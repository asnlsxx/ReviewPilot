# ReviewPilot

**A review workbench for large, AI-assisted pull requests.** Find the edit that breaks a pattern, check what the author claimed, and pick up where you left off after the next push.

[Live two-commit review](https://github.com/asnlsxx/reviewpilot-demo/pull/1) · [Tested control](https://github.com/asnlsxx/reviewpilot-demo/pull/2) · [Local setup](#run-locally) · [GitHub Actions](#run-in-github-actions) · [中文设计记录](design/README.md)

In a 108-file cleanup, most edits look alike. One component also changes the type of a prop. ReviewPilot groups identical edits, keeps that outlier in the reading queue, and links the finding to both versions of the source. The reviewer decides whether to accept the batch.

![ReviewPilot showing the Goose PR, representative files, the ChevronDown type change and verified source evidence](design/images/m46-goose.png)

| Review task | What to look for |
| --- | --- |
| [Pick up a revision](design/images/m46-django.png) | See which file judgments were reused, what the model read this time, and what you have personally reviewed. |
| [Check a claim](design/images/m46-autogpt.png) | Compare the author's exact docs-only statement with the changed production code. [Coverage details](design/images/m46-coverage.png) put incomplete patches first. |
| [Draft a response](design/images/m46-draft.png) | Select findings, edit a short English or Chinese comment and copy Markdown. The workbench keeps your edits local. |

## How a review works

```mermaid
flowchart TD
  A["Public GitHub PR · pinned base and head"] --> B["PR-Agent fork · CLI or trusted Action"]
  B --> C["Preflight · inventory, claims and missing patches"]
  C --> D["Group repeated edits · keep exceptions separate"]
  D --> E["Flash · plan only what still needs reading"]
  E --> F{"Specific unresolved risk?"}
  F -->|Yes| G["Bounded read-only tools · optional Pro review"]
  F -->|No| H["Validate references and coverage"]
  G --> H
  H --> I["ReviewPlan · file decisions and follow-ups"]
  I --> J["Local workbench or one GitHub card"]
  J -->|Next head| K["Recheck requests and invalidate changed files"]
  K --> D
```

| Project | Design choice in ReviewPilot | Boundary |
| --- | --- | --- |
| [PR-Agent](https://github.com/The-PR-Agent/pr-agent/tree/v0.51.0) | Fork at `v0.51.0`. Preserve the CLI, configuration and diff utilities. Add a separate `review_plan` command. | The original `review` remains available. The root Action now runs the pinned ReviewPilot checkout. |
| [SlopGuard](https://github.com/Blue-B/slopguard) | Use observable signals such as a docs-only promise contradicted by source edits. | No AI-authorship score or automatic closure. |
| [Fowlcon](https://github.com/block/fowlcon) | Show representative edits and exceptions before human batch acceptance. | Group at file level. No automatic splitting or dependency guarantees. |
| [Shippie](https://github.com/mattzcarey/shippie) | Investigate specific claims with bounded, read-only snapshot tools. | No shell, writes or arbitrary repository execution. Verify citations before display. |

## Compared with upstream PR-Agent

| Workflow | Upstream `/review` | ReviewPilot `review_plan` |
| --- | --- | --- |
| Main output | Review feedback and findings | A file-by-file reading plan, evidence and editable requests |
| Repeated changes | Inspect the prepared diff | Review a representative before accepting eligible peers. Exceptions stay pending. |
| New commits | Supports incremental review of new changes | Also carries forward individual decisions and rechecks explicit follow-ups against new evidence |
| Coverage | Reports diff limitations | Separates direct reads, reuse, sampling, planned folds and gaps from human progress |
| Delivery | Provider integrations and review comments | Local workbench, importable JSON and an opt-in GitHub card updated in place |

## Follow a live review

[Parcel Relay](https://github.com/asnlsxx/reviewpilot-demo) is a small Python application with a SQLite delivery inbox and a browser viewer. These are staged, reproducible PRs running on GitHub Actions. They are excluded from the independent benchmark.

1. [Carrier replay fix · PR #1](https://github.com/asnlsxx/reviewpilot-demo/pull/1) pairs a deduplication fix with 18 renderer edits. Check the changed refund signature, second lockfile and missing regression cases. The next commit addresses three [predeclared reviewer requests](https://github.com/asnlsxx/reviewpilot-demo/blob/main/review/requests.json). A second plan on that same head measures the cost of a full replan.
2. [Time-zone fix · PR #2](https://github.com/asnlsxx/reviewpilot-demo/pull/2) changes the delay calculation and adds regression tests. Check how much feedback a focused change receives.

**What happened on the second push?** The [same review card](https://github.com/asnlsxx/reviewpilot-demo/pull/1#issuecomment-7997843087) now links to two new assertions and confirms the lockfile left the diff. Eight file judgments were reused and 17 files were sampled. On this head, incremental planning used **1,760 tokens vs 5,224** for a full replan with the same sampling policy. Two files still need human review.

[View the revision comparison](design/images/parcel-relay.png) · [Run receipts and limitations](docs/actions/results.md) · [How the demo is wired](docs/actions/README.md)

## Run locally

Requires Git, Python 3.12, [uv](https://docs.astral.sh/uv/) and Node.js 22.14+ with npm.

```sh
git clone https://github.com/asnlsxx/ReviewPilot.git
cd ReviewPilot
uv sync --locked --python 3.12
```

**Windows** — Run `.\start-reviewpilot.cmd` to build the frontend and start the local service. **macOS / Linux** — Run the following from the checkout.

```sh
npm ci --prefix web
npm run build --prefix web
uv run --locked python -m uvicorn pr_agent.reviewpilot.api:app --host 127.0.0.1 --port 8765 --workers 1
```

Open [localhost:8765](http://127.0.0.1:8765). Keep the workbench on loopback. The current UI is in Chinese, with English and Chinese review drafts.

**Try a saved review without model charges.** Download and extract the entire `reviewpilot-<head SHA>` artifact linked from a demo card. From the checkout, run the command below with the actual path and digest shown on that card. Refresh History. The second revision bundle includes the preceding review. Only import artifacts from trusted runs.

```sh
uv run --locked python -m pr_agent.reviewpilot.import_plan PATH/review-plan.json --sha256 PLAN_SHA256
```

Historical case studies include reports and screenshots. Large source captures and private workbench databases are excluded from Git. A fresh checkout can import the demo or analyze a public PR directly.

**Live analysis** sends PR text and selected code to DeepSeek. Set `DEEPSEEK_API_KEY` in your local environment and optionally supply a read-only `GITHUB_TOKEN` for rate limits. Use `--rules-only` for a local rules pass without model calls. Fetching a PR URL still contacts GitHub.

```sh
uv run --locked pr-agent --pr_url https://github.com/asnlsxx/reviewpilot-demo/pull/2 --json-output plan.json review_plan
```

## Run in GitHub Actions

Copy the [caller workflow](docs/actions/reviewpilot.yml) to `.github/workflows/reviewpilot.yml` in a public personal repository. Set the Actions variable `REVIEWPILOT_SHA` to a reviewed 40-character commit from this fork and set `DEEPSEEK_API_KEY` as an Actions secret. The workflow uses GitHub's ephemeral token. It checks out only the pinned engine in the review job. The sample accepts only same-repository PRs opened and updated by the owner.

The [composite action](action.yaml) runs the local Python package and verifies the recorded engine SHA. Portable captures and a paid full-replan comparison are both opt-in. Read the [trust and retention notes](docs/actions/README.md) before enabling either.

## Evaluation and limits

[Evaluation protocol](design/evaluation.md) · [Recorded case studies](docs/milestones/m46.md) · [JSON contract](design/contracts/reviewpilot.v1.schema.json)

The independent study will compare rules alone, a general model, configured upstream PR-Agent and ReviewPilot. No independent scores are available yet. Token differences in the demo apply to that revision alone. A verified quote proves the text exists at the cited revision. Test assertions in a patch and passing test runs are reported separately.

## License

[MIT](LICENSE). This fork preserves The PR Agent's notice and history. See [provenance and scope](docs/PROVENANCE.md) for the design references and historical scan boundary.
