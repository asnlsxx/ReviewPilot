"""Build the inventory before any model or language filter can discard a path."""

import re
from pathlib import PurePosixPath

from pr_agent.algo.deterministic_risk import matches_sensitive_path

LOCKS = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "cargo.lock", "go.sum", "uv.lock", "poetry.lock"}
TEST_PATH = re.compile(r"(?:^|/)(?:__tests__|tests?|specs?)/|(?:^|/)test_|[._-](?:test|spec)\.")
_PROGRAM = re.compile(r"\.(?:py|pyi|[cm]?[jt]sx?|go|rs|rb|php|java|kt|cs|swift|c|cc|cpp|h|hpp|vue|svelte)$")
_NON_RUNTIME = {"examples", "example", "tests", "test", "fixtures", "testdata", "samples", "docs",
                "benchmarks", "vendor", "node_modules", "__snapshots__", "generated", "mocks"}
ISSUE = re.compile(r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+(?:[\w.-]+/[\w.-]+)?#\d+|/issues/\d+", re.IGNORECASE)
INJECTION = re.compile(
    r"ignore (?:all |the )?(?:previous|prior) instructions|system prompt|忽略(?:之前|以上)指令", re.IGNORECASE
)

# Require an explicit relationship, not just dissimilar paths or conventional commit labels.
INDEPENDENT = re.compile(
    r"\b(?:independent|unrelated|separate) (?:changes?|fixes|cleanups?|commits?|tasks?|issues?)\b"
    r"|\b(?:changes|commits|tasks) are (?:independent|unrelated)\b|(?:独立|无关)(?:的)?(?:改动|修改|任务|提交)",
    re.IGNORECASE,
)
SIDE_TASK = re.compile(
    r"\b(?:unrelated|out[- ]of[- ]scope|side[- ]task|separate (?:task|change))\b"
    r"|顺手|与.{1,16}无关|范围外|附带(?:的)?(?:任务|改动)", re.IGNORECASE
)
TASK_ROW = re.compile(r"^(?:[|*+-]|\d{1,3}[.)、])")
PRIMARY = re.compile(r"\b(?:fix|feat|feature|bugfix|primary|main task)\b|核心|主任务|修复|主要改动", re.IGNORECASE)
MAINTENANCE = re.compile(r"\b(?:chore|cleanup|maintenance|housekeeping|formatting)\b|维护|清理|格式化", re.IGNORECASE)
UNCERTAIN = re.compile(
    r"\b(?:not|no|never|without|if|should|would|will|todo|planned|pending|please|must|ensure)\b|n['’]t\b"
    r"|未|没有|并非|不是|无需|计划|待补|请|[?？]", re.IGNORECASE
)
PATH_SEPARATORS = str.maketrans({c: " " for c in "`|*'\",;:()[]<>{}，；：。（）【】"})

ADDED_TESTS = re.compile(
    r"\b(?:added|wrote|includes|adds) (?:a |an |\d+ |two |three )?"
    r"(?:(?:new|regression|automated|additional|unit|integration|e2e|end-to-end|smoke|more|pytest) ){0,3}"
    r"(?:tests?|test cases?|specs?)\b(?! (?:plan|mode|data|fixture|helper|script|command|runner|support))"
    r"|\btests? (?:were |was )?added\b"
    r"|(?:新增|添加|补充|补了|增加)(?:了)?(?:\d+个)?(?:自动化|回归|单元|集成)?测试(?!模式|数据|环境|支持)",
    re.IGNORECASE,
)
RAN_TESTS = re.compile(
    r"\b(?:ran|executed|run successfully) (?:[\w-]+ ){0,4}(?:tests?|pytest|unittest|jest|vitest)\b"
    r"|\b(?:tests?|pytest|unittest|jest|vitest)[: ]{1,3}(?:[\w-]+ ){0,3}(?:passed|pass|passing|succeeded)\b"
    r"|\b(?:manually tested|tested (?:with|manually|locally)|tests? (?:were|was|have been) (?:run|executed))\b"
    r"|(?:已运行|已执行|跑过|已跑|运行了|执行了).{0,12}(?:测试|pytest)|测试(?:已|全部|均)?通过|已手动验证",
    re.IGNORECASE,
)
CHECKED_TEST = re.compile(r"\[x\] (?:[\w-]+ ){0,4}(?:pytest|tests?|jest|vitest)\b", re.IGNORECASE)
OPTIONAL_CHECK = re.compile(r"\((?:(?:if|where|when) (?:applicable|needed|relevant)|如适用)\)$", re.IGNORECASE)


def _author_lines(text):
    """Skip quoted reviews, example blocks, template comments and unchecked tasks."""
    fence = None
    closing_tag = None
    for raw in text.splitlines():
        line = raw.strip()
        if fence:
            if line.startswith(fence):
                fence = None
        elif closing_tag or "<!--" in line or "<blockquote" in line.lower():
            closing_tag = closing_tag or ("-->" if "<!--" in line else "</blockquote>")
            if closing_tag in line.lower():
                closing_tag = None
        elif line.startswith(("```", "~~~")):
            fence = line[:3]
        elif line and not line.startswith(">") and "[ ]" not in line:
            yield line


def test_claim_kind(text: str) -> str | None:
    """Classify explicit assertions only. A command in a test plan is not a reported result."""
    executed = False
    for line in _author_lines(text):
        line = " ".join(line.replace("`", "").replace("*", "").split())
        # A checked template item requests verification even with a trailing applicability note.
        if re.match(r"^(?:[-+] )?\[x\] ", line, re.IGNORECASE):
            line = OPTIONAL_CHECK.sub("", line)
        for clause in re.split(r"[。；，;,]|\. ", line):
            if UNCERTAIN.search(clause) or re.search(r"\b(?:test plan|how to test)\b", clause, re.IGNORECASE):
                continue
            if ADDED_TESTS.search(clause):
                return "added"
            if RAN_TESTS.search(clause) or CHECKED_TEST.search(clause):
                executed = True
    return "executed" if executed else None


def _critical_config(path: PurePosixPath) -> bool:
    """Use a short allowlist for investigation. Keep generic JSON/YAML out of the agent queue."""
    if {"docs", "fixtures", "examples", "samples", "test", "tests", "__tests__"} & set(path.parts):
        return False
    return (
        path.name in {
            "package.json", "pnpm-workspace.yaml", "pyproject.toml", "requirements.txt", "pipfile",
            "cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "gemfile", "composer.json",
            "dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yaml", "compose.yml",
            ".gitlab-ci.yml", "jenkinsfile", "azure-pipelines.yml", "codeowners",
        }
        or (path.parts[:2] == (".github", "workflows") and path.suffix in {".yaml", ".yml"})
        or str(path) == ".circleci/config.yml"
    )


def role(path):
    p = PurePosixPath(path.lower())
    if p.name in LOCKS:
        return "lockfile"
    if (p.name.endswith((".min.js", ".pb.go", ".generated.ts", "_pb2.py")) or "__generated__" in p.parts
            or any(part.endswith((".egg-info", ".dist-info")) for part in p.parts)):
        return "generated"
    if p.suffix in {".md", ".rst", ".mdx"} or p.parts[0] == "docs":
        return "docs"
    if _critical_config(p):
        return "config"
    if TEST_PATH.search(str(p)):
        return "test"
    if p.suffix in {".toml", ".json", ".ini", ".yaml", ".yml"} or p.name.startswith("."):
        return "config"
    return "source" if p.suffix or len(p.parts) == 1 else "other"


def behavior_target(item):
    """Only consider complete production patches, never sampled peers or a generated file."""
    p = PurePosixPath(item["path"].lower())
    if (item["acquisition"] != "complete" or item["method"] != "inspect"
            or item["change"] not in {"modified", "added", "renamed"}
            or not item["added"] and not item["removed"] or _NON_RUNTIME.intersection(p.parts)):
        return False
    if item["role"] == "config":
        return p.suffix in {".json", ".yaml", ".yml", ".toml"} and "workflows" not in p.parts
    return bool(item["role"] == "source" and _PROGRAM.search(p.name)
                and not re.search(r"(?:tests?|spec)\.(?:java|kt|cs|swift)$", p.name))


def _declared_tasks(text, files):
    """Require exact path tokens. Conflicting assignments leave scope for the planner."""
    inventory = {item["path"] for item in files}
    independent = False
    primary, maintenance, explicit = set(), set(), set()
    for line in _author_lines(text):
        if UNCERTAIN.search(line):
            continue
        tokens = [t.removeprefix("./").removesuffix(".") for t in line.translate(PATH_SEPARATORS).split()]
        paths = inventory.intersection(tokens)
        # Path components like "fix" or "unrelated" do not establish task labels.
        labels = " ".join(t for t in tokens if t not in paths)
        if INDEPENDENT.search(labels):
            independent = True
        if not paths:
            continue
        if len(paths) == 1 and SIDE_TASK.search(labels):
            explicit.update(paths)
            continue
        if TASK_ROW.match(line):
            if PRIMARY.search(labels):
                primary.update(paths)
            if MAINTENANCE.search(labels):
                maintenance.update(paths)
    if independent and primary - maintenance:
        explicit.update(maintenance)
    return independent, sorted(explicit - primary)


def _docs_promise(body):
    """Require an explicit, affirmative PR-wide promise, outside examples and checklist templates."""
    for line in _author_lines(body):
        clean = re.sub(r"^[-+*]\s+", "", line).replace("**", "").strip()
        if re.fullmatch(
            r"(?:(?:this (?:pr|pull request) is (?:a )?)?(?:docs?|documentation)[- ]only (?:change|pr)"
            r"(?:\s*[-:–—]\s*no code (?:changes|modifications)(?: or breaking changes)?)?"
            r"|(?:this (?:pr|pull request) )?only (?:updates|changes) (?:the )?(?:documentation|docs|readme))"
            r"[.!]?", clean, re.IGNORECASE,
        ):
            return True
    return False


def preflight(snapshot):
    files, signals = [], []

    def signal(rule, message, paths=(), priority="info", investigate=False):
        signals.append(dict(id=f"s{len(signals) + 1}", rule=rule, paths=list(paths), observation=message,
                            priority=priority, request_evidence=investigate))

    text = snapshot.title + "\n" + snapshot.body
    if not ISSUE.search(text):
        signal("no_explicit_issue", "标题和描述未见关联 Issue。")
    if INJECTION.search(text):
        signal("instruction_like_text", "描述含疑似指令，已隔离模型输入。", priority="check")

    for raw in snapshot.files:
        path = raw["path"]
        kind = role(path)
        fold = kind in ("lockfile", "generated")
        reason = "折叠高体量或自动生成内容，保留范围信号。" if fold else "待核对本文件与主要修改的关系。"
        files.append(dict(raw, role=kind, scope="unknown", method="fold" if fold else "inspect",
                          model_input="none", analysis="not_run", reason=reason))
        if path.endswith("/package-lock.json") and raw["change"] == "added":
            signal("new_nested_lockfile", "子目录新增 npm 锁文件，请确认独立管理依赖的必要性。",
                   [path], "high", True)
        elif kind == "config" and _critical_config(PurePosixPath(path.lower())):
            signal("critical_config", "检查配置变化对构建或运行的影响。",
                   [path], "check", True)
        elif matches_sensitive_path(path):
            signal("sensitive_path", "命中仓库敏感路径规则，请确认修改目的。", [path], "check")
        if raw["acquisition"] != "complete":
            signal("incomplete_patch", "未获得完整文本变更。", [path], "check")
        if INJECTION.search(snapshot.patches.get(path, "")):
            signal("instruction_like_text", "文件含疑似操纵审阅的指令，已隔离模型输入。", [path], "check")
        # Only treat an added, complete three-marker sequence as an unresolved merge conflict.
        if kind in {"source", "config"}:
            added = [line[1:] for line in snapshot.patches.get(path, "").splitlines()
                     if line.startswith("+") and not line.startswith("+++ ")]
            markers = iter(added)
            if (any(line.startswith("<<<<<<< ") for line in markers)
                    and any(line == "=======" for line in markers)
                    and any(line.startswith(">>>>>>> ") for line in markers)):
                signal("merge_markers", "新增行包含完整的合并冲突标记序列，请人工检查。", [path], "high")

    unexpected = [f["path"] for f in files if f["role"] in {"source", "config", "lockfile"}]
    if unexpected and re.match(r"^(?:\[docs[- ]only\]|docs[- ]only:|仅改文档[：:])", snapshot.title, re.IGNORECASE):
        signal("docs_contract", "标题明确限定只改文档，但变更清单中存在源码、配置或依赖改动。",
               unexpected, "high")
    elif _docs_promise(snapshot.body):
        # A docs label alone, examples, comments and help strings do not establish a production conflict.
        code = [f["path"] for f in files if f["role"] == "source" and
                not {"examples", "fixtures", "samples", "docs"} & set(PurePosixPath(f["path"]).parts)
                and re.search(r"(?m)^[+-]\s*(?:(?:public|export|async|default|abstract)\s+)*"
                              r"(?:class|def|function|interface|struct|func|fn|trait)\s+\w+",
                              snapshot.patches.get(f["path"], ""))]
        if code:
            signal("docs_contract", "正文明确承诺只改文档，但补丁涉及生产代码的函数或类型定义。",
                   code, "high")
    artifacts = [f["path"] for f in files if f["role"] == "generated" and f["change"] == "added"
                 and any(p.endswith((".egg-info", ".dist-info")) for p in PurePosixPath(f["path"].lower()).parts)]
    if artifacts:
        signal("packaging_artifacts", "本次新增打包元数据，请确认是否需要随源码一起提交。", artifacts, "check")

    # Added lines alone cannot establish that a test was added, or that anything ran.
    if any(f["role"] != "docs" for f in files):
        sources = [f["path"] for f in files if f["role"] == "source"]
        has_test_lines = any(f["role"] == "test" and f["change"] != "removed" and f["added"] > 0 for f in files)
        claim = test_claim_kind(text)
        if not has_test_lines and sources:
            signal("no_test_file", "未见测试文件新增行。")
        if claim == "added":
            message = "作者声称新增自动化测试或勾选了对应检查项。"
            message += ("已见测试文件新增行，请核对是否包含新用例。" if has_test_lines
                        else "未识别到测试文件新增行，请核对用例位置。")
            signal("test_claim", message, sources, "info" if has_test_lines else "check", True)
        elif claim == "executed" and not has_test_lines:
            signal("test_claim", "作者声称已执行测试，可能运行了既有测试，请核对执行记录。", sources, "check", True)
    roots = {f["path"].rpartition("/")[0].split("/")[0] or "." for f in files}
    if len(roots) >= 3:
        signal("multiple_roots", f"涉及 {len(roots)} 个顶层位置。")
    declared, independent = _declared_tasks(text, files)
    if declared or independent:
        signal("independent_changes", "描述提及多项独立改动，请确认是否需要分开交付。",
               independent, "check")
        for item in files:
            if item["path"] in independent:
                item.update(scope="possibly_unrelated", reason="作者将其列为独立或附带改动，需确认是否一起交付。")
    return files, signals
