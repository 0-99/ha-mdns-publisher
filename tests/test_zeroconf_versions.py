"""Check upstream selection without depending on live GitHub responses."""

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.request import HTTPRedirectHandler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import install_zeroconf


class ZeroconfVersions(unittest.TestCase):
    @patch.dict(os.environ, GITHUB_TOKEN="test-token")
    @patch("install_zeroconf.time.sleep")
    @patch("install_zeroconf.urlopen")
    def test_api_token_scope(self, urlopen, sleep):
        response = urlopen.return_value
        response.__enter__.return_value.read.side_effect = [
            b'{"tag_name":"2026.12.4"}', b'{"requirements":["zeroconf==0.154.0"]}',
        ]
        busy = install_zeroconf.HTTPError("raw", 503, "busy", {}, None)
        urlopen.side_effect = [response, busy, response]
        self.assertEqual(install_zeroconf.resolve("stable"), ("2026.12.4", "zeroconf==0.154.0"))
        latest, raw, fallback = [call.args[0] for call in urlopen.call_args_list]
        self.assertFalse(raw.has_header("Authorization"))
        for request in (latest, fallback):
            self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
            redirect = HTTPRedirectHandler().redirect_request(
                request, None, 302, "Found", {}, "https://example.org/redirect"
            )
            self.assertFalse(redirect.has_header("Authorization"))

    @patch.dict(os.environ, clear=True)
    @patch("install_zeroconf.urlopen")
    def test_local_api_request_without_token(self, urlopen):
        urlopen.return_value.__enter__.return_value.read.return_value = b"{}"
        install_zeroconf.fetch("https://api.github.com/repos/home-assistant/core/releases/latest")
        self.assertFalse(urlopen.call_args.args[0].has_header("Authorization"))

    @patch.dict(os.environ, GITHUB_TOKEN="test-token")
    @patch("install_zeroconf.resolve", return_value=("dev", "zeroconf==0.154.0"))
    @patch("install_zeroconf.subprocess.run")
    def test_pip_has_no_github_token(self, run, resolve):
        install_zeroconf.install("dev")
        self.assertNotIn("GITHUB_TOKEN", run.call_args.kwargs["env"])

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
