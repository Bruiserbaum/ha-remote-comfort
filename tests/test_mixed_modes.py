"""Zones on one unit left in different modes: the odd one pauses, then switches (real HA)."""

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import async_mock_service

from homeassistant.core import HomeAssistant

from tests.test_integration import _add, _climate, _setup

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


async def test_cold_zone_left_in_cool_switches_to_heat(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-11-29 08:50:00-08:00")
    async_mock_service(hass, "climate", "set_temperature")
    set_mode = async_mock_service(hass, "climate", "set_hvac_mode")
    _climate(hass, "climate.up", 63, 68, "cool")
    _climate(hass, "climate.down", 62, 65, "heat")
    entry = await _setup(hass)
    await _add(hass, entry, "zone", {"name": "Upstairs", "climate_entity": "climate.up", "unit": "Main unit", "compensate": True})
    await _add(hass, entry, "zone", {"name": "Downstairs", "climate_entity": "climate.down", "unit": "Main unit", "compensate": True})
    c = entry.runtime_data

    assert [x.data["hvac_mode"] for x in set_mode if x.data["entity_id"] == "climate.up"][-1] == "off"
    assert not [x for x in set_mode if x.data["entity_id"] == "climate.down"]
    _climate(hass, "climate.up", 63, 68, "off")
    status = hass.states.get("sensor.remote_comfort_home_status")
    assert "switching Upstairs to heat after a 5 min pause" in status.attributes["changeover"]["Main unit"]

    for _ in range(4):  # 2-minute updates
        freezer.tick(timedelta(minutes=2))
        await c.async_refresh()
        await hass.async_block_till_done()
    assert set_mode[-1].data == {"entity_id": "climate.up", "hvac_mode": "heat"}
    assert not [x for x in set_mode if x.data["entity_id"] == "climate.down"]
