"""Exercise actual HA setup, refresh, forecast services, and unload offline."""

import json
import logging
import re
from asyncio import Event
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import quote_plus

import pytest
from aiohttp import ClientConnectionError, ClientResponseError, RequestInfo
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.components.weather import SingleCoordinatorWeatherEntity
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from custom_components.naver_weather_custom import CONFIG_SCHEMA, query_area
from custom_components.naver_weather_custom import api_nweather as api_module
from custom_components.naver_weather_custom import coordinator as coordinator_module
from custom_components.naver_weather_custom.api_nweather import NWeatherAPI
from custom_components.naver_weather_custom.const import (
    ATTR_RETAINED_WEATHER_UPDATED_AT,
    BSE_URL,
    CONF_AREA,
    CONF_LOCATION_ENTITY,
    CONF_TODAY,
    DOMAIN,
    LOCATION,
    NDUST,
    NOW_HUMI,
    NOW_TEMP,
    PUBLIC_TIME_H,
    WEATHER_INFO,
)
from custom_components.naver_weather_custom.runtime import get_domain_data
from custom_components.naver_weather_custom.sensor import (
    NWeatherForecastSensor,
    NWeatherSensor,
)
from custom_components.naver_weather_custom.weather import NWeatherMain
from tests_ha._ha_compat import MockConfigEntry, async_fire_time_changed


def _search_url(query: str) -> str:
    return BSE_URL.format(quote_plus(query))


HOURLY_SOURCE_TIME = "2030-01-01T08:50:00+09:00"
STORED_HOURLY = {
    "datetime": {"__datetime__": "2030-01-01T00:00:00+09:00"},
    "condition": "sunny", "native_temperature": 12, "native_wind_speed": 1, "native_precipitation": 0,
}


@pytest.mark.asyncio
async def test_setup_refresh_forecast_and_unload(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"}, unique_id="synthetic")
    entry.add_to_hass(hass)
    calls = 0

    async def update(api):
        nonlocal calls
        calls += 1
        api.result = {NOW_TEMP[0]: 20 + calls}
        api.forecast_hour = [{
            "datetime": datetime(2030, 1, 1, tzinfo=UTC),
            "condition": "sunny", "native_temperature": 23,
            "native_wind_speed": 2, "native_precipitation": 0,
        }]

    with patch.object(NWeatherAPI, "update", update):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED and calls == 1
        coordinator = entry.runtime_data.coordinator
        entity_id = er.async_get(hass).async_get_entity_id(
            "weather", DOMAIN, "날씨:Naver Weather Custom"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.attributes["temperature"] == 21
        platform = await (await async_get_integration(hass, DOMAIN)).async_get_platform("diagnostics")
        assert await platform.async_get_config_entry_diagnostics(hass, entry) == {"location_method": "고정 지역"}
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None and state.attributes["temperature"] == 22
        forecasts = await hass.services.async_call(
            "weather", "get_forecasts", {"entity_id": entity_id, "type": "hourly"},
            blocking=True, return_response=True,
        )
        assert forecasts is not None
        assert forecasts[entity_id]["forecast"][0]["temperature"] == 23
        assert forecasts[entity_id]["forecast"][0]["wind_speed"] == 7.2
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert not hasattr(entry, "runtime_data")
        assert not coordinator._listeners


def _forbidden() -> ClientResponseError:
    url = URL("https://search.example.invalid/")
    info = RequestInfo(url, "GET", CIMultiDictProxy(CIMultiDict()), url)
    return ClientResponseError(info, (), status=403, message="Forbidden")


@pytest.mark.asyncio
async def test_forbidden_refreshes_keep_last_value_for_one_hour(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"}, unique_id="synthetic")
    entry.add_to_hass(hass)
    fail = False
    temperature = 7.5

    async def update(api):
        if fail:
            raise _forbidden()
        api.result = {NOW_TEMP[0]: temperature}

    clock = [1000.0]
    with patch.object(NWeatherAPI, "update", update), patch.object(
        coordinator_module, "monotonic", lambda: clock[0]
    ), patch.object(
        coordinator_module, "time", lambda: clock[0]
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data.coordinator
        entity_id = er.async_get(hass).async_get_entity_id(
            "weather", DOMAIN, "날씨:Naver Weather Custom"
        )
        assert entity_id is not None

        fail = True
        for elapsed in (600.0, 3599.0):
            clock[0] = 1000.0 + elapsed
            await coordinator.async_refresh()
            await hass.async_block_till_done()
            assert not coordinator.last_update_success
            state = hass.states.get(entity_id)
            assert state is not None and state.attributes["temperature"] == 7.5
            assert state.attributes[ATTR_RETAINED_WEATHER_UPDATED_AT] == "1970-01-01T00:16:40+00:00"

        clock[0] = 1000.0 + 3600.0
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None and state.state == STATE_UNAVAILABLE
        assert ATTR_RETAINED_WEATHER_UPDATED_AT not in state.attributes

        fail = False
        temperature = 8.0
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None and state.state != STATE_UNAVAILABLE
        assert state.attributes["temperature"] == 8.0
        assert ATTR_RETAINED_WEATHER_UPDATED_AT not in state.attributes

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored_method, expected",
    [
        pytest.param({}, "알 수 없음", id="older-snapshot"),
        pytest.param({"location_method": {"__datetime__": "invalid"}}, "알 수 없음", id="invalid-method"),
        pytest.param({"location_method": "sensor_address"}, "센서의 현재 주소", id="known-method"),
    ],
)
async def test_restart_during_refusal_starts_from_recent_stored_values(hass, hass_storage, stored_method, expected):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"}, unique_id="synthetic")
    entry.add_to_hass(hass)
    key = f"{DOMAIN}.{entry.entry_id}"
    fail = True
    saved_at = datetime(2030, 1, 1, tzinfo=UTC)
    wall_clock = saved_at.timestamp() + 600

    async def update(api):
        if fail:
            raise _forbidden()
        api.result = {NOW_TEMP[0]: 9.0}

    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {
        "saved_at": saved_at.timestamp(), "result": {NOW_TEMP[0]: 13.8, PUBLIC_TIME_H[0]: HOURLY_SOURCE_TIME},
        "forecast": [], "forecast_hour": [STORED_HOURLY],
        "weathertype": "맑음",
        **stored_method,
    }}
    with patch.object(NWeatherAPI, "update", update), patch.object(
        coordinator_module, "time", lambda: wall_clock
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        coordinator = entry.runtime_data.coordinator
        entity_id = er.async_get(hass).async_get_entity_id(
            "weather", DOMAIN, "날씨:Naver Weather Custom"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.attributes["temperature"] == 13.8
        assert state.attributes[ATTR_RETAINED_WEATHER_UPDATED_AT] == saved_at.isoformat()
        platform = await (await async_get_integration(hass, DOMAIN)).async_get_platform("diagnostics")
        assert await platform.async_get_config_entry_diagnostics(hass, entry) == {"location_method": expected}
        forecasts = await hass.services.async_call(
            "weather", "get_forecasts", {"entity_id": entity_id, "type": "hourly"},
            blocking=True, return_response=True,
        )
        assert forecasts is not None
        first = forecasts[entity_id]["forecast"][0]
        assert first["temperature"] == 12
        assert first["naver_hourly_times"] == {
            "ha_updated_at": saved_at.isoformat(), "naver_updated_at": HOURLY_SOURCE_TIME,
        }

        wall_clock += 60
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert not coordinator.last_update_success
        retained = await hass.services.async_call(
            "weather", "get_forecasts", {"entity_id": entity_id, "type": "hourly"},
            blocking=True, return_response=True,
        )
        assert retained == forecasts

        fail = False
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=11))
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None and state.attributes["temperature"] == 9.0
        assert ATTR_RETAINED_WEATHER_UPDATED_AT not in state.attributes
        assert coordinator.last_update_success
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_restart_during_refusal_with_old_stored_values_retries_setup(hass, hass_storage):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"}, unique_id="synthetic")
    entry.add_to_hass(hass)
    key = f"{DOMAIN}.{entry.entry_id}"

    async def update(api):
        raise _forbidden()

    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {
        "saved_at": 1000.0, "result": {NOW_TEMP[0]: 13.8}, "forecast": [],
        "forecast_hour": [], "weathertype": "",
    }}
    with patch.object(NWeatherAPI, "update", update), patch.object(
        coordinator_module, "time", lambda: 1000.0 + 3600
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.asyncio
async def test_successful_refresh_is_saved_for_the_next_start(hass, hass_storage):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"}, unique_id="synthetic")
    entry.add_to_hass(hass)

    async def update(api):
        api.result = {NOW_TEMP[0]: 7.5}

    with patch.object(NWeatherAPI, "update", update), patch.object(
        coordinator_module, "time", lambda: 4321.0
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
        await hass.async_block_till_done()
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert saved["saved_at"] == 4321.0 and saved["result"] == {NOW_TEMP[0]: 7.5}
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _set_forecast_payload(api):
    """Populate both forecast periods with synthetic data in native units."""
    api.result = {NOW_TEMP[0]: 21, "Condition": "rainy", "Humidity": "61", PUBLIC_TIME_H[0]: HOURLY_SOURCE_TIME}
    api.forecast_hour = [{
        "datetime": datetime(2030, 1, 1, hour, tzinfo=UTC),
        "condition": "rainy", "native_temperature": 23 + hour,
        "native_wind_speed": 2, "native_precipitation": 1.5,
        "precipitation_probability": 40, "humidity": 61,
        "wind_bearing": 135, "weathertype_hour": "wt9",
    } for hour in range(2)]
    api.forecast = [{
        "datetime": datetime(2030, 1, day, tzinfo=UTC),
        "condition_am": "sunny", "condition_pm": "rainy",
        "temperature": 22 + day, "templow": 12,
        "rain_rate_am": 20, "rain_rate_pm": 40,
        "weathertype_am": "wt1", "weathertype_pm": "wt9",
    } for day in (1, 2)]


@pytest.mark.asyncio
@pytest.mark.parametrize("sensors_first", [True, False])
@pytest.mark.parametrize("imperial", [False, True])
async def test_forecast_sensors_match_services_on_setup_and_clear_on_weather_removal(
    hass, sensors_first, imperial
):
    if imperial:
        hass.config.units = US_CUSTOMARY_SYSTEM
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"}, unique_id="synthetic")
    entry.add_to_hass(hass)
    calls = 0
    forecasts_ready, weather_ready = Event(), Event()
    added_forecasts = 0
    original_weather_added = NWeatherMain.async_added_to_hass
    original_sensor_added = NWeatherForecastSensor.async_added_to_hass

    async def update(api):
        nonlocal calls
        calls += 1
        _set_forecast_payload(api)

    async def weather_added(entity):
        if sensors_first:
            await forecasts_ready.wait()
        await original_weather_added(entity)
        weather_ready.set()

    async def sensor_added(entity):
        nonlocal added_forecasts
        if not sensors_first:
            await weather_ready.wait()
        await original_sensor_added(entity)
        added_forecasts += 1
        if added_forecasts == 2:
            forecasts_ready.set()

    with patch.object(NWeatherAPI, "update", update), patch.object(
        NWeatherMain, "async_added_to_hass", weather_added
    ), patch.object(NWeatherForecastSensor, "async_added_to_hass", sensor_added), patch.object(
        coordinator_module, "time", lambda: datetime(2030, 1, 1, tzinfo=UTC).timestamp()
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        api = entry.runtime_data.api
        registry = er.async_get(hass)
        weather_id = registry.async_get_entity_id("weather", DOMAIN, "날씨:Naver Weather Custom")
        assert weather_id is not None and api.weather_entity is not None
        sensor_ids = []
        for period, key in (("hourly", "ForecastHourly"), ("daily", "ForecastDaily")):
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"날씨:{key}")
            assert entity_id is not None
            sensor_ids.append(entity_id)
            state = hass.states.get(entity_id)
            assert state is not None and state.state == "rainy"
            forecasts = await hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": weather_id, "type": period},
                blocking=True, return_response=True,
            )
            assert forecasts is not None
            forecast = forecasts[weather_id]["forecast"]
            assert state.attributes["forecast"] == forecast and len(forecast) == 2
            first = forecast[0]
            assert "temperature" in first and "native_temperature" not in first
            assert "naver_hourly_times" not in forecast[1]
            if period == "hourly":
                assert first["naver_hourly_times"] == {
                    "ha_updated_at": "2030-01-01T00:00:00+00:00", "naver_updated_at": HOURLY_SOURCE_TIME,
                }
                assert {"precipitation", "wind_speed", "weathertype_hour", "humidity"} <= first.keys()
                assert "native_precipitation" not in first and "native_wind_speed" not in first
                if imperial:
                    assert first["temperature"] != 23 and first["precipitation"] != 1.5
                else:
                    assert first["temperature"] == 23 and first["wind_speed"] == 7.2
                    assert first["precipitation"] == 1.5
            else:
                assert "naver_hourly_times" not in first
                assert {"templow", "weathertype_am", "weathertype_pm", "rain_rate_am", "rain_rate_pm"} <= first.keys()
                assert "native_templow" not in first
        assert calls == 1

        registry.async_remove(weather_id)
        await hass.async_block_till_done()
        assert api.weather_entity is None and calls == 1
        for entity_id in sensor_ids:
            state = hass.states.get(entity_id)
            assert state is not None and state.attributes["forecast"] == []
            assert state.state == STATE_UNKNOWN
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize("moving", [False, True])
@pytest.mark.parametrize("user_device_name", [None, "사용자 지정 기기"])
async def test_upgrade_from_2_5_3_20_preserves_registry(hass, moving, user_device_name):
    area = "서울특별시 중구 명동"
    location = "sensor.synthetic_location"
    hass.states.async_set(location, area, {"Locality": "서울특별시 중구", "Sub Locality": "명동"})
    title = "현재 위치" if moving else area
    entry = MockConfigEntry(
        domain=DOMAIN, title=title, unique_id=f"location:{location}" if moving else area,
        data={CONF_LOCATION_ENTITY: location} if moving else {CONF_AREA: "서울특별시"},
        options={CONF_AREA: area},
    )
    entry.add_to_hass(hass)
    prefix = f"location_{entry.entry_id}" if moving else f"{area} 날씨"
    devices, entities = dr.async_get(hass), er.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, prefix)}, entry_type=None,
        name=f"Naver Weather Custom {title if moving else prefix}", model="NWeather_2.5.3.20",
    )
    if user_device_name:
        devices.async_update_device(device.id, name_by_user=user_device_name)
    expected = {}
    for index, key in enumerate((*WEATHER_INFO, "ForecastHourly", "ForecastDaily", "Naver Weather Custom")):
        unique_id = f"{prefix}:{key}"
        domain = "weather" if key == "Naver Weather Custom" else "sensor"
        row = entities.async_get_or_create(
            domain, DOMAIN, unique_id, config_entry=entry, device_id=device.id,
            suggested_object_id=f"custom_legacy_{index}", has_entity_name=False,
        )
        if key == "Humidity":
            entities.async_update_entity(row.entity_id, name="집")
        expected[unique_id] = row.entity_id
    data = {**entry.data, **dict.fromkeys(expected, True)}
    hass.config_entries.async_update_entry(entry, data=data)

    async def update(api, *args):
        _set_forecast_payload(api)

    with patch.object(NWeatherAPI, "update", update):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.data == data and entry.options[CONF_AREA] == area
    upgraded, = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert upgraded.id == device.id and upgraded.identifiers == {(DOMAIN, prefix)}
    assert upgraded.entry_type == dr.DeviceEntryType.SERVICE and upgraded.model == "NWeather"
    assert upgraded.name == title and upgraded.name_by_user == user_device_name
    rows = er.async_entries_for_config_entry(entities, entry.entry_id)
    assert len(rows) == 34
    assert {row.unique_id: row.entity_id for row in rows} == expected
    assert all(row.has_entity_name and row.device_id == device.id for row in rows)
    assert all(row.name == ("집" if row.unique_id.endswith(":Humidity") else None) for row in rows)
    weather = hass.states.get(expected[f"{prefix}:Naver Weather Custom"])
    assert weather is not None and weather.attributes["friendly_name"] == (user_device_name or title)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("imperial", [False, True])
async def test_service_entity_metadata_and_native_values(hass, imperial):
    if imperial:
        hass.config.units = US_CUSTOMARY_SYSTEM
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "대전광역시"}, unique_id="대전광역시")
    entry.add_to_hass(hass)

    async def update(api):
        api.weathertype = "wt1"
        api.result = {
            "NowTemp": "20", "TodayFeelTemp": "15", "WindSpeed": "2", "WindBearing": "북서",
            "Rainfall": "25.4mm", "Condition": "sunny",
            **dict.fromkeys(("publicTimeC", "publicTimeH", "publicTimeW"), HOURLY_SOURCE_TIME),
        }

    with patch.object(NWeatherAPI, "update", update):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert issubclass(NWeatherSensor, SensorEntity) and issubclass(NWeatherForecastSensor, SensorEntity)
    assert issubclass(NWeatherMain, SingleCoordinatorWeatherEntity)
    weather = entry.runtime_data.api.weather_entity
    assert weather.has_entity_name and weather.name is None
    assert weather.native_apparent_temperature == 15
    attrs = hass.states.get(weather.entity_id).attributes
    assert attrs["apparent_temperature"] == (59 if imperial else 15)
    assert attrs["wind_bearing"] == 315 and attrs["weathertype"] == "wt1"
    assert attrs["attribution"] == "Weather forecast from Naver"
    weather.api.result["WindBearing"] = "미상"
    assert weather.wind_bearing == "미상"
    rows = {
        row.unique_id.split(":")[-1]: row
        for row in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if row.entity_id.startswith("sensor.")
    }
    states = {key: hass.states.get(row.entity_id) for key, row in rows.items()}
    measurements = {
        "NowTemp", "TodayFeelTemp", "Humidity", "WindSpeed", "Rainfall", "UltraFineDust", "FineDust",
    }
    assert len(states) == 33
    for key, state in states.items():
        assert state.attributes.get("state_class") == (SensorStateClass.MEASUREMENT if key in measurements else None)
    for key in ("publicTimeC", "publicTimeH", "publicTimeW"):
        assert rows[key].entity_category == EntityCategory.DIAGNOSTIC
        assert states[key].attributes["device_class"] == "timestamp"
        assert states[key].state == "2029-12-31T23:50:00+00:00"
    wind, rain = states["WindSpeed"], states["Rainfall"]
    assert wind.attributes["device_class"] == "wind_speed"
    assert wind.attributes["unit_of_measurement"] == "m/s" and float(wind.state) == 2
    assert rain.attributes["device_class"] == "precipitation_intensity"
    assert rain.attributes["unit_of_measurement"] == ("in/h" if imperial else "mm/h")
    assert float(rain.state) == (1 if imperial else 25.4)
    assert float(states["NowTemp"].state) == (68 if imperial else 20)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_location_queries_change_on_refresh_while_all_entry_ids_stay_stable(hass):
    location_entity = "sensor.synthetic_location"
    hass.states.async_set(location_entity, "synthetic", {"Locality": "서울특별시 중구", "Sub Locality": "명동"})
    moving = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_entity, CONF_TODAY: True},
                             unique_id=f"location:{location_entity}")
    fixed = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "대전광역시"}, unique_id="대전광역시")
    moving.add_to_hass(hass)
    fixed.add_to_hass(hass)
    queries = []

    async def update(api, area=None, _coordinate_area=None):
        queries.append((api.entry.entry_id, area or api.area))
        _set_forecast_payload(api)

    with patch.object(NWeatherAPI, "update", update):
        # Setting up the first entry sets up the component, which loads every entry of the domain.
        assert await hass.config_entries.async_setup(moving.entry_id)
        await hass.async_block_till_done()
        assert moving.state is ConfigEntryState.LOADED and fixed.state is ConfigEntryState.LOADED
        registry = er.async_get(hass)
        moving_ids = {item.unique_id: item.entity_id for item in er.async_entries_for_config_entry(registry, moving.entry_id)}
        fixed_ids = {item.unique_id: item.entity_id for item in er.async_entries_for_config_entry(registry, fixed.entry_id)}
        keys = {*WEATHER_INFO, "ForecastHourly", "ForecastDaily", "Naver Weather Custom"}
        assert set(moving_ids) == {f"location_{moving.entry_id}:{key}" for key in keys}
        assert set(fixed_ids) == {f"대전광역시 날씨:{key}" for key in keys}
        devices = dr.async_get(hass)
        moving_device = devices.async_get_device_by_identifier((DOMAIN, f"location_{moving.entry_id}"), moving.entry_id)
        fixed_device = devices.async_get_device_by_identifier((DOMAIN, "대전광역시 날씨"), fixed.entry_id)
        assert moving_device is not None and moving_device.name == "현재 위치"
        assert moving_device.configuration_url is None
        assert fixed_device is not None and fixed_device.name == "대전광역시"
        assert fixed_device.configuration_url == _search_url("대전광역시 날씨")
        weather_id = moving_ids[f"location_{moving.entry_id}:Naver Weather Custom"]
        assert hass.states.get(weather_id) is not None
        moving_weather = moving.runtime_data.api.weather_entity
        assert moving_weather is not None and moving_weather.entity_id == weather_id
        assert moving_weather.name is None
        assert hass.states.get(weather_id).attributes["friendly_name"] == "현재 위치"

        hass.states.async_set(location_entity, "synthetic", {"Locality": "부산광역시 해운대구", "Sub Locality": "중1동"})
        coordinator = moving.runtime_data.coordinator
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert sorted(queries[:2]) == sorted([(moving.entry_id, "서울특별시 중구 명동 날씨"), (fixed.entry_id, "대전광역시 날씨")])
        assert queries[2:] == [(moving.entry_id, "부산광역시 해운대구 중1동 날씨")]
        assert moving_ids == {item.unique_id: item.entity_id for item in er.async_entries_for_config_entry(registry, moving.entry_id)}
        assert fixed_ids == {item.unique_id: item.entity_id for item in er.async_entries_for_config_entry(registry, fixed.entry_id)}
        for entry in (moving, fixed):
            assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize("brand_prefix", ["Naver Weather Custom ", ""])
@pytest.mark.parametrize("public_area", ["서울특별시 중구 명동", None])
async def test_failed_first_refresh_sanitizes_legacy_device_link_and_ha_logs(
    hass, caplog, monkeypatch, public_area, brand_prefix,
):
    marker = "비공개시험표식"
    raw = f"{public_area} 734호 {marker}" if public_area else f"{marker} 734호"
    entry = MockConfigEntry(domain=DOMAIN, title=raw, data={CONF_AREA: raw}, unique_id="legacy-area")
    entry.add_to_hass(hass)
    entry_id = entry.entry_id
    identifier = f"{raw} 날씨"
    device_registry = dr.async_get(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry_id, identifiers={(DOMAIN, identifier)},
        name=f"{brand_prefix}{identifier}",
        configuration_url=_search_url(f"{raw} 날씨"),
    )
    device_registry.async_update_device(device.id, name_by_user="사용자 지정 기기")
    entity_registry = er.async_get(hass)
    unique_id = f"{identifier}:Naver Weather Custom"
    entity = entity_registry.async_get_or_create(
        "weather", DOMAIN, unique_id, suggested_object_id="legacy_weather",
        config_entry=entry, device_id=device.id,
    )
    response = AsyncMock(side_effect=ClientConnectionError(f"{marker} transport exception"))
    get_session = Mock(return_value=Mock(get=response))
    monkeypatch.setattr(api_module, "async_get_clientsession", get_session)
    monkeypatch.setattr(hass.bus, "_debug", True)
    core_logger = logging.getLogger("homeassistant.core")
    original_filters = tuple(core_logger.filters)
    original_update = dr.DeviceRegistry.async_update_device
    events = []
    hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, lambda event: events.append(event.data))

    def observe_update(registry, *args, **kwargs):
        core_logger.debug("unrelated synthetic registry debug")
        return original_update(registry, *args, **kwargs)

    monkeypatch.setattr(dr.DeviceRegistry, "async_update_device", observe_update)
    with caplog.at_level(logging.DEBUG):
        await hass.config_entries.async_setup(entry_id)
        await hass.async_block_till_done()
    assert tuple(core_logger.filters) == original_filters
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.entry_id == entry_id and entry.unique_id == "legacy-area"
    assert entity_registry.async_get_entity_id("weather", DOMAIN, unique_id) == entity.entity_id
    assert entry.title == (public_area or "네이버 날씨")
    assert entry.data[CONF_AREA] == raw
    cleaned = device_registry.async_get(device.id)
    assert isinstance(cleaned, dr.DeviceEntry) and cleaned.identifiers == {(DOMAIN, identifier)}
    assert cleaned.configuration_url == (_search_url(f"{public_area} 날씨") if public_area else None)
    assert cleaned.name == (public_area or "네이버 날씨")
    assert cleaned.name_by_user == "사용자 지정 기기"
    if public_area is None:
        get_session.assert_not_called()
        response.assert_not_awaited()
    else:
        get_session.assert_called_once_with(hass)
        response.assert_awaited_once()
        assert response.await_args is not None
        assert response.await_args.args == (_search_url(f"{public_area} 날씨"),)
        assert response.await_args.kwargs["allow_redirects"] is False
    assert marker not in caplog.text
    assert quote_plus(marker) not in caplog.text
    assert "transport exception" not in caplog.text
    assert "이전 값 생략" in caplog.text
    assert "unrelated synthetic registry debug" in caplog.text
    assert any(
        event["action"] == "update" and event["device_id"] == device.id
        and event["changes"].get("name") == f"{brand_prefix}{identifier}"
        for event in events
    )


def _location_weather_markup(location, temperature):
    day = datetime.now(api_module.KST).strftime("%m.%d.")
    weather = (
        '<span><i class="wt_icon ico_wt1"><span>맑음</span></i>'
        '<span class="weather_left"><span class="rainfall">10%</span></span></span>'
    )
    return f"""
        <div class="title_area _area_panel"><h2 class="title">{location}</h2></div>
        <div class="temperature_text">{temperature}°</div>
        <div class="weather_info"><div><div><div class="weather_graphic">
          <div class="weather_main"><i class="wt_icon ico_wt1"><span class="blind">맑음</span></i></div>
        </div></div></div></div>
        <div class="open"><div class="graph_inner _hourly_weather"><ul>
          <li class="_li"><dl><dt class="time">12시</dt>
            <dd class="weather_box"><i class="wt_icon ico_wt1"><span>맑음</span></i></dd>
            <dd><span class="num">{temperature + 1}</span></dd>
          </dl></li>
        </ul></div></div>
        <div class="weekly_forecast_area _toggle_panel"><ul><li class="week_item"><div>
          <div class="cell_date"><span><strong class="day">오늘</strong><span class="date">{day}</span></span></div>
          <div class="cell_weather">{weather}{weather}</div>
          <span class="lowest">10°</span><span class="highest">{temperature + 2}°</span>
        </div></li></ul></div>
    """


def _location_replies(locations):
    return {
        _search_url(f"{query} {kind}"): Mock(status=200, text=AsyncMock(return_value=markup))
        for query, title, temperature in locations
        for kind, markup in (
            ("날씨", _location_weather_markup(title, temperature)),
            ("미세먼지", '<div class="state_info"><div class="grade"><div class="text_box">'
                      f'<span class="num">{temperature + 3}</span></div></div></div>'),
        )
    }


@pytest.mark.parametrize(
    ("rename", "stored_target", "restored"),
    [
        (False, None, True),
        (True, None, True),
        (False, "fixed:서울특별시 중구 명동", True),
        (False, "location:sensor.other", False),
    ],
)
async def test_temporary_catalog_failure_retries_with_the_same_api_and_keeps_user_names(
    hass, hass_storage, caplog, monkeypatch, rename, stored_target, restored,
):
    raw = "서울 중구 명동"
    canonical = "서울특별시 중구 명동"
    entry = MockConfigEntry(domain=DOMAIN, title=raw, data={CONF_AREA: raw}, unique_id="legacy-catalog")
    entry.add_to_hass(hass)
    identifier = f"{raw} 날씨"
    device_registry, entity_registry = dr.async_get(hass), er.async_get(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, identifier)},
        name=f"Naver Weather Custom {identifier}", configuration_url=_search_url(identifier),
    )
    device_registry.async_update_device(device.id, name_by_user="사용자 지정 기기")
    entity_unique_id = f"{identifier}:Naver Weather Custom"
    entity = entity_registry.async_get_or_create(
        "weather", DOMAIN, entity_unique_id, suggested_object_id="legacy_catalog_weather",
        config_entry=entry, device_id=device.id,
    )
    key = f"{DOMAIN}.{entry.entry_id}"
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {
        "saved_at": 1000.0, "result": {NOW_TEMP[0]: 13.8},
        "forecast": [], "forecast_hour": [], "weathertype": "",
    }}
    if stored_target is not None:
        hass_storage[key]["data"]["target"] = stored_target
    monkeypatch.setattr(coordinator_module, "time", lambda: 1100.0)
    ready = False
    read_regions = query_area.public_admin_labels

    def load_regions():
        return read_regions() if ready else ()

    monkeypatch.setattr(query_area, "public_admin_labels", load_regions)
    query_area._complete_catalog.cache_clear()
    replies = _location_replies([(canonical, "중구 명동", 18)])
    get = AsyncMock(side_effect=lambda url, **_kwargs: replies[url])
    get_session = Mock(return_value=Mock(get=get))
    monkeypatch.setattr(api_module, "async_get_clientsession", get_session)
    monkeypatch.setattr(hass.bus, "_debug", True)
    try:
        with caplog.at_level(logging.DEBUG):
            assert (await hass.config_entries.async_setup(entry.entry_id)) is restored
            await hass.async_block_till_done()
        if not restored:
            assert entry.state is ConfigEntryState.SETUP_RETRY
            assert not hasattr(entry, "runtime_data")
            return
        coordinator = entry.runtime_data.coordinator
        assert coordinator.has_recent_data and coordinator.data[NOW_TEMP[0]] == 13.8
        assert entry.title == "네이버 날씨" and entry.data["catalog_title_source"] == "data"
        assert raw not in caplog.text
        get_session.assert_not_called()
        device_entry = device_registry.async_get(device.id)
        assert isinstance(device_entry, dr.DeviceEntry) and device_entry.configuration_url is None
        assert device_entry.name == "네이버 날씨"
        if rename:
            hass.config_entries.async_update_entry(entry, title="사용자 지정 항목")

        ready = True
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.last_update_success and coordinator.data[NOW_TEMP[0]] == "18"
        assert entry.title == ("사용자 지정 항목" if rename else raw)
        assert "catalog_title_source" not in entry.data
        assert entry.unique_id == "legacy-catalog" and entry.data[CONF_AREA] == raw
        assert entity_registry.async_get_entity_id("weather", DOMAIN, entity_unique_id) == entity.entity_id
        device_entry = device_registry.async_get(device.id)
        assert isinstance(device_entry, dr.DeviceEntry) and device_entry.identifiers == {(DOMAIN, identifier)}
        assert device_entry.name == canonical
        assert device_entry.name_by_user == "사용자 지정 기기"
        assert device_entry.configuration_url == _search_url(f"{canonical} 날씨")
        assert [call.args[0] for call in get.await_args_list] == [
            _search_url(f"{canonical} 날씨"), _search_url(f"{canonical} 미세먼지"),
        ]
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        query_area._complete_catalog.cache_clear()


async def test_empty_coordinate_weather_uses_the_same_reading_address(hass, hass_storage, monkeypatch):
    location_sensor = "sensor.synthetic_location"
    primary_area = "서울특별시 은평구 응암2동"
    named_area = "서울특별시 은평구 응암동"
    location = {"Location": [0.5, 0.5], "Locality": "서울특별시", "Sub Locality": "응암동"}
    hass.states.async_set(location_sensor, "synthetic", location)
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor, CONF_TODAY: True}
    )
    entry.add_to_hass(hass)
    resolve = Mock(return_value=primary_area)
    monkeypatch.setattr(api_module, "resolve_admin_area", resolve)
    clock = 1_900_000_000.0
    monkeypatch.setattr(coordinator_module, "time", lambda: clock)

    primary_weather = _search_url(f"{primary_area} 날씨")
    named_weather = _search_url(f"{named_area} 날씨")
    named_air = _search_url(f"{named_area} 미세먼지")
    missing = Mock(status=200, text=AsyncMock(return_value="<html><p>검색 결과</p></html>"))
    replies = _location_replies([(named_area, "은평구 응암동", 0)])
    replies[primary_weather] = missing
    replies[_search_url(f"{primary_area} 미세먼지")] = missing

    async def get(url, **_kwargs):
        if url == primary_weather:
            hass.states.async_set(location_sensor, "synthetic", {
                "Location": [1.5, 1.5], "Locality": "부산광역시 해운대구", "Sub Locality": "중2동",
            })
        return replies[url]

    session = Mock(get=AsyncMock(side_effect=get))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    weather_id = registry.async_get_entity_id(
        "weather", DOMAIN, f"location_{entry.entry_id}:Naver Weather Custom"
    )
    assert weather_id is not None
    state = hass.states.get(weather_id)
    assert state is not None
    assert state.state == "sunny", "The captured sensor address must supply current weather"
    assert state.attributes["temperature"] == 0
    assert [request.args[0] for request in session.get.await_args_list] == [
        primary_weather, primary_weather, primary_weather, named_weather, named_air,
    ]
    resolve.assert_called_once_with(0.5, 0.5)

    coordinator = entry.runtime_data.coordinator
    api = coordinator.api
    assert api.result_area == f"{named_area} 날씨"
    assert api.forecast[0]["temperature"] == 2
    assert api.forecast_hour[0]["native_temperature"] == 1
    assert coordinator.data[NDUST[0]] == "3"
    assert coordinator.last_location_method == "sensor_address"
    assert coordinator.coordinate_area == primary_area

    store_key = f"{DOMAIN}.{entry.entry_id}"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    saved = hass_storage[store_key]["data"]
    last_payload = coordinator.data
    last_forecasts = api.forecast, api.forecast_hour
    assert saved["saved_at"] == clock and saved["location_method"] == "sensor_address"
    assert saved["coordinate_area"] == primary_area

    time_only = (
        '<div class="open"><div class="graph_inner _hourly_weather"><ul>'
        '<li class="_li"><dl><dt class="time">12시</dt></dl></li></ul></div></div>'
    )
    assert api_module.parse_hourly_forecast(
        api_module.BeautifulSoup(time_only, "html.parser").select_one("div.open"),
        datetime.now(api_module.KST),
    )[0]["native_temperature"] is None
    replies[primary_weather] = Mock(status=200, text=AsyncMock(return_value=time_only))
    replies[named_weather] = missing
    hass.states.async_set(location_sensor, "synthetic", location)
    session.get.reset_mock()
    clock += 30
    await coordinator.async_refresh()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()

    assert [request.args[0] for request in session.get.await_args_list] == [
        primary_weather, primary_weather, primary_weather, named_weather,
    ]
    assert not coordinator.last_update_success and coordinator.has_recent_data
    assert coordinator.update_interval == timedelta(minutes=2)
    assert coordinator.data is api.result is last_payload
    assert api.forecast is last_forecasts[0] and api.forecast_hour is last_forecasts[1]
    assert coordinator.last_good_at == saved["saved_at"]
    assert coordinator.last_location_method == saved["location_method"]
    assert coordinator.coordinate_area == saved["coordinate_area"]
    assert coordinator.retained_weather_updated_at == datetime.fromtimestamp(saved["saved_at"], UTC)
    assert hass_storage[store_key]["data"] == saved


@pytest.mark.parametrize("failure", ["same-address", "remembered-address", "province-only", "403", "connection", "air"])
async def test_current_location_does_not_retry_ineligible_alternates(hass, monkeypatch, failure):
    location_sensor = "sensor.synthetic_location"
    primary_area = "서울특별시 종로구 종로1·2·3·4가동"
    named_area = "서울특별시 종로구 사직동"
    coordinate = {"Location": [0.5, 0.5]}
    address = {"Locality": "서울특별시 종로구", "Sub Locality": "사직동"}
    hass.states.async_set(location_sensor, "synthetic", coordinate | address)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda *_point: primary_area)

    replies = _location_replies([(primary_area, "종로구 종로1·2·3·4가동", 15), (named_area, "종로구 사직동", 14)])
    primary_weather = _search_url(f"{primary_area} 날씨")
    primary_air = _search_url(f"{primary_area} 미세먼지")

    async def get(url, **_kwargs):
        if failure == "connection" and url == primary_weather:
            raise ClientConnectionError("synthetic weather connection failure")
        return replies[url]

    session = Mock(get=AsyncMock(side_effect=lambda url, **_: replies[url]))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    assert coordinator.last_location_method == "coordinate_boundary"
    assert [request.args[0] for request in session.get.await_args_list] == [primary_weather, primary_air]
    saved = coordinator.data

    expected = [primary_weather]
    if failure in {"same-address", "remembered-address", "province-only"}:
        primary_address = {
            "same-address": address | {"Sub Locality": "종로1·2·3·4가동"},
            "remembered-address": {},
            "province-only": {"Locality": "서울특별시"},
        }[failure]
        hass.states.async_set(location_sensor, "synthetic", coordinate | primary_address)
        replies[primary_weather] = Mock(status=200, text=AsyncMock(return_value="<html></html>"))
        expected = [primary_weather] * 3
    elif failure == "403":
        replies[primary_weather].status = 403
    elif failure == "air":
        replies[primary_air].status = 403
        expected.append(primary_air)

    session.get.reset_mock()
    session.get.side_effect = get
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [request.args[0] for request in session.get.await_args_list] == expected
    assert not coordinator.last_update_success and coordinator.has_recent_data
    assert coordinator.update_interval == timedelta(minutes=2)
    assert coordinator.data is saved
    assert coordinator.last_location_method == "coordinate_boundary"


@pytest.mark.asyncio
async def test_coordinate_move_commits_only_after_weather_and_air_succeed(hass, hass_storage, monkeypatch):
    location_entity = "sensor.synthetic_location"
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_entity, CONF_TODAY: True})
    entry.add_to_hass(hass)
    hass.states.async_set(location_entity, "synthetic", {"Location": [37.56656, 126.97814]})
    first, second = "중구 명동", "중구 소공동"
    urls = {
        (location, kind): _search_url(f"서울특별시 {location} {kind}")
        for location in (first, second) for kind in ("날씨", "미세먼지")
    }
    replies = _location_replies([(f"서울특별시 {first}", first, 21), (f"서울특별시 {second}", second, 28)])
    rejected_air = Mock(status=403, text=AsyncMock())
    second_air_url = urls[second, "미세먼지"]
    second_air = replies[second_air_url]
    replies[second_air_url] = rejected_air

    async def get(url, **_kwargs):
        return replies[url]

    session = Mock(get=AsyncMock(side_effect=get))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    save_key = f"{DOMAIN}.{entry.entry_id}"

    async def flush_storage():
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
        await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await flush_storage()
    coordinator = entry.runtime_data.coordinator
    api = coordinator.api
    payload, daily, hourly = coordinator.data, api.forecast, api.forecast_hour
    saved = hass_storage[save_key]["data"]
    last_good_refresh = coordinator.last_good_refresh
    assert payload[LOCATION[0]] == first
    assert payload[NDUST[0]] == "24"
    assert daily[0]["temperature"] == 23 and hourly[0]["native_temperature"] == 22
    assert saved["result"] == payload
    assert saved["forecast"][0]["temperature"] == 23 and saved["forecast_hour"][0]["native_temperature"] == 22

    hass.states.async_set(location_entity, "synthetic", {"Locality": "서울특별시 중구", "Sub Locality": "소공동"})
    await coordinator.async_refresh()
    await flush_storage()
    assert not coordinator.last_update_success
    replies[urls[second, "날씨"]].text.assert_awaited_once_with()
    rejected_air.text.assert_not_awaited()
    rejected_air.release.assert_called_once_with()
    assert coordinator.data is payload and api.result is payload
    assert api.result[LOCATION[0]] == first and api.forecast is daily and api.forecast_hour is hourly
    assert hass_storage[save_key]["data"] == saved and coordinator.last_good_refresh == last_good_refresh
    assert coordinator.last_location_method == saved["location_method"] == "coordinate_boundary"
    weather_id = er.async_get(hass).async_get_entity_id(
        "weather", DOMAIN, f"location_{entry.entry_id}:Naver Weather Custom"
    )
    assert weather_id is not None
    state = hass.states.get(weather_id)
    assert state is not None
    assert state.attributes.get(ATTR_RETAINED_WEATHER_UPDATED_AT) == datetime.fromtimestamp(
        saved["saved_at"], UTC
    ).isoformat()

    moved_coordinates = {"Location": [37.56360, 126.98220]}
    entity_ids = [
        item.entity_id for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if item.disabled_by is None
    ]
    assert weather_id in entity_ids
    for attributes in (moved_coordinates, {}):
        hass.states.async_set(location_entity, "synthetic", attributes)
        await coordinator.async_refresh()
        await flush_storage()
        assert not coordinator.last_update_success and not coordinator.has_recent_data
        assert coordinator.retained_weather_updated_at is None
        assert coordinator.update_interval == timedelta(minutes=2)
        for entity_id in entity_ids:
            state = hass.states.get(entity_id)
            assert state is not None and state.state == STATE_UNAVAILABLE
        assert hass_storage[save_key]["data"] == saved

    replies[second_air_url] = second_air
    hass.states.async_set(location_entity, "synthetic", moved_coordinates)
    await coordinator.async_refresh()
    await flush_storage()
    assert coordinator.last_update_success
    assert coordinator.data[LOCATION[0]] == second and coordinator.data[NDUST[0]] == "31"
    assert api.forecast[0]["temperature"] == 30 and api.forecast_hour[0]["native_temperature"] == 29
    recovered = hass_storage[save_key]["data"]
    assert recovered["result"] == coordinator.data
    assert recovered["forecast"][0]["temperature"] == 30
    assert recovered["forecast_hour"][0]["native_temperature"] == 29
    assert coordinator.coordinate_area == recovered["coordinate_area"] == f"서울특별시 {second}"
    state = hass.states.get(weather_id)
    assert state is not None and ATTR_RETAINED_WEATHER_UPDATED_AT not in state.attributes
    assert [call.args[0] for call in session.get.await_args_list] == [
        urls[location, kind]
        for location in (first, second, second, second, second) for kind in ("날씨", "미세먼지")
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("region", "precise", "parent", "empty"),
    [
        pytest.param("서울특별시 중구 명동", "서울특별시 중구 명동", "서울특별시", False, id="seoul-parent-only"),
        pytest.param("경상남도 창원시 성산구 대방동", "창원시 대방동", "경상남도 창원시 성산구", False,
                     id="changwon-abbreviation"),
        pytest.param("서울특별시 중구 명동", "서울특별시 중구 명동", "서울특별시 중구", True,
                     id="same-coordinate-empty"),
    ],
)
async def test_current_location_retains_precise_weather(hass, monkeypatch, region, precise, parent, empty):
    location_entity = "sensor.synthetic_location"
    coordinates = {"Location": [0.5, 0.5]}
    parent_address = {"Locality": parent}
    degraded = parent_address | coordinates if empty else parent_address
    hass.states.async_set(location_entity, "synthetic", coordinates)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_entity, CONF_TODAY: True})
    entry.add_to_hass(hass)
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda *_point: region)

    clock = 1000.0
    wall_offset = 1_900_000_000
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: clock)
    monkeypatch.setattr(coordinator_module, "time", lambda: clock + wall_offset)

    precise_urls = [_search_url(f"{precise} {kind}") for kind in ("날씨", "미세먼지")]
    parent_urls = [_search_url(f"{parent} {kind}") for kind in ("날씨", "미세먼지")]
    replies = _location_replies([(precise, precise, 21), (parent, parent, 30)])
    missing = Mock(status=200, text=AsyncMock(return_value="<html></html>"))

    def get(url, **_kwargs):
        nonlocal clock
        clock += 2
        return replies[url]

    session = Mock(get=AsyncMock(side_effect=get))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [call.args[0] for call in session.get.await_args_list] == precise_urls
    coordinator = entry.runtime_data.coordinator
    api = coordinator.api
    fetch = get_domain_data(hass).fetch
    entity_ids = {
        item.unique_id.rsplit(":", 1)[-1]: item.entity_id
        for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    location_id = entity_ids[LOCATION[0]]
    weather_id = entity_ids["Naver Weather Custom"]
    daily_id, hourly_id = entity_ids["ForecastDaily"], entity_ids["ForecastHourly"]
    payload, daily, hourly = coordinator.data, api.forecast, api.forecast_hour
    daily_display = hass.states.get(daily_id).attributes["forecast"]
    hourly_display = hass.states.get(hourly_id).attributes["forecast"]
    assert daily_display[0]["temperature"] == 23 and hourly_display[0]["temperature"] == 22
    last_fetch, last_refresh, last_success = fetch.last_end, coordinator.last_good_refresh, coordinator.last_good_at
    assert last_fetch == last_refresh == clock and last_success == clock + wall_offset
    assert hass.states.get(location_id).state == precise
    assert ATTR_RETAINED_WEATHER_UPDATED_AT not in hass.states.get(weather_id).attributes

    async def refresh(attributes):
        session.get.reset_mock()
        hass.states.async_set(location_entity, "synthetic", attributes)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        return [call.args[0] for call in session.get.await_args_list]

    fresh_reply = replies[precise_urls[0]]
    if empty:
        replies[precise_urls[0]] = missing
    clock += 60
    expected_requests = ([precise_urls[0]] * 3 if empty else []) + (parent_urls if " " in parent else [])
    assert await refresh(degraded) == expected_requests
    assert coordinator.last_update_success
    if expected_requests:
        assert fetch.last_end == coordinator.last_good_refresh == clock
        assert coordinator.last_good_at == clock + wall_offset
        assert coordinator.last_location_method == "sensor_address"
        assert coordinator.coordinate_area == (precise if empty else None)
        assert hass.states.get(location_id).state == parent
        assert hass.states.get(weather_id).attributes["temperature"] == 30
        assert ATTR_RETAINED_WEATHER_UPDATED_AT not in hass.states.get(weather_id).attributes
    else:
        assert fetch.last_end == last_fetch and coordinator.last_good_refresh == last_refresh
        assert coordinator.last_good_at == last_success
        assert coordinator.last_location_method == "coordinate_boundary"
        assert api.result_area == f"{precise} 날씨"
        assert coordinator.data is api.result is payload
        assert api.forecast is daily and api.forecast_hour is hourly
        assert payload[NDUST[0]] == "24"
        assert hass.states.get(location_id).state == precise
        retained = hass.states.get(weather_id)
        assert retained.state == "sunny" and retained.attributes["temperature"] == 21
        assert retained.attributes[ATTR_RETAINED_WEATHER_UPDATED_AT] == datetime.fromtimestamp(last_success, UTC).isoformat()
        assert hass.states.get(daily_id).attributes["forecast"] == daily_display
        assert hass.states.get(hourly_id).attributes["forecast"] == hourly_display

    replies[precise_urls[0]] = fresh_reply
    clock += 60
    assert await refresh(coordinates) == precise_urls
    assert coordinator.last_update_success and coordinator.last_good_refresh == clock
    assert coordinator.last_good_at == clock + wall_offset
    assert coordinator.last_location_method == "coordinate_boundary"
    assert hass.states.get(location_id).state == precise
    assert ATTR_RETAINED_WEATHER_UPDATED_AT not in hass.states.get(weather_id).attributes

    clock += coordinator_module.STALE_DATA_LIMIT.total_seconds()
    if empty:
        replies[precise_urls[0]] = missing
    assert await refresh(degraded) == expected_requests
    if expected_requests:
        assert coordinator.last_update_success and coordinator.last_good_refresh == clock
        assert coordinator.last_good_at == clock + wall_offset
        assert coordinator.last_location_method == "sensor_address"
        assert hass.states.get(location_id).state == parent
        assert hass.states.get(weather_id).attributes["temperature"] == 30
    else:
        assert not coordinator.last_update_success and not coordinator.has_recent_data
        assert hass.states.get(weather_id).state == STATE_UNAVAILABLE
    assert ATTR_RETAINED_WEATHER_UPDATED_AT not in hass.states.get(weather_id).attributes


async def test_current_location_accepts_parent_on_first_lookup_and_after_empty_sibling(hass, monkeypatch):
    location_entity = "sensor.synthetic_location"
    parent = "서울특별시 중구"
    first, sibling = f"{parent} 명동", f"{parent} 소공동"
    parent_address = {"Locality": parent}
    hass.states.async_set(location_entity, "synthetic", parent_address)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_entity})
    entry.add_to_hass(hass)
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda lat, _lon: first if lat == 0.5 else sibling)

    parent_urls = [_search_url(f"{parent} {kind}") for kind in ("날씨", "미세먼지")]
    first_urls = [_search_url(f"{first} {kind}") for kind in ("날씨", "미세먼지")]
    sibling_weather = _search_url(f"{sibling} 날씨")
    replies = _location_replies([(parent, parent, 30), (first, first, 21)])
    replies[sibling_weather] = Mock(status=200, text=AsyncMock(return_value="<html></html>"))
    session = Mock(get=AsyncMock(side_effect=lambda url, **_kwargs: replies[url]))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    registry = er.async_get(hass)
    location_id = registry.async_get_entity_id("sensor", DOMAIN, f"location_{entry.entry_id}:{LOCATION[0]}")
    weather_id = registry.async_get_entity_id("weather", DOMAIN, f"location_{entry.entry_id}:Naver Weather Custom")
    assert location_id is not None and weather_id is not None

    assert [call.args[0] for call in session.get.await_args_list] == parent_urls
    assert coordinator.last_update_success and coordinator.last_location_method == "sensor_address"
    assert coordinator.coordinate_area is None
    assert hass.states.get(location_id).state == parent
    assert ATTR_RETAINED_WEATHER_UPDATED_AT not in hass.states.get(weather_id).attributes

    hass.states.async_set(location_entity, "synthetic", parent_address | {"Location": [0.5, 0.5]})
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.api.result_area == f"{first} 날씨"
    assert hass.states.get(location_id).state == first

    hass.states.async_set(location_entity, "synthetic", parent_address | {"Location": [1.5, 1.5]})
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [call.args[0] for call in session.get.await_args_list] == parent_urls + first_urls + [
        sibling_weather, sibling_weather, sibling_weather, *parent_urls,
    ]
    assert coordinator.last_update_success and coordinator.last_location_method == "sensor_address"
    assert coordinator.coordinate_area == sibling
    assert hass.states.get(location_id).state == parent
    assert ATTR_RETAINED_WEATHER_UPDATED_AT not in hass.states.get(weather_id).attributes


async def test_fresh_coordinate_weather_gets_retained_timestamp_during_no_fetch_hold(hass, monkeypatch):
    location_entity = "sensor.synthetic_coordinates"
    coordinates = {"Location": [37.56360, 126.98220]}
    hass.states.async_set(location_entity, "synthetic", coordinates)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_entity})
    entry.add_to_hass(hass)
    replies = _location_replies([("서울특별시 중구 소공동", "중구 소공동", 21)])
    session = Mock(get=AsyncMock(side_effect=lambda url, **_: replies[url]))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    monkeypatch.setattr(coordinator_module, "time", lambda: 1000.0)
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: 1000.0)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    assert coordinator.last_update_success and session.get.await_count == 2
    assert coordinator.update_interval == coordinator_module.UPDATE_INTERVAL + timedelta(seconds=1)
    weather_id = er.async_get(hass).async_get_entity_id(
        "weather", DOMAIN, f"location_{entry.entry_id}:Naver Weather Custom"
    )
    assert weather_id is not None
    fresh = hass.states.get(weather_id)
    assert fresh is not None and ATTR_RETAINED_WEATHER_UPDATED_AT not in fresh.attributes

    hass.states.async_remove(location_entity)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success and session.get.await_count == 2
    assert coordinator.update_interval == timedelta(minutes=2)
    retained = hass.states.get(weather_id)
    assert retained is not None and retained.state == fresh.state == "sunny"
    assert retained.attributes["temperature"] == fresh.attributes["temperature"] == 21
    assert retained.attributes[ATTR_RETAINED_WEATHER_UPDATED_AT] == "1970-01-01T00:16:40+00:00"

    hass.states.async_set(location_entity, "synthetic", coordinates)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success and session.get.await_count == 4
    fresh = hass.states.get(weather_id)
    assert fresh is not None and fresh.state == "sunny"
    assert ATTR_RETAINED_WEATHER_UPDATED_AT not in fresh.attributes


async def test_location_without_coordinates_uses_current_then_remembered_legal_dong(hass, hass_storage, monkeypatch):
    location_sensor = "sensor.synthetic_location"
    address = {"Locality": "서울특별시", "Sub Locality": "응암동"}
    area = "서울특별시 응암동"
    hass.states.async_set(location_sensor, "synthetic", address)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    weather_url, air_url = [_search_url(f"{area} {kind}") for kind in ("날씨", "미세먼지")]
    replies = _location_replies([(area, "응암동", 21)])
    session = Mock(get=AsyncMock(side_effect=lambda url, **_kwargs: replies[url]))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)

    assert await hass.config_entries.async_setup(entry.entry_id)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    assert [call.args[0] for call in session.get.await_args_list] == [weather_url, air_url]
    assert coordinator.last_update_success and coordinator.last_location_method == "sensor_address"
    assert coordinator.coordinate_area is None
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["coordinate_area"] is None

    hass.states.async_set(location_sensor, "synthetic", {"Locality": "대전광역시"})
    session.get.reset_mock()
    await coordinator.async_refresh()
    assert [call.args[0] for call in session.get.await_args_list] == [weather_url, air_url]
    assert coordinator.last_update_success and coordinator.last_location_method == "remembered_address"

    hass.states.async_set(location_sensor, "synthetic", address)
    session.get.reset_mock()
    replies[weather_url] = Mock(status=200, text=AsyncMock(return_value="<html></html>"))
    await coordinator.async_refresh()
    assert [call.args[0] for call in session.get.await_args_list] == [weather_url]
    assert not coordinator.last_update_success and coordinator.has_recent_data
    assert coordinator.update_interval == timedelta(minutes=2)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("next_area", "expected_humidity"),
    [
        pytest.param("서울특별시 은평구 응암2동", "61", id="same-coordinate-dong"),
        pytest.param("서울특별시 은평구 응암3동", None, id="different-coordinate-dong"),
    ],
)
async def test_shared_legal_dong_label_carries_humidity_only_within_coordinate_dong(
    hass, monkeypatch, next_area, expected_humidity,
):
    location_sensor = "sensor.synthetic_location"
    first_area = "서울특별시 은평구 응암2동"
    legal_area = "서울특별시 은평구 응암동"
    hass.states.async_set(location_sensor, "synthetic", {
        "Location": [0.5, 0.5], "Locality": "서울특별시", "Sub Locality": "응암동",
    })
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    current = {"area": first_area}
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda *_point: current["area"])
    empty = Mock(status=200, text=AsyncMock(return_value="<html></html>"))
    replies = _location_replies([(legal_area, "은평구 응암동", 18)])
    legal_weather = _search_url(f"{legal_area} 날씨")
    plain_markup = await replies[legal_weather].text()
    humid_markup = plain_markup.replace(
        '<div class="weather_graphic">',
        '<div class="temperature_info"><dl><dt>습도</dt><dd>61%</dd></dl></div><div class="weather_graphic">',
    )
    replies[legal_weather] = Mock(status=200, text=AsyncMock(return_value=humid_markup))
    replies[_search_url(f"{first_area} 날씨")] = empty
    session = Mock(get=AsyncMock(side_effect=lambda url, **_: replies[url]))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    assert coordinator.coordinate_area == first_area and coordinator.data[NOW_HUMI[0]] == "61"

    current["area"] = next_area
    next_weather = _search_url(f"{next_area} 날씨")
    replies[next_weather] = Mock(status=403, text=AsyncMock())
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert coordinator._failed_coordinate_area == next_area

    replies[next_weather] = empty
    replies.update(_location_replies([(legal_area, "은평구 응암동", 19)]))
    session.get.reset_mock()
    await coordinator.async_refresh()
    assert [call.args[0] for call in session.get.await_args_list] == [
        next_weather, next_weather, next_weather, legal_weather, _search_url(f"{legal_area} 미세먼지"),
    ]
    assert coordinator.last_update_success and coordinator.last_location_method == "sensor_address"
    assert coordinator.coordinate_area == next_area
    assert coordinator.api.result_area == f"{legal_area} 날씨"
    assert coordinator.data[NOW_TEMP[0]] == "19"
    assert coordinator.data[NOW_HUMI[0]] == expected_humidity
    assert coordinator._failed_coordinate_area is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_in_flight_area_selection_cannot_restore_removed_entry(hass, monkeypatch):
    sensor = "sensor.synthetic_location"
    hass.states.async_set(sensor, "synthetic", {"Locality": "서울특별시", "Sub Locality": "응암동"})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: sensor})
    entry.add_to_hass(hass)
    api = NWeatherAPI(hass, entry)
    assert await api.async_select_area() is not None
    assert entry.entry_id in get_domain_data(hass).remembered_areas
    prepare = api.async_prepare_areas

    async def remove_during_selection():
        catalog = await prepare()
        assert await hass.config_entries.async_remove(entry.entry_id)
        assert entry.entry_id not in get_domain_data(hass).remembered_areas
        return catalog

    monkeypatch.setattr(api, "async_prepare_areas", remove_during_selection)
    assert await api.async_select_area() is not None
    assert entry.entry_id not in get_domain_data(hass).remembered_areas


async def test_setup_retry_uses_remembered_address_until_the_entry_is_removed(hass, monkeypatch):
    location_sensor = "sensor.synthetic_location"
    area = "서울특별시 응암동"
    hass.states.async_set(location_sensor, "synthetic", {"Locality": "서울특별시", "Sub Locality": "응암동"})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    weather_url, air_url = [_search_url(f"{area} {kind}") for kind in ("날씨", "미세먼지")]
    replies = _location_replies([(area, "응암동", 21)])
    replies[weather_url] = Mock(status=403, text=AsyncMock())
    session = Mock(get=AsyncMock(side_effect=lambda url, **_: replies[url]))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hasattr(entry, "runtime_data")
    assert get_domain_data(hass).remembered_areas[entry.entry_id] == area

    hass.states.async_set(location_sensor, "synthetic", {"Locality": "대전광역시"})
    replies.update(_location_replies([(area, "응암동", 21)]))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data.coordinator
    assert coordinator.api is entry.runtime_data.api
    assert [call.args[0] for call in session.get.await_args_list] == [weather_url, weather_url, air_url]
    assert coordinator.last_location_method == "remembered_address"

    other_sensor = "sensor.synthetic_other_location"
    other_area = "서울특별시 중구 명동"
    hass.states.async_set(other_sensor, "synthetic", {"Locality": "서울특별시 중구", "Sub Locality": "명동"})
    other_entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: other_sensor})
    other_entry.add_to_hass(hass)
    replies.update(_location_replies([(other_area, "중구 명동", 19)]))
    assert await hass.config_entries.async_setup(other_entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert get_domain_data(hass).remembered_areas == {entry.entry_id: area, other_entry.entry_id: other_area}
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert get_domain_data(hass).remembered_areas == {other_entry.entry_id: other_area}


@pytest.mark.parametrize(
    ("has_coordinates", "stored_area", "restored"),
    [
        pytest.param(False, {}, True, id="legacy-without-coordinates"),
        pytest.param(False, {"target": "location:sensor.other"}, False, id="different-sensor"),
        pytest.param(False, {"target": "location:sensor.synthetic_location"}, True, id="same-sensor"),
        pytest.param(True, {}, False, id="legacy-with-coordinates"),
        pytest.param(False, {"coordinate_area": False}, True, id="non-string-stored-area"),
        pytest.param(False, {"coordinate_area": "서울특별시 중구 명동"}, True, id="reading-without-coordinates"),
        pytest.param(True, {"coordinate_area": "서울특별시 중구 명동"}, True, id="same-coordinate-area"),
        pytest.param(True, {"coordinate_area": "서울특별시 중구 소공동"}, False, id="different-coordinate-area"),
    ],
)
async def test_startup_restores_only_eligible_coordinate_payload(
    hass, hass_storage, monkeypatch, has_coordinates, stored_area, restored
):
    location_sensor = "sensor.synthetic_location"
    coordinate_area = "서울특별시 중구 명동"
    address_area = "서울특별시 중구"
    attributes: dict[str, object] = {"Locality": address_area}
    if has_coordinates:
        attributes["Location"] = [0.5, 0.5]
    hass.states.async_set(location_sensor, "synthetic", attributes)
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda *_point: coordinate_area)
    monkeypatch.setattr(coordinator_module, "time", lambda: 1100.0)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    key = f"{DOMAIN}.{entry.entry_id}"
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {
        "saved_at": 1000.0, "result": {NOW_TEMP[0]: 13.8}, "forecast": [], "forecast_hour": [],
        "weathertype": "맑음", **stored_area,
    }}
    session = Mock(get=AsyncMock(return_value=Mock(status=403, text=AsyncMock())))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)

    assert (await hass.config_entries.async_setup(entry.entry_id)) is restored
    await hass.async_block_till_done()
    area = coordinate_area if has_coordinates else address_area
    assert [call.args[0] for call in session.get.await_args_list] == [_search_url(f"{area} 날씨")]
    if not restored:
        assert not hasattr(entry, "runtime_data")
        # Home Assistant's own setup retry schedule applies, not the coordinator's interval.
        assert entry.state is ConfigEntryState.SETUP_RETRY
        return

    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data.coordinator
    assert coordinator.has_recent_data
    assert coordinator.update_interval == timedelta(minutes=2)
    saved_area = stored_area.get("coordinate_area")
    assert coordinator.coordinate_area == (saved_area if isinstance(saved_area, str) else None)
    weather_id = er.async_get(hass).async_get_entity_id(
        "weather", DOMAIN, f"location_{entry.entry_id}:Naver Weather Custom"
    )
    assert weather_id is not None
    state = hass.states.get(weather_id)
    assert state is not None and state.attributes["temperature"] == 13.8
    assert state.attributes[ATTR_RETAINED_WEATHER_UPDATED_AT] == "1970-01-01T00:16:40+00:00"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_native_diagnostics_only_returns_the_entrys_committed_location_method(hass, monkeypatch):
    coordinate_sensor = "sensor.synthetic_coordinates"
    address_sensor = "sensor.synthetic_address"
    hass.states.async_set(coordinate_sensor, "synthetic", {
        "Location": [37.56360, 126.98220], "Locality": "서울특별시", "Sub Locality": "중구",
    })
    hass.states.async_set(address_sensor, "synthetic", {"Locality": "광주광역시 동구", "Sub Locality": "충장동"})
    entries = [
        MockConfigEntry(
            domain=DOMAIN, data={CONF_LOCATION_ENTITY: sensor},
            options={"synthetic_option": "https://config.example.invalid/"},
        )
        for sensor in (coordinate_sensor, address_sensor)
    ]
    replies = _location_replies([
        ("서울특별시 중구 소공동", "중구 소공동", 21), ("광주광역시 동구 충장동", "광주광역시 동구 충장동", 28),
    ])
    session = Mock(get=AsyncMock(side_effect=lambda url, **_: replies[url]))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    for entry in entries:
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert session.get.await_count == 4

    coordinate, address = entries
    platform = await (await async_get_integration(hass, DOMAIN)).async_get_platform("diagnostics")
    diagnostics = platform.async_get_config_entry_diagnostics
    assert await diagnostics(hass, coordinate) == {"location_method": "좌표 기반 행정구역"}
    assert await diagnostics(hass, address) == {"location_method": "센서의 현재 주소"}
    assert session.get.await_count == 4

    hass.states.async_remove(address_sensor)
    await address.runtime_data.coordinator.async_refresh()
    assert session.get.await_count == 6
    assert await diagnostics(hass, address) == {"location_method": "센서의 마지막 주소"}


@pytest.mark.asyncio
async def test_location_without_locality_at_startup_keeps_stored_values_without_error(hass, hass_storage, caplog):
    location_entity = "sensor.synthetic_location"
    hass.states.async_set(location_entity, "synthetic", {})
    moving = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_entity, CONF_TODAY: True},
                             unique_id=f"location:{location_entity}")
    moving.add_to_hass(hass)
    key = f"{DOMAIN}.{moving.entry_id}"
    saved_at = datetime(2030, 1, 1, tzinfo=UTC)
    wall_clock = saved_at.timestamp() + 600
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {
        "saved_at": saved_at.timestamp(), "result": {NOW_TEMP[0]: 13.8, PUBLIC_TIME_H[0]: HOURLY_SOURCE_TIME},
        "forecast": [], "forecast_hour": [STORED_HOURLY],
        "weathertype": "맑음",
    }}
    areas = []

    async def update(api, area=None, _coordinate_area=None):
        areas.append(area)
        api.result = {NOW_TEMP[0]: 9.0}

    with patch.object(NWeatherAPI, "update", update), patch.object(
        coordinator_module, "time", lambda: wall_clock
    ):
        assert await hass.config_entries.async_setup(moving.entry_id)
        await hass.async_block_till_done()
        assert moving.state is ConfigEntryState.LOADED and areas == []
        temperature = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"location_{moving.entry_id}:{NOW_TEMP[0]}"
        )
        assert temperature is not None
        state = hass.states.get(temperature)
        assert state is not None and float(state.state) == 13.8
        hourly_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"location_{moving.entry_id}:ForecastHourly",
        )
        assert hourly_id is not None
        hourly = hass.states.get(hourly_id)
        assert hourly is not None
        assert hourly.attributes["forecast"][0]["naver_hourly_times"] == {
            "ha_updated_at": saved_at.isoformat(), "naver_updated_at": HOURLY_SOURCE_TIME,
        }

        wall_clock += 60
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=11))
        await hass.async_block_till_done()
        assert areas == []
        state = hass.states.get(temperature)
        assert state is not None and float(state.state) == 13.8
        retained = hass.states.get(hourly_id)
        assert retained is not None and retained.attributes["forecast"] == hourly.attributes["forecast"]

        hass.states.async_set(location_entity, "synthetic", {"Locality": "서울특별시 중구", "Sub Locality": "명동"})
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=22))
        await hass.async_block_till_done()
        assert areas == ["서울특별시 중구 명동 날씨"]
        state = hass.states.get(temperature)
        assert state is not None and float(state.state) == 9.0
        assert not [r for r in caplog.records if r.levelname == "ERROR" and DOMAIN in r.name]
        assert await hass.config_entries.async_unload(moving.entry_id)
        await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_location_without_locality_expiring_stored_values_become_unavailable(hass, hass_storage):
    location_entity = "sensor.synthetic_location"
    hass.states.async_set(location_entity, "synthetic", {})
    moving = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_entity, CONF_TODAY: True},
                             unique_id=f"location:{location_entity}")
    moving.add_to_hass(hass)
    key = f"{DOMAIN}.{moving.entry_id}"
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {
        "saved_at": 1000.0, "result": {NOW_TEMP[0]: 13.8}, "forecast": [], "forecast_hour": [],
        "weathertype": "맑음",
    }}
    now = [1000.0 + 55 * 60]

    async def update(api):
        raise AssertionError("no fetch while the location is unknown")

    with patch.object(NWeatherAPI, "update", update), patch.object(
        coordinator_module, "time", lambda: now[0]
    ), patch.object(coordinator_module, "monotonic", lambda: now[0]):
        assert await hass.config_entries.async_setup(moving.entry_id)
        await hass.async_block_till_done()
        temperature = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"location_{moving.entry_id}:{NOW_TEMP[0]}"
        )
        assert temperature is not None
        state = hass.states.get(temperature)
        assert state is not None and float(state.state) == 13.8

        now[0] += 11 * 60
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=11))
        await hass.async_block_till_done()
        state = hass.states.get(temperature)
        assert state is not None and state.state == STATE_UNAVAILABLE
        assert await hass.config_entries.async_unload(moving.entry_id)
        await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_location_config_flow_stores_only_sensor_and_today_and_rejects_duplicates(hass):
    location_entity = "sensor.synthetic_location"
    hass.states.async_set(location_entity, "synthetic", {"Locality": "서울특별시 중구 &"})
    with patch("custom_components.naver_weather_custom.async_setup_entry", return_value=True):
        flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        assert flow["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], {
            CONF_LOCATION_ENTITY: location_entity, CONF_AREA: "ignored", CONF_TODAY: True,
        })
        assert result["type"] is FlowResultType.CREATE_ENTRY
        entry = result["result"]
        assert entry.title == "현재 위치" and entry.unique_id == f"location:{location_entity}"
        assert entry.data == {CONF_LOCATION_ENTITY: location_entity}
        assert entry.options == {CONF_TODAY: True}
        await hass.async_block_till_done()
        flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        assert flow["type"] is FlowResultType.FORM
        duplicate = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_LOCATION_ENTITY: location_entity})
        assert duplicate["type"] is FlowResultType.ABORT
        assert duplicate["reason"] == "already_configured"


@pytest.mark.asyncio
@pytest.mark.parametrize("attributes", [None, {}, {"Locality": ""}, {"Locality": " n/a "},
                                        {"Locality": "& &"}, {"Locality": 1}, {"Sub Locality": "가상동"}])
async def test_location_config_flow_requires_an_existing_sensor_with_normalized_locality(hass, attributes):
    location_entity = "sensor.synthetic_location"
    if attributes is not None:
        hass.states.async_set(location_entity, "synthetic", attributes)
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert flow["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_LOCATION_ENTITY: location_entity})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_LOCATION_ENTITY: "invalid_location_entity"}


@pytest.mark.asyncio
@pytest.mark.parametrize("location_first", [True, False])
@pytest.mark.parametrize("fixed_area", ["", "날씨"])
async def test_location_and_default_fixed_area_config_flows_coexist_in_either_order(hass, location_first, fixed_area):
    location_entity = "sensor.synthetic_location"
    hass.states.async_set(location_entity, "synthetic", {"Locality": "서울특별시 중구"})
    inputs = [{CONF_LOCATION_ENTITY: location_entity}, {CONF_AREA: fixed_area}]
    if not location_first:
        inputs.reverse()
    with patch("custom_components.naver_weather_custom.async_setup_entry", return_value=True):
        entries = []
        for user_input in inputs:
            flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
            assert flow["type"] is FlowResultType.FORM
            result = await hass.config_entries.flow.async_configure(flow["flow_id"], user_input)
            assert result["type"] is FlowResultType.CREATE_ENTRY
            entries.append(result["result"])
            await hass.async_block_till_done()
        assert {entry.unique_id for entry in entries} == {f"location:{location_entity}", "날씨"}
        for entry in entries:
            assert entry.options == {CONF_TODAY: False}
            if entry.unique_id == "날씨":
                assert entry.title == "날씨" and entry.data == {CONF_AREA: "날씨"}
            else:
                assert entry.title == "현재 위치" and entry.data == {CONF_LOCATION_ENTITY: location_entity}


def test_manifest_and_flow_translations():
    root = Path(api_module.__file__).parent
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["integration_type"] == "service"
    assert list(manifest) == ["domain", "name", *sorted(set(manifest) - {"domain", "name"})]

    def keys(value):
        return {k: keys(v) for k, v in value.items()} if isinstance(value, dict) else None

    strings = json.loads((root / "strings.json").read_text())
    for path in ("strings.json", "translations/en.json", "translations/ko.json"):
        text = json.loads((root / path).read_text())
        assert keys(text) == keys(strings)
        assert "담다 패드" not in str(text)
        if path != "translations/ko.json":
            assert not re.search("[가-힣]", str(text))
        assert set(text["config"]["step"]) == {"user", "reconfigure"}
        assert set(text["config"]["abort"]) == {"reconfigure_not_supported", "reconfigure_successful", "already_configured"}
        for section in ("config", "options"):
            for step in text[section]["step"].values():
                assert set(step["data_description"]) == set(step["data"])


async def test_yaml_setup_reports_unsupported_domain(hass, caplog):
    CONFIG_SCHEMA({})
    assert DOMAIN not in caplog.text
    CONFIG_SCHEMA({DOMAIN: {}})
    assert DOMAIN in caplog.text and "does not support YAML" in caplog.text


async def test_today_options_reload_daily_forecast(hass, monkeypatch):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"}, options={CONF_TODAY: True})
    entry.add_to_hass(hass)

    async def update(api):
        _set_forecast_payload(api)
        for offset, row in enumerate(api.forecast):
            row["datetime"] = datetime.now(api_module.KST) + timedelta(days=offset)

    monkeypatch.setattr(NWeatherAPI, "update", update)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    assert runtime.coordinator.api is runtime.api
    daily = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "날씨:ForecastDaily")
    assert daily and len(hass.states.get(daily).attributes["forecast"]) == 2
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {CONF_TODAY: False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data is not runtime and entry.options[CONF_TODAY] is False
    assert [row["temperature"] for row in hass.states.get(daily).attributes["forecast"]] == [24]


async def _reconfigure(hass, entry):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )


async def test_reconfigure_location_preserves_registry_and_legacy_options(hass, monkeypatch):
    old, new = "sensor.first", "sensor.second"
    for sensor, locality in ((old, "서울특별시 중구"), (new, "서울특별시 은평구")):
        hass.states.async_set(sensor, "synthetic", {"Locality": locality})
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_TODAY: True}, options={CONF_LOCATION_ENTITY: old},
        unique_id=f"location:{old}",
    )
    entry.add_to_hass(hass)

    async def update(api, *_args):
        _set_forecast_payload(api)

    monkeypatch.setattr(NWeatherAPI, "update", update)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def ids():
        return {e.unique_id: e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}

    before = ids()
    assert len(before) == 34
    flow = await _reconfigure(hass, entry)
    assert next(iter(flow["data_schema"].schema)).description["suggested_value"] == old
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_LOCATION_ENTITY: new})
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED and entry.unique_id == f"location:{new}"
    assert entry.data[CONF_LOCATION_ENTITY] == new and CONF_TODAY not in entry.data
    assert entry.options == {CONF_TODAY: True}
    assert ids() == before


async def test_reconfigure_fixed_invalid_and_duplicate(hass):
    fixed = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: "날씨"})
    moving = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: "sensor.old"})
    duplicate = MockConfigEntry(domain=DOMAIN, options={CONF_LOCATION_ENTITY: "sensor.used"})
    for entry in (fixed, moving, duplicate):
        entry.add_to_hass(hass)
    assert (await _reconfigure(hass, fixed))["reason"] == "reconfigure_not_supported"
    flow = await _reconfigure(hass, moving)
    for sensor in ("sensor.missing", "sensor.invalid"):
        if sensor == "sensor.invalid":
            hass.states.async_set(sensor, "synthetic", {"Locality": "N/A"})
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_LOCATION_ENTITY: sensor})
        assert result["errors"] == {CONF_LOCATION_ENTITY: "invalid_location_entity"}
        assert next(iter(result["data_schema"].schema)).description["suggested_value"] == sensor
    hass.states.async_set("sensor.used", "synthetic", {"Locality": "서울특별시 중구"})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_LOCATION_ENTITY: "sensor.used"})
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("mode", ["province", "403", "legacy"])
async def test_reconfigure_cannot_reuse_previous_location(hass, hass_storage, monkeypatch, mode):
    old, new = "sensor.first", "sensor.second"
    hass.states.async_set(old, "synthetic", {"Locality": "서울특별시", "Sub Locality": "응암동"})
    hass.states.async_set(new, "synthetic", {"Locality": "대전광역시" if mode == "province" else "서울특별시 중구"})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: old}, unique_id=f"location:{old}")
    entry.add_to_hass(hass)
    key = f"{DOMAIN}.{entry.entry_id}"

    async def update(api, *_args):
        _set_forecast_payload(api)

    with patch.object(NWeatherAPI, "update", update):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.entry_id in get_domain_data(hass).remembered_areas
    if mode != "province":
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
        await hass.async_block_till_done()
        assert hass_storage[key]["data"]["target"] == f"location:{old}"
        if mode == "legacy":
            del hass_storage[key]["data"]["target"]
    session = Mock(get=AsyncMock(return_value=Mock(status=403, text=AsyncMock())))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    flow = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_LOCATION_ENTITY: new})
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert key not in hass_storage
    if mode == "province":
        session.get.assert_not_awaited()
        assert entry.entry_id not in get_domain_data(hass).remembered_areas
    else:
        session.get.assert_awaited_once()


async def test_in_flight_refresh_after_shutdown_cannot_save(hass, hass_storage):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: "sensor.old"})
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.old", "synthetic", {"Locality": "서울특별시 중구"})
    api = NWeatherAPI(hass, entry)
    coordinator = coordinator_module.NWeatherDataUpdateCoordinator(hass, api, entry)
    started, release = Event(), Event()

    async def update(*_args):
        started.set()
        await release.wait()
        _set_forecast_payload(api)

    key = f"{DOMAIN}.{entry.entry_id}"
    with patch.object(api, "update", update):
        task = hass.async_create_task(coordinator._async_update_data())
        await started.wait()
        await coordinator.async_shutdown()
        release.set()
        await task
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert coordinator.last_good_refresh is None and key not in hass_storage
