"""One publisher with individually editable DNS-SD services."""

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import selector

from . import DOMAIN, SCHEMAS
from .publisher import check_unique, definition
from .resolver import DEFAULTS
from .runtime import validate_templates


class PublisherFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=vol.Schema({}))
        return self.async_create_entry(title="mDNS Publisher", data={})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return DNSOptions()

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {"service": ServiceFlow}


class DNSOptions(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        key, default=self.config_entry.options.get(key, value)
                    ): vol.All(vol.Coerce(int), vol.Range(min=1))
                    for key, value in DEFAULTS.items()
                }
            ),
        )


class ServiceFlow(config_entries.ConfigSubentryFlow):
    """Select modes first so only relevant fields appear on the second form."""

    async def async_step_user(self, user_input=None):
        self.previous = None
        return await self.async_step_basics(user_input)

    async def async_step_reconfigure(self, user_input=None):
        self.previous = self._get_reconfigure_subentry()
        return await self.async_step_basics(user_input)

    def records(self):
        entry = self._get_entry()
        records = {s.unique_id: s.data for s in entry.subentries.values()}
        if runtime := getattr(entry, "runtime_data", None):
            records.update(runtime.publisher.records)
        return records

    async def async_step_basics(self, user_input=None):
        old = self.previous.data if self.previous else {}
        errors = {}
        if user_input is not None:
            values = dict(user_input)
            if self.previous:
                values["id"] = self.previous.unique_id
            try:
                values = SCHEMAS["publish"](values)
                records = self.records()
                if not self.previous and values["id"] in records:
                    errors["id"] = "duplicate"
                else:
                    check_unique(values, records)
                    definition({**values, "condition": "always", "target": "local"})
                    self.basics = values
                    return await self.async_step_details()
            except (ValueError, vol.Invalid):
                errors["base"] = "invalid"
        values = {**old, **(user_input or {})}
        fields = {}
        if not self.previous:
            fields[vol.Required("id", default=values.get("id", vol.UNDEFINED))] = str
        fields.update(
            {
                vol.Required("name", default=values.get("name", vol.UNDEFINED)): str,
                vol.Required(
                    "type", default=values.get("type", "_http._tcp.local.")
                ): str,
                vol.Required(
                    "port", default=values.get("port", vol.UNDEFINED)
                ): vol.Coerce(int),
                vol.Required("target", default=values.get("target", "local")): vol.In(
                    ["local", "ip", "entity", "dns"]
                ),
                vol.Required(
                    "condition", default=values.get("condition", "always")
                ): vol.In(["always", "state", "template"]),
                vol.Required("enabled", default=values.get("enabled", True)): bool,
            }
        )
        return self.async_show_form(
            step_id="basics", data_schema=vol.Schema(fields), errors=errors
        )

    async def async_step_details(self, user_input=None):
        old = self.previous.data if self.previous else {}
        errors = {}
        if user_input is not None:
            try:
                data = SCHEMAS["publish"]({**self.basics, **user_input})
                record = definition(data, old, replace=True)
                validate_templates(self.hass, record)
                records = self.records()
                check_unique(record, records)
                if self.previous:
                    if self._get_reconfigure_subentry().data != old:
                        return self.async_abort(reason="changed")
                    return self.async_update_and_abort(
                        self._get_entry(),
                        self.previous,
                        title=record["name"],
                        data=record,
                    )
                if record["id"] in records:
                    return self.async_abort(reason="changed")
                return self.async_create_entry(
                    title=record["name"], unique_id=record["id"], data=record
                )
            except (ValueError, vol.Invalid, TemplateError):
                errors["base"] = "invalid"
        values = {**old, **(user_input or {})}
        fields = {}

        def field(key, validator, default=vol.UNDEFINED, optional=False):
            if optional:
                marker = vol.Optional(
                    key,
                    description={"suggested_value": values[key]}
                    if values.get(key)
                    else {},
                )
            else:
                marker = vol.Required(key, default=values.get(key, default))
            fields[marker] = validator

        match self.basics["target"]:
            case "dns":
                field("hostname", str)
                field("auto_refresh", bool, True)
            case "ip":
                # The multi-value selector always expects a list, including
                # when editing a service saved with a single address.
                if isinstance(values.get("address"), str):
                    values["address"] = [values["address"]]
                field("address", selector.TextSelector({"multiple": True}))
            case "entity":
                field("address_entity", selector.EntitySelector())
                field("attribute", str, optional=True)
        match self.basics["condition"]:
            case "state":
                field("condition_entity", selector.EntitySelector())
                field("condition_state", str)
            case "template":
                field("condition_template", selector.TemplateSelector())
        for key in ("properties", "templates"):
            field(key, selector.ObjectSelector(), optional=True)
        field("duration", vol.Coerce(int), 0)
        field("on_expiry", vol.In(["disable", "delete"]), "disable")
        return self.async_show_form(
            step_id="details", data_schema=vol.Schema(fields), errors=errors
        )
