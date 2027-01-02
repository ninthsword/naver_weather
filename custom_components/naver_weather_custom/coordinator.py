"""Shared update coordinator for the Naver Weather integration."""

import asyncio
from datetime import datetime, timedelta, timezone
from time import monotonic, time
from typing import cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api_nweather import EmptyWeatherResponse, NWeatherAPI, has_usable_weather
from .const import BRAND, DEFAULT_AREA, DOMAIN, NOW_TEMP, NOW_WEATHER, LocationMethod
from .runtime import get_domain_data

UPDATE_INTERVAL = timedelta(minutes=10)
_LOCATION_RETRY_INTERVAL = timedelta(minutes=2)
_COORDINATE_ATTEMPTS = 3
FETCH_GAP = 30.0
# How long entities keep the last good payload while refreshes fail.
STALE_DATA_LIMIT = timedelta(hours=1)
STORAGE_VERSION = 1
_DATETIME_KEY = "__datetime__"


def _encode(value: object) -> object:
    """Make a payload JSON-safe, keeping datetimes recoverable."""
    if isinstance(value, datetime):
        return {_DATETIME_KEY: value.isoformat()}
    if isinstance(value, dict):
        return {key: _encode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_encode(item) for item in value]
    return value


def _decode(value: object) -> object:
    """Invert _encode; raise ValueError or TypeError on a malformed payload."""
    if isinstance(value, dict):
        if set(value) == {_DATETIME_KEY}:
            return datetime.fromisoformat(value[_DATETIME_KEY])
        return {key: _decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item) for item in value]
    return value


class NWeatherDataUpdateCoordinator(DataUpdateCoordinator[dict[str, object]]):
    """Fetch one Naver Weather payload for all entities in a config entry."""

    def __init__(self, hass: HomeAssistant, api: NWeatherAPI, entry: ConfigEntry) -> None:
        """Initialize the shared refresh coordinator."""
        super().__init__(
            hass,
            logger=api.logger,
            name=BRAND,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.api = api
        self._first_refresh = True
        self._fetch_shutdown = False
        self.last_good_refresh: float | None = None
        self.last_location_method: LocationMethod | None = None
        self.coordinate_area: str | None = None
        self._failed_coordinate_area: str | None = None
        self._last_good_at: float | None = None
        self._retaining_data = False
        # HA's debouncer lock already serializes refreshes; these order any direct overlap.
        self._refresh_starts = 0
        self._committed_start = 0
        self._store: Store[dict[str, object]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )

    async def _async_update_data(self) -> dict[str, object]:
        """Refresh the API payload and expose it to all subscribed entities."""
        self._refresh_starts += 1
        started = self._refresh_starts
        fetch = get_domain_data(self.hass).fetch
        location_entity = self.api.location_entity
        is_current_location = location_entity is not None
        area = alternate = None
        coordinate_area = None
        method = LocationMethod.FIXED_AREA
        empty_attempts = 0
        try:
            while True:
                if self._fetch_shutdown:
                    return self.data
                if not self._first_refresh and fetch.last_end is not None:
                    delay = fetch.last_end + FETCH_GAP - monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                async with fetch.lock:
                    if self._fetch_shutdown:
                        return self.data
                    if (
                        not self._first_refresh
                        and fetch.last_end is not None
                        and monotonic() < fetch.last_end + FETCH_GAP
                    ):
                        continue
                    if self._committed_start > started:
                        return self.data
                    if is_current_location and area is None:
                        selection = await self.api.async_select_area()
                        if self._fetch_shutdown:
                            return self.data
                        if selection is None:
                            if self.data is not None and self.has_recent_data:
                                self.logger.debug(
                                    "위치 센서의 위치 정보를 기다리는 동안 현재 데이터를 유지합니다.",
                                )
                                if self._committed_start < started and self._refresh_starts == started:
                                    self.update_interval = _LOCATION_RETRY_INTERVAL
                                    self._retaining_data = True
                                return self.data
                            raise UpdateFailed("위치 센서의 위치 정보를 기다리는 중입니다.")
                        area, method, alternate = selection
                        if method is LocationMethod.COORDINATE_BOUNDARY:
                            coordinate_area = area.removesuffix(f" {DEFAULT_AREA}")
                    fetch_started = monotonic()
                    try:
                        if area is None:
                            await self.api.update()
                        else:
                            await self.api.update(area, coordinate_area)
                    except EmptyWeatherResponse:
                        if method is not LocationMethod.COORDINATE_BOUNDARY:
                            raise
                        empty_attempts += 1
                        if empty_attempts == _COORDINATE_ATTEMPTS:
                            if alternate is None:
                                raise
                            area = alternate
                            method = LocationMethod.SENSOR_ADDRESS
                        continue
                    finally:
                        fetch.last_end = monotonic()
                        self._first_refresh = False
                    break
        except Exception:
            if self._committed_start > started or self._refresh_starts > started:
                raise
            if is_current_location:
                self.update_interval = _LOCATION_RETRY_INTERVAL
                self._failed_coordinate_area = coordinate_area
                if coordinate_area is not None and coordinate_area != self.coordinate_area:
                    self.last_good_refresh = None
            else:
                self.update_interval = UPDATE_INTERVAL
            self._retaining_data = True
            # HA notifies entities only on the first of consecutive failures;
            # tell them if the retained payload becomes unavailable during those failures.
            if not self.has_recent_data and (not is_current_location or not self.last_update_success):
                self.async_update_listeners()
            raise
        if self._fetch_shutdown or self.api.location_entity != location_entity:
            return self.data
        if self._committed_start > started:
            return self.data
        self._committed_start = started
        self.last_good_refresh = monotonic()
        self.last_location_method = method
        self.coordinate_area = coordinate_area
        self._failed_coordinate_area = None
        self._last_good_at = time()
        self._retaining_data = False
        payload = cast(dict[str, object], _encode({
            "target": self.api.configured_target,
            "saved_at": self._last_good_at,
            "location_method": method.value,
            "coordinate_area": self.coordinate_area,
            "result": self.api.result,
            "forecast": self.api.forecast,
            "forecast_hour": self.api.forecast_hour,
            "weathertype": self.api.weathertype,
        }))
        self._store.async_delay_save(lambda: payload, 1)
        # HA rounds the scheduling clock down to a whole second.
        remaining = UPDATE_INTERVAL.total_seconds() - (monotonic() - fetch_started)
        self.update_interval = timedelta(seconds=max(remaining, 0.0) + 1)
        return self.api.result

    async def async_forget_target(self) -> None:
        """Stop writes and cancel this store's pending save before reconfiguration."""
        self._fetch_shutdown = True
        await self._store.async_remove()

    async def async_shutdown(self) -> None:
        """Stop a queued location refresh when its config entry unloads."""
        self._fetch_shutdown = True
        await super().async_shutdown()

    async def async_config_entry_first_refresh(self) -> None:
        """Start from the stored payload when the first refresh fails within the limit."""
        try:
            await super().async_config_entry_first_refresh()
        except ConfigEntryNotReady:
            if not await self._async_restore_recent():
                raise

    async def _async_restore_recent(self) -> bool:
        """Load the last good payload saved before a restart if it is recent enough."""
        failed_coordinate_area = self._failed_coordinate_area
        try:
            stored = await self._store.async_load()
            if not isinstance(stored, dict):
                return False
            stored_target = stored.get("target")
            if stored_target is not None:
                if self.api.location_entity is None and self.api.fixed_area is None:
                    if not isinstance(stored_target, str) or not stored_target.startswith("fixed:"):
                        return False
                elif stored_target != self.api.configured_target:
                    return False
            saved_at = float(cast(float | str, stored["saved_at"]))
            age = time() - saved_at
            result, forecast = _decode(stored["result"]), _decode(stored["forecast"])
            forecast_hour, weathertype = _decode(stored["forecast_hour"]), stored["weathertype"]
        except (KeyError, TypeError, ValueError):
            return False
        if not (
            0 <= age < STALE_DATA_LIMIT.total_seconds()
            and isinstance(result, dict)
            and isinstance(forecast, list)
            and isinstance(forecast_hour, list)
            and (weathertype is None or isinstance(weathertype, str))
            and has_usable_weather(
                result.get(NOW_TEMP[0]), result.get(NOW_WEATHER[0]), weathertype, forecast, forecast_hour
            )
        ):
            return False
        stored_area = stored.get("coordinate_area")
        coordinate_area = stored_area if isinstance(stored_area, str) else None
        if failed_coordinate_area is not None and failed_coordinate_area != coordinate_area:
            return False
        self.api.result, self.api.forecast = result, forecast
        self.api.forecast_hour, self.api.weathertype = forecast_hour, weathertype
        self.last_good_refresh = monotonic() - age
        try:
            self.last_location_method = LocationMethod(stored.get("location_method"))
        except ValueError:
            self.last_location_method = None
        self.coordinate_area = coordinate_area
        self._last_good_at = saved_at
        self._retaining_data = True
        self.data = result
        return True

    @property
    def last_good_at(self) -> float | None:
        """Return the wall-clock timestamp of the current successful payload."""
        return self._last_good_at

    @property
    def retained_weather_updated_at(self) -> datetime | None:
        """Return the last real refresh time while its recent payload is retained."""
        if self._retaining_data and self._last_good_at is not None and self.has_recent_data:
            return datetime.fromtimestamp(self._last_good_at, timezone.utc)
        return None

    @property
    def has_recent_data(self) -> bool:
        """Return whether the last good payload is within the stale-data limit."""
        if self.last_good_refresh is None:
            return False
        age = monotonic() - self.last_good_refresh
        return age < STALE_DATA_LIMIT.total_seconds()
