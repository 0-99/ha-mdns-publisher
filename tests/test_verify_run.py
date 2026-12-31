"""A stable tag can reuse only a matching successful manual validation."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import verify_run


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.ref = {"object": {"type": "tag", "sha": "annotation"}}
        self.tag = {"object": {"type": "commit", "sha": "abc"}, "tag": "v1.2.3",
                    "verification": {"verified": True},
                    "message": "Release v1.2.3\n\nTriggered-by: @test-owner\nValidation-run: 42"}
        self.run = {"event": "workflow_dispatch", "path": ".github/workflows/stable.yml",
                    "actor": {"id": 123, "login": "test-owner"}, "run_attempt": 1, "head_branch": "main",
                    "head_repository": {"full_name": "owner/repo"}}
        self.gate = {"name": "checks / Validate abc", "conclusion": "success"}
        self.create = {"name": "Tag v1.2.3 at abc", "status": "in_progress"}

    def check(self, **changes):
        data = dict(ref=self.ref, tag=self.tag, run=self.run, gate=self.gate, create=self.create)
        for key, fields in changes.items():
            data[key] = data[key] | fields
        responses = {"git/ref/tags/v1.2.3": data["ref"], "git/tags/annotation": data["tag"],
                     "actions/runs/42": data["run"],
                     "actions/runs/42/jobs": {"jobs": [data["gate"], data["create"]]}}
        with patch("verify_run.api", side_effect=responses.__getitem__):
            return verify_run.verified("v1.2.3", "abc", "owner/repo", "123")

    def test_completed_gate_before_tag_push(self):
        self.assertTrue(self.check())
        self.assertTrue(self.check(create={"status": "completed"}))
        signed = self.tag["message"] + "\n-----BEGIN SSH SIGNATURE-----\n...\n-----END SSH SIGNATURE-----\n"
        self.assertTrue(self.check(tag={"message": signed}))

    def test_require_verified_signature_and_matching_caller(self):
        self.assertFalse(self.check(tag={"verification": {"verified": False}}))
        self.assertFalse(self.check(tag={"verification": {}}))
        self.assertFalse(self.check(tag={"message": self.tag["message"].replace("@test-owner", "@other")}))
        self.assertFalse(self.check(tag={"message": "Release v1.2.3\n\nValidation-run: 42"}))

    def test_direct_or_moved_tags_require_tests(self):
        self.assertFalse(self.check(ref={"object": {"type": "commit"}}))
        self.assertFalse(self.check(tag={"message": "Release v1.2.3"}))
        self.assertFalse(self.check(tag={"object": {"type": "commit", "sha": "other"}}))
        self.assertFalse(self.check(tag={"message": self.tag["message"].replace("42", "../jobs")}))

    def test_wrong_workflow_or_caller_requires_tests(self):
        for delta in ({"actor": {"id": 456}}, {"run_attempt": 2}, {"head_branch": "feature"},
                      {"event": "push"}, {"path": "other.yml"},
                      {"head_repository": {"full_name": "fork/repo"}}):
            with self.subTest(delta=delta):
                self.assertFalse(self.check(run=delta))

    def test_mismatched_or_failed_jobs_require_tests(self):
        for result in ("skipped", "failure", "cancelled", None):
            self.assertFalse(self.check(gate={"conclusion": result}))
        self.assertFalse(self.check(gate={"name": "checks / Validate other"}))
        self.assertFalse(self.check(create={"name": "Tag v1.2.4 at abc"}))
        self.assertFalse(self.check(create={"status": "queued"}))
