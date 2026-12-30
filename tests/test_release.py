"""Test the exact HACS archive and release policy without contacting GitHub."""

from contextlib import chdir
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import release


def ref_object(sha, kind="commit"):
    return json.dumps({"object": {"type": kind, "sha": sha}})


def build(number):
    return dict(tag_name=f"v1.2.4-edge.{number}", prerelease=True,
                draft=False, body=release.MARKER)


@patch.dict(os.environ, GITHUB_SERVER_URL="https://github.com", GITHUB_REPOSITORY="owner/repo")
class ReleaseTests(unittest.TestCase):
    def test_archive(self):
        # Package a copy so a test failure can never dirty the working tree.
        with TemporaryDirectory() as work, chdir(work):
            shutil.copytree(ROOT / "custom_components", "custom_components")
            shutil.copy(ROOT / "hacs.json", "hacs.json")
            source = Path("custom_components/mdns_publisher/manifest.json")
            original = source.read_bytes()
            self.assertEqual(json.loads(original)["version"], "0.0.0")
            self.assertEqual(release.package("1.2.4-edge.42"), "integration.zip")
            with ZipFile("integration.zip") as archive:
                manifest = json.loads(archive.read("manifest.json"))
                self.assertEqual(manifest["version"], "1.2.4-edge.42")
                self.assertEqual(manifest["domain"], source.parent.name)
                for name in ("__init__.py", "services.yaml", "translations/de.json",
                             "brand/icon.png", "brand/icon@2x.png",
                             "brand/dark_icon.png", "brand/dark_icon@2x.png"):
                    self.assertIn(name, archive.namelist())
                self.assertNotIn("__pycache__", " ".join(archive.namelist()))
            self.assertEqual(source.read_bytes(), original)

    @patch("release.gh")
    def test_build_once_and_verify_before_upload(self, gh):
        for ref, tag in (("refs/heads/main", "v0.0.1-edge.7"),
                         ("refs/tags/v1.2.3", "v1.2.3")):
            with self.subTest(ref=ref), TemporaryDirectory() as work, chdir(work):
                shutil.copytree(ROOT / "custom_components", "custom_components")
                shutil.copy(ROOT / "hacs.json", "hacs.json")
                bundle = Path("bundle.jsonl")
                bundle.touch()
                sha = "a" * 40
                stable = ref.startswith("refs/tags/")
                history = [ref_object(sha), "[]"] if stable else ["[]"]
                gh.reset_mock()
                gh.side_effect = history + [sha]
                self.assertEqual(release.prepare_archive(ref, sha, 7), tag)
                archive = Path("integration.zip")
                signed = archive.read_bytes()
                with ZipFile(archive) as output:
                    self.assertEqual(json.loads(output.read("manifest.json"))["version"], tag[1:])

                gh.side_effect = history + ["verified"] + ([ref_object(sha)] if stable else []) + [sha, ""]
                with patch.dict(os.environ, ATTESTATION_BUNDLE=str(bundle), PACKAGED_TAG=tag), \
                     patch("release.package", side_effect=AssertionError("repackaged")):
                    release.publish(ref, sha, 7)
                gh.assert_any_call("attestation", "verify", "integration.zip", "--bundle", str(bundle),
                                   "--repo", "owner/repo", "--signer-workflow",
                                   "owner/repo/.github/workflows/publish.yml",
                                   "--source-ref", ref, "--source-digest", sha)
                self.assertEqual(gh.call_args.args[:4], ("release", "create", tag, "integration.zip"))
                self.assertEqual(archive.read_bytes(), signed)

    @patch("release.gh")
    def test_rejected_provenance_never_publishes_or_prunes(self, gh):
        with TemporaryDirectory() as work:
            bundle = Path(work) / "bundle.jsonl"
            bundle.touch()
            gh.side_effect = [json.dumps([[build(1), build(2), build(3)]]),
                              subprocess.CalledProcessError(1, "gh attestation verify")]
            with patch.dict(os.environ, ATTESTATION_BUNDLE=str(bundle), PACKAGED_TAG="v0.0.1-edge.7"):
                with self.assertRaises(subprocess.CalledProcessError):
                    release.publish("refs/heads/main", "abc", 7)
            self.assertEqual(gh.call_args.args[:2], ("attestation", "verify"))
            self.assertFalse(any(c.args[0] == "release" for c in gh.call_args_list))

    @patch("release.gh")
    def test_missing_bundle_or_changed_version(self, gh):
        with patch.dict(os.environ, ATTESTATION_BUNDLE="", PACKAGED_TAG="v1.0.0"):
            with self.assertRaisesRegex(ValueError, "bundle"):
                release.verified_archive("v1.0.0", "refs/tags/v1.0.0", "abc")
            with self.assertRaisesRegex(ValueError, "version changed"):
                release.verified_archive("v1.0.1", "refs/tags/v1.0.1", "abc")
        gh.assert_not_called()

    @patch("release.package")
    @patch("release.gh", side_effect=["[]", "new"])
    def test_superseded_build_skips_packaging(self, gh, package):
        self.assertIsNone(release.prepare_archive("refs/heads/main", "old", 7))
        package.assert_not_called()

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
        self.assertEqual(release.obsolete_edge_builds(items), ["v1.2.4-edge.9"])

    def test_retention_across_stable_versions(self):
        older = build(8) | {"tag_name": "v1.1.9-edge.8"}
        items = [build(10), older, build(9)]
        self.assertEqual(release.obsolete_edge_builds(items), ["v1.1.9-edge.8"])
        self.assertEqual(release.obsolete_edge_builds([older, build(9)]), [])

    @patch("release.verified_archive", return_value="integration.zip")
    @patch("release.gh", side_effect=["[]", "new"])
    def test_superseded(self, gh, verify):
        release.publish("refs/heads/main", "old", 12)
        self.assertEqual(gh.call_count, 2)

    @patch("release.verified_archive", return_value="integration.zip")
    @patch("release.gh")
    def test_edge(self, gh, verify):
        stable = build(1) | {"tag_name": "v1.2.3", "prerelease": False}
        pages = json.dumps([[build(9), build(10), build(11)], [stable]])
        gh.side_effect = [pages, ref_object("previous"), "abc", "", ""]
        release.publish("refs/heads/main", "abc", 12)
        verify.assert_called_once_with("v1.2.4-edge.12", "refs/heads/main", "abc")
        self.assertIn("--prerelease", gh.call_args_list[-2].args)
        gh.assert_called_with("release", "delete", "v1.2.4-edge.9", "--yes", "--cleanup-tag")

    @patch("release.verified_archive", return_value="integration.zip")
    @patch("release.gh")
    def test_first_stable_uses_full_history_even_with_edge_releases(self, gh, verify):
        pages = json.dumps([[build(9)]])
        gh.side_effect = [ref_object("abc"), pages, ref_object("abc"), "abc", ""]
        release.publish("refs/tags/v1.2.4", "abc", 12)
        verify.assert_called_once_with("v1.2.4", "refs/tags/v1.2.4", "abc")
        gh.assert_called_with("release", "create", "v1.2.4", "integration.zip",
                              "--verify-tag", "--title", "v1.2.4", "--notes",
                              "**Full Changelog**: https://github.com/owner/repo/commits/v1.2.4")
        self.assertFalse(any(c.args[:2] == ("release", "delete") for c in gh.call_args_list))

    @patch("release.verified_archive", return_value="integration.zip")
    @patch("release.gh")
    def test_failed_edge_upload_preserves_builds(self, gh, verify):
        pages = json.dumps([[build(9), build(10), build(11)]])
        gh.side_effect = [pages, "abc", RuntimeError("upload failed")]
        with self.assertRaisesRegex(RuntimeError, "upload failed"):
            release.publish("refs/heads/main", "abc", 12)
        self.assertEqual(gh.call_args.args[:2], ("release", "create"))

    @patch("release.verified_archive", return_value="integration.zip")
    @patch("release.gh")
    def test_failed_upload_preserves_builds(self, gh, verify):
        gh.side_effect = [ref_object("abc"), json.dumps([[build(9)]]),
                          ref_object("abc"), "abc", RuntimeError("upload failed")]
        with self.assertRaisesRegex(RuntimeError, "upload failed"):
            release.publish("refs/tags/v1.2.4", "abc", 12)
        self.assertEqual(gh.call_count, 5)

    @patch("release.verified_archive", return_value="integration.zip")
    @patch("release.gh")
    def test_stable_from_earlier_main_commit(self, gh, verify):
        previous = build(1) | {"tag_name": "v1.2.3", "prerelease": False}
        # A stable release from an older commit must preserve every Edge
        # build and use the previous stable tag for its comparison.
        pages = json.dumps([[build(42), build(41), build(40)], [previous]])
        gh.side_effect = [ref_object("old"), pages, ref_object("old"), "new", "ahead", ""]
        release.publish("refs/tags/v1.2.4", "old", 12)
        self.assertEqual(gh.call_args_list[-2], call(
            "api", "repos/{owner}/{repo}/compare/old...new", "--jq", ".status"))
        gh.assert_called_with("release", "create", "v1.2.4", "integration.zip",
                              "--verify-tag", "--generate-notes", "--notes-start-tag", "v1.2.3")
        self.assertFalse(any(c.args[:2] == ("release", "delete") for c in gh.call_args_list))

    @patch("release.gh")
    def test_annotated_tag(self, gh):
        gh.side_effect = [ref_object("object", "tag"), ref_object("abc")]
        self.assertEqual(release.tag_commit("v1.2.3"), "abc")
        self.assertTrue(gh.call_args.args[1].endswith("/git/tags/object"))

    @patch("release.verified_archive", return_value="integration.zip")
    @patch("release.gh")
    def test_reject_unmerged_or_moved_revisions(self, gh, verify):
        # Diverged branches, commits ahead of main, moved tags and missing
        # refs must all fail before creating or deleting a release.
        for answers in (
            [ref_object("other")],
            [ref_object("abc"), "[]", ref_object("abc"), "new-main", "behind"],
            [ref_object("abc"), "[]", ref_object("abc"), "new-main", "diverged"],
            [ref_object("abc"), "[]", ref_object("abc"), "new-main", RuntimeError("API")],
            [ref_object("abc"), "[]", ref_object("moved")],
            [ref_object("abc"), "[]", RuntimeError("missing tag")],
        ):
            with self.subTest(answers=answers):
                gh.reset_mock()
                gh.side_effect = answers
                with self.assertRaises((ValueError, RuntimeError)):
                    release.publish("refs/tags/v1.2.4", "abc", 14)
                self.assertTrue(all(c.args[0] == "api" for c in gh.call_args_list))

    @patch("release.gh")
    def test_stable_versions_must_increase(self, gh):
        stable = build(1) | {"tag_name": "v1.2.4", "prerelease": False}
        for tag in ("v1.2.4", "v1.2.3"):
            gh.side_effect = [ref_object("abc"), json.dumps([[stable]])]
            with self.assertRaisesRegex(ValueError, "increase"):
                release.publish("refs/tags/" + tag, "abc", 14)


class ManualTagTests(unittest.TestCase):
    @patch("release.release_history", return_value=([], "v0.0.9"))
    def test_dispatch_snapshot_and_ancestry(self, history):
        # Exercise real Git objects without modifying the project checkout.
        with TemporaryDirectory() as work, chdir(work):
            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                     "-c", "commit.gpgsign=false", *args], text=True
                ).strip()

            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "initial")
            legacy = git("rev-parse", "HEAD")
            workflow = Path(".github/workflows/publish.yml")
            workflow.parent.mkdir(parents=True)
            shutil.copy(ROOT / workflow, workflow)
            git("add", str(workflow))
            git("commit", "-q", "-m", "enable attestations")
            old = git("rev-parse", "HEAD")
            git("commit", "-q", "--allow-empty", "-m", "dispatch")
            head = git("rev-parse", "HEAD")
            git("commit", "-q", "--allow-empty", "-m", "later")
            later = git("rev-parse", "HEAD")
            git("checkout", "-q", "-b", "feature", old)
            git("commit", "-q", "--allow-empty", "-m", "unmerged")
            feature = git("rev-parse", "HEAD")

            self.assertEqual(release.prepare_tag("minor", "", head), ("v0.1.0", head))
            self.assertEqual(release.prepare_tag("minor", old, head), ("v0.1.0", old))
            with self.assertRaisesRegex(ValueError, "predates"):
                release.prepare_tag("minor", legacy, head)
            for sha in (later, feature):
                with self.assertRaises(subprocess.CalledProcessError):
                    release.prepare_tag("minor", sha, head)
            with self.assertRaisesRegex(ValueError, "Expected a commit"):
                release.prepare_tag("minor", git("rev-parse", "HEAD^{tree}"), head)

    def test_increments(self):
        for increment, expected in (("major", "v2.0.0"), ("minor", "v1.10.0"),
                                    ("patch", "v1.9.4")):
            self.assertEqual(release.next_tag("v1.9.3", increment), expected)
        self.assertEqual(release.next_tag(None, "minor"), "v0.1.0")

    @patch("release.gh")
    def test_stable_baseline(self, gh):
        stable = build(1) | {"tag_name": "v1.10.0", "prerelease": False}
        gh.return_value = json.dumps([[build(2), stable, stable | {"tag_name": "v1.9.9"}],
                                      [stable | {"tag_name": "v2.0.0", "draft": True}]])
        self.assertEqual(release.release_history()[1], "v1.10.0")
        gh.return_value = json.dumps([[build(1)]])
        self.assertIsNone(release.release_history()[1])

    def test_reject_invalid_inputs(self):
        for increment in ("", "0.1.0", "edge", "minor\nsha=x"):
            with self.assertRaisesRegex(ValueError, "major, minor or patch"):
                release.next_tag(None, increment)
        for sha in ("main", "HEAD~1", "abc", "a" * 40 + "\ntag=x"):
            with self.assertRaisesRegex(ValueError, "full commit SHA"):
                release.prepare_tag("patch", sha, "a" * 40)
