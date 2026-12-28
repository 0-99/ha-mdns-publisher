"""User-defined DNS-SD advertisements for Home Assistant."""

import voluptuous as vol

from homeassistant.components import network, zeroconf
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.service import async_register_admin_service

from .publisher import Publisher

DOMAIN = "mdns_publisher"
ID = {vol.Required("id"): vol.All(str, vol.Match(r"^[a-z0-9_-]{1,64}$"))}
SCHEMAS = {
    "publish": vol.Schema({
        **ID,
        vol.Required("name"): str,
        vol.Required("type"): str,
        vol.Required("port"): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        vol.Optional("properties", default=dict): {str: str},
    }),
    "update": vol.Schema({**ID, vol.Required("properties"): {str: str}}),
    "remove": vol.Schema(ID),
}


async def async_setup_entry(hass, entry):
    addresses = await network.async_get_announce_addresses(hass)
    if not addresses:
        raise ConfigEntryNotReady("No local addresses available")

    def save(records):
        hass.config_entries.async_update_entry(entry, data={"records": records})

    publisher = Publisher(await zeroconf.async_get_async_instance(hass), addresses, save)
    await publisher.restore(entry.data.get("records", {}))
    entry.runtime_data = publisher

    async def handle(call):
        try:
            await publisher.change(call.service, call.data)
        except Exception as err:
            raise HomeAssistantError(f"mDNS {call.service} failed: {err}") from err

    async def stop(_event):
        await publisher.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))
    for action, schema in SCHEMAS.items():
        async_register_admin_service(hass, DOMAIN, action, handle, schema=schema)
    return True


async def async_unload_entry(hass, entry):
    for action in SCHEMAS:
        hass.services.async_remove(DOMAIN, action)
    await entry.runtime_data.close()
    return True
