"""Shared Naver Weather service metadata and sensor availability."""

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api_nweather import NWeatherAPI
from .const import DOMAIN
from .coordinator import NWeatherDataUpdateCoordinator


def build_device_info(api: NWeatherAPI) -> DeviceInfo:
    """Link every entity to the same service without exposing moving locations."""
    optional: dict[str, Any] = {}
    if api.location_entity is None and api.configuration_url is not None:
        optional["configuration_url"] = api.configuration_url
    return DeviceInfo(
        entry_type=DeviceEntryType.SERVICE,
        identifiers={(DOMAIN, api.entity_key)},
        manufacturer=api.brand_name,
        model=api.model,
        name=api.device_name,
        sw_version=api.version,
        **optional,
    )


class NWeatherDevice(CoordinatorEntity[NWeatherDataUpdateCoordinator]):
    """A sensor on the shared weather service."""

    _attr_has_entity_name = True

    def __init__(self, api: NWeatherAPI, coordinator: NWeatherDataUpdateCoordinator, unique_suffix: str):
        super().__init__(coordinator)
        self.api = api
        self._attr_unique_id = f"{api.entity_key}:{unique_suffix}"
        self._attr_device_info = build_device_info(api)

    @property
    def available(self) -> bool:
        """Keep the last good data for a bounded time when refreshes fail."""
        return self.coordinator.last_update_success or self.coordinator.has_recent_data
