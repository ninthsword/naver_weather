"""Expose Home Assistant test helpers from the installed pytest plugin."""

from importlib import import_module

try:
    _common = import_module("pytest_homeassistant.common")
except ImportError:
    _common = import_module("pytest_homeassistant_custom_component.common")

MockConfigEntry = _common.MockConfigEntry
async_fire_time_changed = _common.async_fire_time_changed
