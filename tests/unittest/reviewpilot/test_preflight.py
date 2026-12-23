"""Coverage for deterministic scope, test and configuration signals. No model is called."""

from types import SimpleNamespace

import pytest

from pr_agent.reviewpilot import preflight as rules


def scan(body, *paths, title="", extra=()):
    files = [dict(path=p, change="modified", added=2, removed=1, acquisition="complete") for p in paths]
    return rules.preflight(SimpleNamespace(title=title, body=body, files=files + list(extra), patches={}))


@pytest.mark.parametrize("body", [
    "Independent cleanups\n| bugfix | `app.py` |\n| chore | `tools/a.js` |",
    "Two separate changes\n1. Primary: app.py\n2. Maintenance: ./tools/a.js.",
    "两项独立的任务\n- 修复：app.py\n- 清理：tools/a.js",
    "Unrelated cleanup in tools/a.js.",
    "- Unrelated fix: tools/a.js",
    "顺手格式化了 `tools/a.js`。",
    "Out-of-scope: [tools/a.js](https://example.org/diff)",
])
def test_explicit_task_relationship_identifies_only_the_named_file(body):
    files, signals = scan(body, "app.py", "tools/a.js", "a.js")
    assert [f["scope"] for f in files] == ["unknown", "possibly_unrelated", "unknown"]
    signal, = [s for s in signals if s["rule"] == "independent_changes"]
    assert signal["paths"] == ["tools/a.js"]
    assert not signal["request_evidence"]


@pytest.mark.parametrize("body", [
    "Fix startup\n- fix: app.py\n- chore: tools/a.js",
    "These are not independent changes\n- fix: app.py\n- cleanup: tools/a.js",
    "Two independent changes\n- fix: app.py\n- chore: a.js",
    "Two unrelated fixes\n- fix: app.py\n- fix: tools/a.js",
    "Separate changes\n- fix: app.py\n- chore: tools/a.js\n- feature: tools/a.js",
    "Separate changes\n- fix: app.py\n- cleanup: vendor/tools/a.js",
    "tools/a.js is not unrelated to this change",
    "Is tools/a.js out of scope?",
    "Unrelated changes in app.py and tools/a.js",
    "> unrelated: tools/a.js\n```\nunrelated: tools/a.js\n```",
    "<!-- Unrelated: tools/a.js -->",
    "",
])
def test_ambiguous_or_unbound_tasks_never_override_model_scope(body):
    files, _ = scan(body, "app.py", "tools/a.js", "scripts/b.py")
    assert all(f["scope"] == "unknown" for f in files)


@pytest.mark.parametrize("claim,kind", [
    ("Added a regression test for the parser.", "added"),
    ("Adds unit tests. I ran pytest locally.", "added"),
    ("新增了回归测试", "added"),
    ("Tests were added", "added"),
    ("- [x] Added unit tests for the feature (if applicable)", "added"),
    ("* [X] Added regression tests (when needed)", "added"),
    ("All tests pass", "executed"),
    ("I ran `npm test`.", "executed"),
    ("No tests added, but I ran the existing tests.", "executed"),
    ("- [x] `pytest -q`", "executed"),
    ("已执行单元测试", "executed"),
])
def test_claim_is_a_question_with_source_paths_only(claim, kind):
    assert rules.test_claim_kind(claim) == kind
    _, signals = scan(claim, "app.py", "pkg/api.py", "README.md", "client/yarn.lock", "logo.generated.ts")
    signal, = [s for s in signals if s["request_evidence"]]
    assert signal["rule"] == "test_claim"
    assert signal["paths"] == ["app.py", "pkg/api.py"]
    assert ("新增自动化测试" if kind == "added" else "已执行测试") in signal["observation"]


@pytest.mark.parametrize("body", [
    "## Test plan\n- [ ] All tests passed\n- [ ] Added regression tests",
    "How to test: run pytest",
    "Tests: `pytest -q`",
    "Tests run: none",
    "- [ ] Added unit tests for the feature (if applicable)",
    "- [x] No tests were added (if applicable)",
    "<blockquote>\n<li>Added tests in upstream release</li>\n</blockquote>",
    "Ensure tests pass before merging.",
    "I didn't run tests and no tests were added",
    "Will add tests in a follow-up.",
    "No tests ran",
    "尚未执行测试，下周计划新增回归测试。",
    "<!--\n- [x] Ran pytest\n-->\n> All tests passed\n~~~\nAdded tests\n~~~",
    "Added a test plan",
    "Added support for test mode",
    "Added a manual test case",
    "",
])
def test_plan_or_negative_claim_does_not_trigger_investigation(body):
    assert rules.test_claim_kind(body) is None
    _, signals = scan(body, "src/router.go")
    assert not any(s["request_evidence"] for s in signals)


@pytest.mark.parametrize("path", ["test_api.py", "pkg/api_test.go", "src/api.spec.ts", "tests/api.rs"])
def test_visible_test_lines_still_need_verification_if_author_claims_new_cases(path):
    _, signals = scan("Added regression tests", "api.rs", path)
    claim, = [s for s in signals if s["rule"] == "test_claim"]
    assert claim["request_evidence"]
    assert claim["priority"] == "info"
    assert not any(s["rule"] == "no_test_file" for s in signals)


def test_visible_test_changes_do_not_trigger_execution_check():
    _, signals = scan("Ran pytest", "api.py", "tests/api.py")
    assert not any(s["rule"] in {"no_test_file", "test_claim"} for s in signals)


def test_documentation_only_does_not_request_test_evidence():
    _, signals = scan("Added tests", "docs/tests/usage.md", "tests/README.md")
    assert not any(s["rule"] in {"no_test_file", "test_claim"} for s in signals)


@pytest.mark.parametrize("change,removed", [("removed", 4), ("modified", 2), ("renamed", 0)])
def test_deletions_and_metadata_only_renames_are_not_test_additions(change, removed):
    item = dict(path="tests/old.py", change=change, added=0, removed=removed, acquisition="complete")
    _, signals = scan("", "README.md", title="Added tests", extra=[item])
    claim, = [s for s in signals if s["rule"] == "test_claim"]
    assert claim["paths"] == []
    assert claim["request_evidence"]


def test_each_critical_file_has_exactly_one_evidence_request_and_locks_have_their_own_rule():
    critical = [".github/workflows/test_api.yml", "pkg/package.json", "go.mod", "Dockerfile", "pyproject.toml"]
    lock = dict(path="pkg/package-lock.json", change="added", added=100, removed=0, acquisition="complete")
    files, signals = scan("Build updates", *critical, extra=[lock])
    assert all(f["role"] == "config" and f["scope"] == "unknown" for f in files[:-1])
    assert files[-1]["method"] == "fold"
    assert [(s["rule"], s["paths"]) for s in signals if s["request_evidence"]] == [
        *(("critical_config", [p]) for p in critical), ("new_nested_lockfile", [lock["path"]]),
    ]


@pytest.mark.parametrize("path", [
    ".gitignore", "data/settings.json", "docs/package.json", "tests/fixtures/package.json",
    "examples/pyproject.toml", "client/package-lock.json", "package-lock.json", ".github/workflows/README.md",
])
def test_generic_configuration_and_existing_locks_do_not_spend_agent_budget(path):
    _, signals = scan("", path)
    assert not any(s["request_evidence"] for s in signals)
