"""Publish DNS-SD records owned by this integration only."""

import asyncio
import logging
import re
import time
from ipaddress import ip_address
from uuid import uuid4

from zeroconf.asyncio import AsyncServiceInfo

_LOG = logging.getLogger(__name__)


class FieldError(ValueError):
    """Attach the failing field without changing action error messages."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def validate_identity(record):
    # Use a single unescaped instance label. The DNS limit counts UTF-8
    # bytes, so a valid character count can still exceed the wire limit.
    name = record["name"]
    if not name.strip() or "." in name or len(name.encode()) > 63:
        raise FieldError("name", "Use one nonempty instance label of at most 63 bytes")
    if not re.fullmatch(r"_[a-z0-9-]{1,15}\._(?:tcp|udp)\.local\.", record["type"]):
        raise FieldError(
            "type", "Expected _service._tcp.local. or _service._udp.local."
        )


class TxtTooLong(ValueError):
    """Report wire lengths without disclosing the value."""

    def __init__(self, service, key, length, reason):
        self.key = key
        self.length = length
        super().__init__(
            f"Service {service!r} rejected TXT key {key!r}: {length} bytes including key and '=' (maximum 255 bytes). {reason}"
        )


def validate(record):
    """Return the wire representation without modifying the saved source."""
    validate_identity(record)
    if not 1 <= record["port"] <= 65535:
        raise FieldError("port", "Invalid port")
    properties = {}
    truncated = {}
    keys = set()
    for key, value in record["properties"].items():
        # RFC 6763 §6.4: printable US-ASCII except "=". Spaces are significant.
        # Validate before lowercasing so comparison only folds ASCII A-Z.
        if not re.fullmatch(r"[\x20-\x3c\x3e-\x7e]+", key) or key.lower() in keys:
            raise ValueError("Use unique printable ASCII TXT keys without '='")
        keys.add(key.lower())
        # RFC 6763 §6.5 permits arbitrary bytes. This integration carries
        # text as UTF-8 without normalizing or changing its capitalization.
        # Include the "=" in the payload. Each TXT string has a separate
        # one-byte length prefix, counted only toward the total below.
        raw = value.encode("utf-8")
        prefix = len(key) + 1
        length = prefix + len(raw)
        if length > 255:
            mode = record.get("truncation", {}).get(key.lower(), "none")
            if mode == "none":
                raise TxtTooLong(record["id"], key, length, "Truncation is disabled.")
            suffix = "…" if mode == "ellipsis" else ""
            budget = 255 - prefix - len(suffix.encode())
            if budget < 0:
                raise TxtTooLong(
                    record["id"], key, length, "The key and suffix cannot fit."
                )
            # Input is valid UTF-8. Only the final character can be incomplete.
            value = raw[:budget].decode("utf-8", errors="ignore") + suffix
            truncated[key] = {
                "original_bytes": length,
                "published_bytes": prefix + len(value.encode()),
                "mode": mode,
            }
        properties[key] = value
    return properties, truncated


def address(value):
    """Only announce usable unicast endpoints, never scoped or wildcard IPs."""
    if not isinstance(value, str) or "%" in value:
        raise ValueError("Invalid address")
    ip = ip_address(value)
    check = getattr(ip, "ipv4_mapped", None) or ip
    if (
        check.is_multicast
        or check.is_unspecified
        or check.is_loopback
        or str(check) == "255.255.255.255"
    ):
        raise ValueError("Expected a unicast address")
    return str(ip)


def address_list(value):
    """Validate all endpoints before advertising any of them."""
    if isinstance(value, str):
        # Entity states are strings. Attributes can also hold native lists.
        value = value.split(",")
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("Expected at least one address")
    # Canonicalize first so different spellings of one IPv6 address collapse.
    return list(
        dict.fromkeys(
            address(item.strip() if isinstance(item, str) else item) for item in value
        )
    )


def definition(data, previous=None, *, replace=False):
    """Build a serializable definition. A form replaces fields, an action patches them."""
    old = previous or {}
    record = {
        "properties": {},
        "templates": {},
        "enabled": True,
        "persistent": True,
        "target": "local",
        "auto_refresh": True,
        "condition": "always",
        "duration": 0,
        "on_expiry": "disable",
        **({} if replace else old),
        **data,
    }
    record["host"] = old.get("host") or data.get("host") or f"mdns-{uuid4().hex}.local."
    if not replace:
        for field in ("properties", "templates"):
            record[field] = {**old.get(field, {}), **data.get(field, {})}
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", record["id"]):
        raise ValueError("Invalid ID")
    # Rendered sizes are checked again immediately before publication.
    if record["properties"].keys() & record["templates"].keys():
        raise ValueError("Duplicate TXT key")
    combined = {**record["properties"], **dict.fromkeys(record["templates"], "")}
    # A supplied policy replaces the entire map. An empty map revokes all permissions.
    rules = {}
    known = {key.lower() for key in combined}
    for key, mode in record.get("truncation", {}).items():
        folded = key.lower()
        if (
            not key.isascii()
            or folded not in known
            or folded in rules
            or mode not in ("none", "truncate", "ellipsis")
        ):
            raise ValueError(
                "Use unique existing TXT keys and supported truncation modes"
            )
        rules[folded] = mode
    if "truncation" in record:
        record["truncation"] = rules
    try:
        validate({**record, "properties": combined})
    except TxtTooLong as err:
        _LOG.error("%s", err)
        raise
    target = record["target"]
    for field in ("address", "hostname", "address_entity", "attribute"):
        if target != {"address": "ip", "hostname": "dns"}.get(field, "entity"):
            record.pop(field, None)
    if target == "ip":
        try:
            ips = address_list(record.get("address"))
        except ValueError as err:
            raise FieldError("address", str(err)) from err
        # Retain the single-address storage and action response format.
        record["address"] = ips[0] if len(ips) == 1 else ips
    elif target == "dns":
        name = record.get("hostname", "").lower().removesuffix(".")
        if (
            len(name) > 253
            or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in name.split(".")
            )
            or name.split(".")[-1].isdigit()
        ):
            raise FieldError("hostname", "Invalid DNS name")
        # The root dot determines resolver behavior and is part of the cache key.
        record["hostname"] = record["hostname"].lower()
    elif target == "entity":
        if not record.get("address_entity"):
            raise ValueError("Missing address entity")
    elif target != "local":
        raise ValueError("Invalid target")

    condition = record["condition"]
    for field in ("condition_entity", "condition_state", "condition_template"):
        if condition != ("template" if field == "condition_template" else "state"):
            record.pop(field, None)
    if condition == "state" and not (
        record.get("condition_entity") and record.get("condition_state")
    ):
        raise FieldError("condition_state", "Missing condition")
    if condition == "template" and not record.get("condition_template", "").strip():
        raise FieldError("condition_template", "Missing template")
    if condition not in ("always", "state", "template"):
        raise ValueError("Invalid condition")

    # Unrelated edits and repeated enable calls must not extend a lease.
    record.pop("expires_at", None)
    if record["enabled"] and record["duration"]:
        if (
            old.get("enabled")
            and old.get("duration") == record["duration"]
            and old.get("expires_at")
        ):
            record["expires_at"] = old["expires_at"]
        else:
            record["expires_at"] = time.time() + record["duration"]
    return record


def check_unique(record, records):
    for key, other in records.items():
        if key != record["id"] and (record["name"].casefold(), record["type"]) == (
            other["name"].casefold(),
            other["type"],
        ):
            raise ValueError("Instance name already exists for this type")


class Publisher:
    """Serialize actions, event-driven changes and shutdown on the shared responder."""

    def __init__(self, zc, addresses, save, runtime=None):
        self.zc = zc
        self.addresses = addresses
        self.save = save
        self.runtime = runtime
        self.records = {}
        self.active = {}
        self.status = {}
        self.txt = {}
        self.rejected_keys = {}
        self.lock = asyncio.Lock()
        self.closed = False

    def info(self, record, addresses):
        properties, truncated = validate(record)
        info = AsyncServiceInfo(
            record["type"],
            name=record["name"] + "." + record["type"],
            port=record["port"],
            properties=properties,
            server=record["host"],
            parsed_addresses=addresses,
        )

        return info, truncated

    def report_txt(self, key, info, truncated):
        # Warn once per excursion above the aggregate budget, independently
        # of per-key opt-ins. Never log the rendered values or truncations.
        size = len(info.text)
        if size > 1200 and self.txt.get(key, {}).get("txt_bytes", 0) <= 1200:
            _LOG.warning(
                "Service %r publishes %d bytes of TXT data (warning threshold 1200 bytes). Large responses may impair discovery.",
                key,
                size,
            )
        self.txt[key] = {"txt_bytes": size, "truncated_keys": truncated}

    async def restore(self, records):
        for key, data in records.items():
            record = definition(data, data)
            self.records[key] = record
            self.status[key] = ("waiting", None)
        for key in list(self.records):
            await self.change("evaluate", {"id": key})

    async def withdraw(self, key):
        if key in self.active:
            await self.zc.async_unregister_service(self.active[key])
            del self.active[key]

    async def apply(self, record, force):
        key = record["id"]
        info = None
        status = ("disabled", None)
        if record["enabled"]:
            try:
                if self.runtime:
                    resolved = await self.runtime.evaluate(record, force)
                else:
                    resolved = (
                        address_list(record["address"])
                        if record["target"] == "ip"
                        else self.addresses,
                        record["properties"],
                    )
                if resolved is None:
                    status = ("waiting", None)
                else:
                    addresses, properties = resolved
                    info, truncated = self.info(
                        {**record, "properties": properties}, addresses
                    )
                    status = ("published", None)
            except (ValueError, TypeError) as err:
                # Never leave stale endpoints advertised after a failed render.
                status = ("error", str(err))
                # A changing byte count is still the same failure for this key.
                if isinstance(err, TxtTooLong):
                    if self.rejected_keys.get(key) != err.key:
                        _LOG.error("%s", err)
                    self.rejected_keys[key] = err.key
        if info is None:
            await self.withdraw(key)
            self.txt.pop(key, None)
            return status

        old = self.active.get(key)
        if old and old.name == info.name and old.type == info.type:
            # Event callbacks can fire even if the derived TXT data is unchanged.
            if (old.port, old.properties, set(old.parsed_addresses())) == (
                info.port,
                info.properties,
                set(info.parsed_addresses()),
            ):
                self.report_txt(key, info, truncated)
                return status
            await self.zc.async_update_service(info)
        else:
            # Register a replacement name first so a conflict preserves the old service.
            await self.zc.async_register_service(info, allow_name_change=False)
            try:
                await self.withdraw(key)
            except Exception:
                await self.zc.async_unregister_service(info)
                raise
        self.active[key] = info
        self.report_txt(key, info, truncated)
        return status

    async def change(self, action, data):
        async with self.lock:
            if self.closed:
                raise ValueError("Publisher is unloading")
            key = data["id"]
            old = self.records.get(key)
            if action == "publish" and old:
                raise ValueError("ID already exists")
            if not old and action not in ("publish", "sync"):
                if action == "evaluate":
                    return
                raise ValueError("Unknown ID")
            if action == "sync":
                # A UI edit is authoritative, including its original deadline.
                record = definition(data, data)
            elif action in ("update", "publish", "enable", "disable"):
                if action in ("enable", "disable"):
                    data = {"enabled": action == "enable"}
                record = definition(data, old)
            elif action in ("refresh", "evaluate", "remove"):
                record = old
            else:
                raise ValueError("Unknown action")
            check_unique(record, self.records)
            if self.runtime and action in ("publish", "update"):
                self.runtime.validate(record)
            if record.get("expires_at", float("inf")) <= time.time():
                if record["on_expiry"] == "delete":
                    action = "remove"
                else:
                    record = definition({"enabled": False}, record)
            if action == "remove":
                await self.withdraw(key)
                self.records.pop(key, None)
                self.status.pop(key, None)
                self.rejected_keys.pop(key, None)
                self.txt.pop(key, None)
            else:
                try:
                    status = await self.apply(record, action == "refresh")
                except Exception as err:
                    if action not in ("evaluate", "sync", "refresh"):
                        raise
                    _LOG.exception("Could not reconcile mDNS service %s", key)
                    # An authoritative edit or event has invalidated the old
                    # endpoint. Do not keep advertising it after an update failure.
                    await self.withdraw(key)
                    self.txt.pop(key, None)
                    status = ("error", type(err).__name__)
                if (
                    status[0] == "published"
                    and self.rejected_keys.pop(key, None) is not None
                ):
                    if not self.txt[key]["truncated_keys"]:
                        _LOG.info("Service %r is publishing valid TXT data again", key)
                elif status[0] in ("disabled", "waiting"):
                    self.rejected_keys.pop(key, None)
                self.records[key] = record
                self.status[key] = status
            if old != self.records.get(key) and (
                record["persistent"] or (old and old["persistent"])
            ):
                self.save({k: r for k, r in self.records.items() if r["persistent"]})
            if self.runtime:
                self.runtime.changed(key, old)

    async def close(self):
        async with self.lock:
            if self.closed:
                return
            self.closed = True
            if self.runtime:
                await self.runtime.close()
            for key in list(self.active):
                try:
                    await self.withdraw(key)
                except Exception:  # noqa: BLE001 - isolate failures between services
                    _LOG.exception("Could not unregister %s", key)
