# ReviewPilot

**English** · [简体中文](README.zh-CN.md)

**Know what to read first in a large pull request.** ReviewPilot groups repetitive edits, keeps unusual changes in view, and remembers what you reviewed when the next commit arrives.

**[Try the workbench ↗](https://asnlsxx.github.io/ReviewPilot/)**　·　**[See the GitHub Actions review ↗](https://github.com/asnlsxx/reviewpilot-demo/pull/1#issuecomment-7997843087)**　·　[Explore the results](https://asnlsxx.github.io/ReviewPilot/#benchmark)

[![Reviewing a type change in Goose among 108 changed files. A file tree, diff and source evidence appear side by side.](design/images/workbench.png)](https://asnlsxx.github.io/ReviewPilot/#review/goose/1)

## Try a real review

- **[Goose · 108 files](https://asnlsxx.github.io/ReviewPilot/#review/goose/1)** — A React cleanup also changes a prop type. Inspect `ChevronDown.tsx`, then review `AgentHeader.tsx` to unlock batch acceptance for its peers. Outliers stay separate.
- **[Parcel Relay · two commits](https://asnlsxx.github.io/ReviewPilot/#compare/parcel/2)** — Follow a fix from missing tests to two new assertions. [One GitHub comment](https://github.com/asnlsxx/reviewpilot-demo/pull/1) tracks both pushes. [PR #2](https://github.com/asnlsxx/reviewpilot-demo/pull/2) shows a smaller fix with tests.
- **[Django](https://asnlsxx.github.io/ReviewPilot/#compare/django/2)** shows which decisions survived a push. **[AutoGPT](https://asnlsxx.github.io/ReviewPilot/#review/autogpt/1)** pairs a claim with the code it contradicts. **[Hermes](https://asnlsxx.github.io/ReviewPilot/#review/hermes/1)** turns lockfile evidence into an editable review comment.

The demo replays five public cases with selected diffs and recorded evidence. Decisions stay in your browser. The UI is in Chinese, with English and Chinese drafts. No account or API key required.

## How it works

![A pinned PR snapshot becomes a reading plan, verified evidence and a review history.](design/images/review-flow.svg)

Built on [PR-Agent](https://github.com/The-PR-Agent/pr-agent), `/review_plan` runs alongside upstream `/review`. Flash plans the reading order and can request bounded, read-only checks. Pro runs only when you ask. Each source quote is checked against the pinned revision. You decide what to accept, question or revisit.

## What we measured

**100 different public PRs across three studies.** Each row describes a separate set of PRs. Comparisons use the same snapshots within each study.

| Study | Question | Result |
| --- | --- | --- |
| V1 · 50 PRs | Does a second review repeat work? | Across 8 revision pairs, **58.02% fewer tokens** in total than full replanning. **0 incorrect carryovers** among 50 inherited decisions. |
| V2 · 20 PRs | Can a representative stand in for repeated edits? | **90/368 files** could share a review. All 22 labeled deviations stayed visible. One PR accounted for most of the gain. |
| V2.1 · 30 PRs | What could a reviewer safely skip? | **113/405 files (27.90%)** across 8 bulk changes. **26/26 deviations retained**. Two incorrect skips vs 95 for direct Flash. |
| V2.1 · same study | How often did it request unnecessary work? | **1/8** controls received an unfounded request and **0** were blocked, vs **4/8** and **4** blocks for direct Flash. **39/39** source quotes matched exactly. |

We retired automatic Pro escalation after Flash alone made the right call on 4/4 disputed cases vs 2/4 with escalation. The strongest use case is planning a review. V2.1 explicitly flagged only 3 of the 26 retained deviations, found 1/8 test gaps and fully identified 0/6 scope issues. Only 12/39 quotes supported the entire claim on their own. **Ready for review still needs a reviewer.**

[Methods, failure cases and offline recalculation](docs/evaluation/README.md) · [Live demo receipts](docs/actions/results.md)

## Run locally

Install Git, [uv](https://docs.astral.sh/uv/) and Node.js 22.14+ with npm.

```sh
git clone https://github.com/asnlsxx/ReviewPilot.git
cd ReviewPilot
uv sync --locked --python 3.12
```

On **Windows**, run `.\start-reviewpilot.cmd`. On **macOS or Linux**, run these commands.

```sh
npm ci --prefix web
npm run build --prefix web
uv run --locked python -m uvicorn pr_agent.reviewpilot.api:app --host 127.0.0.1 --port 8765 --workers 1
```

Open [the local workbench](http://127.0.0.1:8765). Keep it on loopback. To analyze a new public PR, set `DEEPSEEK_API_KEY` before starting. An optional read-only `GITHUB_TOKEN` raises GitHub rate limits. Live analysis sends selected PR content to DeepSeek. The CLI supports `--rules-only` to skip inference.

**GitHub Actions** · [Copy the workflow](docs/actions/reviewpilot.yml), pin a reviewed commit as `REVIEWPILOT_SHA` and add `DEEPSEEK_API_KEY` as an Actions secret. The example only accepts the owner's same-repository PRs. [Setup, trust boundaries and importing a saved plan →](docs/actions/README.md)

[MIT](LICENSE) · [Upstream history and design credits](docs/PROVENANCE.md) · [Demo source notices](web/showcase/THIRD_PARTY_NOTICES.txt)
