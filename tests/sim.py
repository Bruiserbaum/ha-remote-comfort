"""A small house simulator for scenario tests.

Simulated thermostats answer climate service calls (optionally late, never, or
with errors), the house heats and cools with simple physics, and the outdoor
temperature follows a daily curve. Remote Comfort runs for real on top, driven
by Home Assistant's own clock. Invariants are checked on every step.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
import random
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.remote_comfort.const import DOMAIN, default_options

STEP = timedelta(minutes=1)


@dataclass
class Tstat:
    entity_id: str
    temp: float
    mode: str = "heat"
    setpoint: float = 68.0
    low: float = 66.0
    high: float = 74.0
    modes: list[str] = field(default_factory=lambda: ["off", "heat", "cool"])
    gain: float = 0.0  # extra warming per step (upstairs, sun)
    lag_steps: int = 0  # cloud lag before a command shows up
    ignore_modes: set[str] = field(default_factory=set)  # mode commands silently ignored
    error_rate: float = 0.0  # chance a call raises
    available: bool = True
    pending: list[tuple[int, str, Any]] = field(default_factory=list)
    off_by_us_since: datetime | None = None


class House:
    def __init__(self, hass: HomeAssistant, tstats: list[Tstat], *, shared: bool = True,
                 outdoor: tuple[float, float] = (35, 50), celsius: bool = False, seed: int = 1,
                 weather: bool = True) -> None:
        self.hass = hass
        self.t = {x.entity_id: x for x in tstats}
        self.shared = shared
        self.outdoor_range = outdoor
        self.celsius = celsius
        self.rng = random.Random(seed)
        self.step_no = 0
        self.weather = weather
        self.calls: list[tuple[datetime, str, str, dict]] = []
        self.violations: list[str] = []
        self.mode_changes: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
        self.mixed_since: datetime | None = None
        self.user_off: set[str] = set()
        self.entry: MockConfigEntry | None = None

    # ------------------------------------------------------------ world
    def outdoor(self, when: datetime | None = None) -> float:
        when = when or dt_util.now()
        lo, hi = self.outdoor_range
        hour = when.hour + when.minute / 60
        return lo + (hi - lo) * (0.5 - 0.5 * math.cos((hour - 4) / 24 * 2 * math.pi))

    def write(self, x: Tstat) -> None:
        if not x.available:
            self.hass.states.async_set(x.entity_id, "unavailable", {})
            return
        attrs: dict[str, Any] = {
            "current_temperature": round(x.temp, 1),
            "hvac_modes": x.modes,
            "min_temp": 7 if self.celsius else 45,
            "max_temp": 32 if self.celsius else 90,
            "target_temp_step": 0.5 if self.celsius else 1,
        }
        if x.mode in ("heat", "cool"):
            attrs["temperature"] = x.setpoint
        elif x.mode in ("heat_cool", "auto"):
            attrs["target_temp_low"], attrs["target_temp_high"] = x.low, x.high
        attrs["hvac_action"] = self.action(x)
        self.hass.states.async_set(x.entity_id, x.mode, attrs)

    def action(self, x: Tstat) -> str:
        if x.mode == "off":
            return "off"
        heat_sp = x.setpoint if x.mode == "heat" else x.low if x.mode in ("heat_cool", "auto") else None
        cool_sp = x.setpoint if x.mode == "cool" else x.high if x.mode in ("heat_cool", "auto") else None
        if heat_sp is not None and x.temp < heat_sp - 0.5:
            return "heating"
        if cool_sp is not None and x.temp > cool_sp + 0.5:
            return "cooling"
        return "idle"

    def physics(self) -> None:
        out = self.outdoor()
        calls = {e: self.action(x) for e, x in self.t.items()}
        if self.shared:
            # One air handler: if zones call for opposite things, heat wins (zone panel priority).
            if "heating" in calls.values() and "cooling" in calls.values():
                calls = {e: ("idle" if a == "cooling" else a) for e, a in calls.items()}
        for e, x in self.t.items():
            a = calls[e]
            if a == "heating":
                x.temp += 0.12 * (0.56 if self.celsius else 1)
            elif a == "cooling":
                x.temp -= 0.12 * (0.56 if self.celsius else 1)
            x.temp += (out - x.temp) * 0.0006 + x.gain * (0.56 if self.celsius else 1)

    # ---------------------------------------------------------- services
    def register(self) -> None:
        async def set_mode(call: ServiceCall) -> None:
            await self._handle(call, "mode", call.data["hvac_mode"])

        async def set_temp(call: ServiceCall) -> None:
            data = {k: v for k, v in call.data.items() if k != "entity_id"}
            await self._handle(call, "temp", data)

        self.hass.services.async_register("climate", "set_hvac_mode", set_mode)
        self.hass.services.async_register("climate", "set_temperature", set_temp)

        async def forecasts(call: ServiceCall) -> dict:
            now = dt_util.now()
            hours = [now + timedelta(hours=h) for h in range(24)]
            return {"weather.home": {"forecast": [
                {"datetime": h.isoformat(), "temperature": round(self.outdoor(h), 1)} for h in hours]}}

        self.hass.services.async_register("weather", "get_forecasts", forecasts,
                                          supports_response=SupportsResponse.ONLY)

    async def _handle(self, call: ServiceCall, kind: str, value: Any) -> None:
        ids = call.data["entity_id"]
        ids = [ids] if isinstance(ids, str) else ids
        for e in ids:
            x = self.t[e]
            self.calls.append((dt_util.now(), e, kind, value if isinstance(value, dict) else {"mode": value}))
            if not x.available:
                raise HomeAssistantError(f"{e} unavailable")
            if x.error_rate and self.rng.random() < x.error_rate:
                raise HomeAssistantError(f"{e}: cloud error")
            if kind == "mode" and (value in x.ignore_modes or value not in x.modes):
                if value not in x.modes:
                    raise HomeAssistantError(f"{e}: mode {value} not supported")
                continue
            x.pending.append((self.step_no + x.lag_steps, kind, value))
            if x.lag_steps == 0:
                self._apply_pending(x)

    def _apply_pending(self, x: Tstat) -> None:
        keep = []
        for due, kind, value in x.pending:
            if due > self.step_no:
                keep.append((due, kind, value))
                continue
            if kind == "mode":
                if value != x.mode:
                    self.mode_changes[x.entity_id].append((dt_util.now(), value))
                x.mode = value
            else:
                if "temperature" in value:
                    x.setpoint = float(value["temperature"])
                if "target_temp_low" in value:
                    x.low, x.high = float(value["target_temp_low"]), float(value["target_temp_high"])
        x.pending = keep
        self.write(x)

    # -------------------------------------------------------------- user
    def user_mode(self, entity_id: str, mode: str) -> None:
        x = self.t[entity_id]
        x.mode = mode
        self.mode_changes[entity_id].append((dt_util.now(), f"{mode} (user)"))
        if mode == "off":
            self.user_off.add(entity_id)
        else:
            self.user_off.discard(entity_id)
        self.write(x)

    def user_setpoint(self, entity_id: str, value: float) -> None:
        x = self.t[entity_id]
        x.setpoint = value
        self.write(x)

    # ------------------------------------------------------------ setup
    async def setup(self, zones: list[dict], **options: Any) -> MockConfigEntry:
        self.hass.config.units = METRIC_SYSTEM if self.celsius else US_CUSTOMARY_SYSTEM
        self.register()
        for x in self.t.values():
            self.write(x)
        self.write_weather()
        opts = {**default_options("°C" if self.celsius else "°F"), **options}
        if self.weather:
            opts["weather_entity"] = "weather.home"
        self.entry = MockConfigEntry(domain=DOMAIN, title="Home", entry_id="house", options=opts,
                                     subentries_data=zones)
        self.entry.add_to_hass(self.hass)
        assert await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()
        return self.entry

    def write_weather(self) -> None:
        if self.weather:
            self.hass.states.async_set("weather.home", "cloudy", {"temperature": round(self.outdoor(), 1)})

    # ------------------------------------------------------------- run
    async def run(self, freezer, minutes: int, every: Any = None) -> None:
        for _ in range(minutes):
            self.step_no += 1
            freezer.tick(STEP)
            self.physics()
            for x in self.t.values():
                self._apply_pending(x)
            self.write_weather()
            if every:
                every(self)
            async_fire_time_changed(self.hass, dt_util.utcnow())
            await self.hass.async_block_till_done()
            self.check()

    def status(self) -> dict:
        st = self.hass.states.get("sensor.remote_comfort_home_status")
        return dict(st.attributes) if st else {}

    def check(self) -> None:
        now = dt_util.now()
        lo, hi = (12.5, 29.5) if self.celsius else (55, 85)
        for e, x in self.t.items():
            if x.available and not lo <= x.temp <= hi:
                self.violations.append(f"{now:%a %H:%M} {e} at {x.temp:.1f} outside the guard range")
            if x.mode in ("heat", "cool") and not ((10, 32) if self.celsius else (50, 90))[0] <= x.setpoint <= ((10, 32) if self.celsius else (50, 90))[1]:
                self.violations.append(f"{now:%a %H:%M} {e} setpoint {x.setpoint} outside safety limits")
            # Off because of us for too long
            if x.mode == "off" and e not in self.user_off:
                x.off_by_us_since = x.off_by_us_since or now
                if now - x.off_by_us_since > timedelta(minutes=50):
                    self.violations.append(f"{now:%a %H:%M} {e} left off for {(now - x.off_by_us_since)}")
                    x.off_by_us_since = now  # report once per 50 min
            else:
                x.off_by_us_since = None
        if self.shared:
            # Mixed modes only hurt when zones call for opposite things at once.
            wants = {self.action(x) for x in self.t.values() if x.available}
            if {"heating", "cooling"} <= wants:
                self.mixed_since = self.mixed_since or now
                if now - self.mixed_since > timedelta(minutes=20):
                    self.violations.append(f"{now:%a %H:%M} shared unit in mixed modes for {now - self.mixed_since}")
                    self.mixed_since = now
            else:
                self.mixed_since = None

    # --------------------------------------------------------- analysis
    def flips(self, entity_id: str, within: timedelta) -> list[str]:
        """Automatic heat<->cool switches closer together than `within`."""
        out = []
        changes = [(t, m) for t, m in self.mode_changes[entity_id] if m in ("heat", "cool")]
        for (t1, m1), (t2, m2) in zip(changes, changes[1:], strict=False):
            if m1 != m2 and t2 - t1 < within:
                out.append(f"{entity_id}: {m1} at {t1:%a %H:%M} -> {m2} at {t2:%a %H:%M}")
        return out

    def calls_per_hour(self) -> dict[str, int]:
        """Worst hour: number of service calls per thermostat."""
        buckets: dict[tuple[str, str], int] = defaultdict(int)
        for t, e, _k, _v in self.calls:
            buckets[(e, f"{t:%j%H}")] += 1
        worst: dict[str, int] = defaultdict(int)
        for (e, _h), n in buckets.items():
            worst[e] = max(worst[e], n)
        return dict(worst)


def zone(sid: str, title: str, entity_id: str, unit: str | None = "Main unit", **extra: Any) -> dict:
    data = {"name": title, "climate_entity": entity_id, "compensate": False, "changeover": True, **extra}
    if unit:
        data["unit"] = unit
    return {"subentry_id": sid, "subentry_type": "zone", "title": title, "unique_id": None, "data": data}
