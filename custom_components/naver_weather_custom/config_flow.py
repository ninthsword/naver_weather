"""Config flow for naver_weather."""
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig
from homeassistant.helpers.storage import Store

from .const import (
    CONF_AREA,
    CONF_BROWSER_URL,
    CONF_LOCATION_ENTITY,
    CONF_TODAY,
    DOMAIN,
)
from .coordinator import STORAGE_VERSION
from .query_area import AreaCatalog, browser_origin, public_areas
from .runtime import get_domain_data


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Naver Weather."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, str | bool] | None = None) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            location_entity = user_input.get(CONF_LOCATION_ENTITY)
            if location_entity:
                state = (
                    self.hass.states.get(location_entity)
                    if isinstance(location_entity, str) else None
                )
                catalog = await self.hass.async_add_executor_job(public_areas)
                if state is None or catalog.sensor(state.attributes.get("Locality"), None) is None:
                    errors[CONF_LOCATION_ENTITY] = "invalid_location_entity"
                else:
                    await self.async_set_unique_id(f"location:{location_entity}")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title="현재 위치",
                        data={CONF_LOCATION_ENTITY: location_entity},
                        options={CONF_TODAY: bool(user_input.get(CONF_TODAY, False))},
                    )
            else:
                result = await self._async_add_fixed_entry(user_input)
                if result is not None:
                    return result
                errors[CONF_AREA] = "invalid_area"

        schema = vol.Schema({
            vol.Optional(CONF_AREA): cv.string,
            vol.Optional(CONF_TODAY, default=False): bool,
            vol.Optional(CONF_LOCATION_ENTITY): EntitySelector(EntitySelectorConfig(domain="sensor")),
        })
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the sensor without changing the entry's entity identities."""
        entry = self._get_reconfigure_entry()
        current_location = entry.data.get(CONF_LOCATION_ENTITY, entry.options.get(CONF_LOCATION_ENTITY))
        if current_location is None:
            return self.async_abort(reason="reconfigure_not_supported")

        errors: dict[str, str] = {}
        if user_input is not None:
            location_entity = user_input.get(CONF_LOCATION_ENTITY)
            state = self.hass.states.get(location_entity) if isinstance(location_entity, str) else None
            catalog = await self.hass.async_add_executor_job(public_areas)
            if state is None or catalog.sensor(state.attributes.get("Locality"), None) is None:
                errors[CONF_LOCATION_ENTITY] = "invalid_location_entity"
            else:
                new_unique_id = f"location:{location_entity}"
                if any(
                    other.entry_id != entry.entry_id and (
                        other.unique_id == new_unique_id
                        or other.data.get(CONF_LOCATION_ENTITY, other.options.get(CONF_LOCATION_ENTITY)) == location_entity
                    )
                    for other in self._async_current_entries()
                ):
                    return self.async_abort(reason="already_configured")

                data = {k: v for k, v in entry.data.items() if k not in (CONF_LOCATION_ENTITY, CONF_TODAY)}
                data[CONF_LOCATION_ENTITY] = location_entity
                options = {k: v for k, v in entry.options.items() if k != CONF_LOCATION_ENTITY}
                if CONF_TODAY not in options and CONF_TODAY in entry.data:
                    options[CONF_TODAY] = entry.data[CONF_TODAY]
                if location_entity != current_location:
                    runtime = getattr(entry, "runtime_data", None)
                    if runtime is not None:
                        await runtime.coordinator.async_forget_target()
                    else:
                        await Store(self.hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
                    get_domain_data(self.hass).remembered_areas.pop(entry.entry_id, None)
                return self.async_update_reload_and_abort(
                    entry, unique_id=new_unique_id, data=data, options=options
                )

        schema = vol.Schema({
            vol.Required(CONF_LOCATION_ENTITY): EntitySelector(EntitySelectorConfig(domain="sensor")),
        })
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or {CONF_LOCATION_ENTITY: current_location}
            ),
            errors=errors,
        )

    async def _async_add_fixed_entry(self, user_input: dict[str, str | bool]) -> ConfigFlowResult | None:
        """Store only a verified label for a new entry."""
        catalog = await self.hass.async_add_executor_job(public_areas)
        area = catalog.fixed(user_input.get(CONF_AREA))
        if area is None:
            return None
        await self.async_set_unique_id(area.casefold())
        if self._area_is_configured(area, catalog):
            return self.async_abort(reason="already_configured")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=area, data={CONF_AREA: area},
            options={CONF_TODAY: bool(user_input.get(CONF_TODAY, False))},
        )

    def _area_is_configured(self, area: str, catalog: AreaCatalog) -> bool:
        """Return whether a canonical area matches a new or legacy entry."""
        for entry in self._async_current_entries():
            if CONF_LOCATION_ENTITY in entry.data or CONF_LOCATION_ENTITY in entry.options:
                continue
            entry_area = entry.options.get(
                CONF_AREA, entry.data.get(CONF_AREA)
            )
            if catalog.fixed(entry_area) == area:
                return True
        return False

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> "OptionsFlowHandler":
        """Expose forecast display and optional browser service preferences."""
        return OptionsFlowHandler()


class OptionsFlowHandler(config_entries.OptionsFlowWithReload):
    """Edit forecast and browser service options without allowing area changes."""

    async def async_step_init(self, user_input: dict[str, str | bool] | None = None) -> ConfigFlowResult:
        """Edit the today preference and validate the optional service address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Keep options this form does not show, such as a legacy area, so saving
            # never changes which area the entry reads.
            options = {
                key: value for key, value in self.config_entry.options.items() if key != CONF_BROWSER_URL
            }
            submitted = dict(user_input)
            browser_url = submitted.pop(CONF_BROWSER_URL, "")
            options.update(submitted)
            if not isinstance(browser_url, str) or browser_url.strip():
                origin = browser_origin(browser_url)
                if origin is None:
                    errors[CONF_BROWSER_URL] = "invalid_browser_url"
                else:
                    options[CONF_BROWSER_URL] = origin
            if not errors:
                return self.async_create_entry(data=options)

        today = self.config_entry.options.get(
            CONF_TODAY, self.config_entry.data.get(CONF_TODAY, True)
        )
        schema = vol.Schema({
            vol.Optional(CONF_TODAY, default=today): bool,
            vol.Optional(CONF_BROWSER_URL): cv.string,
        })
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or {CONF_BROWSER_URL: self.config_entry.options.get(CONF_BROWSER_URL, "")}
            ),
            errors=errors,
        )
