"""One publisher with individually editable DNS-SD services."""

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import selector
from homeassistant.util import slugify

from . import DOMAIN, ID, SCHEMAS
from .publisher import (
    FieldError,
    TxtTooLong,
    check_unique,
    definition,
    validate_identity,
)
from .resolver import DEFAULTS
from .runtime import validate_templates

# Suggestions only. Custom DNS-SD types use the same validation as presets.
SERVICE_PORTS = {
    "_http._tcp.local.": 80,
    "_https._tcp.local.": 443,
    "_smb._tcp.local.": 445,
    "_mqtt._tcp.local.": 1883,
    "_ssh._tcp.local.": 22,
    "_sftp-ssh._tcp.local.": 22,
    "_ipp._tcp.local.": 631,
}


def service_selector():
    options = []
    for service, port in SERVICE_PORTS.items():
        name = service.split(".")[0][1:].upper().removesuffix("-SSH")
        options.append({"value": service, "label": f"{name} · {service} · {port}"})
    return selector.SelectSelector({"options": options, "custom_value": True})


def choice(key, options):
    return selector.SelectSelector({"options": options, "translation_key": key})


def service_id(name, records):
    """Keep the numeric suffix inside the action schema's 64-character limit."""
    base = slugify(name)
    candidate = base[:64]
    number = 1
    while candidate in records:
        number += 1
        suffix = f"_{number}"
        candidate = base[: 64 - len(suffix)] + suffix
    return candidate


def txt_selector():
    # Core builds a new selector from each nested configuration on submission.
    # Use plain dictionaries here so validation works on the minimum HA version.
    return selector.ObjectSelector(
        {
            "multiple": True,
            "translation_key": "txt",
            "label_field": "key",
            "fields": {
                "key": {"selector": {"text": {}}, "required": True},
                "kind": {
                    "selector": {
                        "select": {
                            "options": ["static", "template"],
                            "translation_key": "kind",
                        }
                    },
                    "required": True,
                },
                "value": {"selector": {"text": {"multiline": True}}},
                "mode": {
                    "selector": {
                        "select": {
                            "options": ["none", "truncate", "ellipsis"],
                            "translation_key": "mode",
                        }
                    }
                },
            },
        }
    )


def txt_rows(record):
    """Expose the stored action maps together, retaining original key spelling."""
    rules = record.get("truncation", {})
    return [
        {
            "key": key,
            "kind": kind,
            "value": value,
            "mode": rules.get(key.lower(), "none"),
        }
        for source, kind in (("properties", "static"), ("templates", "template"))
        for key, value in record.get(source, {}).items()
    ]


def unpack_txt(details):
    """Detect duplicates before collapsing the rows into dictionaries."""
    path = details.pop("web_path", "")
    rows = details.pop("txt", [])
    if isinstance(rows, dict):
        rows = [rows]
    seen = set()
    if path:
        details["properties"] = {"path": path}
    for row in rows:
        key = row["key"]
        folded = key.lower()
        if path and folded == "path":
            return {"web_path": "duplicate_path"}
        if folded in seen:
            return {"txt": "duplicate_key"}
        seen.add(folded)
        target = "templates" if row["kind"] == "template" else "properties"
        details.setdefault(target, {})[key] = row.get("value", "")
        if row.get("mode", "none") != "none":
            details.setdefault("truncation", {})[folded] = row["mode"]
    return {}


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
            records = self.records()
            if self.previous:
                values["id"] = self.previous.unique_id
            elif not values.get("id"):
                values["id"] = service_id(values["name"], records)
            try:
                vol.Schema(ID)({"id": values["id"]})
                validate_identity(values)
                if not self.previous and values["id"] in records:
                    errors["id"] = "duplicate"
                else:
                    check_unique(values, records)
                    self.basics = values
                    return await self.async_step_details()
            except vol.Invalid:
                errors["id"] = "invalid_id"
            except FieldError as err:
                errors[err.field] = "invalid_" + err.field
            except ValueError:
                errors["name"] = "duplicate_name"
        values = {**old, **(user_input or {})}
        fields = {}
        fields.update(
            {
                vol.Required("name", default=values.get("name", vol.UNDEFINED)): str,
                vol.Required(
                    "type", default=values.get("type", "_http._tcp.local.")
                ): service_selector(),
                vol.Required("target", default=values.get("target", "local")): choice(
                    "target", ["local", "ip", "entity", "dns"]
                ),
                vol.Required(
                    "condition", default=values.get("condition", "always")
                ): choice("condition", ["always", "state", "template"]),
                vol.Required("enabled", default=values.get("enabled", True)): bool,
            }
        )
        if not self.previous:
            fields[
                vol.Optional(
                    "id", description={"suggested_value": values.get("id", "")}
                )
            ] = str
        return self.async_show_form(
            step_id="basics",
            data_schema=vol.Schema(fields),
            errors=errors,
            last_step=False,
            description_placeholders={
                "service_id": f"**ID** · `{self.previous.unique_id}`"
                if self.previous
                else ""
            },
        )

    async def async_step_confirm_dns(self, user_input=None):
        # Show the exact name again and let users add the root dot here.
        if user_input is None:
            return self.async_show_form(
                step_id="confirm_dns",
                data_schema=vol.Schema(
                    {
                        vol.Required(
                            "hostname", default=self.pending_details["hostname"]
                        ): str
                    }
                ),
            )
        return await self._details(
            {**self.pending_details, **user_input}, confirmed=True
        )

    async def async_step_details(self, user_input=None):
        return await self._details(user_input)

    async def _details(self, user_input, *, confirmed=False):
        old = self.previous.data if self.previous else {}
        errors = {}
        if user_input is not None:
            try:
                details = dict(user_input)
                if errors := unpack_txt(details):
                    return self._details_form(user_input, errors)
                data = SCHEMAS["publish"]({**self.basics, **details})
                record = definition(data, old, replace=True)
                # Check the two template sources independently for field errors.
                if record["condition"] == "template":
                    try:
                        validate_templates(self.hass, {**record, "templates": {}})
                    except TemplateError:
                        return self._details_form(
                            user_input,
                            {"condition_template": "invalid_condition_template"},
                        )
                validate_templates(self.hass, {**record, "condition": "always"})
                if (
                    record["target"] == "dns"
                    and not confirmed
                    and not record["hostname"].endswith(".")
                ):
                    self.pending_details = dict(user_input)
                    return await self.async_step_confirm_dns()
                records = self.records()
                try:
                    check_unique(record, records)
                except ValueError:
                    return self.async_abort(reason="changed")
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
            except TxtTooLong as err:
                errors[
                    "web_path"
                    if err.key == "path" and user_input.get("web_path")
                    else "txt"
                ] = "too_long"
            except FieldError as err:
                errors[err.field] = "invalid_" + err.field
            except vol.Invalid as err:
                key = err.path[0] if err.path else "txt"
                if key in ("port", "duration"):
                    errors[key] = "invalid_" + key
                elif key in ("address_entity", "condition_entity"):
                    errors[key] = "invalid_entity"
                else:
                    errors["txt"] = "invalid_txt"
            except TemplateError:
                errors["txt"] = "invalid_template"
            except ValueError:
                errors["txt"] = "invalid_txt"
        return self._details_form(user_input, errors)

    def _details_form(self, user_input, errors):
        old = self.previous.data if self.previous else {}
        values = dict(old if user_input is None else user_input)
        web = self.basics["type"] in ("_http._tcp.local.", "_https._tcp.local.")
        # Only the form splits out path. Storage and action schemas stay generic.
        # Keep path in the list if it needs its own shortening controls.
        if (
            web
            and user_input is None
            and old.get("properties", {}).get("path")
            and "path" not in old.get("truncation", {})
        ):
            values["properties"] = dict(old["properties"])
            values["web_path"] = values["properties"].pop("path")
        if user_input is None:
            values["txt"] = txt_rows(values)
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

        # The second form knows the selected type. A submitted or saved
        # port always takes precedence, even after changing the service type.
        field(
            "port",
            vol.Coerce(int),
            SERVICE_PORTS.get(self.basics["type"], vol.UNDEFINED),
        )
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
        if web:
            field("web_path", str, optional=True)
        field("txt", txt_selector(), optional=True)
        field("duration", vol.Coerce(int), 0)
        field("on_expiry", choice("on_expiry", ["disable", "delete"]), "disable")
        return self.async_show_form(
            step_id="details",
            description_placeholders={"example": "{{ states('sensor.example') }}"},
            last_step=True,
            data_schema=vol.Schema(fields),
            errors=errors,
        )
