"""Exercise the shared location refresh lock and gap with a controllable clock."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import update_coordinator as ha_coordinator
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.naver_weather_custom import api_nweather as api_module
from custom_components.naver_weather_custom import coordinator as coordinator_module
from custom_components.naver_weather_custom.api_nweather import NWeatherAPI
from custom_components.naver_weather_custom.const import (
    CONF_AREA,
    CONF_LOCATION_ENTITY,
    DOMAIN,
)
from custom_components.naver_weather_custom.coordinator import (
    NWeatherDataUpdateCoordinator,
)
from custom_components.naver_weather_custom.query_area import search_url
from tests_ha._ha_compat import MockConfigEntry

FETCH_GAP = 30.0


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.waits: list[float] = []

    async def sleep(self, delay: float) -> None:
        self.waits.append(delay)
        self.now += delay


@pytest.fixture
def clock(no_fetch_gap, monkeypatch):
    """Restore the production gap and replace only the coordinator's clock and sleep."""
    clock = Clock()
    monkeypatch.setattr(coordinator_module, "FETCH_GAP", FETCH_GAP)
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: clock.now)
    monkeypatch.setattr(coordinator_module, "asyncio", SimpleNamespace(sleep=clock.sleep))
    return clock


def _entry(hass, area):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_AREA: area}, unique_id=area)
    entry.add_to_hass(hass)
    return entry


def _coordinator(hass, area):
    entry = _entry(hass, area)
    return NWeatherDataUpdateCoordinator(hass, NWeatherAPI(hass, entry, 1), entry)


@pytest.fixture
def refresh_deadlines(hass, clock, monkeypatch):
    """Capture Home Assistant's poll deadlines on the synthetic clock."""
    deadlines: list[float] = []
    original_call_at = hass.loop.call_at

    def call_at(when, callback, *args, **kwargs):
        if (
            isinstance(getattr(callback, "__self__", None), NWeatherDataUpdateCoordinator)
            and callback.__name__ == "__wrap_handle_refresh_interval"
        ):
            deadlines.append(when)
            return asyncio.TimerHandle(when, callback, args, hass.loop, **kwargs)
        return original_call_at(when, callback, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ha_coordinator, "randint", lambda low, high: low)
        patch.setattr(hass.loop, "time", lambda: clock.now)
        patch.setattr(hass.loop, "call_at", call_at)
        yield deadlines


@pytest.mark.parametrize(
    ("start", "duration"),
    [(100.95, 0.0), (100.49, 75.5), (100.99, 610.0)],
    ids=["immediate", "normal", "overrun"],
)
async def test_successful_refresh_schedules_from_fetch_start(
    hass, clock, monkeypatch, refresh_deadlines, start, duration
):
    coordinator = _coordinator(hass, "검증동")
    clock.now = start

    async def update(api):
        clock.now += duration
        api.result = {}

    monkeypatch.setattr(NWeatherAPI, "update", update)
    await coordinator.async_refresh()
    coordinator.async_add_listener(lambda: None)()

    assert coordinator.last_update_success
    [deadline] = refresh_deadlines
    earliest = max(start + 600, clock.now)
    assert deadline > clock.now
    assert deadline >= earliest
    assert deadline <= earliest + 1.5, "refresh deadline still includes the fetch duration"


@pytest.mark.parametrize("use_address", [False, True], ids=["third-coordinate-attempt", "address-fallback"])
async def test_coordinate_retries_share_fetch_gap_and_schedule_from_successful_attempt(
    hass, clock, monkeypatch, refresh_deadlines, use_address
):
    location_sensor = "sensor.synthetic_location"
    coordinate_area = "서울특별시 은평구 응암2동"
    address_area = "서울특별시 은평구 응암동"
    hass.states.async_set(location_sensor, "synthetic", {
        "Location": [0.5, 0.5], "Locality": "서울특별시", "Sub Locality": "응암동",
    })
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda *_point: coordinate_area)

    empty = Mock(status=200, text=AsyncMock(return_value="<html></html>"))
    weather = Mock(status=200, text=AsyncMock(return_value='<div class="temperature_text">21°</div>'))
    empty_weather_pages = [empty] * (3 if use_address else 2)
    pages = iter([*empty_weather_pages, weather, empty])
    starts: list[float] = []

    def get(_url, **_kwargs):
        starts.append(clock.now)
        clock.now += 4
        return next(pages)

    session = Mock(get=AsyncMock(side_effect=get))
    monkeypatch.setattr(api_module, "async_get_clientsession", lambda _hass: session)
    clock.now = 100.5
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    expected_queries = [search_url(coordinate_area)] * 3
    if use_address:
        expected_queries.append(search_url(address_area))
    expected_queries.append(search_url(address_area if use_address else coordinate_area, "미세먼지"))
    assert [call.args[0] for call in session.get.await_args_list] == expected_queries
    assert clock.waits == ([30, 30, 30] if use_address else [30, 30])
    assert starts[:3] == [100.5, 134.5, 168.5]
    coordinator = hass.data[DOMAIN]["coordinators"][entry.entry_id]
    assert coordinator.last_location_method == ("sensor_address" if use_address else "coordinate_boundary")
    assert coordinator.coordinate_area == coordinate_area
    [deadline] = refresh_deadlines
    success_started = starts[-2]
    assert success_started + 600 <= deadline <= success_started + 601.5
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_failed_refresh_restores_ordinary_poll_delay(hass, clock, monkeypatch, refresh_deadlines):
    coordinator = _coordinator(hass, "검증동")
    clock.now = 100.49
    failure = UpdateFailed("synthetic refresh failure")

    async def update(api):
        clock.now += 75.5
        api.result = {}

    async def fail(_api):
        clock.now += 4
        raise failure

    monkeypatch.setattr(NWeatherAPI, "update", update)
    remove_listener = coordinator.async_add_listener(lambda: None)
    try:
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        assert len(refresh_deadlines) == 2
        clock.now = refresh_deadlines[-1]

        monkeypatch.setattr(NWeatherAPI, "update", fail)
        await coordinator.async_refresh()
        assert coordinator.last_exception is failure
        assert not coordinator.last_update_success
        assert len(refresh_deadlines) == 3
        assert refresh_deadlines[-1] == pytest.approx(int(clock.now) + 600.05, abs=1e-6)
    finally:
        remove_listener()


async def test_first_refreshes_are_serial_and_later_refreshes_wait(hass, clock, monkeypatch):
    first = _coordinator(hass, "검증동")
    second = _coordinator(hass, "검증2동")
    started, release = asyncio.Event(), asyncio.Event()
    starts = []

    async def update(api):
        starts.append((api, clock.now))
        if len(starts) == 1:
            started.set()
            await asyncio.wait_for(release.wait(), 2)
        clock.now += 3
        api.result = {}

    monkeypatch.setattr(NWeatherAPI, "update", update)
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(first._async_update_data())
        await asyncio.wait_for(started.wait(), 2)
        tasks.create_task(second._async_update_data())
        await asyncio.sleep(0)
        assert starts == [(first.api, 100.0)] and clock.waits == []
        release.set()
    assert starts == [(first.api, 100.0), (second.api, 103.0)] and clock.waits == []

    await first._async_update_data()
    assert starts[-1] == (first.api, 106.0 + FETCH_GAP)
    assert clock.waits == [FETCH_GAP]


async def test_gap_sleep_leaves_lock_free_and_rechecks_after_other_fetch(hass, clock, monkeypatch):
    first = _coordinator(hass, "검증동")
    second = _coordinator(hass, "검증2동")
    sleeping, other_ended = asyncio.Event(), asyncio.Event()
    starts = []

    async def sleep(delay):
        wake = clock.now + delay
        clock.waits.append(delay)
        sleeping.set()
        await asyncio.wait_for(other_ended.wait(), 2)
        clock.now = max(wake, clock.now)

    async def update(api):
        starts.append((api, clock.now))
        clock.now += 5
        api.result = {}

    monkeypatch.setattr(coordinator_module.asyncio, "sleep", sleep)
    monkeypatch.setattr(NWeatherAPI, "update", update)
    await first._async_update_data()
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(first._async_update_data())
        await asyncio.wait_for(sleeping.wait(), 2)
        await asyncio.wait_for(second._async_update_data(), 2)
        assert starts == [(first.api, 100.0), (second.api, 105.0)]
        other_ended.set()

    assert clock.waits == [FETCH_GAP, 5.0]
    assert starts[-1] == (first.api, 110.0 + FETCH_GAP)


async def test_failed_update_releases_lock_and_sets_gap_start(hass, clock, monkeypatch):
    first = _coordinator(hass, "검증동")
    second = _coordinator(hass, "검증2동")
    starts = []

    async def update(api):
        starts.append(clock.now)
        clock.now += 4
        if api is second.api:
            raise RuntimeError("synthetic refresh failure")
        api.result = {}

    monkeypatch.setattr(NWeatherAPI, "update", update)
    await first._async_update_data()
    with pytest.raises(RuntimeError, match="synthetic refresh failure"):
        await asyncio.wait_for(second._async_update_data(), 2)
    await asyncio.wait_for(first._async_update_data(), 2)
    assert starts == [100.0, 104.0, 108.0 + FETCH_GAP]
    assert clock.waits == [FETCH_GAP]


async def test_queued_refresh_does_not_fetch_after_entry_unload(hass, clock, monkeypatch, caplog):
    first = _entry(hass, "검증동")
    second = _entry(hass, "검증2동")
    started, release = asyncio.Event(), asyncio.Event()
    starts = []
    block = False

    async def update(api):
        starts.append(api.entry.entry_id)
        if block and api.entry.entry_id == first.entry_id:
            started.set()
            await asyncio.wait_for(release.wait(), 2)
        api.result = {"NowTemp": "21.5"}

    monkeypatch.setattr(NWeatherAPI, "update", update)
    # Setting up the domain's first entry sets up every entry of the domain.
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    assert first.state is second.state is ConfigEntryState.LOADED
    coordinators = hass.data[DOMAIN]["coordinators"]
    running, waiting = coordinators[first.entry_id], coordinators[second.entry_id]
    previous = waiting.data
    block = True
    clock.now += FETCH_GAP
    starts.clear()
    caplog.clear()

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(running._async_update_data())
        await asyncio.wait_for(started.wait(), 2)
        queued = tasks.create_task(waiting._async_update_data())
        await asyncio.sleep(0)
        assert starts == [first.entry_id] and not queued.done()
        assert await hass.config_entries.async_unload(second.entry_id)
        release.set()
    assert queued.result() is previous
    assert starts == [first.entry_id]
    assert not any(
        record.levelno > logging.DEBUG and record.name.startswith("custom_components.naver_weather_custom")
        for record in caplog.records
    )


async def test_older_failure_preserves_state_while_newer_refresh_is_pending(hass, clock, monkeypatch):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: "sensor.synthetic_location"})
    entry.add_to_hass(hass)
    coordinator = NWeatherDataUpdateCoordinator(hass, NWeatherAPI(hass, entry, 1), entry)
    method = coordinator_module.LocationMethod.COORDINATE_BOUNDARY
    select = AsyncMock(side_effect=[("명동 날씨", method, None), ("소공동 날씨", method, None), ("명동 날씨", method, None)])
    monkeypatch.setattr(coordinator.api, "async_select_area", select)
    monkeypatch.setattr(coordinator.api, "update", AsyncMock())
    await coordinator.async_refresh()
    committed_at = coordinator.last_good_refresh
    interval = coordinator.update_interval
    fetching, release = asyncio.Event(), asyncio.Event()

    async def fail(*_args):
        fetching.set()
        await release.wait()
        raise UpdateFailed("synthetic refresh failure")

    monkeypatch.setattr(coordinator.api, "update", fail)
    older = asyncio.create_task(coordinator._async_update_data())
    await asyncio.wait_for(fetching.wait(), 2)
    newer = asyncio.create_task(coordinator._async_update_data())
    await asyncio.sleep(0)
    assert coordinator._refresh_starts == 3
    finish = asyncio.Event()

    async def pending(*_args):
        await finish.wait()

    monkeypatch.setattr(coordinator.api, "update", pending)
    try:
        release.set()
        with pytest.raises(UpdateFailed):
            await asyncio.wait_for(older, 2)
        assert not newer.done()
        assert coordinator.last_good_refresh == committed_at
        assert coordinator._failed_coordinate_area is None
        assert coordinator.update_interval == interval
        assert coordinator.retained_weather_updated_at is None
    finally:
        finish.set()
        await asyncio.wait_for(newer, 2)


async def test_older_refresh_keeps_a_newer_committed_payload_fresh(hass, clock, monkeypatch):
    location_sensor = "sensor.synthetic_location"
    first_area, second_area = "서울특별시 중구 명동", "서울특별시 중구 소공동"
    hass.states.async_set(location_sensor, "synthetic", {"Location": [0.5, 0.5]})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    coordinator = NWeatherDataUpdateCoordinator(hass, NWeatherAPI(hass, entry, 1), entry)
    current = {"area": first_area}
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda *_point: current["area"])
    temperatures = iter(["20.0", None, "22.5", "18.0"])
    queried: list[str | None] = []
    sleeping, release = asyncio.Event(), asyncio.Event()
    block_next = False

    async def update(api, area=None, coordinate_area=None):
        nonlocal block_next
        queried.append(coordinate_area)
        temperature = next(temperatures)
        if temperature is None:
            block_next = True
            raise api_module.EmptyWeatherResponse("synthetic empty page")
        api.result = {"NowTemp": temperature}

    async def sleep(delay):
        nonlocal block_next
        wake = clock.now + delay
        clock.waits.append(delay)
        if block_next:
            block_next = False
            sleeping.set()
            await asyncio.wait_for(release.wait(), 2)
        clock.now = max(wake, clock.now)

    monkeypatch.setattr(NWeatherAPI, "update", update)
    monkeypatch.setattr(coordinator_module.asyncio, "sleep", sleep)
    # Call the refresh directly: HA's debouncer lock would otherwise serialize the two.
    await coordinator._async_update_data()
    assert coordinator.coordinate_area == first_area

    older = asyncio.create_task(coordinator._async_update_data())
    await asyncio.wait_for(sleeping.wait(), 2)
    current["area"] = second_area
    coordinator.data = await asyncio.wait_for(coordinator._async_update_data(), 2)
    assert coordinator.coordinate_area == second_area
    committed_at = coordinator.last_good_refresh
    save = Mock()
    monkeypatch.setattr(coordinator._store, "async_delay_save", save)
    committed_interval = coordinator.update_interval
    release.set()
    assert await asyncio.wait_for(older, 2) is coordinator.data

    save.assert_not_called()
    assert coordinator.last_good_refresh == committed_at
    assert queried == [first_area, first_area, second_area]
    assert coordinator.data == coordinator.api.result == {"NowTemp": "22.5"}
    assert coordinator.coordinate_area == second_area
    assert coordinator._failed_coordinate_area is None
    assert coordinator.has_recent_data
    assert coordinator.retained_weather_updated_at is None
    assert coordinator.update_interval == committed_interval != coordinator_module._LOCATION_RETRY_INTERVAL


async def test_older_refresh_waiting_for_location_keeps_newer_payload_fresh(hass, clock, monkeypatch):
    location_sensor = "sensor.synthetic_location"
    hass.states.async_set(location_sensor, "synthetic", {"Location": [0.5, 0.5]})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_LOCATION_ENTITY: location_sensor})
    entry.add_to_hass(hass)
    coordinator = NWeatherDataUpdateCoordinator(hass, NWeatherAPI(hass, entry, 1), entry)
    monkeypatch.setattr(api_module, "resolve_admin_area", lambda *_point: "서울특별시 중구 소공동")
    temperatures = iter(["20.0", "21.5"])

    async def update(_area, _coordinate_area):
        coordinator.api.result = {"NowTemp": next(temperatures)}

    fetch = AsyncMock(side_effect=update)
    monkeypatch.setattr(coordinator.api, "update", fetch)
    await coordinator.async_refresh()
    sleeping, release = asyncio.Event(), asyncio.Event()

    async def sleep(_delay):
        sleeping.set()
        await asyncio.wait_for(release.wait(), 2)

    monkeypatch.setattr(coordinator_module.asyncio, "sleep", sleep)
    async with asyncio.TaskGroup() as tasks:
        # Bypass HA's refresh lock so the older call can wait outside the fetch lock.
        older = tasks.create_task(coordinator._async_update_data())
        await asyncio.wait_for(sleeping.wait(), 2)
        clock.now += FETCH_GAP
        await asyncio.wait_for(coordinator.async_refresh(), 2)
        committed = coordinator.data
        committed_interval = coordinator.update_interval
        assert committed == {"NowTemp": "21.5"}
        assert coordinator.has_recent_data

        hass.states.async_remove(location_sensor)
        clock.now += FETCH_GAP
        release.set()

    assert older.result() is committed is coordinator.data
    assert fetch.await_count == 2
    assert coordinator.update_interval == committed_interval != coordinator_module._LOCATION_RETRY_INTERVAL
    assert coordinator.retained_weather_updated_at is None
