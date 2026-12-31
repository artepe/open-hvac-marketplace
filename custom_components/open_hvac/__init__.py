"""Open HVAC controller integration."""

from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.importlib import async_import_module

DOMAIN = "open_hvac"
PLATFORMS = ["sensor", "binary_sensor", "number", "select"]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass, config):
    # Headless Core installations keep the same entities without loading a frontend.
    if "frontend" in hass.config.components:
        panel = await async_import_module(hass, f"{__package__}.panel")
        await panel.register(hass)
    return True


async def async_setup_entry(hass, entry):
    controllers = await async_import_module(hass, f"{__package__}.coordinator")
    entities = await async_import_module(hass, f"{__package__}.entity")

    coordinator = controllers.ControllerCoordinator(hass, entry)
    await coordinator.async_start()
    entry.runtime_data = coordinator
    if not coordinator.push:
        entities.remove_replaced(hass, entry, coordinator.data)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
