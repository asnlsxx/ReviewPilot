"""Small, closed set of single-file rewrite witnesses. No repository or PR specific rules."""
import ast
import io
import re
import tokenize


def changed(patch):
    hunk = False
    for line in patch.split("\n"):
        if line.startswith("@@ "):
            hunk = True
        elif hunk and line.startswith(("+", "-")):
            yield line


def versions(snapshot, path):
    sources = getattr(snapshot, "contents", {})
    old = sources.get(("merge_base", path))
    if old is None and snapshot.identity.get("merge_base_sha") == snapshot.identity.get("base_sha"):
        old = sources.get(("base", path))
    return old, sources.get(("head", path))


def _python(before, after):
    # Include comments and literal strings in lexical equality. AST alone loses pragmas.
    def tokens(text):
        skip = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT}
        return [(t.type, t.string) for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type not in skip]

    def parse(source):
        return ast.dump(ast.parse(source, type_comments=True))

    try:
        if parse(before) != parse(after):
            return
        old, new = tokens(before), tokens(after)
        if old == new:
            if any(k == tokenize.COMMENT and re.search(r"(?i)noqa|ignore|pragma|pylint|ruff:", v) for k, v in old):
                return
            return "Python 仅重排空白"
        keep = [t for t in old if not (t[0] == tokenize.COMMENT and
                                      re.fullmatch(r"#\s*noqa:\s*E501\s*", t[1], re.IGNORECASE))]
        if keep == new and before.count("\n") == after.count("\n"):
            return "只移除行长抑制"
    except (SyntaxError, ValueError, TypeError, RecursionError, tokenize.TokenError):
        return


_GO = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|`[^`]*`|"(?:\\.|[^"\\])*"|'
                 r"'(?:\\.|[^'\\])*'|\w+|<<=?|>>=?|:=|<-|[&|=<>!+*/%-]=|\+\+|--|&&|\|\||[^\t ]")


def _go(before, after):
    old, new = _GO.findall(before), _GO.findall(after)
    # Refuse local shadowing, existing uses of "any", or edits inside comments/literals.
    if "any" in old or "interface" not in old or "any" not in new:
        return
    out = []
    i = 0
    while i < len(old):
        if old[i:i + 3] == ["interface", "{", "}"]:
            out.append("any")
            i += 3
        else:
            out.append(old[i])
            i += 1
    if new == out:
        return "Go 空接口别名"


_RUST = re.compile(r'("(?:\\.|[^"\\])*")\s*,\s*([a-zA-Z_]\w*(?:\s*,\s*[a-zA-Z_]\w*)*)\s*,?\s*\)')
_PLACE = re.compile(r"(?<!\{)\{(:[^{}$]*)?\}(?!\})")


def _rust(before, after):
    counts = []
    def replace(match):
        text, names = match.groups()
        args = re.split(r"\s*,\s*", names)
        if len(args) != len(_PLACE.findall(text)) or re.search(r"\{\d|\$|\{\{", text):
            return match[0]
        counts.append(len(args))
        it = iter(args)
        return _PLACE.sub(lambda m: "{" + next(it) + (m[1] or "") + "}", text) + ")"

    # Accept only inline capture in known formatting macros, preserving all outside code.
    normalized = re.sub(r'(\b(?:format|println|eprintln|print|panic|format_args)!\(\s*)' + _RUST.pattern,
                        lambda m: m[1] + _RUST.sub(replace, m[0][len(m[1]):]), before)
    if counts and normalized == after:
        return "Rust 格式串" + ("多变量内联" if max(counts) > 1 else "单变量内联")


def witness(snapshot, path):
    suffix = path.rpartition(".")[2]
    if suffix not in {"go", "py", "rs"} or not getattr(snapshot, "contents", None):
        return
    before, after = versions(snapshot, path)
    if not before or not after or before == after or max(len(before), len(after)) > 450_000:
        return
    if suffix == "go":
        return _go(before, after)
    if suffix == "py":
        return _python(before, after)
    return _rust(before, after)
