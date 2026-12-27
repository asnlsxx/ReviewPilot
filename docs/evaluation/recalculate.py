"""Recompute the published aggregates offline with Python 3.10+.

The CSVs contain frozen decisions and counts. The script checks arithmetic, sample
membership and file integrity. It never runs a model or reads the private archives.
"""

import argparse
import csv
import hashlib
import io
import json
import statistics
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
DIGESTS = {
    "samples.csv": "2f3763a98e75026063765ac447034f338aca8135e684d121874b4112b3e94e40",
    "revisions.csv": "fd6a47d97354abdb589f10ece6d52094beb05679706e997b4ad5f62e6805556a",
    "outcomes.csv": "0dab63ac5b68ffa100b43fb08a74d58bc97ddb87de46f380b1ac12c8ebdf727b",
    "guard-decisions.csv": "607781a1d55cdd61ff4658a1acf332ede497ba21e44a63b79c493e8d754b5044",
    "usage.csv": "6b29fe9fb999f3a2549b84b4d8ca8acab82bbeb92a13096b94692dfff66987f7",
}
ARMS = {
    "v1": ("rules", "direct", "native", "auto"),
    "v2": ("v1", "v2", "direct"),
    "v21": ("v2", "v21", "direct"),
}
# Each rate is in 0.01 CNY per million tokens. Order: cached, uncached, output.
RATES = {"deepseek-flash": (2, 100, 400), "deepseek-v4-pro": (15, 450, 1350)}


def read(name):
    data = (FOLDER / name).read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != DIGESTS[name]:
        raise ValueError(f"Unexpected input: {name}")
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def total(rows, field):
    return sum(int(item[field]) for item in rows if item[field])


def verify_costs(outcomes):
    usage = defaultdict(Counter)
    for receipt in read("usage.csv"):
        rates = RATES[receipt["model"]]
        inp, hit, out = (int(receipt[field]) for field in ("input", "cached", "output"))
        assert 0 <= hit <= inp
        price = hit * rates[0] + (inp - hit) * rates[1] + out * rates[2]
        key = (receipt["cohort"], receipt["trial"])
        usage[key].update(
            input=inp, cached=hit, output=out, calls=int(receipt["calls"]), price=price * int(receipt["factor"])
        )
    for row in outcomes:
        counts = usage.pop((row["cohort"], row["trial"]), Counter())
        assert all(counts[field] == int(row[field]) for field in ("input", "cached", "output", "calls"))
        assert counts["price"] == Decimal(row["cny"]) * 100_000_000
    assert not usage


def spend(rows):
    return {
        "tasks": len(rows),
        "calls": total(rows, "calls"),
        "input": total(rows, "input"),
        "cached": total(rows, "cached"),
        "output": total(rows, "output"),
        "tokens": total(rows, "input") + total(rows, "output"),
        "receipt_CNY": format(sum(Decimal(r["cny"]) for r in rows), ".8f"),
        "mean_ms": round(statistics.mean(int(r["ms"]) for r in rows), 2),
        "median_ms": statistics.median(int(r["ms"]) for r in rows),
    }


def rate(num, den):
    return round(num * 100 / den, 4) if den else None


def mechanical(rows):
    out = {"files": total(rows, "files"), "potential": total(rows, "potential")}
    for field in (
        "exceptions",
        "exceptions_retained",
        "exceptions_skipped",
        "explicit_hits",
        "explicit_false",
        "protected",
        "protected_skipped",
        "skipped",
        "credited",
        "incorrect",
    ):
        if any(r[field] for r in rows):
            out[field] = total(rows, field)
    if "credited" not in out:
        return out
    assert out["credited"] + out["incorrect"] == out["skipped"]
    leader = min(rows, key=lambda r: (-int(r["credited"]), r["case"]))
    rest = [r for r in rows if r is not leader]
    out.update(
        reduction_pct=rate(out["credited"], out["files"]),
        realized_pct=rate(out["credited"], out["potential"]),
        macro_pct=round(100 * statistics.mean(int(r["credited"]) / int(r["files"]) for r in rows), 4),
        top=leader["case"],
        without_top_pct=rate(total(rest, "credited"), total(rest, "files")),
    )
    return out


def subgroup(rows, prefix):
    return [r for r in rows if r["case"].startswith(prefix)]


def evaluate(rows, cohort):
    mech, scope, tests, clean = (subgroup(rows, p) for p in ("ABCE" if cohort == "v1" else "MSTG"))
    out = spend(rows)
    out.update(
        complete=total(rows, "complete"),
        paths=total(rows, "listed"),
        gates=dict(Counter(r["gate"] for r in rows)),
        testing={"hit": total(tests, "target_hit"), "n": len(tests), "green": sum(r["gate"] == "ready" for r in tests)},
        clean={
            "action_fp": total(clean, "action_fp"),
            "n": len(clean),
            "red": sum(r["gate"] == "rework" for r in clean),
            "non_green": sum(r["gate"] != "ready" for r in clean),
        },
        mechanical=mechanical(mech),
        cited=sum(int(r["quotes"]) > 0 for r in rows),
        quotes=total(rows, "quotes"),
        exact=total(rows, "exact"),
    )
    if any(r["full"] for r in rows):
        out["full"] = total(rows, "full")
    if cohort == "v1":
        rejected = subgroup(rows, "F")
        out["scope"] = {
            "tp": total(scope, "scope_hit"),
            "fp": total(scope + clean, "scope_fp"),
            "fn": len(scope) - total(scope, "scope_hit"),
        }
        out["closed"] = {"red": sum(r["gate"] == "rework" for r in rejected), "hit": total(rejected, "target_hit")}
        out["sample"] = {f: total(rows, f) for f in ("checked", "related", "related_exact")}
    else:
        out["scope"] = {"hit": total(scope, "target_hit"), "n": len(scope)}
        out["strict_support"] = total(rows, "support")
        out["rejections"] = total(rows, "rejected")
    if cohort == "v21":
        out["short_hits"] = total([r for r in tests if r["case"] in ("T01", "T02", "T05", "T08")], "target_hit")
        out["changed_tests_hits"] = total([r for r in tests if r["case"] >= "T04"], "target_hit")
    elif cohort == "v2":
        out["changed_tests_hits"] = total([r for r in tests if r["case"] in ("T02", "T03", "T04")], "target_hit")
    return out


def revision_stats(pairs):
    cold, inc = total(pairs, "cold"), total(pairs, "incremental")
    savings = [100 * (1 - int(p["incremental"]) / int(p["cold"])) for p in pairs]
    return {
        "pairs": len(pairs),
        "cold": cold,
        "incremental": inc,
        "saving_pct": rate(cold - inc, cold),
        "median_pct": round(statistics.median(savings), 4),
        "min_pct": round(min(savings), 4),
        "max_pct": round(max(savings), 4),
        **{
            k: total(pairs, k)
            for k in ("files_v2", "reused", "inherited", "stale_correct", "pending_correct", "unsafe_inheritance")
        },
    }


def reproduce():
    if not __debug__:
        raise SystemExit("Run without -O to enable verification")
    samples = read("samples.csv")
    assert len(samples) == len({s["pr"].casefold() for s in samples}) == 100
    roster = {(s["cohort"], s["case"]): s for s in samples}
    assert len(roster) == len(samples)
    outcomes = read("outcomes.csv")
    assert len(outcomes) == len({(r["cohort"], r["trial"]) for r in outcomes}) == 414
    assert total(outcomes, "calls") == 960
    assert all((r["source"], r["case"]) in roster for r in outcomes)
    verify_costs(outcomes)
    result = {}
    for cohort, arms in ARMS.items():
        all_rows = [r for r in outcomes if r["cohort"] == cohort]
        ids = {k for (stage, k) in roster if stage == cohort}
        main = [r for r in all_rows if r["kind"] == "first"]
        assert len(main) == len(ids) * len(arms)
        scores = {"holdout": {}, "all_tasks": spend(all_rows)}
        for arm in arms:
            rows = [r for r in main if r["arm"] == arm]
            assert {r["case"] for r in rows} == ids
            assert all(r["files"] == roster[cohort, r["case"]]["files"] for r in rows)
            scores["holdout"][arm] = evaluate(rows, cohort)
            kept = [r for r in rows if roster[cohort, r["case"]]["binding"] != "timeline"]
            if len(kept) != len(rows):
                scores.setdefault("no_timeline", {})[arm] = evaluate(kept, cohort)
                if cohort == "v1":
                    # Citation sampling was frozen on the original 50, with no replacement.
                    del scores["no_timeline"][arm]["sample"]
        for kind in ("manual", "regression"):
            subset = [r for r in all_rows if r["kind"] == kind]
            if subset:
                scores[kind] = spend(subset)
        result[cohort] = scores
    v1 = result["v1"]
    pairs = read("revisions.csv")
    assert len(pairs) == 8
    for p in pairs:
        later = {r["arm"]: r for r in outcomes if r["kind"] == "second" and r["case"] == p["case"]}
        for arm, metric in (("auto", "incremental"), ("full", "cold")):
            assert int(p[metric]) == int(later[arm]["input"]) + int(later[arm]["output"])
        assert int(p["files_v2"]) == sum(int(p[k]) for k in ("inherited", "stale_correct", "pending_correct"))
    v1["revisions"] = {
        "all": revision_stats(pairs),
        "small": revision_stats([p for p in pairs if int(p["files_v1"]) <= 10]),
        "large": revision_stats([p for p in pairs if int(p["files_v1"]) > 10]),
        "no_timeline": revision_stats([p for p in pairs if roster["v1", p["case"]]["binding"] != "timeline"]),
    }
    for arm in ("single", "auto", "pro"):
        subset = [r for r in outcomes if r["arm"] == arm and r["routing_target"]]
        assert len(subset) == 4
        v1.setdefault("routing", {})[arm] = {
            **spend(subset),
            "correct": sum(r["routing_target"] == r["routing_result"] for r in subset),
            "quotes": total(subset, "quotes"),
            "exact": total(subset, "exact"),
            "routing_quotes": total(subset, "routing_quotes"),
            "routing_related": total(subset, "routing_related"),
        }
    for arm in ("rules", "direct", "native", "auto", "full"):
        subset = [r for r in outcomes if r["kind"] == "second" and r["arm"] == arm]
        assert len(subset) == 8
        v1.setdefault("second", {})[arm] = spend(subset)
    guards = read("guard-decisions.csv")
    assert len(guards) == 51
    for arm in ("v2", "v21"):
        subset = [r for r in guards if r["task"].endswith("-" + arm) and not r["task"].startswith("known-")]
        counts = Counter(r["classification"] for r in subset)
        denominator = counts["pass"] + counts["false_reject"]
        result["v21"].setdefault("guard", {})[arm] = {
            **counts,
            "eligible": denominator,
            "false_reject_pct": rate(counts["false_reject"], denominator),
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit the full breakdown")
    if parser.parse_args().json:
        print(json.dumps(reproduce(), indent=2))
    else:
        results = reproduce()
        print("Verified 100 PRs, 414 outcomes and 960 receipts aggregated by task and model.")
        for stage, scores in results.items():
            print(f"{stage} | candidate | tasks | credited / mechanical files | exact / quotes | tokens")
            for name, row in scores["holdout"].items():
                m = row["mechanical"]
                print(
                    f"{stage} | {name} | {row['tasks']} | {m.get('credited', 'n/a')} / {m['files']} | "
                    f"{row['exact']} / {row['quotes']} | {row['tokens']}"
                )
        p = results["v1"]["revisions"]["all"]
        print(f"Re-review: {p['cold']} -> {p['incremental']} tokens ({p['saving_pct']:.2f}% saved)")
