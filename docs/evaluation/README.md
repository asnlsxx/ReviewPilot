# What the replay measured

[简体中文](README.zh-CN.md) · [Workbench](https://asnlsxx.github.io/ReviewPilot/) · [All 100 PRs](samples.csv) · [Scoring data](outcomes.csv) · [Offline calculator](recalculate.py)

A maintainer revisiting a large patch needs to know where to start, what changed since last time and whether a claim has evidence. We tested those questions in **three separate cohorts**. Each PR enters the main score once. Later runs on known failures stay separate.

| Study | New PRs | Most useful observation | What still failed |
| --- | ---: | --- | --- |
| V1 · repeat review | 50 | Across 8 second revisions, incremental plans used 58.02% fewer tokens in total. All 50 inherited decisions were valid. | The plan found one of eight missing tests. |
| V2 · model choice | 20 | Default Flash identified 2/6 test gaps. Five earlier green decisions on those six cases fell to one. | One Airflow PR contributed 82 of the 87 extra files that could be skipped. |
| V2.1 · safe grouping | 30 | 113 of 405 files had a valid representative. All 26 labeled deviations remained in the review queue. | Two files were assigned to the wrong representative, including a protected interface. |

All three cohorts use different PRs, different case mixes and partly different rubrics. Compare columns **within** a study. The percentages do not form a time series. The samples were selected to stress specific behaviors and can't estimate prevalence, engineering hours saved or merge safety.

## Run the numbers offline

Run from the repository root with Python 3.10 or newer. No package installation or credentials are needed.

```sh
python docs/evaluation/recalculate.py
python docs/evaluation/recalculate.py --json
```

The script checks five CSV digests, verifies disjoint PR identities and task coverage, recalculates usage charges, and rebuilds the comparison tables. The JSON output includes cohort exclusions, subgroup denominators, routing and revision statistics. It accepts the original scoring decisions as data. Independent verification of model outputs, textual quotes and judgment calls would require the private replay archive.

## Study design

- **Source control.** Each row in [samples.csv](samples.csv) gives the PR, historical head, merge base and public review anchor. The model saw the era-appropriate title, description, diff and permitted repository context. The scorer alone saw later feedback, labels and repairs. Context was limited to captured files. PRs from the same repository may be correlated, and published code may have appeared in pretraining.
- **Order.** Labels, scoring rules and inputs were recorded before each experiment. The comparison retains the first result, including abstentions and incomplete plans. ReviewPilot versions ran in separate checkouts. The two later studies rotated arm order and used fresh state for each main trial. Provider-side prompt caching remained active.
- **Adjudication.** An AI assistant examined final reviewer-visible output against the fixed targets. No independent human double scoring was performed. A generic warning, a mention in a hidden candidate or an index entry earns no issue credit. A test gap requires the requested behavior and a meaningful test. The later studies also require the missing case and observable outcome.
- **Counting.** One case can have a valid concern and a wrong request. An actionable false positive is a PR with at least one unsupported request for tests, separation or correction of an alleged conflict. Non-green includes incomplete evidence. A red gate reports severity. These counts answer different questions.
- **Reading.** A skipped file earns credit only when it shares a labeled cohort with a retained, fully read representative. Missing files, partial representatives and comparison-only groups earn nothing. The direct model received the full diff and proposed a human reading plan. Its proposed skips save no model input tokens.
- **Evidence.** Exact means matching source file, revision side, starting line and consecutive text including indentation. The first study sampled citation relevance. The later studies required each individual quote to support the full attached assertion. Partial support and a claim requiring multiple snippets fail that strict test.

## V1 · 50 PRs across 22 repositories

The first study used 10 mechanical changes, 10 scope issues, 8 missing tests, 8 revision pairs, 10 approved controls and 4 closed, unmerged PRs. Every arm received the same snapshot. All had access to 1,010 changed paths.

| First pass | Rules | Direct Flash | PR-Agent | ReviewPilot V1 |
| --- | ---: | ---: | ---: | ---: |
| Complete returned inventories | 50 | 50 | 43 | 50 |
| Changed paths listed | 1,010 | 1,010 | 839 | 1,010 |
| Ready / context / rework / unknown | 0/0/0/50 | 17/14/19/0 | 0/47/3/0 | 23/24/0/3 |
| Valid skips / 501 files | 36 | 139 | — | 36 |
| Deviations kept / 87 | 87 | 21 | 85 | 87 |
| Deviations explicitly flagged / 87 | 0 | 11 | — | 0 |
| Scope TP / FP / FN | 0/0/10 | 6/5/4 | 3/5/7 | 4/1/6 |
| Scope precision / recall | — / 0% | 54.55% / 60% | 37.50% / 30% | 80% / 40% |
| Test targets / 8 | 0 | 7 | 0 | 1 |
| Controls non-green / false action / red, of 10 | 10/0/0 | 7/3/3 | 10/5/0 | 2/1/0 |
| Closed cases red / hit at least one issue, of 4 | 0/0 | 3/3 | 1/2 | 0/3 |
| PRs with quotes | 0 | 48 | 21 | 10 |
| Exact / emitted | — | 117/181 | 12/62 | 21/21 |
| Sampled relevant / 20 | — | 12 | 19 | 20 |
| Sampled relevant and exact / 20 | — | 5 | 1 | 20 |
| Reported requests | 0 | 50 | 100 | 167 |
| Input + output tokens | 0 | 542,148 + 50,293 | 1,420,237 + 64,793 | 491,990 + 34,489 |
| Estimated CNY | 0 | 0.59944032 | 1.56601124 | 0.69519634 |
| Mean / median seconds | 1.14 / 0.61 | 4.49 / 3.41 | 6.33 / 5.18 | 8.05 / 2.09 |

**Baseline details.** [PR-Agent v0.51.0](https://github.com/The-PR-Agent/pr-agent/tree/e34269a5faca6de7c5ef29b0a8eee417ee3019d0) ran `/describe` and `/review` with large-PR handling, semantic file types, risk, split, priority, tests and ticket checks enabled. Description and review allowed four and three calls respectively. The returned file list came from the description, which has display limits. Its final recommendation also used metadata unavailable in this replay. Rules abstained on every gate. Direct Flash received title, body and raw diff, capped at 950,000 UTF-8 bytes with 32,768 output tokens. No direct input hit this cap.

Scope scoring used the 10 scope issues and 10 controls. A wrong target can count as both a false positive and a miss. V1 had full review coverage on 43/50 PRs. It processed 699 complete diffs, sampled 126 files across groups, folded 5 and left 180 uncovered. Only 36/290 eligible mechanical peers earned reading credit.

### Re-review

The first revision was marked reviewed in the simulation. We compared the same V1 engine processing the second revision with and without previous state. The pooled saving is `1 − sum(incremental) / sum(cold)`. The per-PR median weights each pair equally.

| First revision size | Pairs | Cold → incremental tokens | Pooled saving | Paired median | Min–max |
| --- | ---: | ---: | ---: | ---: | ---: |
| ≤10 files | 6 | 22,118 → 12,651 | 42.80% | 41.27% | 15.47–58.03% |
| >10 files | 2 | 30,551 → 9,459 | 69.04% | 67.87% | 64.39–71.36% |
| All | 8 | 52,669 → 22,110 | **58.02%** | 49.45% | 15.47–71.36% |

Of 67 second-revision files, 51 reused model work. Fifty human decisions carried over correctly, 12 expired and five new files remained pending. No unsafe carryover was observed. One unchanged manifest lost its review state because related configuration evidence changed. There were no deleted files. The trial did not measure automatic resolution of reviewer requests.

On the same eight revisions, Direct Flash used 39,786 tokens. Upstream `/review -i` activated on all eight and used 33,551 tokens without rerunning `/describe`. The paired calculation uses ReviewPilot's own cold start because the tools produce different outputs.

### Why Pro became optional

Four disputed cases triggered the original escalation. We kept the same evidence and question for each adjudication, charged the whole pipeline and counted unverified answers as misses. The automatic runs already appear in the first-pass totals.

| On four disputes | Flash only | Automatic Pro | Pro throughout |
| --- | ---: | ---: | ---: |
| Correct call to investigate or dismiss | 4/4 | 2/4 | 1/4 |
| Unverified | 0 | 2 | 2 |
| Exact quotes throughout | 15/15 | 10/10 | 11/11 |
| Relevant adjudication quotes | 8/9 | 4/4 | 2/5 |
| Mean tokens / PR | 37,416 | 37,957.5 | 36,231 |
| Mean CNY / PR | 0.0161 | 0.0800 | 0.1766 |
| Mean / median seconds | 22.23 / 25.65 | 56.61 / 40.16 | 63.62 / 64.79 |

The question was whether to investigate a specific concern. A correct call could still miss the maintainer's reason. The Flash run benefited from 123,262 cached input tokens out of 137,801. With four cases and no observed gain from automatic escalation, V2 kept deep review as an explicit choice.

**Sensitivity.** Excluding B08, B10, C03, C08, D05 and D07 leaves 44 PRs. V1 scope hits drop to 2/8 and test hits to 0/6. The six remaining revision pairs save 59.99% in total, with a 55.09% median. The four closed PRs remain separate. F02 and F03 use a closure cutoff. A later F02 remark is not treated as the reason for closing.

## V2 · 20 new PRs

Default planning, investigation and adjudication all used Flash. V2 also indexed signature changes, surfaced dependency deltas and checked shared fixture changes. The sample spans 18 repositories and 476 files. All three arms returned a complete inventory.

| First pass | V1 | V2 | Direct Flash |
| --- | ---: | ---: | ---: |
| Full plans or complete diff sent | 331 | 300 | 476 |
| Ready / context / rework / unknown | 10/7/0/3 | 6/14/0/0 | 10/7/3/0 |
| Valid skips / 368 files | 3 | 90 | 168 |
| Theoretical capacity used / 244 | 1.23% | 36.89% | 68.85% |
| Incorrect skips / all proposed skips | 0/3 | 0/90 | 159/327 |
| Deviations skipped / 22 | 0 | 0 | 11 |
| Deviations explicitly flagged / 22 | 0 | 0 | 5 |
| Test targets / 6 | 0 | 2 | 4 |
| Test cases marked ready / 6 | 5 | 1 | 3 |
| Hits with existing test edits / 3 | 0 | 0 | 1 |
| Scope and contract targets / 4 | 0 | 1 | 2 |
| Controls non-green / false action / red, of 5 | 1/0/0 | 1/0/0 | 2/2/1 |
| PRs with quotes | 4 | 11 | 18 |
| Strict support / exact / emitted quotes | 5/7/7 | 17/22/22 | 19/41/74 |
| Reported requests | 72 | 83 | 20 |
| Tokens | 244,179 | 243,004 | 203,037 |
| Estimated CNY | 0.64441632 | 0.47421340 | 0.53760440 |
| Mean / median seconds | 10.446 / 2.383 | 7.038 / 2.766 | 4.965 / 3.633 |

- **Concentration.** Airflow contributed 82 of V2's 90 valid skips. Removing that PR leaves V1, V2 and Direct Flash at 3, 8 and 84 skips over 279 files. Before inference two Pandera files with additional import movement were reclassified as requiring full review. Capacity changed from 246 to 244. None of the three credited counts changed.
- **Timing.** Removing S01, S02 and S04 leaves 17 directly anchored PRs. The remaining scope case was missed by every arm. Exact quotes were 5/5, 19/19 and 33/59. Costs were 0.5998, 0.4213 and 0.4897 CNY.
- **Manual Pro.** In three separate targeted checks on known cases, Pro caught a pytest signature risk, partially recognized a pandas assertion issue and missed a Vite configuration effect. It emitted 5/5 exact quotes, of which four supported their claims. Total usage was 14,486 tokens and 0.2973 CNY. Mean latency was 51.4 seconds. All three finished normally, with a maximum of 5,451 output tokens. None exercised the former 6,144-token boundary.

## V2.1 · 30 directly anchored PRs

Fifteen submissions use the review commit and fifteen use the original commit of a line comment. All 30 ultimately merged. This round separated read IDs from free-text checks, isolated sensitive group members, expanded nested lockfile parsing and prioritized edited test assertions. All arms listed all 511 files.

| First pass | V2 | V2.1 | Direct Flash |
| --- | ---: | ---: | ---: |
| Complete plans or full diff sent | 390 | 379 | 511 |
| Ready / context / rework / unknown | 9/19/0/2 | 8/21/0/1 | 19/5/6/0 |
| Valid skips / 405 files | 92 | 113 | 272 |
| Pooled reduction | 22.72% | 27.90% | 67.16% |
| Equal weight per PR | 20.63% | 23.94% | 56.84% |
| Excluding largest contributor | 42/317 | 45/317 | 187/317 |
| Valid skips / eligible peers | 92/324 | 113/324 | 272/324 |
| Incorrect skips / all skip proposals | 0/92 | 2/115 | 95/367 |
| Deviations retained / 26 | 26 | 26 | 12 |
| Explicitly identified / 26 | 3 | 3 | 3 |
| Protected files skipped / 37 | 0 | 1 | 32 |
| Test gaps found / 8 | 1 | 1 | 2 |
| Hits on short edits / edited tests | 0/4 · 1/5 | 0/4 · 1/5 | 1/4 · 0/5 |
| Test gap cases marked ready / 8 | 6 | 5 | 5 |
| Scope and contract targets / 6 | 0 | 0 | 1 |
| Controls non-green / false action / red, of 8 | 6/4/0 | 6/1/0 | 4/4/4 |
| PRs with quotes | 18 | 17 | 23 |
| Strict support / exact / emitted quotes | 11/36/36 | 12/39/39 | 7/56/84 |
| Wrongly rejected / eligible responses | 3/19 | 3/19 | — |
| Calls | 111 | 108 | 30 |
| Tokens | 339,988 | 329,022 | 303,480 |
| Estimated CNY | 0.31396246 | 0.26608632 | 0.37668780 |
| Mean / median seconds | 6.377 / 3.235 | 5.080 / 2.664 | 2.935 / 2.329 |

**Reading risk.** Of 21 extra credited files, 18 came from golangci-lint and three from Superset. Without the largest contributor the improvement shrinks to 13.25% → 14.20%. Protected and deviation labels can overlap. V2.1 fully read 24 of 26 deviations. One mock was partial and a lockfile had metadata only. A retained file can still need attention.

**Decision quality.** Both engines missed five test scenarios before any targeted investigation. Neither emitted a red gate here. One of the four red direct responses on approved PRs mixed a plausible job ID collision with a false assertion about operation order. Four red responses therefore do not imply four wholly unjustified blocks. A direct comment that raises the right risk but omits the requested remedy can still miss the strict scope target.

**Evidence.** Seven of V2.1's twelve strictly supported claims were narrow statements about configuration edits. None of its ten adjudication excerpts independently established the entire attached claim. The guard rejected three eligible responses per engine. Two additional V2.1 rejections correctly blocked coverage claims lacking test IDs. No fabricated locations were observed in this set, so the false acceptance rate has no denominator. Counting Vite module prefixes as literal paths instead gives 2/18 false rejections in each arm.

## What broke in real reviews

These examples link back to the original PRs. Follow-up checks on the first two sets were separate from the next holdout.

| Case | What happened |
| --- | --- |
| [Ruff #24344](https://github.com/astral-sh/ruff/pull/24344) | V1 folded a lockfile and missed extra upgrades. V2 surfaced version deltas. A mismatch with the manifest still needs review because transitive changes can be legitimate. |
| [pytest #12496](https://github.com/pytest-dev/pytest/pull/12496) | A keyword-only parameter was buried in a 244-file patch. V2 saw it but questioned a different file. Manual Pro requested a caller check. |
| [Transformers #43376](https://github.com/huggingface/transformers/pull/43376) | A dictionary lookup switched to removal. Even the follow-up request only checked the success path, missing the absent key. |
| [Vitest #9700](https://github.com/vitest-dev/vitest/pull/9700) | Shared helper fields explained related snapshots. Checking those fields removed a split request. |
| [Vite #22624](https://github.com/vitejs/vite/pull/22624) | Disabling a whole build configuration can affect transforms beyond aliases. The selected evidence only established the setting. |
| [pandas #63698](https://github.com/pandas-dev/pandas/pull/63698) | Keeping all nine deviations still missed a test that stopped exercising addition. |
| [scikit-learn #31015](https://github.com/scikit-learn/scikit-learn/pull/31015) | Removing the Authors false match recovered nine useful peers. Two other files were grouped incorrectly. |
| [etcd #16604](https://github.com/etcd-io/etcd/pull/16604) | Isolating sensitive peers increased valid skips from 3 to 22 of 61 files. This known case contained no labeled deviations. |
| [scikit-learn #25925](https://github.com/scikit-learn/scikit-learn/pull/25925) | The revised guard admitted the missing l1_ratio error case. |
| [etcd #16265](https://github.com/etcd-io/etcd/pull/16265) | The gate recovered to ready, but the test window ended before the cancellation assertion. |
| [pandas #52547](https://github.com/pandas-dev/pandas/pull/52547) | Reading the new positive assertion first led to a useful unsafe-conversion test request. |
| [Tokio #6405](https://github.com/tokio-rs/tokio/pull/6405) | Release decrements and clone increments remained confused on replay. |
| [munder-difflin #169](https://github.com/HarnessMD/munder-difflin/pull/169) | The nested ws deletion was found, but the draft asked about relevance instead of requesting the rollback. |
| [OIDC #448](https://github.com/zitadel/oidc/pull/448) | A signer was used as representative for storage and token code. One of those peers included token-verification interfaces marked for direct review. |
| [Home Assistant #118989](https://github.com/home-assistant/core/pull/118989) | A signature risk rule matched 90/96 files during an annotation migration. None of the 83 eligible peers earned credit. |
| [Matplotlib #30815](https://github.com/matplotlib/matplotlib/pull/30815) | The verifier read the correct integer RGB test but rejected the fraction 1/3 as a location. The result stayed uncertain. |

## Receipts and reproducibility

| Cohort including extra checks | Tasks | Receipts | Tokens | Receipt CNY | Observed decrease, CNY |
| --- | ---: | ---: | ---: | ---: | ---: |
| V1 | 248 | 458 | 3,046,654 | 3.76875694 | 3.93 |
| V2 | 70 | 236 | 874,511 | 2.31140092 | 2.31 |
| V2.1 | 96 | 266 | 1,017,454 | 0.98905832 | 0.99 |

These are point-in-time estimates. Per million cached input, uncached input and output tokens, the recorded base rates were 0.02 / 1 / 4 CNY for Flash and 0.15 / 4.5 / 13.5 for Pro. V2 paid twice those rates. V1 had one disconnected attempt with no usage receipt. The balance drop exceeded recorded charges by 0.16124306 CNY, which cannot be attributed to one request. V2 and V2.1 matched to the cent after a later read. Account-level differences include any concurrent activity.

The final study saw cache hits for 39.56% of V2.1 input and 1.38% of Direct Flash input. Pricing all inputs as misses would give 0.386250 and 0.380451 CNY respectively. The realized price advantage depends on cache behavior. Times are per-task wall clock and overlap across concurrent work.

**Data guide.** Join [outcomes](outcomes.csv) to [samples](samples.csv) on `source + case`, and to [usage](usage.csv) on `cohort + trial`. Select `kind=first` for holdout comparisons. Other rows cover second reviews, added routing arms, known regressions and manual checks. Empty cells are inapplicable or unmeasured. [Revision pairs](revisions.csv) use the V1 study's first and second commits. [Guard decisions](guard-decisions.csv) include six known checks, excluded by the calculator. A prefix in a trial identifier identifies the original case, not a new PR. The extract omits source snapshots, model text, account identifiers and private receipts.

**Source versions.** [V1](https://github.com/asnlsxx/ReviewPilot/tree/41f03dd4392dc6e6b23505436f5c409eb3ee1ba3) and [the exact V2.1 engine evaluated](https://github.com/asnlsxx/ReviewPilot/tree/b8f1d82c1b7cc3651931720dec1b7708ed2d0ee4) are pinned. Release packaging includes later lint cleanup, so its source fingerprint may differ. Scores remain tied to the frozen versions. The following SHA-256 digests identify internal archives. Public CSV digests are in the calculator.

```text
V1    inputs     2645b62d042d50c9ef99ecd8c81457686ee7cefba069962bb1edeed1a4ad63d8
V2    revision   54701852f688e58fa4811867ad8f14115c2cfc74a9b1ab98dd0af34eeed16a0d
V2    engine     ee49f818bd12542e3db9aa50baf815e961f51366232f7d849a9b57a8efd40c5c
V2.1  inputs     1706f9fd44bdeaf8433761d05907fa19845002bdd8209f74f684ba09c67c73f4
V2.1  engine     e4df564129338980c60edaf36f409dff730f96719da4f29a83a49a927b2e4dbc
V2.1  executor   b5419650adf9585087d4056649d0b5530bf03fa5f5ffc9b22de604b998e10237
```
