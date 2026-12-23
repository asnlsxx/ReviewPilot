# Parcel Relay · two GitHub reviews

[PR #1 · replay handling](https://github.com/asnlsxx/reviewpilot-demo/pull/1#issuecomment-7997843087) · [PR #2 · time zones](https://github.com/asnlsxx/reviewpilot-demo/pull/2#issuecomment-7997705984) · [Workflow at the time of the review](https://github.com/asnlsxx/reviewpilot-demo/blob/caf3cb6a86d2a8a1ec305a80592f7a661c779bcf/.github/workflows/reviewpilot.yml)

These two exercises use fictional parcel data. The commits, model calls, GitHub comments and tests ran on GitHub Actions. The findings were planted in a public demo and the [three reviewer requests](https://github.com/asnlsxx/reviewpilot-demo/blob/caf3cb6a86d2a8a1ec305a80592f7a661c779bcf/review/requests.json) were supplied ahead of time. Neither exercise belongs to the independent benchmark.

## One review across two commits

Two carriers can both send event 23. The fix keeps those deliveries distinct while rejecting an exact retry. It also changes the way 18 renderers label events.

- **First commit [`5f8ebfd8`](https://github.com/asnlsxx/reviewpilot-demo/commit/5f8ebfd8b87a92dcdfeeb35a2e504405eb86acc9).** ReviewPilot read nine files, sampled 16 against a representative and folded one lockfile. The refund renderer was the only outlier. Pro compared the [original signature](https://github.com/asnlsxx/reviewpilot-demo/blob/8970846455f0eeaa0a6751db8795951ecfff1b3c/dispatch/views/refunded.py#L4) with the [new signature](https://github.com/asnlsxx/reviewpilot-demo/blob/5f8ebfd8b87a92dcdfeeb35a2e504405eb86acc9/dispatch/views/refunded.py#L5). Removing the USD default would break one-argument callers. The route used one Pro call with 1,673 input and 1,668 output tokens.
- **Second commit [`2278e3f0`](https://github.com/asnlsxx/reviewpilot-demo/commit/2278e3f0955d27e409904032be53ffe2e2d57731).** The [default is back](https://github.com/asnlsxx/reviewpilot-demo/blob/2278e3f0955d27e409904032be53ffe2e2d57731/dispatch/views/refunded.py#L5). The tests exercise [duplicate rejection](https://github.com/asnlsxx/reviewpilot-demo/blob/2278e3f0955d27e409904032be53ffe2e2d57731/tests/test_replay.py#L27) and the [one-argument refund call](https://github.com/asnlsxx/reviewpilot-demo/blob/2278e3f0955d27e409904032be53ffe2e2d57731/tests/test_replay.py#L52). The second lockfile left the PR. The same GitHub comment was updated in place. The first card remains in the [opening review summary](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51366065876).
- **Why the card is still yellow.** All three requests matched the new diff. The refund code changed and the inbox gained new evidence. A human still needs to recheck those files. Reusing the inbox analysis did not mark it reviewed.

![Imported V1 and V2 with the measured token comparison, two stale human decisions and three verified requests](../../design/images/parcel-relay.png)

## What the model reported

| Run | Engine | Input | Output | Total | Separate app tests |
| --- | --- | ---: | ---: | ---: | --- |
| [PR #1 · first review](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51366065876) | [`11045602`](https://github.com/asnlsxx/ReviewPilot/commit/11045602796b234164031aa41dcef25b64051aca) | 7,204 | 1,966 | 9,170 | [7 passed](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51363430788/job/158689385420) |
| [PR #1 · incremental](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51366603507) | [`11045602`](https://github.com/asnlsxx/ReviewPilot/commit/11045602796b234164031aa41dcef25b64051aca) | 1,726 | 34 | 1,760 | [13 passed](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51366603507/job/158700307414) |
| [PR #1 · same-head full control](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51366603507) | [`11045602`](https://github.com/asnlsxx/ReviewPilot/commit/11045602796b234164031aa41dcef25b64051aca) | 4,988 | 236 | 5,224 | Same test job |
| [PR #2 · focused change](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51365307672) | [`6b051b6e`](https://github.com/asnlsxx/ReviewPilot/commit/6b051b6e4f5dd724c3e81fd69a65e431749d1fe3) | 1,196 | 62 | 1,258 | [11 passed](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51365307672/job/158695843138) |

Both V2 plans used the same head, previous state and mechanical sampling. Incremental planning reused eight file judgments, sampled 17 files and sent only `tests/test_replay.py` for planning. The full control disabled file reuse. The incremental plan used 3,464 fewer tokens (66.31%). Both runs were billed. The comparison found matching file changes, human states and follow-up results, with no file scope differences. This is one paired observation. It does not measure review time or a general accuracy rate.

PR #2 was green. The bot pointed to [the tests](https://github.com/asnlsxx/reviewpilot-demo/blob/c7b63a1f2ef869e1f3c8b32550b8b56270fb9c47/tests/test_delay.py#L13) and asked for no changes.

## Recovery and verification

The [opening run](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51363430788) passed the application tests and stopped at GitHub capture with `invalid_token`. The original validator rejected long, dot-separated installation tokens. The [fix](https://github.com/asnlsxx/ReviewPilot/commit/6b051b6e4f5dd724c3e81fd69a65e431749d1fe3) accepts bounded bearer values and rejects embedded whitespace. Editing the description did not trigger a new run on the old merge preview. The owner [retried the identical application SHA](https://github.com/asnlsxx/reviewpilot-demo/actions/runs/51366065876) through the trusted default-branch workflow. The next push triggered the normal PR workflow automatically. No extra application commit was needed.

Each downloaded ZIP matched GitHub's SHA-256 digest. Each card matched its archived Markdown, and the preceding plan inside V2 matched the original V1 plan byte for byte. The [import command](README.md#import) restored both versions from V2 and the control separately. In the V2 archive, inspect `compare.json`, `review-plan.json`, `full-plan.json` and `previous/review-plan.json`. GitHub retains these artifacts for up to 90 days. The screenshot and this table remain available afterward.
