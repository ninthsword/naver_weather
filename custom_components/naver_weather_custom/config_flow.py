"""Config flow for naver_weather."""
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

from .const import (
    CONF_AREA,
    CONF_BROWSER_URL,
    CONF_LOCATION_ENTITY,
    CONF_TODAY,
    DOMAIN,
)
from .query_area import AreaCatalog, browser_origin, public_areas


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
                    return self.async_create_entry(title="현재 위치", data={
                        CONF_LOCATION_ENTITY: location_entity,
                        CONF_TODAY: user_input.get(CONF_TODAY, False),
                    })
            else:
                result = await self._async_add_fixed_entry(user_input)
                if result is not None:
                    return result
                errors[CONF_AREA] = "invalid_area"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_AREA): cv.string,
                    vol.Optional(CONF_TODAY, default=False): bool,
                    vol.Optional(CONF_LOCATION_ENTITY): EntitySelector(
                        EntitySelectorConfig(domain="sensor")
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_import(self, user_input: dict[str, str | bool] | None = None) -> ConfigFlowResult:
        """Handle configuration by yaml file."""
        result = await self._async_add_fixed_entry(user_input) if user_input is not None else None
        return result if result is not None else self.async_abort(reason="invalid_area")

    async def _async_add_fixed_entry(self, user_input: dict[str, str | bool]) -> ConfigFlowResult | None:
        """Store only a verified label for a new UI or imported entry."""
        catalog = await self.hass.async_add_executor_job(public_areas)
        area = catalog.fixed(user_input.get(CONF_AREA))
        if area is None:
            return None
        await self.async_set_unique_id(area.casefold())
        if self._area_is_configured(area, catalog):
            return self.async_abort(reason="already_configured")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=area, data={**user_input, CONF_AREA: area})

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
        return OptionsFlowHandler(config_entry)


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Edit forecast and browser service options without allowing area changes."""

    def __init__(self, config_entry: config_entries.ConfigEntry):
        """Initialize the options flow."""
        self._entry = config_entry

    async def async_step_init(self, user_input: dict[str, str | bool] | None = None) -> ConfigFlowResult:
        """Edit the today preference and validate the optional service address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Keep options this form does not show, such as a legacy area, so saving
            # never changes which area the entry reads.
            options = {
                key: value for key, value in self._entry.options.items() if key != CONF_BROWSER_URL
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
                return self.async_create_entry(title="", data=options)

        today = self._entry.options.get(
            CONF_TODAY, self._entry.data.get(CONF_TODAY, True)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Optional(CONF_TODAY, default=today): bool,
                vol.Optional(CONF_BROWSER_URL, description={
                    "suggested_value": self._entry.options.get(CONF_BROWSER_URL, ""),
                }): cv.string,
            }),
            errors=errors,
        )
