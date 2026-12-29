"""Decision engine for Remote Comfort.

This module is deliberately free of Home Assistant imports so the comfort
logic can be unit tested in isolation. The coordinator gathers state from
Home Assistant, feeds it in as plain dataclasses, and applies the result.

All temperatures (setpoints, offsets, thresholds) are in the house's unit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from statistics import fmean


class Period(StrEnum):
    """What the house is doing right now."""

    HOME = "home"
    WORKING = "working"
    AWAY = "away"
    RETURNING = "returning"
    SLEEP = "sleep"
    VACATION = "vacation"
    PAUSED = "paused"


class DayType(StrEnum):
    REMOTE = "remote"
    OFFICE = "office"
    OFF = "off"


class Mode(StrEnum):
    """User override for the whole house."""

    AUTO = "auto"
    HOME = "home"
    AWAY = "away"
    SLEEP = "sleep"
    VACATION = "vacation"
    PAUSED = "paused"


class Role(StrEnum):
    BEDROOM = "bedroom"
    OFFICE = "office"
    LIVING = "living"
    OTHER = "other"


class SuppressMethod(StrEnum):
    SETBACK = "setback"
    OFF = "off"


OCCUPIED = {Period.HOME, Period.WORKING, Period.RETURNING, Period.SLEEP}

# Which rooms "count" when judging comfort in each period.
ACTIVE_ROLES: dict[Period, set[Role]] = {
    Period.SLEEP: {Role.BEDROOM},
    Period.WORKING: {Role.OFFICE, Role.LIVING},
    Period.HOME: {Role.LIVING, Role.OFFICE, Role.OTHER},
    Period.RETURNING: {Role.LIVING, Role.OFFICE, Role.OTHER},
}


def _hm(value: str) -> int:
    """'HH:MM[:SS]' -> minutes after midnight. Raises ValueError if malformed."""
    parts = str(value).split(":")
    hours, minutes = int(parts[0]), int(parts[1])
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError(f"invalid time {value!r}")
    return hours * 60 + minutes


def _in_window(minute: int, start: int, end: int) -> bool:
    """Half-open window [start, end) that may wrap past midnight."""
    start %= 1440
    end %= 1440
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


@dataclass(slots=True)
class Schedule:
    remote_days: set[int]  # 0 = Monday
    office_days: set[int]
    wake_time: str = "06:30"
    off_day_wake_time: str = "08:00"
    sleep_time: str = "22:30"
    work_start: str = "08:00"
    work_end: str = "17:00"
    leave_time: str = "07:30"
    return_time: str = "17:30"

    def day_type(self, weekday: int) -> DayType:
        if weekday in self.remote_days:
            return DayType.REMOTE
        if weekday in self.office_days:
            return DayType.OFFICE
        return DayType.OFF


@dataclass(slots=True)
class Prefs:
    comfort_cool: float = 74
    comfort_heat: float = 69
    sleep_cool: float = 70
    sleep_heat: float = 66
    away_cool: float = 80
    away_heat: float = 62
    vacation_offset: float = 4
    min_gap: float = 3  # minimum distance between heat and cool targets

    # Lead times (minutes) for reaching the next period's targets.
    wake_lead: int = 30
    sleep_lead: int = 30
    return_lead: int = 45
    lead_per_degree: float = 6  # extra minutes per degree beyond the weather threshold
    max_lead: int = 180

    # Weather
    hot_threshold: float = 90
    cold_threshold: float = 25
    precool_offset: float = 2
    precool_until: str = "14:00"
    hot_away_cap: float = 3  # on hot days, away cool target is at most comfort + this
    cold_away_cap: float = 4  # on cold days, away heat target is at least comfort - this

    # Zones
    idle_zone_offset: float = 2  # relax zones with no active rooms while occupied
    compensation_limit: float = 3

    # Balancing (zones that share one HVAC unit)
    balance_enabled: bool = True
    balance_trigger: float = 1  # leading zone must be this far from target
    balance_spread: float = 3  # ...and this much worse than the zone we close
    balance_safety: float = 3  # never let a closed zone drift further than this
    balance_setback: float = 5
    balance_min_minutes: int = 10
    balance_max_minutes: int = 45
    balance_cooldown_minutes: int = 15
    suppress_method: SuppressMethod = SuppressMethod.SETBACK

    # Presence
    presence_sets_away: bool = False
    # Nobody must be home this long before presence switches to away targets
    # (phones drop off Wi-Fi and motion sensors go quiet while people sit still).
    away_delay: int = 30

    # Absolute limits for anything sent to a thermostat (freeze/overheat guard).
    safety_min: float = 50
    safety_max: float = 90

    # House guard: hard limits on actual room temperatures. Overrides
    # everything (holds, balancing, away/vacation, pause).
    guard_enabled: bool = True
    guard_min: float = 55
    guard_max: float = 85
    guard_margin: float = 2  # must recover this far inside the limit to end
    guard_switch_mode: bool = True  # may switch an off/wrong-mode thermostat

    # Automatic heat/cool changeover (thermostats without a heat/cool mode)
    changeover_enabled: bool = True
    changeover_delta: float = 2  # how far past the opposite target before switching
    changeover_min_minutes: int = 60  # minimum time in a mode before switching again
    changeover_pause_minutes: int = 5  # time in "off" between modes
    heat_lockout: float = 70  # never switch to heat when it's this warm outside
    cool_lockout: float = 55  # never switch to cool when it's this cold outside


@dataclass(slots=True)
class Room:
    room_id: str
    name: str
    zone_id: str
    role: Role
    temperature: float | None
    floor: str | None = None


@dataclass(slots=True)
class Zone:
    zone_id: str
    name: str
    unit: str | None
    hvac_mode: str  # as reported by the thermostat
    thermostat_temp: float | None
    compensate: bool = True
    min_temp: float | None = None
    max_temp: float | None = None
    step: float = 1.0
    floor: str | None = None
    hvac_modes: list[str] | None = None  # supported modes, if known
    changeover: bool = True  # may switch between heat and cool automatically
    # What the zone serves, used when no rooms are set up for it
    # (e.g. {"bedroom"} for an upstairs where you sleep). None = everything.
    roles: set[Role] | None = None


@dataclass(slots=True)
class Weather:
    high: float | None = None  # forecast high over the next ~18 hours
    low: float | None = None  # forecast low over the next ~18 hours
    current: float | None = None


@dataclass(slots=True)
class Inputs:
    now: datetime
    schedule: Schedule
    prefs: Prefs
    zones: list[Zone]
    rooms: list[Room]
    weather: Weather = field(default_factory=Weather)
    occupied: bool | None = None
    mode: Mode = Mode.AUTO
    day_override: DayType | None = None
    # All configured zones, including ones whose thermostat is unavailable.
    # Suppressions for unavailable zones are kept so they can be undone later.
    configured_zone_ids: set[str] | None = None
    # Zones with a manual hold: never switched between heat and cool.
    held_zone_ids: set[str] = field(default_factory=set)


@dataclass(slots=True)
class ZoneDecision:
    zone_id: str
    name: str
    comfort_temp: float | None
    comfort_source: str  # "rooms", "all rooms", "thermostat", "none"
    active_rooms: list[str]
    direction: str | None  # "cool", "heat", "dual" or None when not controlled
    target: float | None  # target in the active direction
    demand: float | None  # degrees away from target (positive = needs conditioning)
    temperature: float | None = None  # setpoint to send (cool/heat modes)
    target_low: float | None = None  # setpoints to send (heat_cool mode)
    target_high: float | None = None
    hvac_mode: str | None = None  # mode to set, when we change it
    suppressed: bool = False
    in_use: bool = False  # serves rooms that matter right now
    guard: bool = False  # house guard is forcing this zone
    reason: str = ""


@dataclass(slots=True)
class Decision:
    period: Period
    day_type: DayType
    cool_target: float
    heat_target: float
    hot_day: bool
    cold_day: bool
    return_lead: int
    reasons: list[str]
    zones: dict[str, ZoneDecision]
    guarded: list[str] = field(default_factory=list)  # zone names under guard
    changeover: dict[str, str] = field(default_factory=dict)  # unit/zone -> status


@dataclass(slots=True)
class _Suppression:
    since: datetime
    prev_mode: str


@dataclass(slots=True)
class _ModeState:
    """Heat/cool state of one HVAC unit (or a zone without a unit)."""

    direction: str  # "cool" or "heat"
    since: datetime
    pending: str | None = None  # switching to this, after the pause
    resume_at: datetime | None = None
    # Zones we owe a mode: switched off for the pause, or told to switch and
    # not yet confirmed. They are retried until the thermostat shows the mode.
    zone_ids: list[str] = field(default_factory=list)
    commanded_at: datetime | None = None
    manual_period: str | None = None  # mode set by hand during this period


@dataclass(slots=True)
class _Guard:
    direction: str  # "cool" or "heat"
    since: datetime
    prev_mode: str | None = None  # set when the guard switched the mode


class Engine:
    """Stateful decision engine (state = active balancing suppressions)."""

    def __init__(self) -> None:
        self.suppressed: dict[str, _Suppression] = {}
        self.cooldown_until: dict[str, datetime] = {}
        self.guarded: dict[str, _Guard] = {}
        self.modes: dict[str, _ModeState] = {}
        # Each thermostat's mode at the last evaluation (to spot changes made by hand).
        self.last_modes: dict[str, str] = {}
        self._prev_modes: dict[str, str] = {}

    def export_state(self) -> dict[str, dict[str, dict[str, str | None]]]:
        """Engine state in a JSON-friendly form (for persistence across restarts)."""
        return {
            "suppressed": {
                zone_id: {"since": sup.since.isoformat(), "prev_mode": sup.prev_mode}
                for zone_id, sup in self.suppressed.items()
            },
            "guarded": {
                zone_id: {"direction": g.direction, "since": g.since.isoformat(), "prev_mode": g.prev_mode}
                for zone_id, g in self.guarded.items()
            },
            "modes": {
                key: {
                    "direction": m.direction,
                    "since": m.since.isoformat(),
                    "pending": m.pending,
                    "resume_at": m.resume_at.isoformat() if m.resume_at else None,
                    "zone_ids": list(m.zone_ids),
                    "manual_period": m.manual_period,
                }
                for key, m in self.modes.items()
            },
        }

    def import_state(self, data: dict) -> None:
        data = data if isinstance(data, dict) else {}
        for zone_id, item in (data.get("suppressed") or {}).items():
            try:
                since = datetime.fromisoformat(item["since"])
                prev_mode = str(item["prev_mode"])
            except (KeyError, TypeError, ValueError):
                continue
            if prev_mode and prev_mode != "off":
                self.suppressed[zone_id] = _Suppression(since=since, prev_mode=prev_mode)
        for zone_id, item in (data.get("guarded") or {}).items():
            try:
                direction = str(item["direction"])
                since = datetime.fromisoformat(item["since"])
                prev_mode = item.get("prev_mode")
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if direction in ("cool", "heat"):
                self.guarded[zone_id] = _Guard(direction, since, str(prev_mode) if prev_mode else None)
        for key, item in (data.get("modes") or {}).items():
            try:
                direction = str(item["direction"])
                since = datetime.fromisoformat(item["since"])
                pending = item.get("pending")
                resume_at = datetime.fromisoformat(item["resume_at"]) if item.get("resume_at") else None
                zone_ids = [str(z) for z in item.get("zone_ids") or []]
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if direction in ("cool", "heat") and pending in (None, "cool", "heat"):
                self.modes[key] = _ModeState(
                    direction, since, pending, resume_at if pending else None,
                    zone_ids, manual_period=item.get("manual_period"),
                )

    def owed_modes(self) -> dict[str, str]:
        """Zones we switched off (balancing or a changeover) -> mode they belong in."""
        owed = {zone_id: sup.prev_mode for zone_id, sup in self.suppressed.items()}
        for state in self.modes.values():
            for zone_id in state.zone_ids:
                owed[zone_id] = state.pending or state.direction
        return owed

    def settle(self, zone_id: str) -> None:
        """A zone was put back in its mode outside the normal cycle (shutdown, failsafe)."""
        self.suppressed.pop(zone_id, None)
        for state in self.modes.values():
            if zone_id in state.zone_ids:
                state.zone_ids.remove(zone_id)
                if state.pending and not state.zone_ids:
                    state.direction, state.pending, state.resume_at = state.pending, None, None

    def release_zone(self, zone_id: str, now: datetime, cooldown_minutes: int) -> None:
        """Forget a suppression (e.g. a person turned the zone back on)."""
        if self.suppressed.pop(zone_id, None) is not None:
            self.cooldown_until[zone_id] = now + timedelta(minutes=cooldown_minutes)

    # ------------------------------------------------------------------ period
    @staticmethod
    def _leads(prefs: Prefs, weather: Weather) -> tuple[bool, bool, int, int]:
        hot = weather.high is not None and weather.high >= prefs.hot_threshold
        cold = weather.low is not None and weather.low <= prefs.cold_threshold
        extra = 0.0
        if hot:
            extra = max(extra, (weather.high - prefs.hot_threshold) * prefs.lead_per_degree)
        if cold:
            extra = max(extra, (prefs.cold_threshold - weather.low) * prefs.lead_per_degree)
        return_lead = min(prefs.max_lead, int(prefs.return_lead + extra))
        wake_lead = min(prefs.max_lead, int(prefs.wake_lead + extra / 2))
        return hot, cold, return_lead, wake_lead

    @staticmethod
    def scheduled_period(
        now: datetime,
        schedule: Schedule,
        prefs: Prefs,
        day_type: DayType,
        return_lead: int,
        wake_lead: int,
    ) -> Period:
        minute = now.hour * 60 + now.minute
        wake = _hm(schedule.off_day_wake_time if day_type is DayType.OFF else schedule.wake_time)
        sleep = _hm(schedule.sleep_time)
        if _in_window(minute, sleep - prefs.sleep_lead, wake - wake_lead):
            return Period.SLEEP
        if day_type is DayType.REMOTE:
            if _in_window(minute, _hm(schedule.work_start), _hm(schedule.work_end)):
                return Period.WORKING
            return Period.HOME
        if day_type is DayType.OFFICE:
            leave = _hm(schedule.leave_time)
            back = _hm(schedule.return_time)
            if _in_window(minute, back - return_lead, back):
                return Period.RETURNING
            if _in_window(minute, leave, back - return_lead):
                return Period.AWAY
        return Period.HOME

    # ----------------------------------------------------------------- evaluate
    def evaluate(self, inp: Inputs) -> Decision:
        prefs = inp.prefs
        reasons: list[str] = []
        hot, cold, return_lead, wake_lead = self._leads(prefs, inp.weather)

        # Day type: before wake-up we are still on "yesterday's" night, but the
        # sleep window covers that, so today's weekday is fine.
        day_type = inp.day_override or inp.schedule.day_type(inp.now.weekday())
        period = self.scheduled_period(
            inp.now, inp.schedule, prefs, day_type, return_lead, wake_lead
        )

        if inp.mode is Mode.PAUSED:
            period = Period.PAUSED
            reasons.append("Paused by user")
        elif inp.mode is Mode.VACATION:
            period = Period.VACATION
            reasons.append("Vacation mode")
        elif inp.mode is Mode.AWAY:
            period = Period.AWAY
            reasons.append("Forced away by user")
        elif inp.mode is Mode.SLEEP:
            period = Period.SLEEP
            reasons.append("Forced sleep by user")
        elif inp.mode is Mode.HOME:
            if period in (Period.AWAY, Period.RETURNING):
                period = Period.HOME
            reasons.append("Forced home by user")
        else:
            if inp.occupied and period in (Period.AWAY, Period.RETURNING):
                period = Period.HOME
                reasons.append("Someone is home during a scheduled away period")
            elif (
                inp.occupied is False
                and prefs.presence_sets_away
                and period in (Period.HOME, Period.WORKING)
            ):
                period = Period.AWAY
                reasons.append("Nobody is home")

        cool, heat = self._house_targets(inp, period, hot, cold, reasons)

        zones: dict[str, ZoneDecision] = {}
        changeover: dict[str, str] = {}
        if period is not Period.PAUSED:
            overrides = self._changeover(inp, period, cool, heat, reasons, changeover)
            zones = self._zone_targets(inp, period, cool, heat, overrides)
            self._balance(inp, period, zones, reasons)
        else:
            # Never leave a zone off because of a changeover, even when paused.
            present = {z.zone_id: z for z in inp.zones}
            for state in self.modes.values():
                if state.pending:
                    state.direction, state.pending, state.resume_at = state.pending, None, None
                    state.since = state.commanded_at = inp.now
                for zone_id in list(state.zone_ids):
                    zone = present.get(zone_id)
                    if zone is None:
                        continue  # unavailable: keep owing it
                    if zone.hvac_mode == "off":
                        zones[zone_id] = ZoneDecision(
                            zone_id, zone.name, None, "none", [], None, None, None,
                            hvac_mode=state.direction, reason="Finishing changeover",
                        )
                    else:
                        state.zone_ids.remove(zone_id)
            # Hand back anything we closed.
            for zone in inp.zones:
                if (sup := self.suppressed.pop(zone.zone_id, None)) is not None:
                    zones[zone.zone_id] = ZoneDecision(
                        zone.zone_id, zone.name, None, "none", [], None, None, None,
                        hvac_mode=sup.prev_mode if zone.hvac_mode == "off" else None,
                        reason="Released on pause",
                    )

        guarded = self._guard(inp, zones, reasons)

        return Decision(
            period=period,
            day_type=day_type,
            cool_target=cool,
            heat_target=heat,
            hot_day=hot,
            cold_day=cold,
            return_lead=return_lead,
            reasons=reasons,
            zones=zones,
            guarded=guarded,
            changeover=changeover,
        )

    def _house_targets(
        self, inp: Inputs, period: Period, hot: bool, cold: bool, reasons: list[str]
    ) -> tuple[float, float]:
        p = inp.prefs
        if period is Period.SLEEP:
            cool, heat = p.sleep_cool, p.sleep_heat
        elif period is Period.AWAY:
            cool, heat = p.away_cool, p.away_heat
        elif period is Period.VACATION:
            cool, heat = p.away_cool + p.vacation_offset, p.away_heat - p.vacation_offset
        else:
            cool, heat = p.comfort_cool, p.comfort_heat

        minute = inp.now.hour * 60 + inp.now.minute
        if hot:
            reasons.append(f"Hot day ahead (forecast high {inp.weather.high:g})")
            if period is Period.AWAY and cool > p.comfort_cool + p.hot_away_cap:
                cool = p.comfort_cool + p.hot_away_cap
                reasons.append("Limiting away drift so the house doesn't heat-soak")
            if period in (Period.HOME, Period.WORKING) and minute < _hm(p.precool_until):
                cool -= p.precool_offset
                reasons.append(f"Pre-cooling until {p.precool_until}")
        if cold:
            reasons.append(f"Cold day ahead (forecast low {inp.weather.low:g})")
            if period is Period.AWAY and heat < p.comfort_heat - p.cold_away_cap:
                heat = p.comfort_heat - p.cold_away_cap
                reasons.append("Limiting away setback so recovery stays short")

        return cool, heat

    @staticmethod
    def _direction(mode: str) -> str | None:
        if mode == "cool":
            return "cool"
        if mode == "heat":
            return "heat"
        if mode in ("heat_cool", "auto"):
            return "dual"
        return None

    def _zone_comfort(
        self, inp: Inputs, period: Period, zone: Zone, cool: float, heat: float
    ) -> tuple[float | None, str, list[str], bool, bool, float, float]:
        """(comfort, source, rooms used, idle, in use, zone cool target, zone heat target)."""
        p = inp.prefs
        roles = ACTIVE_ROLES.get(period)
        rooms = [r for r in inp.rooms if r.zone_id == zone.zone_id]
        active = [r for r in rooms if roles is None or r.role in roles]
        readings = [r.temperature for r in active if r.temperature is not None]
        source = "rooms"
        names = [r.name for r in active]
        if not readings:
            readings = [r.temperature for r in rooms if r.temperature is not None]
            source = "all rooms"
            names = [r.name for r in rooms]
        if not readings and zone.thermostat_temp is not None:
            readings = [zone.thermostat_temp]
            source = "thermostat"
            names = []
        comfort = round(fmean(readings), 2) if readings else None
        if comfort is None:
            source = "none"
        if rooms:
            idle = bool(roles is not None and not active)
            in_use = bool(roles is not None and active and source == "rooms")
        elif zone.roles:
            # No rooms set up: the zone's own "what's in this zone" decides.
            idle = bool(roles is not None and not (zone.roles & roles))
            in_use = bool(roles is not None and zone.roles & roles)
            names = sorted(r.value for r in zone.roles & roles) if in_use and roles else []
        else:
            idle, in_use = False, False
        z_cool, z_heat = cool, heat
        if idle:
            z_cool += p.idle_zone_offset
            z_heat -= p.idle_zone_offset
        return comfort, source, names, idle, in_use, z_cool, z_heat

    def _effective_mode(self, zone: Zone) -> str:
        """The mode a zone is really in, seeing through 'off' that we caused."""
        if zone.hvac_mode == "off":
            sup = self.suppressed.get(zone.zone_id)
            if sup is not None:
                return sup.prev_mode
            for state in self.modes.values():
                if zone.zone_id in state.zone_ids:
                    return state.pending or state.direction
        return zone.hvac_mode

    def _zone_targets(
        self,
        inp: Inputs,
        period: Period,
        cool: float,
        heat: float,
        overrides: dict[str, str] | None = None,
    ) -> dict[str, ZoneDecision]:
        p = inp.prefs
        overrides = overrides or {}
        out: dict[str, ZoneDecision] = {}
        for zone in inp.zones:
            comfort, source, names, idle, in_use, z_cool, z_heat = self._zone_comfort(
                inp, period, zone, cool, heat
            )
            sup = self.suppressed.get(zone.zone_id)
            mode = sup.prev_mode if sup and zone.hvac_mode == "off" else zone.hvac_mode
            override = overrides.get(zone.zone_id)
            if override is not None:
                mode = override
            direction = self._direction(mode)

            # Bias the thermostat so the rooms that matter hit the target,
            # not wherever the thermostat happens to hang on the wall.
            bias = 0.0
            if (
                zone.compensate
                and source in ("rooms", "all rooms")
                and zone.thermostat_temp is not None
                and comfort is not None
            ):
                bias = max(
                    -p.compensation_limit,
                    min(p.compensation_limit, zone.thermostat_temp - comfort),
                )

            if idle:
                reason = "Not in use right now, relaxed"
            elif names:
                reason = f"Comfort for {', '.join(names)} ({source})"
            else:
                reason = f"Comfort from {source}"
            dec = ZoneDecision(
                zone_id=zone.zone_id,
                name=zone.name,
                comfort_temp=comfort,
                comfort_source=source,
                active_rooms=names,
                direction=direction,
                target=None,
                demand=None,
                in_use=in_use,
                reason=reason,
            )
            if direction == "cool":
                dec.target = z_cool
                dec.temperature = self._fit(zone, z_cool + bias, p)
                if comfort is not None:
                    dec.demand = round(comfort - z_cool, 2)
            elif direction == "heat":
                dec.target = z_heat
                dec.temperature = self._fit(zone, z_heat + bias, p)
                if comfort is not None:
                    dec.demand = round(z_heat - comfort, 2)
            elif direction == "dual":
                # Dual-setpoint thermostats need a gap; the cool side wins.
                z_heat = min(z_heat, z_cool - p.min_gap)
                dec.target_low = self._fit(zone, z_heat + bias, p)
                dec.target_high = self._fit(zone, z_cool + bias, p)
            elif override == "off":
                dec.reason = "Changeover pause"
            else:
                dec.reason = f"Thermostat is {zone.hvac_mode}; not controlling"
            if override is not None and override != zone.hvac_mode:
                dec.hvac_mode = override
                if override != "off":
                    dec.reason = f"Switched to {override}"
            out[zone.zone_id] = dec
        return out

    # --------------------------------------------------------------- changeover
    def _changeover(
        self,
        inp: Inputs,
        period: Period,
        cool: float,
        heat: float,
        reasons: list[str],
        status: dict[str, str],
    ) -> dict[str, str]:
        """Pick heat or cool for thermostats that can't do both at once.

        Zones on the same HVAC unit switch together. Returns zone -> mode to set.
        """
        p = inp.prefs
        now = inp.now
        grace = timedelta(minutes=5)
        overrides: dict[str, str] = {}
        self._prev_modes = self.last_modes
        self.last_modes = {z.zone_id: z.hvac_mode for z in inp.zones}
        groups: dict[str, list[Zone]] = {}
        for zone in inp.zones:
            key = f"unit:{zone.unit}" if zone.unit else f"zone:{zone.zone_id}"
            groups.setdefault(key, []).append(zone)
        if inp.configured_zone_ids is not None:
            # Forget units whose zones were all removed (keep ones merely unavailable).
            for key in list(self.modes):
                st = self.modes[key]
                if key.startswith("zone:") and key[5:] not in inp.configured_zone_ids:
                    self.modes.pop(key)
                elif st.pending:
                    st.zone_ids = [z for z in st.zone_ids if z in inp.configured_zone_ids]

        for key, members in groups.items():
            label = key.split(":", 1)[1] if key.startswith("unit:") else members[0].name
            if any(z.zone_id in self.guarded for z in members):
                status[label] = "house guard in control"
                continue
            st = self.modes.get(key)

            # --- in the middle of a switch: pause, then the new mode
            if st is not None and st.pending:
                ours = [z for z in members if z.zone_id in st.zone_ids]
                interfered = [
                    z for z in ours
                    if z.hvac_mode not in ("off", st.pending)
                    and (st.commanded_at is None or now - st.commanded_at > grace)
                ]
                if interfered and all(z.hvac_mode == st.direction for z in interfered):
                    # Still in the old mode: the thermostat ignored "off" (some
                    # can't be switched off remotely). Skip the pause.
                    for z in ours:
                        overrides[z.zone_id] = st.pending
                    reasons.append(f"{label}: thermostat didn't turn off; switching straight to {st.pending}")
                    st.direction, st.pending, st.resume_at = st.pending, None, None
                    st.since = st.commanded_at = now
                    status[label] = f"{st.direction} (just switched, no pause)"
                    continue
                if interfered:
                    st.direction = interfered[0].hvac_mode if interfered[0].hvac_mode in ("cool", "heat") else st.direction
                    # Zones still off from our pause go back to the mode they had.
                    for z in ours:
                        if z.hvac_mode == "off":
                            overrides[z.zone_id] = st.direction
                    st.pending, st.resume_at = None, None
                    st.zone_ids = [z.zone_id for z in ours if z.hvac_mode == "off"]
                    st.commanded_at = now
                    st.since, st.manual_period = now, period.value
                    status[label] = "mode changed by hand; automatic changeover paused"
                    reasons.append(f"{label}: mode changed by hand during changeover; leaving it")
                    continue
                if st.resume_at is None or now >= st.resume_at:
                    for z in ours:
                        overrides[z.zone_id] = st.pending
                    reasons.append(f"{label}: switched to {st.pending}")
                    # zone_ids stay until each thermostat confirms the new mode.
                    st.direction, st.pending, st.resume_at = st.pending, None, None
                    st.since = st.commanded_at = now
                    status[label] = f"{st.direction} (just switched)"
                else:
                    for z in ours:
                        overrides[z.zone_id] = "off"
                    left = max(1, int((st.resume_at - now).total_seconds() // 60))
                    status[label] = f"pausing before {st.pending} ({left} min)"
                    reasons.append(f"{label}: off for {left} more min before switching to {st.pending}")
                continue

            # --- after a switch: make sure every thermostat really changed mode
            if st is not None and st.zone_ids:
                retry = False
                for z in members:
                    if z.zone_id not in st.zone_ids:
                        continue
                    if z.hvac_mode != "off":
                        st.zone_ids.remove(z.zone_id)  # confirmed (or changed by hand: handled below)
                    elif st.commanded_at is None or now - st.commanded_at > grace:
                        overrides[z.zone_id] = st.direction
                        retry = True
                if retry:
                    st.commanded_at = now
                    reasons.append(f"{label}: thermostat didn't switch to {st.direction}; retrying")

            modes = {z.zone_id: self._effective_mode(z) for z in members}
            if any(m in ("heat_cool", "auto") for m in modes.values()):
                status[label] = "thermostat handles heat/cool itself"
                continue
            running = {m for m in modes.values() if m in ("cool", "heat")}
            if not running:
                status[label] = "off"
                continue
            if len(running) > 1:
                self._resolve_mixed(inp, period, key, label, members, modes, cool, heat, overrides, reasons, status)
                continue
            current = next(iter(running))
            on_zones = [z for z in members if modes[z.zone_id] == current]

            if st is None:
                st = self.modes[key] = _ModeState(current, now)
            elif st.direction != current:
                if st.commanded_at is not None and now - st.commanded_at < grace:
                    # Thermostat hasn't caught up with our switch yet: repeat it.
                    for z in on_zones:
                        overrides[z.zone_id] = st.direction
                    status[label] = f"{st.direction} (waiting for thermostat)"
                    continue
                st.direction, st.since, st.manual_period = current, now, period.value
                st.commanded_at = None
                reasons.append(f"{label}: mode changed to {current} by hand; leaving it until the next period")
            if st.manual_period is not None:
                if st.manual_period == period.value:
                    status[label] = f"{current} (set by hand)"
                    continue
                st.manual_period = None

            status[label] = current
            if not p.changeover_enabled or not all(z.changeover for z in members):
                continue
            if any(z.zone_id in inp.held_zone_ids for z in members):
                status[label] = f"{current} (manual hold)"
                continue

            need_heat = need_cool = False
            for z in on_zones:
                comfort, _, _, _, _, z_cool, z_heat = self._zone_comfort(inp, period, z, cool, heat)
                if comfort is None:
                    continue
                need_heat |= comfort <= z_heat - p.changeover_delta
                need_cool |= comfort >= z_cool + p.changeover_delta
            want = None
            if current == "cool" and need_heat and not need_cool:
                want = "heat"
            elif current == "heat" and need_cool and not need_heat:
                want = "cool"
            if want is None:
                continue
            if any(z.hvac_modes is not None and want not in z.hvac_modes for z in on_zones):
                status[label] = f"{current} (needs {want}, but the thermostat can't)"
                continue
            outdoor = inp.weather.current
            if outdoor is not None and want == "heat" and outdoor >= p.heat_lockout:
                status[label] = f"{current} (heat locked out: {outdoor:g}° outside)"
                continue
            if outdoor is not None and want == "cool" and outdoor <= p.cool_lockout:
                status[label] = f"{current} (cooling locked out: {outdoor:g}° outside)"
                continue
            wait = st.since + timedelta(minutes=p.changeover_min_minutes) - now
            if wait > timedelta(0):
                left = max(1, int(wait.total_seconds() // 60))
                status[label] = f"{current} (needs {want}; can switch in {left} min)"
                continue

            for z in on_zones:
                self.suppressed.pop(z.zone_id, None)  # balancing restarts in the new mode
            if p.changeover_pause_minutes > 0 and all(_can_turn_off(z) for z in on_zones):
                st.pending = want
                st.resume_at = now + timedelta(minutes=p.changeover_pause_minutes)
                st.zone_ids = [z.zone_id for z in on_zones]
                st.commanded_at = now
                for z in on_zones:
                    overrides[z.zone_id] = "off"
                status[label] = f"pausing before {want} ({p.changeover_pause_minutes} min)"
                reasons.append(f"{label}: switching from {current} to {want}")
            else:
                st.direction, st.since, st.commanded_at = want, now, now
                for z in on_zones:
                    overrides[z.zone_id] = want
                status[label] = f"{want} (just switched)"
                reasons.append(f"{label}: switched from {current} to {want}")
        return overrides

    def _resolve_mixed(
        self,
        inp: Inputs,
        period: Period,
        key: str,
        label: str,
        members: list[Zone],
        modes: dict[str, str],
        cool: float,
        heat: float,
        overrides: dict[str, str],
        reasons: list[str],
        status: dict[str, str],
    ) -> None:
        """Zones on one unit disagree (one heating, one cooling).

        A shared unit can only do one at a time, so pick the mode the house
        needs most and bring the odd zones in line (through the usual pause).
        """
        p = inp.prefs
        now = inp.now
        desc = ", ".join(f"{z.name} {modes[z.zone_id]}" for z in members if modes[z.zone_id] in ("cool", "heat"))
        prefix = f"mixed modes ({desc})"
        if not p.changeover_enabled or not all(z.changeover for z in members):
            status[label] = f"{prefix}; automatic heat/cool is off, so leaving alone"
            return
        if any(z.zone_id in inp.held_zone_ids for z in members):
            status[label] = f"{prefix}; manual hold, leaving alone"
            return
        st = self.modes.get(key)
        if st is not None and st.commanded_at is not None and now - st.commanded_at < timedelta(minutes=5):
            status[label] = f"{prefix}; waiting for the thermostats to catch up"
            return
        unit_mode = st.direction if st is not None else None
        by_hand = [
            z for z in members
            if modes[z.zone_id] in ("cool", "heat")
            and modes[z.zone_id] != unit_mode
            and self._prev_modes.get(z.zone_id) not in (None, z.hvac_mode)
        ]
        if by_hand:
            # Someone just switched a zone to the other mode: people win,
            # until the next period (bedtime, morning...).
            if st is None:
                others = [modes[z.zone_id] for z in members if z not in by_hand and modes[z.zone_id] in ("cool", "heat")]
                st = self.modes[key] = _ModeState(others[0] if others else modes[by_hand[0].zone_id], now)
            st.manual_period = period.value
            reasons.append(f"{label}: {', '.join(z.name for z in by_hand)} switched to "
                           f"{modes[by_hand[0].zone_id]} by hand; leaving it until the next period")
        if st is not None and st.manual_period == period.value:
            status[label] = f"{prefix}; changed by hand, leaving it until the next period"
            return
        if st is not None and st.manual_period is not None:
            st.manual_period = _ACKNOWLEDGED  # a new period: line the zones up when needed

        heat_need = cool_need = 0.0
        for z in members:
            comfort, _, _, _, _, z_cool, z_heat = self._zone_comfort(inp, period, z, cool, heat)
            if comfort is None:
                continue
            heat_need = max(heat_need, z_heat - comfort)
            cool_need = max(cool_need, comfort - z_cool)
        want = None
        if heat_need >= p.changeover_delta and heat_need > cool_need:
            want = "heat"
        elif cool_need >= p.changeover_delta and cool_need > heat_need:
            want = "cool"
        outdoor = inp.weather.current
        if want == "heat" and outdoor is not None and outdoor >= p.heat_lockout:
            want = None
        if want == "cool" and outdoor is not None and outdoor <= p.cool_lockout:
            want = None
        if want is None:
            status[label] = f"{prefix}; nothing needs heat or cooling right now"
            return
        odd = [z for z in members if modes[z.zone_id] in ("cool", "heat") and modes[z.zone_id] != want]
        if any(z.hvac_modes is not None and want not in z.hvac_modes for z in odd):
            status[label] = f"{prefix}; needs {want}, but a thermostat can't"
            return

        other = "cool" if want == "heat" else "heat"
        st = self.modes.get(key) or _ModeState(other, now)
        self.modes[key] = st
        for z in odd:
            self.suppressed.pop(z.zone_id, None)
        names = ", ".join(z.name for z in odd)
        reasons.append(f"{label}: {names} set to {other} while the unit needs {want}; switching")
        if p.changeover_pause_minutes > 0 and all(_can_turn_off(z) for z in odd):
            st.pending = want
            st.resume_at = now + timedelta(minutes=p.changeover_pause_minutes)
            st.zone_ids = [z.zone_id for z in odd]
            st.commanded_at = now
            st.manual_period = None
            for z in odd:
                overrides[z.zone_id] = "off"
            status[label] = f"{prefix}; switching {names} to {want} after a {p.changeover_pause_minutes} min pause"
        else:
            st.direction, st.since, st.commanded_at, st.manual_period = want, now, now, None
            st.zone_ids = [z.zone_id for z in odd]
            for z in odd:
                overrides[z.zone_id] = want
            status[label] = f"{prefix}; switched {names} to {want}"

    @staticmethod
    def _fit(zone: Zone, value: float, p: Prefs) -> float:
        step = zone.step if zone.step and zone.step > 0 else 1.0
        value = min(p.safety_max, max(p.safety_min, value))
        value = round(value / step) * step
        if zone.min_temp is not None:
            value = max(zone.min_temp, value)
        if zone.max_temp is not None:
            value = min(zone.max_temp, value)
        return round(value, 2)

    # -------------------------------------------------------------------- guard
    @staticmethod
    def _blank(zone: Zone) -> ZoneDecision:
        return ZoneDecision(zone.zone_id, zone.name, None, "none", [], None, None, None)

    def _guard(self, inp: Inputs, zones: dict[str, ZoneDecision], reasons: list[str]) -> list[str]:
        """Hard indoor limits. Runs last, so it overrides every other decision."""
        p = inp.prefs
        if inp.configured_zone_ids is not None:
            for zone_id in list(self.guarded):
                if zone_id not in inp.configured_zone_ids:
                    self.guarded.pop(zone_id)
        active: list[str] = []
        for zone in inp.zones:
            temps = [
                r.temperature for r in inp.rooms
                if r.zone_id == zone.zone_id and r.temperature is not None
            ]
            if zone.thermostat_temp is not None:
                temps.append(zone.thermostat_temp)
            hottest = max(temps) if temps else None
            coldest = min(temps) if temps else None
            g = self.guarded.get(zone.zone_id)

            if g is not None:
                recovered = (
                    not p.guard_enabled
                    or not temps
                    or (g.direction == "cool" and hottest <= p.guard_max - p.guard_margin)
                    or (g.direction == "heat" and coldest >= p.guard_min + p.guard_margin)
                )
                if recovered:
                    self.guarded.pop(zone.zone_id)
                    if g.prev_mode is not None and g.prev_mode != zone.hvac_mode:
                        dec = zones.get(zone.zone_id) or self._blank(zone)
                        # Mode goes back; setpoints follow next cycle in that mode.
                        dec.hvac_mode = g.prev_mode
                        dec.temperature = dec.target_low = dec.target_high = None
                        dec.reason = f"Guard ended; restoring {g.prev_mode}"
                        zones[zone.zone_id] = dec
                    reasons.append(f"Guard ended for {zone.name}")
                    continue
            elif p.guard_enabled and temps:
                if hottest >= p.guard_max:
                    g = _Guard("cool", inp.now)
                elif coldest <= p.guard_min:
                    g = _Guard("heat", inp.now)
                else:
                    continue
                self.guarded[zone.zone_id] = g
            else:
                continue

            # Guard is active for this zone.
            active.append(zone.name)
            mode = self._effective_mode(zone)
            if zone.hvac_mode == "off":
                self.settle(zone.zone_id)  # the guard takes over any mode we owed this zone
            else:
                self.suppressed.pop(zone.zone_id, None)
            compatible = ("cool", "heat_cool", "auto") if g.direction == "cool" else ("heat", "heat_cool", "auto")
            dec = zones.get(zone.zone_id) or self._blank(zone)
            zones[zone.zone_id] = dec
            dec.suppressed = False
            dec.guard = True
            reading = hottest if g.direction == "cool" else coldest
            if mode in compatible:
                target_mode = mode
            elif p.guard_switch_mode and (zone.hvac_modes is None or g.direction in zone.hvac_modes):
                target_mode = g.direction
                if g.prev_mode is None:
                    g.prev_mode = mode
            else:
                dec.hvac_mode = None
                dec.temperature = dec.target_low = dec.target_high = None
                dec.reason = f"Guard: {reading:g}° but the thermostat is {zone.hvac_mode} and may not be switched"
                reasons.append(f"GUARD: {zone.name} is at {reading:g}° and can't be corrected automatically")
                continue
            dec.hvac_mode = target_mode if target_mode != zone.hvac_mode else None

            cool_to = min(p.comfort_cool, p.guard_max - p.guard_margin)
            heat_to = max(p.comfort_heat, p.guard_min + p.guard_margin)
            if target_mode == "cool":
                dec.temperature, dec.target_low, dec.target_high = self._fit(zone, cool_to, p), None, None
            elif target_mode == "heat":
                dec.temperature, dec.target_low, dec.target_high = self._fit(zone, heat_to, p), None, None
            else:
                dec.temperature = None
                dec.target_high = self._fit(zone, cool_to, p)
                dec.target_low = self._fit(zone, min(heat_to, cool_to - p.min_gap), p)
            verb = "cooling" if g.direction == "cool" else "heating"
            dec.reason = f"Guard: {reading:g}° is past the limit; {verb}"
            reasons.append(f"GUARD: {zone.name} is at {reading:g}°, {verb} regardless of schedule")
        return active

    # ---------------------------------------------------------------- balancing
    def _balance(
        self,
        inp: Inputs,
        period: Period,
        decisions: dict[str, ZoneDecision],
        reasons: list[str],
    ) -> None:
        p = inp.prefs
        now = inp.now
        zones_by_id = {z.zone_id: z for z in inp.zones}

        def release(zone_id: str, why: str) -> None:
            sup = self.suppressed.pop(zone_id)
            self.cooldown_until[zone_id] = now + timedelta(minutes=p.balance_cooldown_minutes)
            dec = decisions.get(zone_id)
            zone = zones_by_id.get(zone_id)
            if dec is not None and zone is not None and zone.hvac_mode == "off":
                dec.hvac_mode = sup.prev_mode
            if dec is not None:
                dec.reason = f"Released: {why}"

        # Forget suppressions only for zones removed from the configuration.
        # A zone whose thermostat is merely unavailable keeps its record so a
        # zone we switched off gets switched back on when it returns.
        if inp.configured_zone_ids is not None:
            for zone_id in list(self.suppressed):
                if zone_id not in inp.configured_zone_ids:
                    self.suppressed.pop(zone_id)

        # A zone outside any unit group can't be balanced; let go of any record.
        for zone in inp.zones:
            if not zone.unit and zone.zone_id in self.suppressed:
                release(zone.zone_id, "not part of a shared unit")

        allowed = p.balance_enabled and period in OCCUPIED
        groups: dict[str, list[Zone]] = {}
        for zone in inp.zones:
            if zone.unit:
                groups.setdefault(zone.unit, []).append(zone)

        for unit, members in groups.items():
            decs = [decisions[z.zone_id] for z in members]
            directions = {d.direction for d in decs if d.direction}
            usable = (
                allowed
                and len(members) >= 2
                and len(directions) == 1
                and next(iter(directions)) in ("cool", "heat")
            )
            if not usable:
                for z in members:
                    if z.zone_id in self.suppressed:
                        release(z.zone_id, "balancing not applicable")
                continue

            open_decs = [
                d for d in decs if d.zone_id not in self.suppressed and d.demand is not None
            ]
            leader = max(open_decs, key=lambda d: d.demand, default=None)
            lead_demand = leader.demand if leader else None

            for dec in decs:
                if dec is leader:
                    continue
                sup = self.suppressed.get(dec.zone_id)
                if dec.demand is None:
                    # No temperature for this zone: never keep it closed blind.
                    if sup is not None:
                        release(dec.zone_id, "lost temperature data")
                    continue
                if sup is not None:
                    elapsed = (now - sup.since).total_seconds() / 60
                    if dec.demand >= p.balance_safety:
                        release(dec.zone_id, "zone drifted too far")
                    elif elapsed >= p.balance_max_minutes:
                        release(dec.zone_id, "maximum closed time reached")
                    elif (lead_demand is None or lead_demand <= 0) and elapsed >= p.balance_min_minutes:
                        release(dec.zone_id, "other zones caught up")
                    else:
                        self._apply_suppression(dec, p, leader, zones_by_id[dec.zone_id])
                    continue

                if now < self.cooldown_until.get(dec.zone_id, now) or dec.zone_id in self.guarded:
                    continue
                if lead_demand is None or lead_demand < p.balance_trigger:
                    continue
                if lead_demand - dec.demand < p.balance_spread:
                    continue
                # Occupied zones are only closed once they're at/below target;
                # idle zones may drift up to the safety margin.
                limit = 0 if dec.in_use else p.balance_safety - 1
                if dec.demand > limit:
                    continue
                zone = zones_by_id[dec.zone_id]
                self.suppressed[dec.zone_id] = _Suppression(since=now, prev_mode=zone.hvac_mode)
                self._apply_suppression(dec, p, leader, zone)

            if any(d.suppressed for d in decs) and leader is not None:
                reasons.append(
                    f"Balancing {unit}: pushing air to {leader.name}"
                )

    def _apply_suppression(
        self, dec: ZoneDecision, p: Prefs, leader: ZoneDecision | None, zone: Zone
    ) -> None:
        dec.suppressed = True
        to = f" to favor {leader.name}" if leader else ""
        if p.suppress_method is SuppressMethod.OFF:
            dec.hvac_mode = "off"
            dec.temperature = None
            dec.reason = f"Closed{to} (zone off)"
        else:
            if dec.direction == "cool":
                dec.temperature = self._fit(zone, (dec.target or 0) + p.balance_setback, p)
            else:
                dec.temperature = self._fit(zone, (dec.target or 0) - p.balance_setback, p)
            dec.reason = f"Closed{to} (setback)"


_ACKNOWLEDGED = "acknowledged"  # manual_period: a hand change whose period has ended


def _can_turn_off(zone: Zone) -> bool:
    """Whether the changeover pause can switch this thermostat off."""
    return zone.hvac_modes is None or "off" in zone.hvac_modes
