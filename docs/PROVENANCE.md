# Project provenance

ReviewPilot is a fork of [The-PR-Agent/pr-agent at v0.51.0](https://github.com/The-PR-Agent/pr-agent/tree/e34269a5faca6de7c5ef29b0a8eee417ee3019d0). Its [MIT notice](../LICENSE) remains in the repository. The original installation and usage guide is available in the [upstream README](https://github.com/The-PR-Agent/pr-agent/blob/v0.51.0/README.md).

Three other projects informed design decisions. ReviewPilot implements its own checks, grouping, reviewer state, tools and UI. It does not vendor these projects, their prompts or their dependencies.

| Reference | License at review time | Influence |
| --- | --- | --- |
| [SlopGuard](https://github.com/Blue-B/slopguard/blob/main/LICENSE) | Contains the Commons Clause | Preflight and human disposition. No source copied. |
| [Fowlcon](https://github.com/block/fowlcon/blob/main/LICENSE) | Apache-2.0 | Separate repeated work from deviations in a reading plan. |
| [Shippie](https://github.com/mattzcarey/shippie/blob/main/LICENSE) | MIT | Ask narrow questions of repository context. |

The reports in `design/examples` document past development cases using public pull requests, including selected source excerpts and measurements. They are not a distributable corpus of repository snapshots. Original excerpts belong to their respective authors. Full PR captures, local databases, credentials and private workspaces are excluded. The demo's portable artifacts contain only its public example code and review data.

## Interactive examples

The Pages build serves a fixed set of seven revision packets for five public reviews from [web/showcase](../web/showcase). These include bounded patch previews and selected source lines needed to inspect the evidence. [Attribution and licenses](../web/showcase/THIRD_PARTY_NOTICES.txt) ship with the site. The demo replays previously recorded model results, including a Pro response. It does not reproduce the study or send data to a model provider. Review decisions and draft edits are local to the browser.

To reproduce the static build, run `npm ci`, `npm run build:pages` and `npm run test:pages` from `web/` with Chrome installed. The [deployment workflow](../.github/workflows/pages.yml) only uploads `web/dist-pages`. The [evaluation appendix](evaluation/README.md) includes separate, de-identified scoring data and the scope of offline verification.

## Historical security boundary

This fork retains upstream Git ancestry. A redacted scan found credential-shaped strings in old upstream configuration revisions from 2023. Those values are absent from the pinned base and the release tree. We have not tested them against any service. The history has not been rewritten. Treat historical revisions as untrusted and never use example credentials. New contributions and the separate demo repository are checked independently. Report sensitive findings privately, without posting values in issues.
