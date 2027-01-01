"""Integration tests with Home Assistant Core installed, without live LAN traffic."""

import tempfile
import unittest
from importlib.util import find_spec
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock, patch

if find_spec("homeassistant"):
    from homeassistant import config_entries, loader
    from homeassistant.core import Context, HomeAssistant
    from homeassistant.exceptions import Unauthorized
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.storage import Store

    from custom_components import mdns_publisher as integration
    from custom_components.mdns_publisher.config_flow import ServiceFlow
    from custom_components.mdns_publisher.switch import ServiceSwitch


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant Core")
class TestRuntime(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        hass = self.hass = HomeAssistant(directory.name)
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        # Start each in-memory registry empty without scheduling disk I/O.
        self.enterContext(patch.object(Store, "async_load", return_value=None))
        await hass.config_entries.async_initialize()
        # Keep real registry mutations, but never schedule writes after test teardown.
        self.enterContext(patch.object(hass.config_entries, "_async_schedule_save"))
        await dr.async_load(hass)
        await er.async_load(hass)
        self.data = {
            "id": "demo",
            "name": "Demo",
            "type": "_http._tcp.local.",
            "port": 8080,
            "host": "original.local.",
            "properties": {"path": "/"},
        }
        entry = self.entry = config_entries.ConfigEntry(
            version=1,
            minor_version=1,
            domain=integration.DOMAIN,
            title="Publisher",
            data={"records": {"demo": self.data}},
            options={},
            source="user",
            unique_id=integration.DOMAIN,
            discovery_keys=MappingProxyType({}),
            subentries_data=(),
        )
        hass.config_entries._entries[entry.entry_id] = entry
        await integration.async_migrate_entry(hass, entry)
        with (
            patch.object(
                integration.network,
                "async_get_announce_addresses",
                return_value=["192.0.2.1"],
            ),
            patch.object(
                integration.zeroconf,
                "async_get_async_instance",
                return_value=AsyncMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await integration.async_setup_entry(hass, entry)
        self.runtime = entry.runtime_data
        self.pub = self.runtime.publisher
        self.addAsyncCleanup(self.pub.close)

    async def call(self, action, **data):
        return await self.hass.services.async_call(
            integration.DOMAIN,
            action,
            data,
            blocking=True,
            return_response=action == "list",
        )

    async def test_migration_and_actions(self):
        self.assertEqual(self.entry.version, 2)
        self.assertEqual(self.pub.active["demo"].server, "original.local.")
        self.assertEqual((await self.call("list"))["records"][0]["status"], "published")
        await self.call("disable", id="demo")
        self.assertFalse(self.runtime.find("demo").data["enabled"])
        await self.call("enable", id="demo")
        await self.call("remove", id="demo")
        self.assertFalse(self.entry.subentries)
        self.assertFalse(self.pub.active)

    async def test_switch_permissions(self):
        switch = ServiceSwitch(self.runtime, "demo")
        switch.hass = self.hass
        self.hass.auth = MagicMock()
        self.hass.auth.async_get_user = AsyncMock(
            return_value=MagicMock(is_admin=False)
        )
        switch.async_set_context(Context(user_id="nonadmin"))
        with self.assertRaises(Unauthorized):
            await switch.async_turn_off()
        self.assertIn("demo", self.pub.active)

    async def test_events(self):
        states = self.hass.states
        await self.call(
            "update",
            id="demo",
            target="entity",
            address_entity="sensor.nas",
            attribute="ip",
            condition="state",
            condition_entity="binary_sensor.online",
            condition_state="on",
            templates={"rev": "{{ states('sensor.rev') }}"},
        )
        self.assertEqual(self.pub.status["demo"][0], "waiting")
        states.async_set("binary_sensor.online", "on")
        states.async_set("sensor.nas", "ok", {"ip": "192.0.2.2"})
        states.async_set("sensor.rev", "001")
        await self.hass.async_block_till_done()
        self.assertEqual(self.pub.active["demo"].parsed_addresses(), ["192.0.2.2"])
        self.assertEqual(self.pub.active["demo"].properties[b"rev"], b"001")
        states.async_set("sensor.rev", "002")
        await self.hass.async_block_till_done()
        self.assertEqual(self.pub.active["demo"].properties[b"rev"], b"002")
        self.assertNotIn("rev", self.runtime.find("demo").data["properties"])
        states.async_set("sensor.nas", "unavailable")
        await self.hass.async_block_till_done()
        self.assertEqual(self.pub.status["demo"][0], "error")
        self.assertFalse(self.pub.active)

    async def test_form(self):
        flow = ServiceFlow()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, "service")
        flow.context = {"source": "user"}
        result = await flow.async_step_user()
        basics = result["data_schema"](
            {
                "id": "office",
                "name": "Office",
                "target": "ip",
                "condition": "template",
            }
        )
        result = await flow.async_step_basics(basics)
        details = result["data_schema"](
            {
                "address": ["192.0.2.1", "2001:db8::1", "fd00::1"],
                "condition_template": "{{ true }}",
            }
        )
        result = await flow.async_step_details(details)
        self.assertEqual(
            result["data"]["address"], ["192.0.2.1", "2001:db8::1", "fd00::1"]
        )

    async def test_address_entity_changes(self):
        set_state = self.hass.states.async_set
        ips = ["192.0.2.1", "2001:db8::1", "fd00::1"]
        set_state("sensor.nas", ", ".join(ips))
        await self.call(
            "update", id="demo", target="entity", address_entity="sensor.nas"
        )
        self.assertCountEqual(self.pub.active["demo"].parsed_addresses(), ips)
        await self.call("update", id="demo", attribute="ips")
        for value in ([], [ips[0], "invalid"], None):
            set_state("sensor.nas", "ok", {"ips": value})
            await self.hass.async_block_till_done()
            self.assertNotIn("demo", self.pub.active)
            self.assertEqual(self.pub.status["demo"][0], "error")
        set_state("sensor.nas", "ok", {"ips": ips[1:]})
        await self.hass.async_block_till_done()
        self.assertCountEqual(self.pub.active["demo"].parsed_addresses(), ips[1:])

    async def test_edit_single_address(self):
        await self.call("update", id="demo", target="ip", address="192.0.2.1")
        item = self.runtime.find("demo")
        flow = ServiceFlow()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, "service")
        flow.context = {"source": "reconfigure", "subentry_id": item.subentry_id}
        result = await flow.async_step_reconfigure()
        result = await flow.async_step_basics(result["data_schema"]({}))
        self.assertEqual(result["data_schema"]({})["address"], ["192.0.2.1"])
        await self.call("update", id="demo", address=["192.0.2.1", "fd00::1"])
        self.assertEqual(
            self.runtime.find("demo").data["address"], ["192.0.2.1", "fd00::1"]
        )

    async def test_ui_reconfigure_and_delete(self):
        item = self.runtime.find("demo")
        flow = ServiceFlow()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, "service")
        flow.context = {"source": "reconfigure", "subentry_id": item.subentry_id}
        result = await flow.async_step_reconfigure()
        basics = result["data_schema"]({"type": "_https._tcp.local."})
        result = await flow.async_step_basics(basics)
        self.assertEqual(result["data_schema"]({})["port"], 8080)
        result = await flow.async_step_details(result["data_schema"]({"port": 8123}))
        self.assertEqual(result["reason"], "reconfigure_successful")
        await self.hass.async_block_till_done()
        self.assertEqual(self.pub.active["demo"].port, 8123)
        self.hass.config_entries.async_remove_subentry(self.entry, item.subentry_id)
        await self.hass.async_block_till_done()
        self.assertFalse(self.pub.active)

    async def test_template_condition(self):
        await self.call(
            "update",
            id="demo",
            condition="template",
            condition_template="{{ is_state('input_boolean.test', 'on') }}",
        )
        self.assertFalse(self.pub.active)
        self.hass.states.async_set("input_boolean.test", "on")
        await self.hass.async_block_till_done()
        self.assertIn("demo", self.pub.active)

    async def test_dns_confirmation_and_web_path(self):
        for name, confirmed in (
            ("app.example.", None),
            ("app.example", "app.example."),
            ("printer", "printer"),
        ):
            with self.subTest(name=name):
                flow = ServiceFlow()
                flow.hass = self.hass
                flow.handler = (self.entry.entry_id, "service")
                flow.context = {"source": "user"}
                result = await flow.async_step_user()
                result = await flow.async_step_basics(
                    result["data_schema"](
                        {
                            "id": "app",
                            "name": "App",
                            "type": "_https._tcp.local.",
                            "target": "dns",
                        }
                    )
                )
                details = result["data_schema"](
                    {
                        "hostname": name,
                        "web_path": "/docs/",
                        "txt": [{"key": "version", "kind": "static", "value": "1"}],
                    }
                )
                result = await flow.async_step_details(details)
                if confirmed:
                    self.assertEqual(result["step_id"], "confirm_dns")
                    self.assertEqual(result["data_schema"]({})["hostname"], name)
                    result = await flow.async_step_confirm_dns({"hostname": confirmed})
                self.assertEqual(result["data"]["hostname"], confirmed or name)
                self.assertEqual(
                    result["data"]["properties"], {"path": "/docs/", "version": "1"}
                )

    async def test_generated_id_and_field_errors(self):
        flow = ServiceFlow()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, "service")
        flow.context = {"source": "user"}
        result = await flow.async_step_user()
        self.assertFalse(result["last_step"])
        schema = result["data_schema"]
        for invalid, field, reason in [
            ({"id": "bad id!"}, "id", "invalid_id"),
            ({"id": "demo"}, "id", "duplicate"),
            ({"name": "Demo"}, "name", "duplicate_name"),
            ({"name": "bad.name"}, "name", "invalid_name"),
            ({"type": "bad"}, "type", "invalid_type"),
        ]:
            bad = await flow.async_step_basics(schema({"name": "Example", **invalid}))
            self.assertEqual(bad["errors"], {field: reason})
        result = await flow.async_step_basics(schema({"name": "Demo!", "target": "ip"}))
        self.assertEqual(flow.basics["id"], "demo_2")
        self.assertTrue(result["last_step"])
        schema = result["data_schema"]
        for invalid, field in [
            ({"port": 65536}, "port"),
            ({"address": ["2001:db8::gg"]}, "address"),
            ({"duration": -1}, "duration"),
        ]:
            bad = await flow.async_step_details(
                schema({"address": ["192.0.2.1"], **invalid})
            )
            self.assertEqual(bad["errors"], {field: "invalid_" + field})
        result = await flow.async_step_basics(
            (await flow.async_step_user())["data_schema"](
                {"name": "Büro Drucker", "id": ""}
            )
        )
        self.assertEqual(flow.basics["id"], "buro_drucker")

    async def test_txt_editor_round_trip(self):
        await self.call(
            "update",
            id="demo",
            properties={"Title": "001", "empty": ""},
            templates={"rev": "{{ 42 }}"},
            truncation={"TITLE": "truncate", "rev": "ellipsis", "path": "ellipsis"},
        )
        item = self.runtime.find("demo")
        flow = ServiceFlow()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, "service")
        flow.context = {"source": "reconfigure", "subentry_id": item.subentry_id}
        result = await flow.async_step_reconfigure()
        self.assertNotIn("id", result["data_schema"].schema)
        self.assertIn("demo", result["description_placeholders"]["service_id"])
        result = await flow.async_step_basics(
            result["data_schema"]({"name": "Renamed"})
        )
        schema = result["data_schema"]
        rows = next(
            k.description["suggested_value"] for k in schema.schema if k == "txt"
        )
        self.assertEqual(len(rows), 4)
        await flow.async_step_details(schema({"txt": rows}))
        saved = self.runtime.find("demo").data
        self.assertEqual(saved["name"], "Renamed")
        for key in ("properties", "templates", "truncation", "id", "host"):
            self.assertEqual(saved[key], item.data[key])

    async def test_path_collisions_and_templates(self):
        flow = ServiceFlow()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, "service")
        flow.context = {"source": "user"}
        result = await flow.async_step_user()
        result = await flow.async_step_basics(
            result["data_schema"]({"id": "app", "name": "App"})
        )
        for kind in ("static", "template"):
            result = await flow.async_step_details(
                result["data_schema"](
                    {
                        "web_path": "/docs/",
                        "txt": [{"key": "PATH", "kind": kind, "value": "/"}],
                    }
                )
            )
            self.assertIn("duplicate_path", result["errors"].values())
        result = await flow.async_step_details(
            result["data_schema"](
                {
                    "txt": [
                        {"key": "path", "kind": "template", "value": "{{ '/docs/' }}"}
                    ]
                }
            )
        )
        self.assertIn("path", result["data"]["templates"])

    async def test_service_choices(self):
        from pathlib import Path

        import voluptuous as vol
        import yaml

        from custom_components.mdns_publisher.config_flow import service_selector

        suggestions = service_selector().config
        services = yaml.safe_load(
            Path(integration.__file__).with_name("services.yaml").read_text()
        )
        for action in ("publish", "update"):
            select = services[action]["fields"]["type"]["selector"]["select"]
            self.assertTrue(select["custom_value"])
            self.assertEqual(select["options"], suggestions["options"])
        expected = {
            "http": 80,
            "https": 443,
            "smb": 445,
            "mqtt": 1883,
            "ssh": 22,
            "sftp-ssh": 22,
            "ipp": 631,
        }
        types = {f"_{kind}._tcp.local.": port for kind, port in expected.items()}
        self.assertEqual(set(types), {s["value"] for s in suggestions["options"]})
        for service, port in {
            **types,
            "_demo._tcp.local.": None,
            "_demo._udp.local.": None,
        }.items():
            with self.subTest(service=service):
                flow = ServiceFlow()
                flow.hass = self.hass
                flow.handler = (self.entry.entry_id, "service")
                flow.context = {"source": "user"}
                result = await flow.async_step_user()
                basics = result["data_schema"](
                    {"id": "test", "name": "Test", "type": service}
                )
                form = await flow.async_step_basics(basics)
                schema = form["data_schema"]
                if port is None:
                    with self.assertRaises(vol.Invalid):
                        schema({})
                else:
                    self.assertEqual(schema({})["port"], port)
                self.assertEqual(
                    "web_path" in schema.schema,
                    service in ("_http._tcp.local.", "_https._tcp.local."),
                )
                bad = await flow.async_step_details(
                    schema(
                        {
                            "port": 9001,
                            "txt": [
                                {"key": "x", "kind": "static", "value": "1"},
                                {"key": "X", "kind": "template", "value": "2"},
                            ],
                        }
                    )
                )
                self.assertEqual(bad["errors"], {"txt": "duplicate_key"})
                self.assertEqual(bad["data_schema"]({})["port"], 9001)
                result = await flow.async_step_details(schema({"port": 9001}))
                self.assertEqual(result["data"]["port"], 9001)
                self.assertEqual(result["data"]["type"], service)

    async def test_oversize_template_withdraws_and_recovers(self):
        self.hass.states.async_set("sensor.value", "ä" * 126 + "A")
        await self.call(
            "update", id="demo", templates={"k": "{{ states('sensor.value') }}"}
        )
        self.assertIn("demo", self.pub.active)
        self.hass.states.async_set("sensor.value", "ä" * 127)
        await self.hass.async_block_till_done()
        self.assertEqual(self.pub.status["demo"][0], "error")
        self.assertNotIn("demo", self.pub.active)
        self.hass.states.async_set("sensor.value", "Ä")
        await self.hass.async_block_till_done()
        self.assertEqual(self.pub.active["demo"].properties[b"k"], "Ä".encode())

    async def test_template_truncation(self):
        self.hass.states.async_set("sensor.value", "ä" * 127)
        with self.assertNoLogs("custom_components.mdns_publisher.publisher"):
            await self.call(
                "update",
                id="demo",
                templates={"k": "{{ states('sensor.value') }}"},
                truncation={"K": "ellipsis"},
            )
            self.assertEqual(
                self.pub.active["demo"].properties[b"k"].decode(), "ä" * 125 + "…"
            )
            self.hass.states.async_set("sensor.value", "Ok")
            await self.hass.async_block_till_done()
            self.assertEqual(self.pub.active["demo"].properties[b"k"], b"Ok")
            self.assertFalse(self.pub.txt["demo"]["truncated_keys"])
