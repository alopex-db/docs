import importlib.util
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "reports", Path(__file__).parents[1] / "import-release-reports.py"
)
REPORTS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPORTS)


def git(root, *args):
    return (
        subprocess.check_output(
            ["git", "-C", str(root), *args], stderr=subprocess.DEVNULL
        )
        .decode()
        .strip()
    )


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        git(self.root, "init", "-q")
        git(self.root, "config", "user.name", "test")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "commit", "-qm", "base", "--allow-empty")
        self.base = git(self.root, "rev-parse", "HEAD")
        git(
            self.root,
            "update-ref",
            "refs/remotes/alopex/tags/alopex-py-v0.8.16",
            self.base,
        )
        self.payload = {
            "schema": "alopex-release-verification/v2",
            "version": "0.8.16",
            "identity": {
                "commit": self.base,
                "tag": "alopex-py-v0.8.16",
                "run_id": "123",
                "run_attempt": 1,
                "run_url": "https://github.com/alopex-db/alopex/actions/runs/123",
            },
            "verifier_commit": self.base,
            "started_at": "2026-10-20T00:00:00Z",
            "completed_at": "2026-10-20T00:00:01Z",
            "outcome": "success",
            "failure_stage": None,
            "suite": "availability",
            "environment": {"package_source": "crates.io / PyPI", "rust": "1.96", "nim": "nimlang/nim:2.2", "python": "3.11"},
            "steps": [{"name": "install", "status": "success"}],
        }
        self.md = "# リリース確認レポート: v0.8.16\n\n> 総合結果: **✅ 全ステップ成功**\n\n### 1. install ✅\n"
        self.stem = "reports/release-verification/v0.8.16/run-123-1"
        self.ref = "refs/remotes/alopex/report/verify-release-v0.8.16-123-1"

    def publish(self, extra=False):
        for ext, data in [("md", self.md), ("json", json.dumps(self.payload))]:
            path = self.root / f"{self.stem}.{ext}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)
        if extra:
            (self.root / "README.md").write_text("unrelated")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "report")
        git(self.root, "update-ref", self.ref, "HEAD")
        git(self.root, "reset", "--hard", self.base)

    def test_pull_pair_and_retry_preserves_exact_bytes(self):
        self.publish()
        paths = REPORTS.import_ref(self.root, self.ref)
        self.assertEqual(len(paths), 2)
        before = {p: p.read_bytes() for p in paths}
        REPORTS.import_ref(self.root, self.ref)
        self.assertEqual(before, {p: p.read_bytes() for p in paths})
        self.assertFalse(
            (self.root / "reports/release-verification/v0.8.16.md").exists()
        )

    def test_exact_source_selection_ignores_other_pending_refs(self):
        self.publish()
        other = "refs/remotes/alopex/report/verify-release-v0.8.16-456-1"
        git(self.root, "update-ref", other, "HEAD")
        selected = REPORTS.exact_source_ref(self.root, "0.8.16", "123", "1")
        self.assertEqual(selected, self.ref)
        self.assertEqual(len(REPORTS.import_ref(self.root, selected)), 2)
        with self.assertRaisesRegex(SystemExit, "exact source report branch is missing"):
            REPORTS.exact_source_ref(self.root, "0.8.16", "789", "1")

    def test_collision_does_not_overwrite_either_half(self):
        self.publish()
        path = self.root / f"{self.stem}.md"
        path.parent.mkdir(parents=True)
        path.write_text("retained old evidence")
        with self.assertRaisesRegex(ValueError, "collision"):
            REPORTS.import_ref(self.root, self.ref)
        self.assertEqual(path.read_text(), "retained old evidence")
        self.assertFalse((self.root / f"{self.stem}.json").exists())

    def test_rejects_outcome_mismatch(self):
        self.payload["outcome"] = "failure"
        self.publish()
        with self.assertRaisesRegex(ValueError, "outcome"):
            REPORTS.import_ref(self.root, self.ref)

    def test_rejects_unrelated_source_changes(self):
        self.publish(extra=True)
        with self.assertRaisesRegex(ValueError, "unrelated"):
            REPORTS.import_ref(self.root, self.ref)

    def test_rejects_private_logs_even_on_historical_versions(self):
        self.payload["steps"][0].update(
            log_excerpt=["private runner diagnostic"],
            diagnostics=["private runner diagnostic"],
        )
        self.publish()
        with self.assertRaisesRegex(ValueError, "private diagnostics"):
            REPORTS.import_ref(self.root, self.ref)
        self.assertFalse((self.root / f"{self.stem}.json").exists())

    def test_rejects_wrong_source_tag(self):
        self.payload["identity"]["commit"] = "a" * 40
        self.publish()
        with self.assertRaisesRegex(ValueError, "peeled public tag"):
            REPORTS.import_ref(self.root, self.ref)

    def test_rejects_relabelled_smoke_as_full_suite(self):
        self.payload["suite"] = "scenarios"
        self.publish()
        with self.assertRaisesRegex(ValueError, "complete suite"):
            REPORTS.import_ref(self.root, self.ref)

    def test_incomplete_report_is_retained_as_incomplete(self):
        self.payload.update(outcome="incomplete", failure_stage="install")
        self.payload["steps"][0]["status"] = "incomplete"
        self.md = self.md.replace("✅ 全ステップ成功", "⚠️ 未完了").replace(
            "install ✅", "install ⚠️"
        )
        self.publish()
        REPORTS.import_ref(self.root, self.ref)
        stored = json.loads((self.root / f"{self.stem}.json").read_text())
        self.assertEqual(stored["outcome"], "incomplete")

    def unresolved_failure(self, version="0.8.16"):
        self.payload.update(version=version, outcome="failure",
                            failure_stage="install", suite="scenarios")
        self.payload["identity"].update(commit="unresolved", tag="unresolved")
        self.payload["steps"][0]["status"] = "failure"
        self.md = self.md.replace("v0.8.16", f"v{version}").replace(
            "✅ 全ステップ成功", "❌ 失敗あり").replace("install ✅", "install ❌")
        self.stem = f"reports/release-verification/v{version}/run-123-1"
        self.ref = f"refs/remotes/alopex/report/verify-release-v{version}-123-1"
        if version == "unknown" or version == "0.8.17":
            self.public_report(version, "failure")

    def public_report(self, version="0.8.17", outcome="success"):
        self.payload = {
            "schema": "alopex-release-verification/v2",
            "version": version,
            "started_at": "2026-10-20T00:00:00.123456Z",
            "completed_at": "2026-10-20T00:00:01.123456Z",
            "outcome": outcome,
            "failure_stage": None if outcome == "success" else "workflow orchestration",
            "environment": {"package_source": "crates.io / PyPI",
                            "rust": "1.96", "nim": "nimlang/nim:2.2", "python": "3.11"},
            "identity": {
                "commit": self.base if outcome == "success" else "unresolved",
                "tag": f"alopex-py-v{version}" if outcome == "success" else "unresolved",
                "run_id": "123", "run_attempt": 1,
                "run_url": "https://github.com/alopex-db/alopex/actions/runs/123",
                "responsibility": "Stable Delivery / downstream availability",
            },
            "suite": "availability",
            "verifier_commit": self.base,
            "steps": [{
                "name": "workflow orchestration", "status": outcome,
                "description": "A verification workflow step failed or was skipped; see the recorded step outcomes.",
                "duration_ms": None, "log_excerpt": [], "diagnostics": [],
            }],
        }
        self.md = REPORTS.render_public_pair(self.payload)
        self.stem = f"reports/release-verification/v{version}/run-123-1"
        self.ref = f"refs/remotes/alopex/report/verify-release-v{version}-123-1"

    def test_unknown_version_failed_pair_is_immutable_and_not_canonical(self):
        self.unresolved_failure("unknown")
        self.publish()
        origin = {"head_sha": self.base,
                  "head_repository": {"full_name": "alopex-db/alopex"}}
        with patch.object(REPORTS, "read_run", return_value=origin) as read:
            paths = REPORTS.import_ref(self.root, self.ref)
            self.assertEqual(len(paths), 2)
            self.assertEqual(REPORTS.import_ref(self.root, self.ref), paths)
            read.assert_called_with("123")
        self.assertFalse((self.root / "reports/release-verification/vunknown.json").exists())

    def test_known_version_unresolved_failure_does_not_replace_canonical(self):
        self.unresolved_failure()
        self.publish()
        canonical = self.root / "reports/release-verification/v0.8.16.json"
        canonical.parent.mkdir(parents=True)
        canonical.write_text("prior success")
        with patch.object(REPORTS, "read_run", return_value={
            "head_sha": self.base,
            "head_repository": {"full_name": "alopex-db/alopex"},
        }):
            REPORTS.import_ref(self.root, self.ref)
        self.assertEqual(canonical.read_text(), "prior success")

    def test_unresolved_pair_rejects_wrong_producing_run(self):
        self.unresolved_failure("unknown")
        self.publish()
        for origin in ({"head_sha": "a" * 40,
                        "head_repository": {"full_name": "alopex-db/alopex"}},
                       {"head_sha": self.base,
                        "head_repository": {"full_name": "someone/else"}}):
            with self.subTest(origin=origin), \
                 patch.object(REPORTS, "read_run", return_value=origin):
                with self.assertRaisesRegex(ValueError, "producing source run"):
                    REPORTS.import_ref(self.root, self.ref)
                self.assertFalse((self.root / f"{self.stem}.json").exists())

    def test_unknown_version_success_is_rejected(self):
        self.payload["version"] = "unknown"
        self.md = self.md.replace("v0.8.16", "vunknown")
        self.stem = "reports/release-verification/vunknown/run-123-1"
        self.ref = "refs/remotes/alopex/report/verify-release-vunknown-123-1"
        self.publish()
        with self.assertRaisesRegex(ValueError, "unknown release version"):
            REPORTS.import_ref(self.root, self.ref)

    def test_public_pair_accepts_typed_outcomes(self):
        for outcome in ("success", "failure", "incomplete"):
            with self.subTest(outcome=outcome):
                self.public_report(outcome=outcome)
                REPORTS.validate(self.payload, self.md.encode(), "0.8.17", "123", "1",
                                 allow_unresolved=True)

    def test_public_pair_rejects_private_fields_and_markdown(self):
        for layer in ("report", "environment", "identity", "step", "description",
                      "log_excerpt", "diagnostics", "markdown"):
            with self.subTest(layer=layer):
                self.public_report(outcome="failure")
                payload = copy.deepcopy(self.payload)
                md = self.md.encode()
                private = "/private/operator/run.log"
                if layer == "report":
                    payload["private_path"] = private
                elif layer == "environment":
                    payload["environment"]["private_path"] = private
                elif layer == "identity":
                    payload["identity"]["private_path"] = private
                elif layer == "step":
                    payload["steps"][0]["private_path"] = private
                elif layer == "description":
                    payload["steps"][0]["description"] = private
                elif layer in ("log_excerpt", "diagnostics"):
                    payload["steps"][0][layer] = [private]
                else:
                    md += ("\n" + private).encode()
                with self.assertRaises(ValueError):
                    REPORTS.validate(payload, md, "0.8.17", "123", "1",
                                     allow_unresolved=True)

    def test_unknown_version_dispatch_filter_selects_failed_pair(self):
        self.unresolved_failure("unknown")
        self.publish()
        manifest = self.root / "manifest.txt"
        with patch.object(REPORTS, "read_run", return_value={
            "head_sha": self.base,
            "head_repository": {"full_name": "alopex-db/alopex"},
        }), patch.object(sys, "argv", ["import-release-reports.py", "--repo",
                                     str(self.root), "--version", "unknown",
                                     "--manifest", str(manifest)]):
            REPORTS.main()
        self.assertEqual(len(manifest.read_text().splitlines()), 2)

    def full_scenarios(self):
        names = [
            "verify-release-embedded ビルド",
            "公開版 alopex-embedded 実行時依存 smoke",
            "公開版 SQL transaction failure conformance",
            "mode-parity 検証 (verify.py)",
            "mode-parity デモ (demo.py)",
            "v0.7 機能デモ: demo_cluster.py",
            "v0.7 機能デモ: demo_routing.py",
            "v0.7 機能デモ: demo_dataframe_p3.py",
            "v0.8.16 Embedded API 全シナリオ",
            "v0.8.16 ベクトル検索 API (demo_vector_api.py)",
            "v0.8.16 組み込み API サーフェス (demo_api_surfaces.py)",
            "v0.8.16 v0.8.11 SQL mutation contracts",
            "install",
            "aggregate",
            "scalar",
            "SQL",
            "v0.8.16 public vector scenario",
        ]
        self.payload["suite"] = "scenarios"
        self.payload["steps"] = [{"name": name, "status": "success"} for name in names]
        self.md = (
            "# リリース確認レポート: v0.8.16\n\n> 総合結果: **✅ 全ステップ成功**\n\n"
            + "".join(f"### {i}. {name} ✅\n" for i, name in enumerate(names, 1))
        )

    def test_full_scenarios_publish_canonical_and_immutable_pairs(self):
        self.full_scenarios()
        self.publish()
        paths = REPORTS.import_ref(self.root, self.ref)
        self.assertEqual(len(paths), 4)
        for ext in ["md", "json"]:
            self.assertEqual(
                (
                    self.root / f"reports/release-verification/v0.8.16.{ext}"
                ).read_bytes(),
                (self.root / f"{self.stem}.{ext}").read_bytes(),
            )

    def test_older_pending_run_cannot_replace_newer_canonical_report(self):
        self.full_scenarios()
        self.publish()
        prior = json.loads(json.dumps(self.payload))
        prior["identity"]["run_id"] = "456"
        canonical = self.root / "reports/release-verification/v0.8.16.json"
        canonical.parent.mkdir(parents=True)
        canonical.write_text(json.dumps(prior))
        markdown = canonical.parent / "v0.8.16.md"
        markdown.write_text("newer canonical")
        REPORTS.import_ref(self.root, self.ref)
        self.assertEqual(markdown.read_text(), "newer canonical")
        self.assertEqual(json.loads(canonical.read_text())["identity"]["run_id"], "456")

    def test_legacy_markdown_does_not_block_or_promote_new_pair_ingestion(self):
        path = self.root / f"{self.stem}.md"
        path.parent.mkdir(parents=True)
        path.write_text(self.md)
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "legacy Markdown-only publisher")
        git(self.root, "update-ref", self.ref, "HEAD")
        git(self.root, "reset", "--hard", self.base)
        paths = REPORTS.import_ref(self.root, self.ref)
        self.assertEqual(paths, [path])
        self.assertEqual(path.read_text(), self.md)
        self.assertFalse(
            (self.root / "reports/release-verification/v0.8.16.md").exists()
        )
        self.assertFalse((self.root / f"{self.stem}.json").exists())

    def test_data_only_branch_uses_actual_run_source_identity(self):
        # The verifier is the earlier base; publication adds only report data
        # on a later main snapshot whose source tree need not equal that verifier.
        (self.root / "README.md").write_text("later main")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "later main snapshot")
        self.base = git(self.root, "rev-parse", "HEAD")
        verifier = self.payload["verifier_commit"]
        self.publish()
        with patch.object(
            REPORTS,
            "read_run",
            return_value={
                "head_sha": verifier,
                "head_repository": {"full_name": "alopex-db/alopex"},
            },
        ) as read:
            REPORTS.import_ref(self.root, self.ref)
            read.assert_called_once_with("123")

    def test_data_only_branch_rejects_wrong_source_run(self):
        self.payload["verifier_commit"] = "a" * 40
        self.publish()
        with patch.object(
            REPORTS,
            "read_run",
            return_value={
                "head_sha": "b" * 40,
                "head_repository": {"full_name": "alopex-db/alopex"},
            },
        ):
            with self.assertRaisesRegex(ValueError, "producing source run"):
                REPORTS.import_ref(self.root, self.ref)
        self.assertFalse((self.root / f"{self.stem}.md").exists())

    def test_data_only_branch_rejects_fork_origin(self):
        self.payload["verifier_commit"] = "a" * 40
        self.publish()
        with patch.object(
            REPORTS,
            "read_run",
            return_value={
                "head_sha": "a" * 40,
                "head_repository": {"full_name": "someone/fork"},
            },
        ):
            with self.assertRaisesRegex(ValueError, "producing source run"):
                REPORTS.import_ref(self.root, self.ref)

    def test_legacy_build_label_is_corrected_only_in_canonical_view(self):
        self.full_scenarios()
        self.md += "\n| ソースビルド | なし(公開パッケージのみ使用) |\n"
        self.publish()
        REPORTS.import_ref(self.root, self.ref)
        self.assertEqual((self.root / f"{self.stem}.md").read_text(), self.md)
        canonical = (self.root / "reports/release-verification/v0.8.16.md").read_text()
        self.assertIn("crates.ioの公開crateをコンパイル", canonical)
        self.assertNotIn("ソースビルド | なし", canonical)
        self.assertEqual(
            (self.root / f"{self.stem}.json").read_bytes(),
            (self.root / "reports/release-verification/v0.8.16.json").read_bytes(),
        )


if __name__ == "__main__":
    unittest.main()
