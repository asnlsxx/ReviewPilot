# Running the ReviewPilot Action

The [example caller](reviewpilot.yml) targets an owner-operated public repository on GitHub.com. It intentionally ignores forks, other contributors, reruns by other actors and events other than PR open and push. This is a narrowly scoped demonstration, not a general-purpose bot for untrusted contributors.

1. Choose a reviewed commit on [the ReviewPilot branch](https://github.com/asnlsxx/ReviewPilot/commits/reviewpilot). Set its 40-character hash as the repository variable `REVIEWPILOT_SHA`.
2. Add a repository Actions secret named `DEEPSEEK_API_KEY`. GitHub provides its own short-lived workflow token. No personal token is needed.
3. Commit the example caller to `.github/workflows/reviewpilot.yml` on the default branch. Adjust the base branch filter if necessary. Open a PR from another branch of the same repository using the owner's account.
4. Check the run summary for the engine commit. The review step reads the PR as data from GitHub. It installs dependencies from the engine lockfile and runs the checked-out Python package. The reviewed branch is never checked out or executed in the job that has model access. Run application tests in a separate, read-only job without secrets.

The caller needs read access to contents and actions plus permission to write PR comments. If your repository requires read-only automation, set `post-comment: 'false'` and remove comment write permission. The run still produces a summary and artifact. Do not use this workflow on private material. Selected PR data goes to DeepSeek.

## Replay a two-commit review

The [Parcel Relay caller](https://github.com/asnlsxx/reviewpilot-demo/blob/main/.github/workflows/reviewpilot.yml) pins the engine by literal SHA, enables `portable` and `compare-full`, and supplies an approved JSON checklist from the base branch only for the opening review. The checklist simulates a reviewer asking for two regression tests and the removal of an extra lockfile. It does not claim those requests were discovered by a model. The model still runs the same planner and conditional investigation as the CLI.

- Wait for the opening run to succeed before pushing a new head. The second run uses the event's prior SHA to select the previous, successful, owner-triggered artifact from this workflow, repository and branch. The adapter checks PR identity and engine fingerprint, then replays the capture and decisions in fresh SQLite databases.
- A portable artifact includes the public PR capture, approved decisions and prior reviews. Enable this only for content you are authorized to redistribute. No SQLite database or runtime secrets are uploaded. If a previous run or capture is missing, the action fails explicitly. The replay chain is bounded to 12 revisions.
- The optional full control is another paid analysis of the **same** PR head with the same previous state. It keeps mechanical sampling enabled and turns off incremental reuse. Compare total billed input and output tokens in `compare.json`. A matched follow-up demonstrates a file or assertion change. Check the independent tests job to see whether the code ran successfully.
- One comment owned by `github-actions[bot]` is created or updated. The action checks the current head before writing. Stale runs cannot intentionally replace the new review, and duplicate anchors stop publication.

### If the opening review fails

The demo also supports an owner-initiated recovery on `main`. Open **Actions → ReviewPilot → Run workflow**. Supply the number of an open, single-commit PR and the complete head SHA. The action checks both against GitHub. Application tests run separately on the PR event. The recovery job runs the trusted engine from the default branch and never executes the PR branch.

On the next push the action checks the previous artifact against a successful run of the same workflow. A normal PR run must match the head branch and commit. A recovery run must come from the default branch and its run title must bind the PR number and exact prior SHA. Both paths validate the repository, actor, artifact name, captured PR identity, plan, decisions and engine fingerprint. The [run receipts](results.md) show both paths. The minimal example caller above omits dispatch and demo policies.

## Import

Download the artifact from a trusted run, extract it and use the command in the comment. `--sha256` verifies the primary JSON against the card. The importer checks the source inventory, quoted lines and revision history, and rebuilds local state without opening an external database. If the artifact omits the capture, importing needs GitHub access to the same PR revision. Keep the entire folder structure. GitHub's artifact retention applies, up to 90 days here.

If you already have a different local history for the same PR, import into a fresh directory with `--home PATH` and start the workbench with `REVIEWPILOT_HOME` set to that directory. Only import downloads from a reviewed workflow.
