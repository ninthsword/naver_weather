"""Privacy-safe diagnostics for a Naver Weather config entry."""

from homeassistant.core import HomeAssistant

from .const import LocationMethod
from .runtime import NWeatherConfigEntry

_LOCATION_LABELS = {
    LocationMethod.FIXED_AREA: "고정 지역",
    LocationMethod.COORDINATE_BOUNDARY: "좌표 기반 행정구역",
    LocationMethod.SENSOR_ADDRESS: "센서의 현재 주소",
    LocationMethod.REMEMBERED_ADDRESS: "센서의 마지막 주소",
    None: "알 수 없음",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: NWeatherConfigEntry
) -> dict[str, str]:
    """Report only the strategy of the last committed payload."""
    runtime = getattr(entry, "runtime_data", None)
    coordinator = runtime.coordinator if runtime is not None else None
    method = coordinator.last_location_method if coordinator is not None else None
    return {"location_method": _LOCATION_LABELS[method]}
