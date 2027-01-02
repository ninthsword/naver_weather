"""Support for Naver Weather sensors."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import cast

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.components.weather import Forecast
from homeassistant.const import EntityCategory
from homeassistant.helpers.typing import StateType

from .api_nweather import NWeatherAPI
from .const import WEATHER_INFO
from .coordinator import NWeatherDataUpdateCoordinator
from .nweather_device import NWeatherDevice
from .runtime import NWeatherConfigEntry
from .weather import build_daily_forecast, build_hourly_forecast


def _parse_numeric(value: object) -> int | float | None:
    """Accept finite decimal readings without guessing malformed values."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[+-]?\d+", text):
            try:
                return int(text)
            except ValueError:  # Python limits the number of integer digits.
                return None
        if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)", text):
            number = float(text)
            return number if isfinite(number) else None
    return None


def _parse_rainfall(value: object) -> int | float | None:
    if isinstance(value, str):
        match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(?:mm(?:/h)?)?\s*", value, re.I)
        return _parse_numeric(match[1]) if match else None
    return _parse_numeric(value)


def _parse_timestamp(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.tzinfo is not None else None


def _parse_text(value: object) -> str | None:
    return None if value is None else str(value)


@dataclass(frozen=True, kw_only=True)
class NWeatherSensorEntityDescription(SensorEntityDescription):
    """Describe a sensor and how to read it from the current payload."""

    value_fn: Callable[[NWeatherAPI], StateType | datetime]


def _description(key: str) -> NWeatherSensorEntityDescription:
    _, _, unit, icon, device_class, translation_key = WEATHER_INFO[key]
    measurement = key in {
        "NowTemp", "TodayFeelTemp", "Humidity", "WindSpeed", "Rainfall", "UltraFineDust", "FineDust",
    }
    timestamp = device_class == SensorDeviceClass.TIMESTAMP
    if timestamp:
        parse = _parse_timestamp
    elif key == "Rainfall":
        parse = _parse_rainfall
    elif unit:
        parse = _parse_numeric
    else:
        parse = _parse_text
    return NWeatherSensorEntityDescription(
        key=key,
        translation_key=translation_key,
        icon=icon,
        device_class=SensorDeviceClass(device_class) if device_class else None,
        native_unit_of_measurement=unit or None,
        suggested_unit_of_measurement=unit if key == "WindSpeed" else None,
        suggested_display_precision=1 if key in {"NowTemp", "TodayFeelTemp"} else None,
        state_class=SensorStateClass.MEASUREMENT if measurement else None,
        entity_category=EntityCategory.DIAGNOSTIC if timestamp else None,
        value_fn=lambda api: parse(api.result.get(key)),
    )


SENSOR_DESCRIPTIONS: tuple[NWeatherSensorEntityDescription, ...] = tuple(
    _description(key) for key in WEATHER_INFO
)
FORECAST_DESCRIPTIONS = (
    SensorEntityDescription(key="ForecastHourly", translation_key="forecast_hourly", icon="mdi:clock-outline"),
    SensorEntityDescription(key="ForecastDaily", translation_key="forecast_daily", icon="mdi:calendar"),
)


async def async_setup_entry(hass, config_entry: NWeatherConfigEntry, async_add_entities):
    """Set up weather readings and companion forecasts."""
    runtime = config_entry.runtime_data
    async_add_entities([
        *(NWeatherSensor(description, runtime.api, runtime.coordinator) for description in SENSOR_DESCRIPTIONS),
        *(NWeatherForecastSensor(description, runtime.api, runtime.coordinator) for description in FORECAST_DESCRIPTIONS),
    ])


class NWeatherSensor(NWeatherDevice, SensorEntity):  # pyright: ignore[reportIncompatibleVariableOverride]
    """Expose one reading from the shared weather payload."""

    entity_description: NWeatherSensorEntityDescription

    def __init__(self, description: NWeatherSensorEntityDescription, api: NWeatherAPI, coordinator: NWeatherDataUpdateCoordinator):
        super().__init__(api, coordinator, description.key)
        self.entity_description = description  # pyright: ignore[reportIncompatibleVariableOverride]

    @property
    def native_value(self) -> StateType | datetime:  # pyright: ignore[reportIncompatibleVariableOverride]
        return self.entity_description.value_fn(self.api)


class NWeatherForecastSensor(NWeatherDevice, SensorEntity):  # pyright: ignore[reportIncompatibleVariableOverride]
    """Expose the weather service's converted forecasts without recording them."""

    _unrecorded_attributes = frozenset({"forecast"})

    def __init__(self, description: SensorEntityDescription, api: NWeatherAPI, coordinator: NWeatherDataUpdateCoordinator):
        super().__init__(api, coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the first forecast condition, if present."""
        forecast = cast(list[Forecast], self.extra_state_attributes["forecast"])
        return forecast[0].get("condition") if forecast else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return forecasts converted with the weather entity's units and precision."""
        weather_entity = self.api.weather_entity
        if weather_entity is None:
            return {"forecast": []}
        forecast = (
            build_hourly_forecast(self.api, getattr(self.coordinator, "last_good_at", None))
            if self.entity_description.key == "ForecastHourly"
            else build_daily_forecast(self.api, False)
        )
        return {"forecast": weather_entity._convert_forecast(forecast)}
