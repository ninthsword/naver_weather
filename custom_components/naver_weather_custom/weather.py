"""Support for Naver Weather Sensors."""
from datetime import datetime, timezone

from homeassistant.components.weather import (
    ATTR_FORECAST_CONDITION,
    ATTR_FORECAST_NATIVE_PRECIPITATION,
    ATTR_FORECAST_NATIVE_TEMP,
    ATTR_FORECAST_NATIVE_TEMP_LOW,
    ATTR_FORECAST_NATIVE_WIND_SPEED,
    ATTR_FORECAST_PRECIPITATION_PROBABILITY,
    ATTR_FORECAST_TIME,
    ATTR_FORECAST_WIND_BEARING,
    Forecast,
    SingleCoordinatorWeatherEntity,
)
from homeassistant.components.weather.const import WeatherEntityFeature
from homeassistant.const import (
    UnitOfPrecipitationDepth,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import callback

from .api_nweather import (
    KST,
    NWeatherAPI,
    filter_daily_forecast_rows,
    parse_wind_direction,
)
from .const import (
    ATTR_RETAINED_WEATHER_UPDATED_AT,
    CONDITION,
    FEEL_TEMP,
    NOW_HUMI,
    NOW_TEMP,
    PUBLIC_TIME_H,
    WIND_DIR,
    WIND_SPEED,
)
from .coordinator import NWeatherDataUpdateCoordinator
from .nweather_device import build_device_info
from .runtime import NWeatherConfigEntry


def _forecast_datetime(value) -> str | None:
    """Return a forecast timestamp as a UTC RFC3339 string for Home Assistant."""
    if isinstance(value, datetime):
        timestamp = value
    elif isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None

    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=KST)
    return timestamp.astimezone(timezone.utc).isoformat()


def build_daily_forecast(api, twice_daily: bool) -> list[Forecast]:
    forecast = []

    daily_rows = filter_daily_forecast_rows(
        api.forecast, bool(api.today), datetime.now(KST)
    )
    for data in daily_rows:
        #주간
        next_day = {
            ATTR_FORECAST_TIME: _forecast_datetime(data.get("datetime")),
            ATTR_FORECAST_CONDITION: condition_daily(data["condition_am"], data["condition_pm"]),
            ATTR_FORECAST_NATIVE_TEMP_LOW: data["templow"],
            ATTR_FORECAST_NATIVE_TEMP: data["temperature"],
            ATTR_FORECAST_PRECIPITATION_PROBABILITY: data["rain_rate_am"],
            #ATTR_FORECAST_WIND_BEARING: data[""],
            #ATTR_FORECAST_WIND_SPEED: data[""],

            # Not officially supported, but nice additions.
            "condition_am": data["condition_am"],
            "condition_pm": data["condition_pm"],
            "weathertype_am": data["weathertype_am"],
            "weathertype_pm": data["weathertype_pm"],

            "rain_rate_am": data["rain_rate_am"],
            "rain_rate_pm": data["rain_rate_pm"]
        }

        if twice_daily:
            next_day[ATTR_FORECAST_CONDITION] = data["condition_am"]
            next_day["is_daytime"] = True

        forecast.append(next_day)

        # FORECAST_TWICE_DAILY 일때만
        if twice_daily:
            #야간
            next_day = {
                ATTR_FORECAST_TIME: _forecast_datetime(data.get("datetime")),
                ATTR_FORECAST_CONDITION: data["condition_pm"],
                ATTR_FORECAST_NATIVE_TEMP_LOW: data["templow"],
                ATTR_FORECAST_NATIVE_TEMP: data["temperature"],
                ATTR_FORECAST_PRECIPITATION_PROBABILITY: data["rain_rate_pm"],
                #ATTR_FORECAST_WIND_BEARING: data[""],
                #ATTR_FORECAST_WIND_SPEED: data[""],
                "is_daytime" : False,

                # Not officially supported, but nice additions.
                "condition_am": data["condition_am"],
                "condition_pm": data["condition_pm"],
                "weathertype_am": data["weathertype_am"],
                "weathertype_pm": data["weathertype_pm"],

                "rain_rate_am": data["rain_rate_am"],
                "rain_rate_pm": data["rain_rate_pm"]
            }
            forecast.append(next_day)

    return forecast


def build_hourly_forecast(api, saved_at: float | None = None) -> list[Forecast]:
    forecast = []

    for data in api.forecast_hour:
        # Hourly parser data stays in native units until this HA boundary.
        native_wind_speed = data.get("native_wind_speed")
        if native_wind_speed is None:
            native_wind_speed = data.get("wind_speed")
        next_day = {
            ATTR_FORECAST_TIME: _forecast_datetime(data.get("datetime")),
            ATTR_FORECAST_CONDITION: data.get("condition"),
            ATTR_FORECAST_NATIVE_TEMP: data.get("native_temperature"),
            ATTR_FORECAST_PRECIPITATION_PROBABILITY: data.get("precipitation_probability"),
            ATTR_FORECAST_WIND_BEARING: data.get("wind_bearing"),
            ATTR_FORECAST_NATIVE_WIND_SPEED: native_wind_speed,
            ATTR_FORECAST_NATIVE_PRECIPITATION: data.get("native_precipitation"),

            # Not officially supported, but nice additions.
            "weathertype_hour": data.get("weathertype_hour"),
            #"condition_pm": data["condition_pm"],
            "humidity": data.get("humidity"),
        }

        forecast.append(next_day)

    if forecast:
        naver_updated_at = api.result.get(PUBLIC_TIME_H[0])
        if saved_at is not None or isinstance(naver_updated_at, str):
            forecast[0]["naver_hourly_times"] = {
                "ha_updated_at": (
                    datetime.fromtimestamp(saved_at, timezone.utc).isoformat()
                    if saved_at is not None else None
                ),
                "naver_updated_at": naver_updated_at if isinstance(naver_updated_at, str) else None,
            }

    return forecast


def condition_daily(am, pm):

    list = ["snowy", "pouring", "rainy", "cloudy", "windy"]

    for feature in list:
        if ( feature in am or feature in pm ):
            if feature in am:
                return am
            else:
                return pm

    return am


async def async_setup_entry(hass, config_entry: NWeatherConfigEntry, async_add_entities):
    """Add a entity from a config_entry."""

    runtime = config_entry.runtime_data
    api = runtime.api
    coordinator = runtime.coordinator

    async_add_entities([NWeatherMain(api, coordinator)])


class NWeatherMain(SingleCoordinatorWeatherEntity[NWeatherDataUpdateCoordinator]):
    """Representation of a weather condition."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_attribution = "Weather forecast from Naver"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_precipitation_unit = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_native_wind_speed_unit = UnitOfSpeed.METERS_PER_SECOND
    _attr_supported_features = ( WeatherEntityFeature.FORECAST_DAILY | WeatherEntityFeature.FORECAST_TWICE_DAILY | WeatherEntityFeature.FORECAST_HOURLY )

    def __init__(self, api: NWeatherAPI, coordinator: NWeatherDataUpdateCoordinator):
        super().__init__(coordinator)
        self.api = api
        self._attr_unique_id = f"{api.entity_key}:Naver Weather Custom"
        self._attr_device_info = build_device_info(api)

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success or self.coordinator.has_recent_data

    async def async_added_to_hass(self):
        """Expose HA's forecast conversion to this entry's forecast sensors."""
        await super().async_added_to_hass()
        self.api.weather_entity = self
        self.coordinator.async_update_listeners()

    async def async_will_remove_from_hass(self) -> None:
        """Clear the converter and update sensors when this weather entity leaves."""
        await super().async_will_remove_from_hass()
        if self.api.weather_entity is self:
            self.api.weather_entity = None
            self.coordinator.async_update_listeners()

    @property
    def extra_state_attributes(self) -> dict[str, object]:  # pyright: ignore[reportIncompatibleVariableOverride]
        attributes: dict[str, object] = {}
        if updated_at := self.coordinator.retained_weather_updated_at:
            attributes[ATTR_RETAINED_WEATHER_UPDATED_AT] = updated_at.isoformat()
        if isinstance(self.api.weathertype, str) and self.api.weathertype:
            attributes["weathertype"] = self.api.weathertype
        return attributes

    @property
    def native_apparent_temperature(self) -> float | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        try:
            return float(self.api.result[FEEL_TEMP[0]])
        except (KeyError, TypeError, ValueError):
            return None

    # HA declares a cached descriptor; retain this integration's property semantics.
    @property
    def native_temperature(self) -> float | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the temperature."""
        try:
            return float(self.api.result[NOW_TEMP[0]])
        except (AttributeError, KeyError, TypeError, ValueError):
            return

    # HA declares a cached descriptor; retain this integration's property semantics.
    @property
    def humidity(self) -> int | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the humidity."""
        try:
            return int(self.api.result[NOW_HUMI[0]])
        except (AttributeError, KeyError, TypeError, ValueError):
            return

    # HA declares a cached descriptor; retain this integration's property semantics.
    @property
    def native_wind_speed(self) -> float | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the wind speed."""
        try:
            return float(self.api.result[WIND_SPEED[0]])
        except (AttributeError, KeyError, TypeError, ValueError):
            return

    # HA declares a cached descriptor; retain this integration's property semantics.
    @property
    def wind_bearing(self) -> float | str | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the wind bearing."""
        raw = self.api.result.get(WIND_DIR[0])
        degrees = parse_wind_direction(raw)
        return raw if degrees is None else degrees

    # HA declares a cached descriptor; retain this integration's property semantics.
    @property
    def condition(self) -> str | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the weather condition."""
        return self.api.result.get(CONDITION[0])

    @callback
    def _async_forecast_daily(self) -> list[Forecast]:
        return build_daily_forecast(self.api, False)

    @callback
    def _async_forecast_twice_daily(self) -> list[Forecast]:
        return build_daily_forecast(self.api, True)

    @callback
    def _async_forecast_hourly(self) -> list[Forecast]:
        return build_hourly_forecast(self.api, self.coordinator.last_good_at)
