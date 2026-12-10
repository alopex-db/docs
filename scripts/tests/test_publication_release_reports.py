import json
import subprocess
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import test_import_release_reports as fixtures

receiver = fixtures.REPORTS
contract = receiver.publication


class PublicationReportsTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.ReportTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.root
        self.ref = "refs/remotes/alopex/report/verify-release-failure-v0.8.16-123-2"

    def publish(self, original=True, extra=False, mutate=None, version="0.8.16"):
        record = {"schema": contract.SCHEMA, "repository": "alopex-db/alopex", "version": version,
                  "run_id": "123", "publication_attempt": 2, "publisher_commit": self.case.base,
                  "outcome": "failure", "stage": "docs_ingestion", "source_artifact": "release-verification-123-1",
                  "verification": None}
        blobs = {}
        if original:
            originals = {"json": json.dumps(self.case.payload).encode(), "md": self.case.md.encode()}
            record["verification"] = {"producing_attempt": 1, "outcome": self.case.payload["outcome"],
                                      "sha256": {ext: contract.digest(data) for ext, data in originals.items()}}
            blobs.update({contract.original_stem(record) + "." + ext: data for ext, data in originals.items()})
        prefix = contract.stem(record)
        blobs[prefix + ".json"] = json.dumps(record).encode()
        blobs[prefix + ".md"] = contract.render(record)
        if mutate:
            mutate(record, blobs)
        for name, data in blobs.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if extra:
            (self.root / "README.md").write_text("unrelated")
        fixtures.git(self.root, "add", ".")
        fixtures.git(self.root, "commit", "-qm", "publication failure")
        fixtures.git(self.root, "update-ref", self.ref, "HEAD")
        fixtures.git(self.root, "reset", "--hard", self.case.base)
        return record, blobs

    def test_receiver_handles_exact_workflow_dispatch_and_keeps_scheduled_recovery(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/publish-release-verification.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("repository_dispatch:", workflow)
        self.assertIn("Alopex report ingest ${{ inputs.run_id", workflow)
        self.assertIn("${{ inputs.dispatch_id || github.run_id }}", workflow)
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("+refs/heads/report/verify-release-*", workflow)
        self.assertIn("EVENT_RUN_ID", workflow)
        self.assertIn("EVENT_RUN_ATTEMPT", workflow)
        self.assertIn("EVENT_RECORD_KIND", workflow)
        self.assertIn("EVENT_DISPATCH_ID", workflow)
        self.assertIn('[[ "${EVENT_DISPATCH_ID}" =~ ^[0-9a-f]{32}$ ]]', workflow)
        self.assertIn("event-bound imports must use workflow_dispatch on docs main", workflow)
        self.assertIn("--verification-run-id", workflow)
        self.assertIn("report_branch=\"report/verify-release-v", workflow)
        self.assertIn('"${manifest_count}" == 2 || "${manifest_count}" == 4', workflow)
        self.assertIn("REQUESTED_VERSION", workflow)
        self.assertIn("ref: ${{ github.ref }}", workflow)
        self.assertIn('"fix/431-report-failure-ingest"', workflow)
        self.assertIn('"HEAD:refs/heads/${TARGET_BRANCH}"', workflow)
        self.assertIn('"refs/heads/${TARGET_BRANCH}:refs/remotes/origin/${TARGET_BRANCH}"', workflow)
        self.assertIn('"origin/${TARGET_BRANCH}:${report}"', workflow)
        self.assertIn("failure-only branch inputs cannot target docs main", workflow)

    def test_import_keeps_successful_original_and_failure_separate_on_retry(self):
        record, blobs = self.publish()
        for _ in range(2):
            paths = receiver.import_ref(self.root, self.ref)
            self.assertEqual(len(paths), 4)
            self.assertEqual({str(p.relative_to(self.root)): p.read_bytes() for p in paths}, blobs)
        self.assertEqual(json.loads((self.root / (contract.original_stem(record) + ".json")).read_text())["outcome"], "success")
        self.assertFalse((self.root / "reports/release-verification/v0.8.16.json").exists())

    def test_unavailable_original_preserves_only_publication_evidence(self):
        record, blobs = self.publish(original=False)
        paths = receiver.import_ref(self.root, self.ref)
        self.assertEqual(len(paths), 2)
        self.assertIsNone(record["verification"])

    def test_unknown_version_without_original_is_retained(self):
        self.ref = "refs/remotes/alopex/report/verify-release-failure-vunknown-123-2"
        record, blobs = self.publish(original=False, version="unknown")
        paths = receiver.import_ref(self.root, self.ref)
        self.assertEqual({str(p.relative_to(self.root)): p.read_bytes() for p in paths}, blobs)
        self.assertIsNone(record["verification"])

    def test_version_dispatch_selects_publication_failure_branch(self):
        record, blobs = self.publish(original=False, version="0.8.16")
        manifest = self.root / "manifest.txt"
        with patch.object(sys, "argv", ["import-release-reports.py", "--repo",
                                        str(self.root), "--version", "0.8.16",
                                        "--manifest", str(manifest)]):
            receiver.main()
        self.assertEqual(len(manifest.read_text().splitlines()), len(blobs))
        self.assertEqual(
            {str(path.relative_to(self.root)): path.read_bytes() for path in
             (self.root / contract.stem(record)).parent.glob("*-publication-failure.*")},
            {path: data for path, data in blobs.items() if "publication-failure" in path},
        )

    def test_branch_e2e_imports_only_the_exact_failure_run_and_attempt(self):
        record, blobs = self.publish(original=True)
        wrong = "refs/remotes/alopex/report/verify-release-failure-v0.8.16-123-9"
        fixtures.git(self.root, "update-ref", wrong, self.ref)
        manifest = self.root / "branch-manifest.txt"
        with patch.object(sys, "argv", [
            "import-release-reports.py", "--repo", str(self.root),
            "--version", "0.8.16", "--failure-run-id", "123",
            "--failure-attempt", "2", "--manifest", str(manifest),
        ]):
            receiver.main()
        self.assertEqual(len(manifest.read_text().splitlines()), 4)
        self.assertEqual(
            {str(path.relative_to(self.root)): path.read_bytes() for path in
             (self.root / contract.stem(record)).parent.glob("run-123-1.*")},
            {path: data for path, data in blobs.items() if "-publication-failure." not in path},
        )
        self.assertFalse((self.root / "reports/release-verification/v0.8.16.json").exists())

    def test_original_collision_keeps_existing_bytes_and_ingests_failure_snapshot(self):
        record, blobs = self.publish()
        path = self.root / (contract.original_stem(record) + ".json")
        path.parent.mkdir(parents=True)
        path.write_text("older immutable bytes")
        receiver.import_ref(self.root, self.ref)
        self.assertEqual(path.read_text(), "older immutable bytes")
        snapshot = contract.original_snapshot_stem(record)
        self.assertEqual(
            (self.root / (snapshot + ".json")).read_bytes(),
            blobs[contract.original_stem(record) + ".json"],
        )
        self.assertTrue((self.root / (contract.stem(record) + ".json")).exists())

    def test_different_existing_original_is_preserved_with_exact_incoming_snapshot(self):
        record, blobs = self.publish()
        original = contract.original_stem(record)
        # Existing docs main bytes represent the same run but a distinct retained
        # rendering. They remain immutable while the event's exact pair is kept.
        (self.root / original).parent.mkdir(parents=True)
        (self.root / (original + ".json")).write_bytes(b"existing historical JSON")
        (self.root / (original + ".md")).write_bytes(b"existing historical Markdown")
        snapshot = contract.original_snapshot_stem(record)
        for _ in range(2):
            paths = receiver.import_ref(self.root, self.ref)
            self.assertEqual(len(paths), 4)
        self.assertEqual((self.root / (original + ".json")).read_bytes(), b"existing historical JSON")
        self.assertEqual((self.root / (original + ".md")).read_bytes(), b"existing historical Markdown")
        self.assertEqual((self.root / (snapshot + ".json")).read_bytes(), blobs[original + ".json"])
        self.assertEqual((self.root / (snapshot + ".md")).read_bytes(), blobs[original + ".md"])
        failure_md = (self.root / (contract.stem(record) + ".md")).read_text()
        self.assertIn(snapshot, failure_md)

    def test_snapshot_collision_prevents_partial_failure_record_writes(self):
        record, _ = self.publish()
        original = contract.original_stem(record)
        (self.root / original).parent.mkdir(parents=True)
        (self.root / (original + ".json")).write_bytes(b"existing historical JSON")
        (self.root / (original + ".md")).write_bytes(b"existing historical Markdown")
        snapshot = contract.original_snapshot_stem(record)
        (self.root / (snapshot + ".json")).parent.mkdir(parents=True, exist_ok=True)
        (self.root / (snapshot + ".json")).write_bytes(b"different snapshot")
        with self.assertRaisesRegex(ValueError, "collision"):
            receiver.import_ref(self.root, self.ref)
        self.assertFalse((self.root / (contract.stem(record) + ".json")).exists())

    def test_original_tampering_is_rejected(self):
        self.publish(mutate=lambda record, blobs: blobs.update({contract.original_stem(record) + ".md": b"changed"}))
        with self.assertRaisesRegex(ValueError, "digest"):
            receiver.import_ref(self.root, self.ref)

    def test_unrelated_changes_are_rejected(self):
        self.publish(extra=True)
        with self.assertRaisesRegex(ValueError, "unrelated"):
            receiver.import_ref(self.root, self.ref)

    def test_branch_attempt_cannot_relabel_failure(self):
        self.publish()
        wrong = self.ref[:-1] + "3"
        fixtures.git(self.root, "update-ref", wrong, self.ref)
        with self.assertRaises(subprocess.CalledProcessError):
            receiver.import_ref(self.root, wrong)

    def test_full_scenario_original_does_not_promote_canonical_from_failure(self):
        self.case.full_scenarios()
        self.publish()
        receiver.import_ref(self.root, self.ref)
        self.assertFalse((self.root / "reports/release-verification/v0.8.16.json").exists())

    def test_unresolved_release_is_retained_without_claiming_tag_validation(self):
        self.case.payload.update(outcome="failure", failure_stage="install")
        self.case.payload["identity"].update(commit="unresolved", tag="unresolved")
        self.case.payload["steps"][0]["status"] = "failure"
        self.case.md = self.case.md.replace("✅ 全ステップ成功", "❌ 失敗あり").replace("install ✅", "install ❌")
        record, _ = self.publish()
        receiver.import_ref(self.root, self.ref)
        stored = json.loads((self.root / (contract.original_stem(record) + ".json")).read_text())
        self.assertEqual(stored["identity"]["commit"], "unresolved")


if __name__ == "__main__":
    unittest.main()
