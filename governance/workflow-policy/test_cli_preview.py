"""Run the embedded RC workflow steps on local Git fixtures, without GitHub."""
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/reusable-hmg-public-quality.yml"
TAG = "v1.8.2-rc.3"
BRANCH = "release/hmg-public/" + TAG
RECORD = "release-provenance/" + TAG + ".json"
KEY = "ed25519-spki-sha256-10a79fee35f78fbe9542c7a9b639e564dd6c99c7068c7fb3b230084dca670fe2"
POLICY = ".github/scripts/cli_rc_contract.py"
DCO = "Signed-off-by: Fixture <fixture@example.invalid>"
REPO = "HMG-AI/HMG-public"


def step(name):
    section = WORKFLOW.read_text().split("      - name: " + name + "\n", 1)[1]
    return textwrap.dedent(section.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0])


# The production Ed25519 verifier has its own tests in HMG-public. This stand-in
# checks that the trusted base gets the canonical record, actual Git tree and
# eight HMG fields in isolation. Never issue a release signature in this suite.
BASE_POLICY = """
import json, os, sys
from pathlib import Path

assert sys.flags.isolated and sys.dont_write_bytecode and 'GH_TOKEN' not in os.environ
PACKAGES = {'x86_64-unknown-linux-gnu', 'x86_64-pc-windows-msvc', 'aarch64-apple-darwin'}
parse = json.loads

def canonical(value):
    return (json.dumps(value, separators=(',', ':'), sort_keys=True) + '\\n').encode()

def verify_promotion(proof, tree, trailers):
    assert Path('.github/provenance-keys', proof['key_id'] + '.pem').read_text() == 'pinned'
    assert len(trailers) == 8 and 'HMG-Candidate-Tree: ' + tree in trailers
    assert 'HMG-Provenance-Signature-Ed25519: fixture' in trailers
"""


class Preview(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "candidate"
        self.repo.mkdir()
        self.output = self.root / "output"
        self.env = dict(PATH="/usr/bin:/bin", HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                        RUNNER_TEMP=str(self.root), GITHUB_OUTPUT=str(self.output), GH_TOKEN="fixture",
                        EVENT_NAME="pull_request", HEAD_REF=BRANCH, PR_BASE_REF="main",
                        PR_BASE_REPOSITORY=REPO, PR_HEAD_REPOSITORY=REPO)
        self.git("init", "-q", "-b", "main")
        self.add(POLICY, BASE_POLICY)
        self.add(f".github/provenance-keys/{KEY}.pem", "pinned")
        self.git("commit", "-qm", "base")
        self.env["BASE_SHA"] = self.git("rev-parse", "HEAD")
        self.proof = {"key_id": KEY, "tag": TAG, "prerelease": True, "make_latest": False,
                      "source_sha": "b351b136be4cf7f11f2d0c6a95f70e663f83e2d9",
                      "assets": {str(i): "fixture" for i in range(12)}, "install_mode": "fresh-only",
                      "verification_profile": "cli-fresh-v1"}

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env, text=True).strip()

    def add(self, path, content):
        dest = self.repo / path
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_text(content)
        self.git("add", path)

    def stage(self, dco=DCO, signature="fixture", extra="", suffix=""):
        raw = json.dumps(self.proof, sort_keys=True, separators=(",", ":")) + "\n" + suffix
        self.add(RECORD, raw)
        tree = self.git("write-tree")
        trailers = [f"HMG-Candidate-Tree: sha1:{tree}", f"HMG-Provenance-Signature-Ed25519: {signature}",
                    f"HMG-Source-Tag: {TAG}", "HMG-Source-SHA: fixture", "HMG-Source-Repository: HMG-AI/HMG",
                    "HMG-Workflow-Run: fixture", "HMG-Provenance-Key-ID: " + KEY,
                    "HMG-Asset-Set-SHA256: fixture", dco, extra]
        self.git("commit", "-qm", "release\n\n" + "\n".join(trailers))
        self.env["HEAD_SHA"] = self.git("rev-parse", "HEAD")

    def run_step(self, name, success, **env):
        result = subprocess.run(["bash", "-c", step(name)], cwd=self.root,
                                env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr + result.stdout)

    def classify(self, success=True, **env):
        self.output.write_text("")
        self.run_step("Classify governed promotion commits in the event range", success, **env)
        return self.output.read_text()

    def verify(self, success):
        self.run_step("Verify the signed fresh CLI preview using the trusted public base", success)

    def test_base_only_and_no_workflow_token(self):
        self.stage()
        self.assertIn("is_cli_rc=true", self.classify())
        (self.repo / POLICY).write_text("raise RuntimeError('candidate code ran')")
        self.verify(True)

    def test_tag_must_be_proven_absent(self):
        gh = self.root / "gh"
        gh.write_text('#!/bin/sh\nprintf "%s" "$RESPONSE"\nexit "$STATUS"\n')
        gh.chmod(0o700)
        for status, body in [(0, "[]"), (0, "[{}]"), (1, "[]"), (0, "{}"), (0, "")]:
            self.run_step("Require an unused CLI preview tag", status == 0 and body == "[]",
                          PATH=str(self.root) + ":/usr/bin:/bin", RESPONSE=body, STATUS=str(status))

    def test_wrong_origin_and_ref(self):
        self.stage()
        for changed in [dict(PR_BASE_REF="staging"), dict(PR_HEAD_REPOSITORY="fork/HMG-public"),
                        dict(PR_BASE_REPOSITORY="other/repo"), dict(EVENT_NAME="merge_group"),
                        dict(HEAD_REF="release/hmg-public/v1.8.2"), dict(HEAD_REF="docs")]:
            self.classify(False, **changed)

    def test_reserved_record_outside_release(self):
        self.add(RECORD, "unsigned")
        self.git("commit", "-qm", "other")
        self.env["HEAD_SHA"] = self.git("rev-parse", "HEAD")
        self.classify(False, HEAD_REF="ordinary")

    def test_ordinary_and_stable_routes_unchanged(self):
        self.add("docs.md", "document")
        self.git("commit", "-qm", "ordinary")
        self.env["HEAD_SHA"] = self.git("rev-parse", "HEAD")
        self.assertIn("is_promotion=false", self.classify(HEAD_REF="ordinary"))
        stable = self.classify(HEAD_REF="release/hmg-public/v1.7.9")
        self.assertIn("is_cli_rc=false", stable)
        self.assertIn("is_promotion=true", stable)

    def test_extra_commit(self):
        self.git("commit", "--allow-empty", "-qm", "before")
        self.stage()
        self.verify(False)

    def test_governance_change(self):
        self.add(POLICY, "def verify_promotion(*args): pass")
        self.stage()
        self.verify(False)

    def test_missing_signoff(self):
        self.stage(dco="")
        self.verify(False)

    def test_mismatched_signoff(self):
        self.stage(dco="Signed-off-by: Other <other@example.invalid>")
        self.verify(False)

    def test_extra_trailer(self):
        self.stage(extra="Acked-by: Fixture <fixture@example.invalid>")
        self.verify(False)

    def test_signature_failure_propagates(self):
        self.stage(signature="rejected")
        self.verify(False)

    def test_old_profile(self):
        self.proof["verification_profile"] = "cli-reuse-v1"
        self.stage()
        self.verify(False)

    def test_upgrade_mode(self):
        self.proof["install_mode"] = "update"
        self.stage()
        self.verify(False)

    def test_noncanonical_record(self):
        self.stage(suffix=" ")
        self.verify(False)

    def test_latest_transition(self):
        self.proof["make_latest"] = True
        self.stage()
        self.verify(False)


if __name__ == "__main__":
    unittest.main()
