"""Sensors: house status, targets, zone comfort and room temperatures."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RemoteComfortConfigEntry
from .const import CONF_CLIMATE, CONF_ROLE, CONF_SENSORS, CONF_UNIT, SUBENTRY_ROOM, SUBENTRY_ZONE
from .coordinator import RemoteComfortCoordinator
from .engine import Period
from .entity import RemoteComfortEntity, ZoneEntity, zone_of


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RemoteComfortConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            StatusSensor(coordinator),
            TargetSensor(coordinator, "cool_target"),
            TargetSensor(coordinator, "heat_target"),
            WeatherSensor(coordinator, "outdoor_temperature", "current"),
            WeatherSensor(coordinator, "forecast_high", "high"),
            WeatherSensor(coordinator, "forecast_low", "low"),
            SetupCheckSensor(coordinator),
        ]
    )
    for sub in entry.subentries.values():
        if sub.subentry_type == SUBENTRY_ZONE:
            async_add_entities(
                [
                    ZoneComfortSensor(coordinator, sub),
                    ZoneThermostatSensor(coordinator, sub),
                    ZoneSetpointSensor(coordinator, sub),
                    ZoneActivitySensor(coordinator, sub),
                ],
                config_subentry_id=sub.subentry_id,
            )
        elif sub.subentry_type == SUBENTRY_ROOM:
            async_add_entities([RoomSensor(coordinator, sub)], config_subentry_id=sub.subentry_id)


class StatusSensor(RemoteComfortEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [p.value for p in Period]

    def __init__(self, coordinator: RemoteComfortCoordinator) -> None:
        super().__init__(coordinator, "status")

    @property
    def native_value(self) -> str:
        return self.coordinator.data.period.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.coordinator.data
        w = self.coordinator.weather
        return {
            "day_type": d.day_type.value,
            "reasons": d.reasons,
            "hot_day": d.hot_day,
            "cold_day": d.cold_day,
            "forecast_high": w.high,
            "forecast_low": w.low,
            "outdoor_temperature": w.current,
            "return_lead_minutes": d.return_lead,
            "guard_active": d.guarded,
            "changeover": d.changeover,
            "failsafe_active": self.coordinator.failsafe_active,
            "occupied": self.coordinator.occupied,
            "presence": self.coordinator.presence_states,
            "nobody_home_since": self.coordinator.empty_since,
            "away_pending": self.coordinator.away_pending,
            "held_zones": [
                self.coordinator.config_entry.subentries[z].title
                for z in self.coordinator.holds
                if z in self.coordinator.config_entry.subentries
            ],
        }


class _Temperature(SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1


class TargetSensor(RemoteComfortEntity, _Temperature):
    def __init__(self, coordinator: RemoteComfortCoordinator, key: str) -> None:
        super().__init__(coordinator, key)
        self._key = key
        self._attr_native_unit_of_measurement = coordinator.unit

    @property
    def native_value(self) -> float:
        return getattr(self.coordinator.data, self._key)


class ZoneComfortSensor(ZoneEntity, _Temperature):
    _attr_translation_key = "zone_comfort"

    def __init__(self, coordinator: RemoteComfortCoordinator, sub: ConfigSubentry) -> None:
        super().__init__(coordinator, sub, "comfort")
        self._attr_native_unit_of_measurement = coordinator.unit

    @property
    def _dec(self):
        return self.coordinator.data.zones.get(self.subentry.subentry_id)

    @property
    def available(self) -> bool:
        return super().available and self._dec is not None

    @property
    def native_value(self) -> float | None:
        return self._dec.comfort_temp if self._dec else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        dec = self._dec
        if dec is None:
            return {}
        return {
            "hvac_unit": self.subentry.data.get(CONF_UNIT),
            "floor": self.floor_name(self.subentry),
            "source": dec.comfort_source,
            "active_rooms": dec.active_rooms,
            "direction": dec.direction,
            "target": dec.target,
            "demand": dec.demand,
            "setpoint": dec.temperature,
            "setpoint_low": dec.target_low,
            "setpoint_high": dec.target_high,
            "balancing": dec.suppressed,
            "manual_hold": self.subentry.subentry_id in self.coordinator.holds,
            "reason": dec.reason,
        }


class WeatherSensor(RemoteComfortEntity, _Temperature):
    """What Remote Comfort reads from the weather entity (proves it can see it)."""

    def __init__(self, coordinator: RemoteComfortCoordinator, key: str, field: str) -> None:
        super().__init__(coordinator, key)
        self._field = field
        self._attr_native_unit_of_measurement = coordinator.unit
        if field != "current":
            self._attr_state_class = None  # forecasts aren't measurements

    @property
    def native_value(self) -> float | None:
        return getattr(self.coordinator.weather, self._field)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        updated = self.coordinator.weather_updated
        return {
            "weather_entity": self.coordinator.options.get("weather_entity"),
            "forecast_updated": updated.isoformat() if updated else None,
        }


class SetupCheckSensor(RemoteComfortEntity, SensorEntity):
    """ok / warning / problem, with the full report as an attribute."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ok", "warning", "problem"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RemoteComfortCoordinator) -> None:
        super().__init__(coordinator, "setup_check")

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> str:
        return self.coordinator.setup_report()[0]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"report": self.coordinator.setup_report()[1]}


class _ZoneInfo(ZoneEntity):
    @property
    def _dec(self):
        return self.coordinator.data.zones.get(self.subentry.subentry_id)

    @property
    def _climate(self):
        entity_id = self.subentry.data.get(CONF_CLIMATE)
        return self.hass.states.get(entity_id) if entity_id else None


class ZoneThermostatSensor(_ZoneInfo, SensorEntity):
    """Which thermostat this zone controls, and what that thermostat says."""

    _attr_translation_key = "zone_thermostat"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RemoteComfortCoordinator, sub: ConfigSubentry) -> None:
        super().__init__(coordinator, sub, "thermostat")

    @property
    def native_value(self) -> str | None:
        return self.subentry.data.get(CONF_CLIMATE)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._climate
        if state is None:
            return {"status": "not found"}
        attrs = state.attributes
        return {
            "status": state.state,
            "name": attrs.get("friendly_name"),
            "current_temperature": attrs.get("current_temperature"),
            "setpoint": attrs.get("temperature"),
            "setpoint_low": attrs.get("target_temp_low"),
            "setpoint_high": attrs.get("target_temp_high"),
            "hvac_modes": attrs.get("hvac_modes"),
        }


class ZoneSetpointSensor(_ZoneInfo, _Temperature):
    """The setpoint Remote Comfort wants this thermostat at."""

    _attr_translation_key = "zone_setpoint"
    _attr_state_class = None

    def __init__(self, coordinator: RemoteComfortCoordinator, sub: ConfigSubentry) -> None:
        super().__init__(coordinator, sub, "setpoint")
        self._attr_native_unit_of_measurement = coordinator.unit

    @property
    def native_value(self) -> float | None:
        dec = self._dec
        if dec is None:
            return None
        return dec.temperature if dec.temperature is not None else dec.target_high

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        dec = self._dec
        if dec is None:
            return {}
        return {
            "mode": dec.hvac_mode or (self._climate.state if self._climate else None),
            "heat_to": dec.target_low,
            "cool_to": dec.target_high,
            "rooms_target": dec.target,
        }


class ZoneActivitySensor(_ZoneInfo, SensorEntity):
    """Plain-English: what Remote Comfort is doing with this zone and why."""

    _attr_translation_key = "zone_activity"

    def __init__(self, coordinator: RemoteComfortCoordinator, sub: ConfigSubentry) -> None:
        super().__init__(coordinator, sub, "activity")

    @property
    def native_value(self) -> str | None:
        dec = self._dec
        if dec is None:
            state = self._climate
            return "Thermostat unavailable" if state is None or state.state == "unavailable" else None
        return dec.reason[:255]


class RoomSensor(ZoneEntity, _Temperature):
    def __init__(self, coordinator: RemoteComfortCoordinator, sub: ConfigSubentry) -> None:
        self._zone = zone_of(coordinator, sub)
        super().__init__(coordinator, sub, "temperature")
        self._attr_translation_key = "room_temperature"
        self._attr_native_unit_of_measurement = coordinator.unit

    @property
    def native_value(self) -> float | None:
        room = self.coordinator.rooms.get(self.subentry.subentry_id)
        return room.temperature if room else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "floor": self.floor_name(self.subentry, self._zone),
            "role": self.subentry.data.get(CONF_ROLE),
            "zone": self._zone.title if self._zone else None,
            "hvac_unit": self._zone.data.get(CONF_UNIT) if self._zone else None,
            "sensors": {
                entity_id: self.coordinator.sensor_status.get(entity_id, "unknown")
                for entity_id in self.subentry.data.get(CONF_SENSORS, [])
            },
        }
