"""The switch expresses intent even while a condition prevents publication."""

from homeassistant.components.switch import SwitchEntity

from . import DOMAIN
from .entity import ServiceEntity, setup_entities


async def async_setup_entry(hass, entry, async_add_entities):
    setup_entities(entry, async_add_entities, "switch", ServiceSwitch)


class ServiceSwitch(ServiceEntity, SwitchEntity):
    _attr_translation_key = "publication"

    @property
    def is_on(self):
        return self.record["enabled"]

    async def _change(self, action):
        # Forward the original context so HA enforces admin access here too.
        await self.hass.services.async_call(
            DOMAIN, action, {"id": self.key}, blocking=True, context=self._context
        )

    async def async_turn_on(self, **kwargs):
        await self._change("enable")

    async def async_turn_off(self, **kwargs):
        await self._change("disable")
