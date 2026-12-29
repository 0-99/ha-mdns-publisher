"""Check upstream selection without depending on live GitHub responses."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import install_zeroconf


class ZeroconfVersions(unittest.TestCase):
    @patch("install_zeroconf.fetch")
    def test_channels(self, fetch):
        minimum = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]
        manifest = {"requirements": ["other==1.0", "zeroconf==0.150.1"]}
        for channel, ref in [("minimum", minimum), ("stable", "2026.5.1"), ("dev", "dev")]:
            with self.subTest(channel=channel):
                fetch.side_effect = [{"tag_name": ref}, manifest] if channel == "stable" else [manifest]
                self.assertEqual(install_zeroconf.resolve(channel), (ref, "zeroconf==0.150.1"))
                path = "homeassistant/components/zeroconf/manifest.json"
                fetch.assert_called_with(
                    f"https://raw.githubusercontent.com/home-assistant/core/{ref}/{path}",
                    f"https://api.github.com/repos/home-assistant/core/contents/{path}?ref={ref}",
                )

    @patch("install_zeroconf.time.sleep")
    @patch("install_zeroconf.urlopen")
    def test_busy_raw_server(self, urlopen, sleep):
        response = urlopen.return_value
        response.__enter__.return_value.read.return_value = b'{"ok": true}'
        busy = install_zeroconf.HTTPError("raw", 503, "busy", {}, None)
        urlopen.side_effect = [busy, response]
        result = install_zeroconf.fetch("https://raw.example", "https://api.example")
        self.assertEqual(result, {"ok": True})
        self.assertEqual(urlopen.call_args.args[0].full_url, "https://api.example")
        sleep.assert_called_once()

    @patch("install_zeroconf.fetch")
    def test_reject_missing_ambiguous_or_unpinned_versions(self, fetch):
        for requirements in ([], ["zeroconf>=0.1.0"], ["zeroconf==0.1.0", "zeroconf==0.2.0"]):
            fetch.return_value = {"requirements": requirements}
            with self.assertRaises(ValueError):
                install_zeroconf.resolve("dev")
