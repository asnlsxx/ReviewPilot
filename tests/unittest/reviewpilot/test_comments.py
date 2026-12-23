"""Exercise the deterministic renderer without a server, credentials or network."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from pr_agent.reviewpilot.comments import build_comments
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools
from pr_agent.reviewpilot.preflight import preflight
from pr_agent.reviewpilot.snapshot import Snapshot, load_snapshot

ROOT = Path(__file__).resolve().parents[3]


def change(path, removed, added, *, title="Maintenance", body=""):
    head, base = "1" * 40, "2" * 40
    ident = dict(repo="demo/tool", pr=40, head_sha=head, base_sha=base, merge_base_sha=base)
    raw = (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
           f"@@ -1,{len(removed)} +1,{len(added)} @@\n"
           + "".join("-" + line + "\n" for line in removed) + "".join("+" + line + "\n" for line in added))
    f = dict(path=path, change="modified", added=len(added), removed=len(removed), acquisition="complete",
             patch_sha256=hashlib.sha256(raw.encode()).hexdigest())
    contents = {("head", path): "\n".join(added), ("merge_base", path): "\n".join(removed)}
    snap = Snapshot(ident, title, body, [f], {path: raw}, contents, [], 1)
    files, signals = preflight(snap)
    plan = dict(files=files, signals=signals, snapshot=ident, inventory="complete", evidence=[], run_id="run",
                draft=[dict(paths=[path], evidence_ids=[], text="UNTRUSTED MODEL CLAIM")])
    return snap, plan


@pytest.mark.parametrize(("title", "body", "language"), [
    ("", "", "en"),
    ("Fix the retry counter", "```\n这里有很多中文使用说明\n```", "en"),
    ("修复 CLI 命令的错误提示", "附上测试日志和复现步骤。", "zh"),
    ("fix: API", "这里调整了列表的分页参数，补充边界用例。\n> This is quoted English text.", "zh"),
])
def test_language_is_based_on_prose_not_code_or_review_quotes(title, body, language):
    result = build_comments(*change("app.py", ["pass"], ["def save(): pass"], title=title, body=body))
    assert result["language"] == language
    assert "UNTRUSTED" not in str(result)
    assert all("`save`" in result["items"][0][key] for key in ("en", "zh"))


@pytest.mark.parametrize(("path", "old", "new", "literals"), [
    ("package.json", '"@org/core": "^3.2.0",', '"@org/core": "^3.2.1",', ["@org/core", "^3.2.0", "^3.2.1"]),
    ("requirements.txt", "worker==1.0.2", "worker==1.0.3", ["worker", "1.0.2", "1.0.3"]),
    (".github/workflows/run.yml", "uses: owner/build@v2", "uses: owner/build@v3", ["owner/build@v2", "owner/build@v3"]),
    ("Cargo.toml", 'edition = "2021"', 'edition = "2024"', ["edition", "2021", "2024"]),
    ("settings.yaml", "retries: 5", "retries: 3", ["retries", "5", "3"]),
])
def test_changes_pair_same_setting_and_never_translate_literals(path, old, new, literals):
    result = build_comments(*change(path, [old], [new]))
    for key in ("en", "zh"):
        fact = result["facts"][path][key]
        assert all(f"`{token}`" in fact for token in [path, *literals])


def test_new_dependency_keeps_literal_name_and_version():
    result = build_comments(*change("package.json", [], ['"@org/extra": "~2.4.6",']))
    item, = result["items"]
    assert "`@org/extra`" in item["en"] and "`~2.4.6`" in item["zh"]


def test_config_never_quotes_arbitrary_values_or_pairs_distinct_keys():
    snapshot, plan = change("package.json", ['"a": "0.1.0"', '"secret_key": "0.5.4"'],
                            ['"b": "1.0.2"', '"secret_key": "1.2.3"', '"script": "run-dangerous-command"'])
    out = build_comments(snapshot, plan)
    assert "0.1.0" not in str(out) and "secret_key" not in str(out) and "dangerous" not in str(out)
    snapshot.patches["package.json"] = snapshot.patches["package.json"].replace('"a"', '"b"')
    assert "0.1.0" not in str(build_comments(snapshot, plan))


def test_scope_templates_protect_file_names_and_omit_restricted_contents():
    snapshot, plan = change("a`[link](url)\u202e.py", ["pass"], ["def run(): pass"])
    text = build_comments(snapshot, plan)["items"][0]["en"]
    assert text.startswith("`` a`[link](url)\\u202e.py ``")
    assert "\u202e" not in text
    snapshot, plan = change(".env", ["x"], ["def confidential(): pass"])
    assert "confidential" not in str(build_comments(snapshot, plan))
    plan["snapshot"] = dict(plan["snapshot"], head_sha="d" * 40)
    with pytest.raises(ValueError):
        build_comments(snapshot, plan)


def test_test_claim_and_conflict_use_signal_kinds_without_prose():
    snapshot, plan = change("lib.py", ["pass"], ["def branch(): pass"], body="I ran pytest")
    assert build_comments(snapshot, plan)["items"][0]["kind"] == "test"
    snapshot, plan = change("lib.py", ["pass"], ["<<<<<<< ours", "=======", ">>>>>>> theirs"])
    assert build_comments(snapshot, plan)["items"][0]["kind"] == "conflict"


def citation(snapshot, side, path, number):
    tools = ReadOnlyTools(snapshot)
    return tools.verify(tools.call("read_file", dict(side=side, path=path, start_line=number, end_line=number)))


@pytest.mark.parametrize("count", [1, 3])
def test_action_batch_needs_a_verified_read_for_every_file(count):
    paths = [f".github/workflows/build-{i}.yml" for i in range(count)]
    snapshots = [change(path, ["# build"], ["  - uses: vendor/tool@v2"])[0] for path in paths]
    snap = snapshots[0]
    for other in snapshots[1:]:
        snap.contents.update(other.contents)
        snap.files.extend(other.files)
        snap.patches.update(other.patches)
    snap.expected_files = count
    if count == 1:
        # Match the CLI fixture in which only the cited source line is a reliable witness.
        snap.files[0]["patch_sha256"] = "f" * 64
    files, signals = preflight(snap)
    refs = [dict(id="ev-" + s["id"], signal_id=s["id"], verdict="supported", snapshot=snap.identity, run_id="run",
                 citations=[citation(snap, "head", s["paths"][0], 1)])
            for s in signals if s["rule"] == "critical_config"]
    draft = dict(paths=paths, evidence_ids=[r["id"] for r in refs])
    plan = dict(files=files, signals=signals, snapshot=snap.identity, inventory="complete", evidence=refs,
                run_id="run", draft=[draft])
    result = build_comments(snap, plan)
    comment, = result["items"]
    assert all("`vendor/tool@v2`" in result["facts"][path]["en"] for path in paths)
    assert "`vendor/tool@v2`" in comment["en"] and "`vendor/tool@v2`" in comment["zh"]
    assert comment["evidence_ids"] == draft["evidence_ids"]
    if count > 1:
        assert "2 other workflows" in comment["en"]
        refs[-1]["citations"][0]["excerpt"] = "fiction"
        assert "2 other workflows" not in build_comments(snap, plan)["items"][0]["en"]


def test_risk_requires_a_verified_read_of_both_changed_lines():
    path = "src/Badge.tsx"
    before = "export function Badge({ count }) {"
    after = "export function Badge({ count }: { count?: number }) {"
    snapshot, plan = change(path, [before], [after])
    plan["draft"] = []
    reads = [citation(snapshot, "merge_base", path, 1), citation(snapshot, "head", path, 1)]
    plan["routing"] = dict(dispute=dict(focus="contract", status="check", paths=[path], citations=reads))
    comment = build_comments(snapshot, plan)["items"][0]
    assert comment["kind"] == "risk" and "`count?: number`" in comment["en"]
    assert "`Badge`" in comment["zh"] and not comment["evidence_ids"]
    reads[1]["excerpt"] = "bad reference"
    assert not build_comments(snapshot, plan)["items"]


def test_workspace_needs_direct_membership_and_matching_source_range():
    path = "tools/package-lock.json"
    snap, plan = change(path, [], ["{}"])
    plan["signals"] = [dict(id="s1", rule="new_nested_lockfile", paths=[path])]
    snap.contents["base", "package.json"] = '{\n"workspaces": ["tools"]\n}'
    cite = citation(snap, "base", "package.json", 2)
    plan["evidence"] = [dict(id="ev", signal_id="s1", verdict="supported", citations=[cite],
                             snapshot=snap.identity, run_id="run")]
    plan["draft"][0]["evidence_ids"] = ["ev"]
    item = build_comments(snap, plan)["items"][0]
    assert item["kind"] == "workspace" and "`tools` as a workspace" in item["en"]
    cite["commit_sha"] = "a" * 40
    other = build_comments(snap, plan)["items"][0]
    assert not other["evidence_ids"] and "workspace" not in other["en"]
    snap.contents["base", "package.json"] = '{\n"name": "tools",\n"workspaces": ["web"]\n}'
    plan["evidence"][0]["citations"] = [citation(snap, "base", "package.json", 2)]
    assert "workspace" not in build_comments(snap, plan)["items"][0]["en"]


@pytest.mark.parametrize(("key", "kinds", "tokens"), [
    ("autogpt", ["contract", "config", "scope"], ["next", "15.4.7", "15.4.8", "_GoogleDriveFileBase"]),
    ("hermes", ["workspace", "scope"], ["web", "package.json", "web/package-lock.json", "*.db", "cache/"]),
    ("goose", ["scope", "risk"], ["useMemo", "className?: string", "ChevronDown"]),
    ("django", [], []),
])
def test_pinned_public_examples(key, kinds, tokens):
    base = ROOT / "design/examples"
    row = json.loads((base / "m4/presets.json").read_bytes())[key][-1]
    directory = ROOT.parent / ".reviewpilot" / row["folder"]
    if not directory.is_dir():
        pytest.skip("Offline public capture not installed")
    plan = json.loads((base / "m35" / (row["name"] + ".json")).read_bytes())
    snapshot = load_snapshot(directory)
    original = deepcopy(plan)
    result = build_comments(snapshot, plan)
    assert original == plan
    assert list(result["facts"]) == [f["path"] for f in plan["files"]]
    assert [i["kind"] for i in result["items"]] == kinds
    for i, draft in enumerate(plan["draft"]):
        assert result["items"][i]["paths"] == draft["paths"]
        assert result["items"][i]["evidence_ids"] == draft["evidence_ids"]
    for lang in ("en", "zh"):
        text = "\n".join(i[lang] for i in result["items"])
        assert all(f"`{token}`" in text for token in tokens)
