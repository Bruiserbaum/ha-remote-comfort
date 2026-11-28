"""Button: run a setup check and post the report as a notification."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RemoteComfortConfigEntry
from .coordinator import RemoteComfortCoordinator
from .entity import RemoteComfortEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RemoteComfortConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([SetupCheckButton(entry.runtime_data)])


class SetupCheckButton(RemoteComfortEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RemoteComfortCoordinator) -> None:
        super().__init__(coordinator, "run_setup_check")

    async def async_press(self) -> None:
        await self.coordinator.async_run_setup_check()
