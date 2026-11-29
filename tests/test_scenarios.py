"""Multi-day scenarios on a simulated house (see sim.py)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from homeassistant.core import HomeAssistant

from tests.sim import House, Tstat, zone

pytest_plugins = ["pytest_homeassistant_custom_component"]

SAT_6AM = "2026-11-28 06:00:00-08:00"
TWO_ZONES = [zone("up", "Upstairs", "climate.up"), zone("down", "Downstairs", "climate.down")]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def report(name: str, house: House, caplog) -> list[str]:
    problems = list(house.violations)
    for e in house.t:
        problems += house.flips(e, timedelta(minutes=55))
    for e, n in house.calls_per_hour().items():
        if n > 12:
            problems.append(f"{e}: {n} service calls in one hour")
    errors = [r.getMessage() for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]
    problems += [f"log error: {m[:200]}" for m in errors]
    print(f"\n=== {name}: {len(problems)} problem(s)")
    for p in problems[:25]:
        print("   ", p)
    for e, ch in house.mode_changes.items():
        print(f"    {e} mode changes: {len(ch)}; final {house.t[e].mode} @ {house.t[e].temp:.1f} (sp {house.t[e].setpoint})")
    print("    status:", house.status().get("changeover"), "| reasons:", house.status().get("reasons", [])[:4])
    return problems


async def test_winter_furnace_shared(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68, gain=0.01), Tstat("climate.down", 62, "heat", 65)],
              outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 72 * 60)
    assert not report("winter, shared unit, upstairs left in cool", h, caplog)


async def test_shoulder_shared(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 70, "cool", 74, gain=0.02), Tstat("climate.down", 68, "heat", 69)],
              outdoor=(42, 82))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 72 * 60)
    assert not report("shoulder season (42-82F), shared unit", h, caplog)


async def test_summer_shared(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 78, "cool", 74, gain=0.03), Tstat("climate.down", 75, "cool", 74)],
              outdoor=(72, 101))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 72 * 60)
    assert not report("summer, shared unit", h, caplog)


async def test_shoulder_separate_units(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 70, "cool", 74, gain=0.02), Tstat("climate.down", 68, "heat", 69)],
              outdoor=(42, 82), shared=False)
    await h.setup([zone("up", "Upstairs", "climate.up", "Upstairs unit"),
                   zone("down", "Downstairs", "climate.down", "Downstairs unit")])
    await h.run(freezer, 72 * 60)
    assert not report("shoulder season, separate units", h, caplog)


async def test_cloud_lag(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68, lag_steps=4), Tstat("climate.down", 62, "heat", 65, lag_steps=4)],
              outdoor=(42, 82))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 48 * 60)
    assert not report("cloud lag 4 min, shoulder", h, caplog)


async def test_long_cloud_lag(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68, lag_steps=9), Tstat("climate.down", 62, "heat", 65, lag_steps=9)],
              outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 24 * 60)
    assert not report("cloud lag 9 min (longer than the 5 min grace)", h, caplog)


async def test_flaky_cloud(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68, error_rate=0.4), Tstat("climate.down", 62, "heat", 65, error_rate=0.4)],
              outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 24 * 60)
    assert not report("40% of calls fail", h, caplog)


async def test_ignores_off(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68, ignore_modes={"off"}), Tstat("climate.down", 62, "heat", 65)],
              outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 12 * 60)
    assert not report("thermostat silently ignores 'off'", h, caplog)


async def test_no_off_mode(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68, modes=["heat", "cool"]),
                     Tstat("climate.down", 62, "heat", 65, modes=["heat", "cool"])], outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 12 * 60)
    assert not report("thermostat has no 'off' mode", h, caplog)


async def test_unavailable_mid_pause(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68), Tstat("climate.down", 62, "heat", 65)], outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 2)
    h.t["climate.up"].available = False
    h.write(h.t["climate.up"])
    await h.run(freezer, 40)
    h.t["climate.up"].available = True
    h.write(h.t["climate.up"])
    await h.run(freezer, 12 * 60)
    assert not report("upstairs unavailable for 40 min during the pause", h, caplog)


async def test_restart_mid_pause(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68), Tstat("climate.down", 62, "heat", 65)], outdoor=(30, 45))
    entry = await h.setup(TWO_ZONES)
    await h.run(freezer, 2)
    assert h.t["climate.up"].mode == "off"
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await h.run(freezer, 12 * 60)
    assert not report("reload during the pause", h, caplog)


async def test_control_off_mid_pause(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68), Tstat("climate.down", 62, "heat", 65)], outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 2)
    assert h.t["climate.up"].mode == "off"
    await hass.services.async_call("switch", "turn_off",
                                   {"entity_id": "switch.remote_comfort_home_thermostat_control"}, blocking=True)
    await h.run(freezer, 6 * 60)
    assert not report("thermostat control switched off during the pause", h, caplog)


async def test_user_changes(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 66, "heat", 66), Tstat("climate.down", 66, "heat", 66)], outdoor=(30, 45))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 60)
    await h.run(freezer, 120)  # 09:00, the "home" period runs until bedtime
    h.user_mode("climate.up", "cool")  # someone wants the bedroom cool, by hand
    await h.run(freezer, 120)
    assert h.t["climate.up"].mode == "cool", h.status().get("changeover")
    assert "changed by hand" in h.status()["changeover"]["Main unit"]
    h.user_setpoint("climate.down", 72)  # someone turns downstairs up: held
    await h.run(freezer, 120)
    assert h.t["climate.down"].setpoint == 72
    # At bedtime (a new period) upstairs is lined up with the unit again
    await h.run(freezer, 13 * 60)
    assert h.t["climate.up"].mode == "heat"
    h.user_mode("climate.down", "off")  # someone turns downstairs off: stays off
    await h.run(freezer, 3 * 60)
    assert h.t["climate.down"].mode == "off"
    assert not report("people changing things", h, caplog)


async def test_no_weather(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 70, "cool", 74, gain=0.02), Tstat("climate.down", 68, "heat", 69)],
              outdoor=(42, 82), weather=False)
    await h.setup(TWO_ZONES)
    await h.run(freezer, 48 * 60)
    assert not report("no weather entity, shoulder", h, caplog)


async def test_celsius(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 17, "cool", 20, gain=0.005), Tstat("climate.down", 16.5, "heat", 18)],
              outdoor=(0, 7), celsius=True)
    await h.setup(TWO_ZONES)
    await h.run(freezer, 48 * 60)
    assert not report("celsius winter", h, caplog)


async def test_dual_setpoint(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 70, "heat_cool", modes=["off", "heat", "cool", "heat_cool"], gain=0.02),
                     Tstat("climate.down", 68, "heat_cool", modes=["off", "heat", "cool", "heat_cool"])],
              outdoor=(42, 82))
    await h.setup(TWO_ZONES)
    await h.run(freezer, 48 * 60)
    assert not report("thermostats in heat_cool (auto) mode", h, caplog)


async def test_unload_mid_pause(hass: HomeAssistant, freezer, caplog) -> None:
    freezer.move_to(SAT_6AM)
    h = House(hass, [Tstat("climate.up", 63, "cool", 68), Tstat("climate.down", 62, "heat", 65)], outdoor=(30, 45))
    entry = await h.setup(TWO_ZONES)
    await h.run(freezer, 2)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    h.violations += [] if h.t["climate.up"].mode != "off" else ["unload left upstairs off"]
    assert not report("integration unloaded during the pause", h, caplog)
