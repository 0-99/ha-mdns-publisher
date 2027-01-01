"""User-defined DNS-SD advertisements for Home Assistant."""

import voluptuous as vol
from homeassistant.components import network, zeroconf
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from .publisher import definition
from .runtime import Runtime, subentry

DOMAIN = "mdns_publisher"
PLATFORMS = [Platform.SWITCH, Platform.SENSOR]
ID = {vol.Required("id"): vol.All(str, vol.Match(r"^[a-z0-9_-]{1,64}$"))}
# Keep TXT values as strings so identifiers such as "001" survive a round trip.
FIELDS = {
    "name": str,
    "type": str,
    "port": cv.port,
    "properties": {str: str},
    "templates": {str: str},
    "truncation": {str: vol.In(["none", "truncate", "ellipsis"])},
    "target": vol.In(["local", "ip", "entity", "dns"]),
    "address": vol.Any(str, [str]),
    "address_entity": cv.entity_id,
    "attribute": str,
    "hostname": str,
    "auto_refresh": cv.boolean,
    "condition": vol.In(["always", "state", "template"]),
    "condition_entity": cv.entity_id,
    "condition_state": str,
    "condition_template": str,
    "enabled": cv.boolean,
    "duration": vol.All(vol.Coerce(int), vol.Range(min=0, max=2147483647)),
    "on_expiry": vol.In(["disable", "delete"]),
}
SCHEMAS = {
    "publish": vol.Schema(
        {
            **ID,
            vol.Optional("persistent"): cv.boolean,
            **{
                (vol.Required if k in ("name", "type", "port") else vol.Optional)(k): v
                for k, v in FIELDS.items()
            },
        }
    ),
    "update": vol.Schema({**ID, **{vol.Optional(k): v for k, v in FIELDS.items()}}),
    **{action: vol.Schema(ID) for action in ("remove", "enable", "disable", "refresh")},
    "list": vol.Schema({}),
}


async def async_migrate_entry(hass, entry):
    if entry.version != 1:
        return entry.version == 2
    # Retain the original .local host. Skip already migrated records if
    # Home Assistant stopped between creating subentries and updating version.
    existing = {item.unique_id for item in entry.subentries.values()}
    for key, data in entry.data.get("records", {}).items():
        if key not in existing:
            hass.config_entries.async_add_subentry(
                entry, subentry(definition({**data, "id": key}))
            )
    hass.config_entries.async_update_entry(entry, data={}, version=2, minor_version=1)
    return True


async def async_setup_entry(hass, entry):
    addresses = await network.async_get_announce_addresses(hass)
    if not addresses:
        raise ConfigEntryNotReady("No local addresses available")
    # Only borrow the responder. Closing its sockets would break other integrations.
    runtime = entry.runtime_data = Runtime(
        hass, entry, await zeroconf.async_get_async_instance(hass), addresses
    )
    publisher = runtime.publisher
    try:
        await publisher.restore(runtime.definitions())
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await publisher.close()
        raise

    async def handle(call):
        if call.service == "list":
            return {
                "records": [
                    {
                        **r,
                        "status": publisher.status[k][0],
                        "error": publisher.status[k][1],
                    }
                    for k, r in publisher.records.items()
                ]
            }
        try:
            await publisher.change(call.service, call.data)
        except Exception as err:
            raise HomeAssistantError(f"mDNS {call.service} failed: {err}") from err

    async def stop(_event):
        await publisher.close()

    entry.async_on_unload(entry.add_update_listener(runtime.entry_updated))
    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))
    for action, schema in SCHEMAS.items():
        # Switches delegate to these same handlers with their original user context.
        async_register_admin_service(
            hass,
            DOMAIN,
            action,
            handle,
            schema=schema,
            supports_response=SupportsResponse.ONLY
            if action == "list"
            else SupportsResponse.NONE,
        )
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    for action in SCHEMAS:
        hass.services.async_remove(DOMAIN, action)
    await entry.runtime_data.publisher.close()
    return True
