"""Configure the local publisher."""

import voluptuous as vol
from homeassistant import config_entries

from . import DOMAIN


class PublisherFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        # All records share one action namespace and a single config entry.
        # A second entry would register handlers for the same action names.
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        # The form confirms setup. Individual service definitions are supplied
        # later through the publish action, so no endpoint is required here.
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=vol.Schema({}))
        return self.async_create_entry(title="mDNS Publisher", data={"records": {}})
