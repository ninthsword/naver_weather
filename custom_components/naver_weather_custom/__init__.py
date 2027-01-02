"""Naver Weather Sensor for Homeassistant."""
import logging
from pathlib import Path

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.http.server import StaticPathConfig
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.decorators import websocket_command
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .api_nweather import NWeatherAPI as API
from .const import CONF_AREA, DEFAULT_AREA, DOMAIN, PLATFORMS, SW_VERSION, WEATHER_INFO
from .coordinator import NWeatherDataUpdateCoordinator
from .query_area import AreaCatalog
from .runtime import (
    DATA_DOMAIN,
    NWeatherConfigEntry,
    NWeatherRuntimeData,
    get_domain_data,
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)
_CARD_PATH = f"/{DOMAIN}/frontend"
# Store the original title's field, rather than copying the original title.
_CATALOG_TITLE_SOURCE = "catalog_title_source"
_FALLBACK_TITLE = "네이버 날씨"


@websocket_command(
    {vol.Required("type"): f"{DOMAIN}/card_entities", vol.Required("entity_id"): str}
)
@callback
def _card_entities(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict
) -> None:
    """Return the readable companion entities of a loaded weather entity."""
    entity_id = msg["entity_id"]
    can_read = connection.user.permissions.check_entity
    registry = er.async_get(hass)
    weather = registry.async_get(entity_id)
    entry = (
        hass.config_entries.async_get_entry(weather.config_entry_id)
        if weather and weather.config_entry_id
        else None
    )
    if (
        not entity_id.startswith("weather.")
        or not weather
        or weather.platform != DOMAIN
        or entry is None
        or entry.state is not ConfigEntryState.LOADED
        or not can_read(entity_id, POLICY_READ)
    ):
        connection.send_error(msg["id"], "not_found", "날씨 엔티티를 찾을 수 없습니다")
        return

    prefix = weather.unique_id.rpartition(":")[0]
    entities = {}
    for key in (*WEATHER_INFO, "ForecastHourly", "ForecastDaily"):
        sensor_id = registry.async_get_entity_id("sensor", DOMAIN, f"{prefix}:{key}")
        if (
            sensor_id
            and (sensor := registry.async_get(sensor_id))
            and sensor.config_entry_id == entry.entry_id
            and can_read(sensor_id, POLICY_READ)
        ):
            entities[key] = sensor_id
    connection.send_result(msg["id"], {"entities": entities})


async def async_setup(hass: HomeAssistant, config: dict):
    """Register the card and its WebSocket command."""
    websocket_api.async_register_command(hass, _card_entities)
    if "frontend" in hass.config.components and hass.http is not None:
        try:
            from homeassistant.components import frontend

            await hass.http.async_register_static_paths(
                [StaticPathConfig(_CARD_PATH, str(Path(__file__).parent / "frontend"), cache_headers=False)]
            )
            frontend.add_extra_js_url(hass, f"{_CARD_PATH}/naver-weather-card.js?v={SW_VERSION}")
        except Exception:
            _LOGGER.warning("네이버 날씨 카드의 프런트엔드 등록에 실패했습니다")
    return True


def _update_device_metadata(
    registry: "dr.DeviceRegistry", device_id: str, configuration_url: str | None, name: str | None,
) -> None:
    """Hide the replaced metadata from the core event bus's synchronous debug log."""
    logger = logging.getLogger("homeassistant.core")
    prefix = f"<Event {dr.EVENT_DEVICE_REGISTRY_UPDATED}[L]: action=update, device_id={device_id}, changes="

    def redact_previous_values(record: logging.LogRecord) -> bool:
        if (
            record.levelno == logging.DEBUG
            and record.msg == "Bus:Handling %s"
            and isinstance(record.args, tuple)
            and len(record.args) == 1
            and isinstance(record.args[0], str)
            and record.args[0].startswith(prefix)
        ):
            record.args = (f"{prefix}이전 값 생략>",)
        return True

    logger.addFilter(redact_previous_values)
    try:
        registry.async_update_device(device_id, configuration_url=configuration_url, name=name)
    finally:
        logger.removeFilter(redact_previous_values)


def _sync_fixed_metadata(hass: HomeAssistant, entry: ConfigEntry, api: API, catalog: AreaCatalog) -> None:
    """Keep fixed display metadata safe without replacing stable registry identities."""
    title = entry.title
    data = dict(entry.data)
    source = data.get(_CATALOG_TITLE_SOURCE)
    if source in ("data", "options"):
        if title != _FALLBACK_TITLE:
            data.pop(_CATALOG_TITLE_SOURCE)
        elif catalog.available:
            original = (entry.options if source == "options" else data).get(CONF_AREA)
            title = api.fixed_area or _FALLBACK_TITLE
            if isinstance(original, str) and catalog.fixed(original, exact=True) is not None:
                title = original
            data.pop(_CATALOG_TITLE_SOURCE)
    elif catalog.fixed(title, exact=True) is None:
        for source, values in (("data", entry.data), ("options", entry.options)):
            if title == values.get(CONF_AREA):
                # HA includes the integration-generated title in setup warnings.
                title = api.fixed_area or _FALLBACK_TITLE
                if not catalog.available:
                    data[_CATALOG_TITLE_SOURCE] = source
                    title = _FALLBACK_TITLE
                break
    if title != entry.title or data != entry.data:
        hass.config_entries.async_update_entry(entry, title=title, data=data)

    registry = dr.async_get(hass)
    identity = (DOMAIN, api.entity_key)
    configuration_url = api.configuration_url
    generated_names = {
        f"{api.brand_name} {api.entity_key}", f"{api.brand_name} {DEFAULT_AREA}",
        api.entity_key, DEFAULT_AREA, _FALLBACK_TITLE,
    }
    if area := api.area:
        generated_names.add(f"{api.brand_name} {area}")
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if identity not in device.identifiers:
            continue
        name = api.device_name if device.name in generated_names else device.name
        if device.configuration_url != configuration_url or device.name != name:
            _update_device_metadata(registry, device.id, configuration_url, name)


async def async_setup_entry(hass: HomeAssistant, entry: NWeatherConfigEntry) -> bool:
    """Set up naver_weather from a config entry."""
    get_domain_data(hass)
    api = API(hass, entry)
    catalog = await api.async_prepare_areas()
    if api.location_entity is None:
        _sync_fixed_metadata(hass, entry, api, catalog)
        if not catalog.available:
            api.on_catalog_recovered = lambda recovered: _sync_fixed_metadata(hass, entry, api, recovered)
    coordinator = NWeatherDataUpdateCoordinator(hass, api, entry)

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = NWeatherRuntimeData(api=api, coordinator=coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    
    return True


async def async_unload_entry(hass: HomeAssistant, entry: NWeatherConfigEntry) -> bool:
    """Unload the entry's platforms."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget the entry's remembered address; an unload or setup retry keeps it."""
    if DATA_DOMAIN in hass.data:
        get_domain_data(hass).remembered_areas.pop(entry.entry_id, None)
