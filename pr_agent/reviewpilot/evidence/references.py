"""Keep source selection and presentation separate. Only server-side reads become citations."""
import re
import unicodedata

from pr_agent.reviewpilot.runtime import Stop


def select_reads(ids, readings, *, required=(), exact=False):
    """Resolve in one tool packet. A model may select verified reads, never supply source coordinates."""
    if (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
            or len(ids) != len(set(ids)) or not set(required) <= set(ids) <= readings.keys()
            or (exact and ids != list(required))):
        raise Stop("invalid_reference")
    selected = [readings[i] for i in ids]
    if any(row.get("read_id") != i or row.get("verification") != "exact_match"
           for row, i in zip(selected, ids, strict=True)):
        raise Stop("invalid_reference")
    return selected


# ASCII identifier boundaries deliberately allow adjacent Chinese prose. A dotted name is
# not by itself a path, and the digits in l1_ratio are not a line number.
_LINE = re.compile(
    r"(?<![a-z0-9_])(?:[lr]|lines?\s*[:#]?\s*)\d+(?![a-z0-9_])"
    r"|(?:第\s*)?\d+(?:\s*[-~至]\s*\d+)?\s*行|行号\s*[:#]?\s*\d+"
    r"|[a-z_][\w.-]*:\d+(?::\d+)?(?![a-z0-9_])", re.ASCII | re.IGNORECASE
)
_FILE = re.compile(
    r"(?:[\w-]+)?\.(?:py[iw]?|pyx|js|[cm]?[jt]sx?|vue|svelte|java|scala|kt[s]?|cpp|cc|cxx|[ch]|hpp|cs|"
    r"go|rs|rb|php|swift|exs?|lua|sql|sh|bash|ps1|bat|mdx?|html?|css|scss|xml|json[cl]?|ya?ml|toml|"
    r"txt|csv|rst|diff|patch|ini|cfg|conf|lock|env|gitignore|mod|sum|proto|snap|gradle|zig|dart|asm)"
    r"(?![\w-])|(?<!\w)(?:Dockerfile|Makefile|Jenkinsfile)(?!\w)", re.ASCII | re.IGNORECASE
)
_UNSAFE = re.compile(r"[\\/\x00-\x1f#\x60]|</?[a-zA-Z!][^>]*>|[\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def has_locator(text):
    """Reject path/line claims in prose even next to otherwise valid symbols."""
    value = unicodedata.normalize("NFKC", text)
    return bool(_UNSAFE.search(value) or _LINE.search(value) or _FILE.search(value))
