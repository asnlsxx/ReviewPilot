"""Extract an independent PR observation from downloaded public pages, without copying review discussions."""

import argparse
import hashlib
import html
import json
import re
from pathlib import Path


def _extract(path, route):
    raw = path.read_bytes()
    page = raw.decode("utf-8")
    data, = re.findall(r'<script [^>]*type="application/json"[^>]*>(.*?)</script>', page, re.DOTALL)[-1:]
    return page, json.loads(data)["payload"][route], hashlib.sha256(raw).hexdigest()


def observe(pr_page, commits):
    page, layout, digest = _extract(pr_page, "pullRequestsLayoutRoute")
    pr = layout["pullRequest"]
    url, = re.findall(r'property="og:url" content="([^"]+)"', page)
    body, = re.findall(r'<clipboard-copy [^>]*data-dd-action-name="pr.description.copy_markdown" '
                       r'value="([^"]*)"', page)
    entry = {key: pr[key] for key in ("number", "title", "headSha", "baseSha", "commitsCount")}
    entry.update(url=html.unescape(url), body=html.unescape(body), page_sha256=digest)
    chain = []
    for path in commits:
        _, route, digest = _extract(path, "commitRoute")
        commit = route["commit"]
        chain.append(dict(url="https://github.com" + commit["url"], oid=commit["oid"],
                          parents=commit["parents"], page_sha256=digest))
    return dict(pull_request=entry, commits=chain)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("pr_page", type=Path)
    parser.add_argument("commits", nargs="+", type=Path, help="Commit pages from head backwards, excluding base")
    args = parser.parse_args()
    result = observe(args.pr_page, args.commits)
    with (args.snapshot / "github-pages.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
