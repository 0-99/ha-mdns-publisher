"""Test the exact HACS archive and release policy without contacting GitHub."""

from contextlib import chdir
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import release


def build(number):
    return dict(tag_name=f"v1.2.4-edge.{number}", prerelease=True,
                draft=False, body=release.MARKER)


class ReleaseTests(unittest.TestCase):
    def test_archive(self):
        # Package a copy so a test failure can never dirty the working tree.
        with TemporaryDirectory() as work, chdir(work):
            shutil.copytree(ROOT / "custom_components", "custom_components")
            shutil.copy(ROOT / "hacs.json", "hacs.json")
            source = Path("custom_components/mdns_publisher_0_99/manifest.json")
            original = source.read_bytes()
            self.assertEqual(json.loads(original)["version"], "0.0.0")
            self.assertEqual(release.package("1.2.4-edge.42"), "integration.zip")
            with ZipFile("integration.zip") as archive:
                manifest = json.loads(archive.read("manifest.json"))
                self.assertEqual(manifest["version"], "1.2.4-edge.42")
                self.assertEqual(manifest["domain"], source.parent.name)
                for name in ("__init__.py", "services.yaml", "translations/de.json"):
                    self.assertIn(name, archive.namelist())
                self.assertNotIn("__pycache__", " ".join(archive.namelist()))
            self.assertEqual(source.read_bytes(), original)

    def test_versions(self):
        self.assertEqual(release.edge_tag(None, 1), "v0.0.1-edge.1")
        self.assertEqual(release.edge_tag("v1.2.9", 42), "v1.2.10-edge.42")
        for ref in ("refs/tags/v1.02.3", "refs/tags/v1.2.3-edge.1", "refs/heads/topic"):
            with self.assertRaises(ValueError):
                release.publish(ref, "abc", 42)

    def test_retention(self):
        # Protect drafts, unmarked releases and stable tags even if they
        # share a prefix or contain a copy of the marker.
        items = [build(9), build(11), build(10), build(8) | {"draft": True},
                 build(7) | {"body": None}, build(6) | {"prerelease": False},
                 build(4) | {"tag_name": "v1.2.4-beta.4"},
                 build(3) | {"tag_name": "v1.2.4-dev.3"},
                 build(5) | {"tag_name": "v1.2.3"}]
        self.assertEqual(release.obsolete(items, 2), ["v1.2.4-edge.9"])
        self.assertEqual(len(release.obsolete(items, 0)), 3)

    @patch("release.gh", return_value="new")
    def test_superseded(self, gh):
        release.publish("refs/heads/main", "old", 12)
        self.assertEqual(gh.call_count, 1)

    @patch("release.package", return_value="integration.zip")
    @patch("release.gh")
    def test_edge(self, gh, package):
        stable = build(1) | {"tag_name": "v1.2.3", "prerelease": False}
        pages = json.dumps([[build(9), build(10), build(11)], [stable]])
        gh.side_effect = ["abc", pages, "previous", "", ""]
        release.publish("refs/heads/main", "abc", 12)
        package.assert_called_once_with("1.2.4-edge.12")
        self.assertIn("--prerelease", gh.call_args_list[-2].args)
        gh.assert_called_with("release", "delete", "v1.2.4-edge.9", "--yes", "--cleanup-tag")

    @patch("release.package", return_value="integration.zip")
    @patch("release.gh")
    def test_stable(self, gh, package):
        pages = json.dumps([[build(9)]])
        gh.side_effect = ["abc", pages, "", ""]
        release.publish("refs/tags/v1.2.4", "abc", 12)
        package.assert_called_once_with("1.2.4")
        self.assertEqual(gh.call_args_list[-2], call("release", "create", "v1.2.4",
                         "integration.zip", "--verify-tag", "--generate-notes"))
        gh.assert_called_with("release", "delete", "v1.2.4-edge.9", "--yes", "--cleanup-tag")

    @patch("release.package", return_value="integration.zip")
    @patch("release.gh")
    def test_failed_upload_preserves_builds(self, gh, package):
        gh.side_effect = ["abc", json.dumps([[build(9)]]), RuntimeError("upload failed")]
        with self.assertRaisesRegex(RuntimeError, "upload failed"):
            release.publish("refs/tags/v1.2.4", "abc", 12)
        self.assertEqual(gh.call_count, 3)
