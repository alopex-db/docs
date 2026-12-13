#!/usr/bin/env python3
"""Pull immutable report pairs from the public engine repo using docs' own token.

Only data from a report-only commit is imported. Incoming code is never executed.
Run-specific records cannot be overwritten. A complete scenario result additionally
updates the version's canonical JSON/Markdown pair, ordered by producing run/attempt.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.request

_spec = importlib.util.spec_from_file_location("publication_record", Path(__file__).with_name("publication_record.py"))
publication = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(publication)
FAILURE_BRANCH = re.compile(r"^report/verify-release-failure-v([0-9]+\.[0-9]+\.[0-9]+|unknown)-([1-9][0-9]*)-([1-9][0-9]*)$")

PUBLIC_FAILURE_BRANCH = re.compile(r"^report/verify-release-failure-v([0-9]+\.[0-9]+\.[0-9]+|unknown)-([1-9][0-9]*)-([1-9][0-9]*)-public-([0-9a-f]{64})$")

BRANCH = re.compile(r"^report/verify-release-v(\d+\.\d+\.\d+|unknown)-(\d+)-(\d+)$")
MARKERS = {
    "success": "✅ 全ステップ成功",
    "failure": "❌ 失敗あり",
    "incomplete": "⚠️ 未完了",
}

# Fixed public metadata from the v0.8.17 verifier source. Descriptions are
# pinned by digest so an incoming report cannot choose its own public prose.
PUBLIC_STEP_DIGESTS = {
    "コンテナイメージビルド": "e821b6c1170aa1530067b7e094260a7a7eb3a537017f041eac5e01040e615053",
    "verify-release-embedded ビルド": "a226b74f816f1269ae480766f2b8796e6f2be70892fdb54e5847b1d9309b19c4",
    "公開版 alopex-embedded 実行時依存 smoke": "214c1aec25163ea7f9fedcbe6ee11e9a9a8461a9c8f1f3b7822ae04e2d5c33cb",
    "公開版 SQL transaction failure conformance": "a50cc743b59e1c62132b197dc185674596d6dd8ce17874bbb08c3691019b6448",
    "mode-parity 検証 (verify.py)": "9782a297f6a592699f3547df579eef3c3ef1c20eb4375caebb8bc4d607910300",
    "mode-parity デモ (demo.py)": "ad30877fee8974cabb9b8247f718af1f363d00144a21b1c72aabaa442ed4cbf7",
    "v0.7 機能デモ: demo_cluster.py": "6f227ec223e049dba94d876e3052a54b65812cded54642702cbd49002477be23",
    "v0.7 機能デモ: demo_routing.py": "f3da151902619ed973278c24fe50030616e48e96bb3ad90cb9cd2c9d3732c79a",
    "v0.7 機能デモ: demo_dataframe_p3.py": "9a8545dc62f1c8b4de25ef02f91f7b92faecfcce813345278f966f83b182a40e",
    "v{version} 回帰保証: alopex-sql aggregate state/distinct/parallel": "baa33337075357d504d4f87d8e31ed3b28cc3b024b658523be96120f48e4a78d",
    "v{version} SQL scalar/PRAGMA 動作保証": "9e0a739df78c4954a17186f0773fd38cb9435c12a7fcd0425a4361334c2794bb",
    "v{version} v0.8 SQL correctness incl. native JSON/JSONB, JSON-on-TEXT, FETCH/WITH TIES pagination, TRY_CAST, standard predicates, frames, named WINDOW, and QUALIFY (demo_sql_v08.py)": "2d514db701ca9dadfcecf6f1a1895e669feaf7a5e11c0795a9b2dcdf439683a5",
    "v{version} v0.8.11 SQL mutation contracts": "f58e5ba2ebdf6b984bf1bfd3e7ce5643f19fda0857d142760b94fa8ff22137ff",
    "v{version} 組み込み API サーフェス (demo_api_surfaces.py)": "d2719b04c007f1174df5dd68d6d14c4b683a6d5f7e233515b5cf94626e05f4bf",
    "v{version} ベクトル検索 API (demo_vector_api.py)": "8dc52f9dbf322e1d04216709d8db5e5fbb35706813b10632aab3408496881a26",
    "v{version} Embedded API 全シナリオ": "19000ceda511ec89aed8cac1ac9ccb8b5d043d9943234837c84bc4535763f420",
    "public package availability": "9918f51027cf3d0bef1f2978dae18f5c87ba785d74241c937ee4a2d93b64ae2e",
    "v{version} public vector scenario": "5fee782707e98db00f2f43ab54e4120e5dcefeca7f991abdf6c82607fc6f24d7",
    "Core latest after Python publication": "66de22e7e3e70d832770cf2cae3ed830811bf30b3502ad5b7e54f2846cfebdc6",
    "workflow orchestration": "c3767642bc65137beb40961c952b79c1dc01f517091542fab49ef7fb775b6536",
}
# Current public verifier metadata, including native execution.
CURRENT_NATIVE_STEP_DIGESTS = {
    '公開パッケージの隔離インストール': 'bf793cc087d0988fd45f093742e6a631a2c603711a25018cb4a13fe3bafbcbb4',
    'v0.7 機能デモ: demo_dataframe_p3.py': '814187102e0ecd31a74b92331c4ab94b1526f2ef84edd275eee02ee7722e82d2',
    'v{version} Embedded API 全シナリオ': 'dd073785a9d70c41b5da07e99ca9f5f03367f92ad8a51e00e4f88598cd96274a',
    'v{version} public vector scenario': '4434ced57cf6b560daf0616bee26db791643300d7f96c1480acfc3c815498b14',
}

REPORT_FIELDS = {"schema", "version", "started_at", "completed_at", "outcome",
                 "failure_stage", "environment", "identity", "suite",
                 "verifier_commit", "steps"}
ENVIRONMENT_FIELDS = {"package_source", "rust", "nim", "python"}
IDENTITY_FIELDS = {"commit", "tag", "run_id", "run_attempt", "run_url", "responsibility"}
STEP_FIELDS = {"name", "status", "description", "duration_ms", "log_excerpt", "diagnostics"}
PUBLIC_RESPONSIBILITY = "Stable Delivery / downstream availability"
LEGACY_0816_SOURCE = "6e2c91311f7e6f1e985b322991283d02a95251ae"
LEGACY_0816_STEP_DIGESTS = {
    "公開パッケージの隔離インストール": "bf793cc087d0988fd45f093742e6a631a2c603711a25018cb4a13fe3bafbcbb4",
    "v0.7 機能デモ: demo_dataframe_p3.py": "814187102e0ecd31a74b92331c4ab94b1526f2ef84edd275eee02ee7722e82d2",
    "v{version} Embedded API 全シナリオ": "dd073785a9d70c41b5da07e99ca9f5f03367f92ad8a51e00e4f88598cd96274a",
    "v{version} public vector scenario": "4434ced57cf6b560daf0616bee26db791643300d7f96c1480acfc3c815498b14",
}


def strict_public_pair(payload, markdown, version):
    """Admit only the source-defined, publishable v0.8.17 report shape."""
    environment = payload.get("environment")
    identity = payload.get("identity")
    if (set(payload) != REPORT_FIELDS or not isinstance(environment, dict)
            or set(environment) != ENVIRONMENT_FIELDS or not isinstance(identity, dict)
            or set(identity) != IDENTITY_FIELDS):
        raise ValueError("invalid public report fields")
    legacy_0816 = version == "0.8.16" and payload.get("verifier_commit") == LEGACY_0816_SOURCE
    allowed_rust = {"1.96", "unknown"}
    allowed_nim = {"nimlang/nim:2.2", "unknown"}
    allowed_responsibilities = {PUBLIC_RESPONSIBILITY}
    if legacy_0816:
        allowed_rust.add("rustc 1.96.0 (ac68faa20 2026-05-25)")
        allowed_nim.add("not used (parser bundled in public crates)")
        allowed_responsibilities.add("Public package scenarios")
    if (environment["package_source"] != "crates.io / PyPI"
            or environment["python"] != "3.11"
            or type(environment["rust"]) is not str
            or environment["rust"] not in allowed_rust
            or type(environment["nim"]) is not str
            or environment["nim"] not in allowed_nim
            or identity["responsibility"] not in allowed_responsibilities):
        raise ValueError("invalid public report environment or responsibility")
    timestamp = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z"
    if (not isinstance(payload["started_at"], str)
            or not re.fullmatch(timestamp, payload["started_at"])
            or not isinstance(payload["completed_at"], str)
            or not re.fullmatch(timestamp, payload["completed_at"])):
        raise ValueError("invalid public report time")
    if not isinstance(payload["steps"], list):
        raise ValueError("invalid public report steps")
    if payload["suite"] not in {"availability", "scenarios"}:
        raise ValueError("invalid public report suite")
    if not re.fullmatch(r"[0-9a-f]{40}", payload["verifier_commit"]):
        raise ValueError("invalid public verifier identity")
    for step in payload["steps"]:
        if not isinstance(step, dict) or set(step) != STEP_FIELDS:
            raise ValueError("invalid public report step fields")
        name, description = step["name"], step["description"]
        if not isinstance(name, str) or not isinstance(description, str):
            raise ValueError("invalid public report metadata")
        template = name.replace(f"v{version}", "v{version}") if version != "unknown" else name
        normalized = description.replace(f"v{version}", "v{version}") if version != "unknown" else description
        expected = (LEGACY_0816_STEP_DIGESTS.get(template) if legacy_0816 else None)
        expected = expected or PUBLIC_STEP_DIGESTS.get(template)
        if ((expected is None and template not in CURRENT_NATIVE_STEP_DIGESTS) or ("{version}" in template and version == "unknown")
                or hashlib.sha256(normalized.encode()).hexdigest() not in {expected, CURRENT_NATIVE_STEP_DIGESTS.get(template)}):
            raise ValueError("invalid public report metadata")
        duration = step["duration_ms"]
        if (duration is not None and (type(duration) is not int or not 0 <= duration <= 604800000)):
            raise ValueError("invalid public report duration")
        if step["log_excerpt"] != [] or step["diagnostics"] != []:
            raise ValueError("private diagnostic in public report")
    if markdown != render_public_pair(payload).encode():
        raise ValueError("public Markdown differs from validated report")


def render_public_pair(payload):
    """Independent receiver copy of the fixed verifier Markdown layout."""
    version = payload["version"]
    status = payload["outcome"]
    summaries = {
        "success": "✅ 全ステップ成功",
        "failure": "❌ 失敗あり",
        "incomplete": "⚠️ 未完了",
    }
    lines = [f"# リリース確認レポート: v{version}", "",
             f"> 総合結果: **{summaries[status]}**", ""]
    if status == "success" and payload.get("suite") == "scenarios":
        lines += [f"v{version} の crates.io / PyPI 公開パッケージを使い、下記の全シナリオを実行した。",
                  "ライブラリ、ファイル永続化、CLI、HTTP、gRPC、単一メンバーのcluster-aware経路を確認した。",
                  "各ステップの結果と実行時間を以下に示す。"]
    elif status == "success":
        lines += [f"v{version} は、PyPIから完全一致wheelを取得し、隔離先への導入と",
                  "最小importが成功している。既知機能・実行経路・性能の正しさは、",
                  "対象commitのDevelopment CI / Extended Verificationが所有する。"]
    elif status == "failure":
        lines.append(f"v{version} の確認中に失敗したステップがある。詳細は下記を参照。")
    else:
        lines.append(f"v{version} の確認は完了していない。完了済みの証跡と中断段階を下記に残す。")
    lines += ["", "## ステップ", ""]
    for index, step in enumerate(payload["steps"], 1):
        mark = {"success": "✅", "failure": "❌", "incomplete": "⚠️"}[step["status"]]
        lines += [f"### {index}. {step['name']} {mark}", "", step["description"], ""]
        if step["duration_ms"] is not None:
            lines += [f"> 実行時間: **{step['duration_ms'] / 1000:.3f} 秒**", ""]
    env, identity = payload["environment"], payload["identity"]
    lines += ["---", "", "## 検証環境", "", "| 項目 | 値 |", "|---|---|",
              f"| 対象バージョン | v{version} |",
              f"| 開始日時 (UTC) | {payload['started_at']} |",
              f"| 終了日時 (UTC) | {payload['completed_at']} |",
              f"| パッケージ取得元 | {env['package_source']} |",
              "| Rust製品の導入 | crates.ioの公開crateをコンパイル（作業コピーの製品コードは使用しない） |"
              if payload.get("suite") == "scenarios"
              else "| ソースビルド | なし(公開パッケージのみ使用) |",
              f"| Rust | `{env['rust']}` |",
              f"| Nim(ビルド専用イメージ) | `{env['nim']}` |",
              f"| Python | `{env['python']}` |", "",
              "## 証跡", "", "| 項目 | 値 |", "|---|---|",
              f"| 検証スイート | {payload.get('suite', 'availability')} |",
              f"| Verifier commit | `{payload.get('verifier_commit', 'unknown')}` |",
              f"| Commit | `{identity['commit']}` |",
              f"| Tag | `{identity['tag']}` |",
              f"| Run | `{identity['run_id']}` / attempt `{identity['run_attempt']}` |",
              f"| 責務層 | {identity['responsibility']} |",
              f"| 失敗段階 | {payload['failure_stage'] or 'なし'} |",
              f"| 実行 | {identity['run_url']} |", ""]
    return "\n".join(lines)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def read_run(run_id):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "alopex-release-report-ingestion",
    }
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    request = urllib.request.Request(
        f"https://api.github.com/repos/alopex-db/alopex/actions/runs/{run_id}",
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def validate_source_run(repo, ref, payload, require_producing_run=False):
    verifier = payload.get("verifier_commit")
    parent = git(repo, "rev-parse", f"{ref}^").decode().strip()
    if verifier in (None, "unknown"):
        if not require_producing_run:
            return  # Historical availability reports did not carry verifier identity.
        expected = parent
    else:
        if not re.fullmatch(r"[0-9a-f]{40}", verifier):
            raise ValueError("invalid verifier commit")
        expected = verifier
    if require_producing_run or parent != expected:
        # A data-only branch need not carry an unmerged verifier's workflow files.
        # The producing Actions run binds the report to the actual tested verifier.
        origin = read_run(payload["identity"]["run_id"])
        if (
            origin.get("head_sha") != expected
            or origin.get("head_repository", {}).get("full_name") != "alopex-db/alopex"
        ):
            raise ValueError("report differs from its producing source run")


def validate(payload, markdown, version, run_id, attempt, allow_unresolved=False):
    if not isinstance(payload, dict):
        raise ValueError("invalid report object")
    if (
        payload.get("schema") != "alopex-release-verification/v2"
        or payload.get("version") != version
    ):
        raise ValueError("schema/version mismatch")
    if version == "unknown" and payload.get("outcome") == "success":
        raise ValueError("unknown release version cannot be successful")
    identity = payload.get("identity", {})
    if (identity.get("run_id"), identity.get("run_attempt")) != (run_id, int(attempt)):
        raise ValueError("producing run/attempt mismatch")
    unresolved = (allow_unresolved and payload.get("outcome") in {"failure", "incomplete"}
                  and identity.get("commit") == "unresolved"
                  and identity.get("tag") in {"unresolved", f"alopex-py-v{version}"})
    if not unresolved and (identity.get("tag") != f"alopex-py-v{version}" or not re.fullmatch(
        r"[0-9a-f]{40}", identity.get("commit", "")
    )):
        raise ValueError("release source identity missing")
    if (
        identity.get("run_url")
        != f"https://github.com/alopex-db/alopex/actions/runs/{run_id}"
    ):
        raise ValueError("unexpected run URL")
    if not payload.get("started_at") or not payload.get("completed_at"):
        raise ValueError("incomplete timing")
    steps = payload.get("steps")
    if not isinstance(steps, list) or any(
        not isinstance(s, dict) or s.get("status") not in MARKERS for s in steps
    ):
        raise ValueError("invalid steps")
    if any(s.get("log_excerpt", []) != [] or s.get("diagnostics", []) != [] for s in steps):
        raise ValueError("private diagnostics are not publishable")
    status = (
        "failure"
        if any(s["status"] == "failure" for s in steps)
        else "incomplete"
        if not steps or any(s["status"] == "incomplete" for s in steps)
        else "success"
    )
    if payload.get("outcome") != status:
        raise ValueError("outcome inconsistent with scenarios")
    expected_stage = next(
        (s["name"] for s in steps if s["status"] == status and status != "success"),
        "workflow orchestration" if not steps else None,
    )
    if payload.get("failure_stage") != expected_stage:
        raise ValueError("failure stage inconsistent with scenarios")
    legacy_0816 = (version == "0.8.16" and payload.get("suite") == "scenarios"
                   and payload.get("verifier_commit") == LEGACY_0816_SOURCE)
    if (version == "unknown" or tuple(map(int, version.split("."))) >= (0, 8, 17)
            or legacy_0816):
        strict_public_pair(payload, markdown, version)
    text = markdown.decode("utf-8")
    if (
        not text.startswith(f"# リリース確認レポート: v{version}\n")
        or f"> 総合結果: **{MARKERS[status]}**" not in text
    ):
        raise ValueError("Markdown outcome differs from JSON")
    names = [s.get("name") for s in steps]
    for index, step in enumerate(steps, 1):
        mark = {"success": "✅", "failure": "❌", "incomplete": "⚠️"}[step["status"]]
        if f"### {index}. {step['name']} {mark}\n" not in text:
            raise ValueError("Markdown omits a recorded scenario")
    if payload.get("suite") == "scenarios" and status == "success":
        if not re.fullmatch(r"[0-9a-f]{40}", payload.get("verifier_commit", "")):
            raise ValueError("full scenario verifier identity missing")
        required = {
            "verify-release-embedded ビルド",
            "公開版 alopex-embedded 実行時依存 smoke",
            "公開版 SQL transaction failure conformance",
            "mode-parity 検証 (verify.py)",
            "mode-parity デモ (demo.py)",
            "v0.7 機能デモ: demo_cluster.py",
            "v0.7 機能デモ: demo_routing.py",
            "v0.7 機能デモ: demo_dataframe_p3.py",
            f"v{version} Embedded API 全シナリオ",
            f"v{version} ベクトル検索 API (demo_vector_api.py)",
            f"v{version} 組み込み API サーフェス (demo_api_surfaces.py)",
            f"v{version} v0.8.11 SQL mutation contracts",
        }
        if len(names) != 17 or len(set(names)) != 17 or not required.issubset(names):
            raise ValueError("successful scenario report lacks the complete suite")
    return payload


def canonical_markdown(markdown):
    """Correct a legacy display label while preserving immutable raw evidence."""
    old = "| ソースビルド | なし(公開パッケージのみ使用) |".encode()
    new = "| Rust製品の導入 | crates.ioの公開crateをコンパイル（作業コピーの製品コードは使用しない） |".encode()
    parts = markdown.rsplit(old, 1)
    return new.join(parts) if len(parts) == 2 else markdown


def put_immutable(path, content):
    if path.is_symlink():
        raise ValueError(f"symlink report refused: {path}")
    if path.exists() and path.read_bytes() != content:
        raise ValueError(f"immutable report collision: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def import_failure(repo, ref, match, projection=False):
    version, run_id, attempt = match.groups()[:3]
    stem = f"reports/release-verification/v{version}/run-{run_id}-{attempt}-publication-failure"

    def read(path):
        size = int(git(repo, "cat-file", "-s", f"{ref}:{path}"))
        mode = git(repo, "ls-tree", ref, "--", path).decode().split()[0]
        if size > publication.MAX_BYTES or mode != "100644":
            raise ValueError("invalid publication blob size/mode")
        return git(repo, "show", f"{ref}:{path}")

    record = json.loads(read(stem + ".json"))
    publication.validate(record)
    if (record["version"], record["run_id"], record["publication_attempt"]) != (version, run_id, int(attempt)):
        raise ValueError("publication branch identity mismatch")
    paths = {stem + "." + ext for ext in ("json", "md")}
    original = publication.original_stem(record)
    if original:
        paths.update(original + "." + ext for ext in ("json", "md"))
    changed = set(git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", ref).decode().splitlines())
    if changed != paths:
        raise ValueError("publication commit changes unrelated or missing paths")
    blobs = {path: read(path) for path in paths}
    publication.verify_bundle(record, blobs)
    if projection and publication.bundle_digest(blobs) != match.group(4):
        raise ValueError("public projection ref digest mismatch")
    validate_source_run(repo, ref, {
        "verifier_commit": record["publisher_commit"], "identity": {"run_id": run_id},
    })
    if original:
        payload = json.loads(blobs[original + ".json"])
        validate(payload, blobs[original + ".md"], version, run_id,
                 record["verification"]["producing_attempt"], allow_unresolved=True)
        if payload["identity"]["commit"] != "unresolved":
            tag = git(repo, "rev-parse", f"refs/remotes/alopex/tags/alopex-py-v{version}^{{commit}}").decode().strip()
            if tag != payload["identity"]["commit"]:
                raise ValueError("original verification differs from public tag")
    # Keep the source event's exact bytes even when a historical copy already
    # occupies the run-id path. Never overwrite that immutable copy; retain the
    # incoming pair beside the failure record under its publication attempt.
    destinations = {path: path for path in paths}
    if projection:
        target = publication.projection_failure_stem(record, match.group(4))
        for ext in ("json", "md"):
            destinations[stem + "." + ext] = target + "." + ext
    if original:
        original_paths = {original + ".json", original + ".md"}
        collision = any(
            (repo / path).exists() and (repo / path).read_bytes() != blobs[path]
            for path in original_paths
        )
        if collision:
            snapshot = publication.original_snapshot_stem(record)
            destinations.update({path: snapshot + path[len(original):] for path in original_paths})
    # Preflight all canonical and fallback paths before writing any evidence.
    for path, data in blobs.items():
        target = repo / destinations[path]
        if target.is_symlink() or (target.exists() and target.read_bytes() != data):
            raise ValueError(f"immutable publication collision: {destinations[path]}")
    for path, data in blobs.items():
        put_immutable(repo / destinations[path], data)
    return [repo / destinations[path] for path in sorted(paths)]


def import_ref(repo, ref):
    branch = ref.removeprefix("refs/remotes/alopex/")
    public_failure = PUBLIC_FAILURE_BRANCH.fullmatch(branch)
    if public_failure:
        return import_failure(repo, ref, public_failure, projection=True)
    failure = FAILURE_BRANCH.fullmatch(branch)
    if failure:
        return import_failure(repo, ref, failure)
    match = BRANCH.fullmatch(branch)
    if not match:
        return []  # Legacy Markdown-only branches remain historical; never promote them.
    version, run_id, attempt = match.groups()
    stem = f"reports/release-verification/v{version}/run-{run_id}-{attempt}"
    paths = {f"{stem}.{ext}" for ext in ("md", "json")}
    changed = set(
        git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", ref)
        .decode()
        .splitlines()
    )
    # Pre-pair publishers left Markdown-only branches behind. Retain their
    # historical bytes, but never promote them to the canonical scenario pair.
    if changed == {f"{stem}.md"}:
        markdown = git(repo, "show", f"{ref}:{stem}.md")
        text = markdown.decode("utf-8")
        if not text.startswith(f"# リリース確認レポート: v{version}\n") or not any(
            f"> 総合結果: **{marker}**" in text for marker in MARKERS.values()
        ):
            raise ValueError("invalid legacy report header/outcome")
        target = repo / f"{stem}.md"
        put_immutable(target, markdown)
        return [target]
    if changed != paths:
        raise ValueError(f"report commit changes unrelated paths: {branch}")
    blobs = {ext: git(repo, "show", f"{ref}:{stem}.{ext}") for ext in ("md", "json")}
    payload = validate(json.loads(blobs["json"]), blobs["md"], version, run_id,
                       attempt, allow_unresolved=True)
    unresolved = payload["identity"]["commit"] == "unresolved"
    if not unresolved:
        # A resolved source remains bound to the immutable public Python tag.
        tag = (
            git(
                repo,
                "rev-parse",
                f"refs/remotes/alopex/tags/alopex-py-v{version}^{{commit}}",
            )
            .decode()
            .strip()
        )
        if tag != payload["identity"]["commit"]:
            raise ValueError("report source differs from peeled public tag")
    validate_source_run(repo, ref, payload,
                        require_producing_run=unresolved)
    # Validate collisions before writing either half of the immutable pair.
    for ext, blob in blobs.items():
        target = repo / f"{stem}.{ext}"
        if target.is_symlink() or (target.exists() and target.read_bytes() != blob):
            raise ValueError(f"immutable report collision: {target}")
    written = []
    for ext, blob in blobs.items():
        target = repo / f"{stem}.{ext}"
        put_immutable(target, blob)
        written.append(target)
    if payload.get("suite") == "scenarios" and payload["outcome"] == "success":
        canonical = repo / f"reports/release-verification/v{version}"
        prior_path = Path(str(canonical) + ".json")
        prior = json.loads(prior_path.read_text()) if prior_path.exists() else None
        rank = (int(run_id), int(attempt))
        prior_rank = (
            (-1, -1)
            if not prior
            else (int(prior["identity"]["run_id"]), prior["identity"]["run_attempt"])
        )
        if rank >= prior_rank:
            for ext, blob in blobs.items():
                target = Path(str(canonical) + "." + ext)
                if ext == "md":
                    blob = canonical_markdown(blob)
                if target.is_symlink():
                    raise ValueError("canonical symlink refused")
                target.write_bytes(blob)
                written.append(target)
    return written


def exact_source_ref(repo, version, run_id, attempt, failure=False):
    if (not re.fullmatch(r"(?:\d+\.\d+\.\d+|unknown)", version)
            or not re.fullmatch(r"[1-9][0-9]*", run_id)
            or not re.fullmatch(r"[1-9][0-9]*", attempt)):
        raise ValueError("exact source selection requires version, run ID, and attempt")
    prefix = "report/verify-release-failure" if failure else "report/verify-release"
    branch = f"{prefix}-v{version}-{run_id}-{attempt}"
    ref = f"refs/remotes/alopex/{branch}"
    refs = git(repo, "for-each-ref", "--format=%(refname)", ref + "*" if failure else ref).decode().splitlines()
    if failure:
        public_refs = [r for r in refs if r.startswith(ref + "-public-")
                       and PUBLIC_FAILURE_BRANCH.fullmatch(r.removeprefix("refs/remotes/alopex/"))]
        if len(public_refs) > 1:
            raise ValueError("ambiguous public recovery projections")
        if public_refs:
            return public_refs[0]
    if ref not in refs:
        raise SystemExit("exact source report branch is missing")
    return ref


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--version", default="")
    parser.add_argument("--failure-run-id", default="")
    parser.add_argument("--failure-attempt", default="")
    parser.add_argument("--verification-run-id", default="")
    parser.add_argument("--verification-attempt", default="")
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    if args.version and not re.fullmatch(r"(?:\d+\.\d+\.\d+|unknown)", args.version):
        parser.error("version must be X.Y.Z or unknown")
    if bool(args.failure_run_id) != bool(args.failure_attempt):
        parser.error("failure run ID and attempt must be supplied together")
    if bool(args.verification_run_id) != bool(args.verification_attempt):
        parser.error("verification run ID and attempt must be supplied together")
    if args.failure_run_id and args.verification_run_id:
        parser.error("failure and verification identities are mutually exclusive")
    if args.failure_run_id:
        if (not args.version
                or not re.fullmatch(r"[1-9][0-9]*", args.failure_run_id)
                or not re.fullmatch(r"[1-9][0-9]*", args.failure_attempt)):
            parser.error("failure-only import requires a valid version, run ID, and attempt")
        refs = [exact_source_ref(args.repo, args.version, args.failure_run_id,
                                 args.failure_attempt, failure=True)]
    elif args.verification_run_id:
        if (not args.version
                or not re.fullmatch(r"[1-9][0-9]*", args.verification_run_id)
                or not re.fullmatch(r"[1-9][0-9]*", args.verification_attempt)):
            parser.error("exact verification import requires a valid version, run ID, and attempt")
        refs = [exact_source_ref(args.repo, args.version, args.verification_run_id,
                                 args.verification_attempt)]
    else:
        pattern = f"v{args.version}-*" if args.version else "v*"
        refs = (
            git(
                args.repo,
                "for-each-ref",
                "--format=%(refname)",
                f"refs/remotes/alopex/report/verify-release-{pattern}",
                f"refs/remotes/alopex/report/verify-release-failure-{pattern}",
            )
            .decode()
            .splitlines()
        )
    # A complete projection owns this exact event; do not import its private
    # historical source refs again during the scheduled recovery scan.
    projections = {}
    for ref in refs:
        match = PUBLIC_FAILURE_BRANCH.fullmatch(ref.removeprefix("refs/remotes/alopex/"))
        if match:
            identity = match.groups()[:3]
            if identity in projections:
                raise ValueError("ambiguous public recovery projections")
            projections[identity] = ref
    superseded = set(projections)
    for identity, ref in projections.items():
        version, run_id, attempt = identity
        path = f"reports/release-verification/v{version}/run-{run_id}-{attempt}-publication-failure.json"
        record = json.loads(git(args.repo, "show", f"{ref}:{path}"))
        publication.validate(record)
        if record.get("verification"):
            superseded.add((version, run_id, str(record["verification"]["producing_attempt"])))
    paths = set()
    for ref in refs:
        branch = ref.removeprefix("refs/remotes/alopex/")
        legacy = FAILURE_BRANCH.fullmatch(branch) or BRANCH.fullmatch(branch)
        if legacy and legacy.groups() in superseded:
            continue
        paths.update(import_ref(args.repo, ref))
    args.manifest.write_text(
        "".join(
            f"{p.relative_to(args.repo)}\t{hashlib.sha256(p.read_bytes()).hexdigest()}\n"
            for p in sorted(paths)
        )
    )
    print(f"validated {len(paths)} report files")


if __name__ == "__main__":
    main()
