"""Bilingual, local review comments derived from pinned edits. No model prose is copied into a comment."""

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath

from unidiff import PatchSet
from unidiff.errors import UnidiffParseError

from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools, readable
from pr_agent.reviewpilot.preflight import _author_lines
from pr_agent.reviewpilot.store import _check_input

_NAME = r"[A-Za-z_$][\w$]{0,72}"
_VERSION = r"[~^v=<>]{0,2}\d{1,5}(?:\.\d{1,5}){0,3}(?:-[A-Za-z0-9.-]{1,20})?"
_SETTING = re.compile(
    rf"""["']?([@\w./-]{{1,80}})["']?\s*(?::|==|=)\s*["']?({_VERSION}|true|false)["']?,?"""
)
_ACTION = re.compile(r"-?\s*uses:\s*([\w./-]{1,90})@([\w.-]{1,64})")
_DECLARATION = re.compile(rf"(?:(?:export|public|default|async|abstract|pub)\s+)*"
                          rf"(class|function|func|fn|def|interface|trait|struct)\s+({_NAME})\b")
_BINDING = re.compile(rf"(?:const|let|var)\s+({_NAME})\s*=\s*({_NAME})\(")
_IMPORT = re.compile(rf"""import\s+({_NAME})\s*(?:,.*)?\bfrom\s+['"][^'"]+['"]""")
_SIGNATURE = re.compile(
    rf"(?:export\s+)?(?:default\s+)?function\s+({_NAME})\(\s*\{{\s*({_NAME})\s*\}}"
    rf"(?:\s*:\s*\{{\s*(\2\??:\s*{_NAME}(?:\[\])?)\s*\}})?\s*\)"
)
_KEY = re.compile(r"""["']?([a-zA-Z_][\w.-]{0,60})["']?\s*[:=]""")
_PRIVATE = re.compile(r"token|password|secret|api[-_]?key|private[-_]?key", re.IGNORECASE)
_ORIGIN = {"merge_markers": "conflict", "docs_contract": "contract", "packaging_artifacts": "artifacts",
           "new_nested_lockfile": "workspace", "critical_config": "config", "test_claim": "test"}


def _language(snapshot):
    # Count prose, not paths, fenced examples, issue templates or URLs. A terse title is a useful tie-breaker.
    text = "\n".join(_author_lines(snapshot.title + "\n" + snapshot.title + "\n" + snapshot.body))
    text = re.sub(r"https?://\S+|`[^`\n]*`|\b[\w./-]{1,256}/[\w./-]+", " ", text)
    han = len(re.findall(r"[\u3400-\u9fff]", text))
    words = len(re.findall(r"[a-zA-Z]{2,}", text))
    return "zh" if han >= 2 and han > words else "en"


def _code(token):
    """Keep an untrusted filename in one GitHub code span, including embedded backticks."""
    text = "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in token)
    if "`" not in text and text == text.strip():
        return f"`{text}`"
    fence = "`" * (1 + max(map(len, re.findall("`+", text)), default=0))
    return f"{fence} {text} {fence}"


@dataclass(frozen=True)
class _Fact:
    en: str
    zh: str
    tag: str = "file"
    # Literal before/after lines for linking a disputed contract to the arbitration reads.
    edits: tuple = ()


def _edits(snapshot, f):
    """Only pair lines within the same contiguous replacement, never across hunks or context."""
    path = f["path"]
    patch = snapshot.patches.get(path)
    if (not patch or f["acquisition"] != "complete" or not readable(path)
            or not readable(f.get("previous_path", path)) or len(patch) > 300_000
            or f["role"] in {"lockfile", "generated", "docs"}
            or hashlib.sha256(patch.encode()).hexdigest() != f["patch_sha256"]):
        return []
    changes = []
    try:
        for hunk in PatchSet(patch)[0]:
            removed, added = [], []
            for row in hunk:
                if row.is_added or row.is_removed:
                    text = row.value.strip()
                    if text and len(text) <= 300:
                        (added if row.is_added else removed).append(text)
                elif removed or added:
                    changes.append((removed, added))
                    removed, added = [], []
            if removed or added:
                changes.append((removed, added))
    except (ValueError, IndexError, UnidiffParseError):
        return []
    return changes


def _setting(line):
    match = _SETTING.fullmatch(line)
    return match.groups() if match and not _PRIVATE.search(match[1]) else None


def _replacement(path, old, new, f):
    if f["role"] == "config" or f["path"].endswith("requirements.txt"):
        if len(old) == len(new) == 1:
            left, right = _ACTION.fullmatch(old[0]), _ACTION.fullmatch(new[0])
            if left and right and left[1] == right[1] and left[2] != right[2]:
                a, b = _code("@".join(left.groups())), _code("@".join(right.groups()))
                return _Fact(f"{path} changes {a} to {b}.", f"{path} 将 {a} 改为 {b}。", "action")
        before = [v for line in old if (v := _setting(line))]
        after = [v for line in new if (v := _setting(line))]
        prior, counts = dict(before), Counter(k for k, _ in before + after)
        for name, value in after:
            if name in prior and counts[name] == 2 and prior[name] != value:
                tag = "version" if "." in value or value.startswith("v") else "key"
                return _Fact(f"{path} changes `{name}` from `{prior[name]}` to `{value}`.",
                             f"{path} 将 `{name}` 从 `{prior[name]}` 改为 `{value}`。", tag)
    if len(old) == 1 and len(new) == 1 and f["path"].endswith((".ts", ".tsx")):
        left, right = _SIGNATURE.match(old[0]), _SIGNATURE.match(new[0])
        if left and right and left.groups()[:2] == right.groups()[:2] and right[3] and right[3] != left[3]:
            if left[3]:
                return _Fact(f"{path} changes `{right[1]}` from `{left[3]}` to `{right[3]}`.",
                             f"{path} 将 `{right[1]}` 的 `{left[3]}` 改为 `{right[3]}`。", "type", (old[0], new[0]))
            return _Fact(f"{path} adds the type annotation `{right[3]}` to `{right[1]}`.",
                         f"{path} 为 `{right[1]}` 的参数新增了 `{right[3]}` 类型注解。", "type", (old[0], new[0]))
    left, right = _BINDING.match(old[0]), _BINDING.match(new[0])
    if left and right and left[1] == right[1] and left[2] != right[2]:
        tag = "hook" if all(re.match(r"use[A-Z]", m[2]) for m in (left, right)) else "call"
        return _Fact(f"{path} switches `{left[1]}` from `{left[2]}` to `{right[2]}`.",
                     f"{path} 将 `{left[1]}` 从 `{left[2]}` 改为 `{right[2]}`。", tag)
    return None


def _fact(snapshot, f):
    path = _code(f["path"])
    changes = _edits(snapshot, f)
    for old, new in changes:
        if old and new and (fact := _replacement(path, old, new, f)):
            return fact
    removed = {line for old, _ in changes for line in old}
    added = [line for _, new in changes for line in new if line not in removed]
    if PurePosixPath(f["path"]).name == ".gitignore":
        rules = [line for line in added if re.fullmatch(r"[\w.*?/-]{1,52}", line)]
        if rules:
            second = next((r for r in rules[1:] if r.endswith("/")), None)
            tokens = [_code(rules[0])] + ([_code(second)] if second else [])
            return _Fact(f"{path} adds {' and '.join(tokens)} to the ignore list.",
                         f"{path} 新增了 {' 和 '.join(tokens)} 两条忽略规则。" if second else
                         f"{path} 新增了忽略规则 {tokens[0]}。", "ignore")
    if f["role"] == "config":
        for line in added:
            if m := _ACTION.fullmatch(line):
                action = _code("@".join(m.groups()))
                return _Fact(f"{path} uses {action}.", f"{path} 引用了 {action}。", "action")
            if (setting := _setting(line)) and ("." in setting[1] or setting[1].startswith("v")):
                name, value = map(_code, setting)
                return _Fact(f"{path} sets {name} to {value}.", f"{path} 将 {name} 设为 {value}。", "version")
            if (m := _KEY.match(line)) and not _PRIVATE.search(m[1]):
                return _Fact(f"{path} edits the `{m[1]}` setting.", f"{path} 修改了配置项 `{m[1]}`。", "key")
    if f["role"] in {"source", "test"}:
        old_names = {m[2] for line in removed if (m := _DECLARATION.match(line))}
        for line in added:
            if (m := _DECLARATION.match(line)) and m[2] not in old_names:
                name = m[1] if m[1] in {"class", "interface", "struct", "trait"} else "function"
                return _Fact(f"{path} adds the {name} `{m[2]}`.", f"{path} 新增了 `{m[2]}` 的定义。", "decl")
        for line in added:
            if re.fullmatch(rf"{_NAME}\.{_NAME}\(.*\)", line):
                call = line.split("(")[0]
                return _Fact(f"{path} adds a call to `{call}`.", f"{path} 新增了对 `{call}` 的调用。", "invocation")
        retained = {m[1] for _, new in changes for line in new if (m := _IMPORT.match(line))}
        for old, _ in changes:
            for line in old:
                if (m := _IMPORT.match(line)) and m[1] not in retained:
                    return _Fact(f"{path} removes a default import of `{m[1]}`.",
                                 f"{path} 删除了 `{m[1]}` 的默认导入。", "import")
    if f["change"] == "added":
        if f["role"] == "lockfile":
            return _Fact(f"{path} is a new {f['added']:,}-line lockfile.",
                         f"{path} 是本次新增的锁文件，共 {f['added']:,} 行。")
        if f["role"] == "generated":
            return _Fact(f"{path} is a new generated file.", f"{path} 是本次新增的生成文件。")
        return _Fact(f"{path} is a new file.", f"{path} 是本次新增的文件。")
    if f["change"] == "removed":
        return _Fact(f"This removes {path}.", f"本次删除了 {path}。")
    if f.get("previous_path") and f["change"] == "renamed":
        old = _code(f["previous_path"])
        return _Fact(f"This renames {old} to {path}.", f"本次将 {old} 重命名为 {path}。")
    if f["acquisition"] != "complete":
        return _Fact(f"The full diff for {path} is unavailable.", f"未获得 {path} 的完整改动。")
    unit = "line" if f["added"] == 1 else "lines"
    return _Fact(f"{path} has {f['added']:,} {unit} added and {f['removed']:,} removed.",
                 f"{path} 新增 {f['added']:,} 行，删除 {f['removed']:,} 行。")


def _citations(snapshot, record):
    tools = ReadOnlyTools(snapshot)
    for citation in record.get("citations", []):
        try:
            args = {k: citation[k] for k in ("side", "path", "start_line", "end_line")}
            checked = tools.verify(tools.call("read_file", args))
            if all(citation.get(k) == v for k, v in checked.items() if k != "read_id"):
                yield checked
        except (KeyError, TypeError, ValueError):
            continue


def _workspace(snapshot, directory, citations):
    """A base manifest claim needs both explicit membership and the precise cited declaration."""
    for cite in citations:
        if (cite["side"], cite["path"]) != ("base", "package.json"):
            continue
        try:
            source = snapshot.contents["base", "package.json"].replace("\r\n", "\n")
            value = json.loads(source)["workspaces"]
            matches = list(re.finditer(r'"workspaces"\s*:\s*', source))
            if len(matches) != 1:
                continue
            match = matches[0]
            actual, end = json.JSONDecoder().raw_decode(source, match.end())
            members = value.get("packages") if isinstance(value, dict) else value
            if (actual == value and isinstance(members, list) and directory in members
                    and cite["start_line"] <= source.count("\n", 0, match.start()) + 1
                    and source.count("\n", 0, end) + 1 <= cite["end_line"]):
                return True
        except (ValueError, TypeError, KeyError, RecursionError):
            continue
    return False


def _comment(kind, path, fact, snapshot, citations, docs):
    name = _code(path)
    en, zh = fact.en, fact.zh
    if kind == "workspace":
        directory = str(PurePosixPath(path).parent)
        if _workspace(snapshot, directory, citations):
            sub = _code(directory)
            en = f"This adds {name}, and the base `package.json` already lists {sub} as a workspace."
            zh = f"根目录的 `package.json` 已将 {sub} 列为工作区，这次又新增了 {name}。"
        return (en + " Which install command needs the separate lockfile?",
                zh + "能贴一下需要这份独立锁文件的安装命令吗？")
    if kind == "contract":
        return ("The PR says it only changes docs, but " + en[:1].lower() + en[1:] +
                " Could you split out the code changes?",
                "PR 声明只改文档，但 " + zh + "能把代码改动拆到单独的 PR 吗？")
    if kind == "conflict":
        return (f"{name} adds merge conflict markers. Could you resolve the conflict before review?",
                f"{name} 新增了合并冲突标记。能先解决这处冲突吗？")
    if kind == "artifacts":
        return (en + " Could you leave the generated package metadata out of this PR?",
                zh + "能从这次提交里移除自动生成的打包元数据吗？")
    if kind == "test":
        return (en + " Could you link the test that covers this change and its result?",
                zh + "能给出覆盖这次改动的测试用例和运行结果吗？")
    if kind == "config":
        if fact.tag == "action":
            return (en + " Could you link the workflow run that checks this version?",
                    zh + "能贴一下使用这个版本的工作流运行记录吗？")
        if fact.tag == "version" and docs:
            return (en + " Could you move the version change to a separate PR?",
                    zh + "能把这次版本调整单独提一个 PR 吗？")
        return (en + " Could you share the command you used to check this configuration?",
                zh + "能贴一下验证这处配置时用的命令吗？")
    if kind == "risk":
        return (en + " Does the type check still pass for existing callers?",
                zh + "能附上现有调用方的类型检查结果吗？")
    if fact.tag == "ignore":
        return en + " Could you move these ignore rules to their own PR?", zh + "能把这组忽略规则单独提一个 PR 吗？"
    if fact.tag == "hook":
        return (en + " Could you isolate the hook change in its own commit?",
                zh + "能把这处 Hook 调整拆成单独的提交吗？")
    if fact.tag == "call":
        return (en + " Could you isolate this change in its own commit?",
                zh + "能把这处调用方式的调整拆成单独的提交吗？")
    if docs and fact.tag == "decl":
        return (en + " Could you move this to the PR that introduces the feature?",
                zh + "能把它放到对应的功能 PR 里吗？")
    return (en + " What part of this PR depends on that change?",
            zh + "这次 PR 的哪部分功能需要这处改动？")


def _workflow(paths, citations, fact, facts):
    """Use a shared version only if every grouped workflow has its own verified head line."""
    actions = {}
    for cite in citations:
        if (cite["side"] == "head" and cite["path"].startswith(".github/workflows/")
                and (match := _ACTION.fullmatch(cite["excerpt"].strip()))):
            path = cite["path"]
            action = _code("@".join(match.groups()))
            actions[path] = action
            if path in paths and facts[path].tag == "file":
                name = _code(path)
                facts[path] = _Fact(f"{name} uses {action}.", f"{name} 引用了 {action}。", "action")
    if set(actions) != set(paths) or len(set(actions.values())) != 1:
        return fact
    action = actions[paths[0]]
    name = _code(paths[0])
    count = len(paths) - 1
    if not count:
        if fact.tag == "action" and action in fact.en:
            return fact
        return _Fact(f"{name} uses {action}.", f"{name} 引用了 {action}。", "action")
    noun = "workflow" if count == 1 else "workflows"
    return _Fact(f"{name} and {count} other {noun} use {action}.",
                 f"{name} 等 {len(paths)} 个工作流都引用了 {action}。", "action")


def _contract_risk(snapshot, dispute, facts):
    if dispute.get("status") != "check" or dispute.get("focus") != "contract":
        return None
    for path in reversed(dispute["paths"]):
        if path not in facts or facts[path].tag != "type":
            continue
        before, after = facts[path].edits
        reads = {(c["side"], n, line.strip()) for c in _citations(snapshot, dispute) if c["path"] == path
                 for n, line in enumerate(c["excerpt"].split("\n"), c["start_line"])}
        prior = {"merge_base"}
        if snapshot.identity["base_sha"] == snapshot.identity["merge_base_sha"]:
            prior.add("base")
        edits = [line for hunk in PatchSet(snapshot.patches[path])[0] for line in hunk]
        if (any(r.is_removed and r.value.strip() == before and any((s, r.source_line_no, before) in reads
                for s in prior) for r in edits) and any(r.is_added and r.value.strip() == after
                and ("head", r.target_line_no, after) in reads for r in edits)):
            return path
    return None


def build_comments(snapshot, plan) -> dict:
    """Render the existing draft order and associations; never use free-form agent text as evidence."""
    files = _check_input(snapshot, plan)
    facts = {path: _fact(snapshot, f) for path, f in files.items()}
    evidence = {ev["id"]: ev for ev in plan["evidence"] if ev["verdict"] == "supported"
                and ev["snapshot"] == snapshot.identity and ev["run_id"] == plan["run_id"]}
    signals = {s["id"]: s for s in plan["signals"] if s["rule"] in _ORIGIN}
    docs = any(s["rule"] == "docs_contract" for s in signals.values())
    seen, items = set(), []
    risk = _contract_risk(snapshot, plan.get("routing", {}).get("dispute", {}), facts)

    def append(kind, paths, refs, cites):
        # One concrete example is easier to act on than a paragraph of file names.
        target = next((p for p in paths if facts[p].tag != "file"), paths[0])
        fact = _workflow(paths, cites, facts[target], facts) if kind == "config" else facts[target]
        en, zh = _comment(kind, target, fact, snapshot, cites, docs)
        items.append(dict(kind=kind, paths=paths, evidence_ids=refs, en=en, zh=zh))

    for draft in plan.get("draft", []):
        paths = list(draft["paths"])
        if not paths:
            paths = [next((p for p, f in files.items() if f["role"] == "source"), next(iter(files), ""))]
        if any(p not in facts for p in paths):
            continue
        refs, cites, bound = [], [], []
        for key in draft["evidence_ids"]:
            ev = evidence.get(key)
            if not ev or ev["signal_id"] not in signals:
                continue
            signal = signals[ev["signal_id"]]
            if set(paths).isdisjoint(signal["paths"]):
                continue
            bound.append(signal)
            verified = list(_citations(snapshot, ev))
            if verified and len(verified) == len(ev["citations"]):
                refs.append(key)
                cites.extend(verified)
        # Some requests (e.g. a missing test) intentionally have no verified code citation.
        if not bound:
            bound = [s for s in signals.values() if s["id"] not in seen
                     and (s["paths"] == draft["paths"] or s["paths"][:3] == draft["paths"])][:1]
        seen.update(s["id"] for s in bound)
        kind = _ORIGIN[bound[0]["rule"]] if bound else "scope"
        if paths == [risk] and kind == "scope":
            kind = "risk"
        append(kind, paths, refs, cites)
    if risk and not any(item["kind"] == "risk" for item in items):
        append("risk", [risk], [], [])
    return dict(language=_language(snapshot), items=items,
                facts={path: dict(en=fact.en, zh=fact.zh, tag=fact.tag) for path, fact in facts.items()})
