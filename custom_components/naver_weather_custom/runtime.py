"""Shared and per-entry runtime state for Naver Weather."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeAlias

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

if TYPE_CHECKING:
    from .api_nweather import NWeatherAPI
    from .coordinator import NWeatherDataUpdateCoordinator


@dataclass
class FetchState:
    """Serialize and space requests across all entries."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_end: float | None = None


@dataclass
class NWeatherDomainData:
    """Keep shared state across entry reloads and setup retries."""

    remembered_areas: dict[str, str] = field(default_factory=dict)
    fetch: FetchState = field(default_factory=FetchState)


DATA_DOMAIN: HassKey[NWeatherDomainData] = HassKey(DOMAIN)


def get_domain_data(hass: HomeAssistant) -> NWeatherDomainData:
    """Initialize shared state on first use."""
    if DATA_DOMAIN not in hass.data:
        hass.data[DATA_DOMAIN] = NWeatherDomainData()
    return hass.data[DATA_DOMAIN]


@dataclass
class NWeatherRuntimeData:
    """Hold the resources of one loaded entry."""

    api: NWeatherAPI
    coordinator: NWeatherDataUpdateCoordinator


NWeatherConfigEntry: TypeAlias = ConfigEntry[NWeatherRuntimeData]
