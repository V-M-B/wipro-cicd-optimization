"""Phase 6 analysis: paired, bootstrapped headline table for every optimization stage, from cipro data.

Reads `experiments/results/cipro.sqlite` strictly read-only (SQLite URI `mode=ro`) and uses cipro's own metric
and pricing code (`cipro.metrics.run_metrics`, `cipro.metrics.load_pricing`, `cipro.logs.cache_hit_rate`,
`cipro.classify`). Nothing in the output is typed by hand.

Outputs (a new JSON file per run; old ones are never overwritten):
  experiments/results/phase6-analysis-<UTCstamp>.json     every pair, every exclusion, every statistic, the seed
  docs/phase-results/phase-6-results.md                   generated Markdown (overwritten on each run)
  docs/dissertation/figures/fig6..fig9-phase6-*.svg/.png  figures (matplotlib; SVG-only fallback without it)

Usage (from the repository root):
  python scripts/analyze_experiment.py                       # stats + markdown + JSON; SVG-only figures
  experiments/notebooks/.venv/Scripts/python scripts/analyze_experiment.py   # same, plus PNG figures (Windows)

The figure environment (PLAN.md requires SVG and PNG) is a local venv, git-ignored:
  python -m venv experiments/notebooks/.venv
  experiments/notebooks/.venv/Scripts/python -m pip install matplotlib==3.11.2      (Windows)
  experiments/notebooks/.venv/bin/python -m pip install matplotlib==3.11.2          (Linux/macOS)

Options: --db PATH, --resamples N (default 10000), --seed N (default 20261125), --no-figures.

Statistics use the standard library only (random.Random with a fixed seed), so results are identical with or
without numpy/matplotlib installed. The Wilcoxon signed-rank test is reported only if scipy is importable.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import sqlite3
import statistics
import sys
import time
import tomllib
from collections import defaultdict
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools/cipro/src"))
from cipro.classify import OVERHEAD  # noqa: E402
from cipro.logs import cache_hit_rate  # noqa: E402
from cipro.metrics import RunMetrics, load_pricing, percentile, run_metrics, ts  # noqa: E402

BASELINE = "ci-baseline.yml"
# (key, round, workflow, column label)
STAGES = [
    ("cache", "a", "ci-cache.yml", "+ Cache"),
    ("parallel", "b", "ci-parallel.yml", "+ Parallel/Shard"),
    ("tia", "a", "ci-optimized.yml", "+ TIA"),
    ("ephemeral", "e", "ci-ephemeral.yml", "+ Ephemeral"),
]
STAGE_DESC = {
    "cache": "dependency + Docker layer caches",
    "parallel": "cache + DAG of parallel jobs + duration-balanced sharding",
    "tia": "parallel/shard + path filtering + test impact analysis",
    "ephemeral": "TIA stage on autoscaled ephemeral self-hosted runners (ARC)",
}
PALETTE = {"baseline": "#6b7280", "cache": "#2563eb", "parallel": "#d97706", "tia": "#059669", "ephemeral": "#7c3aed"}
MARKER = {"baseline": "o", "cache": "s", "parallel": "^", "tia": "D", "ephemeral": "v"}
BRANCH_RE = re.compile(r"^exp/(?P<round>[a-z])/(?P<id>\d+)-(?P<category>[a-z-]+)$")
# A "test job": any job whose name says it runs tests. The baseline/cache single job is build-test-publish.
TEST_JOB_RE = re.compile(r"(test|e2e|-it\b|-unit\b)", re.I)

# metric key -> (label, unit). Order is the order of the detailed tables.
METRICS = {
    "wall_clock_s": ("Wall-clock", "s"),
    "time_to_first_job_s": ("Queue time (first job created -> first job started)", "s"),
    "queue_total_s": ("Queue time summed over all jobs", "s"),
    "billable_min": ("Billable minutes per run", "min"),
    "cost_usd": ("Cost per run (GitHub-hosted list price)", "usd"),
    "cache_hit_rate": ("Cache hit rate (actions/cache restores)", "share"),
    "overhead_share": ("Time in setup/install (cipro overhead buckets)", "share"),
    "install_share": ("Time in install + toolchain steps only", "share"),
    "ttfs_s": ("Developer time-to-first-signal", "s"),
    "tests_share": ("Tests executed, share of paired baseline", "share"),
}


# ---------------------------------------------------------------- data access

def connect_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def load_manifest() -> dict[int, dict]:
    p = ROOT / "experiments/commits/manifest.toml"
    with p.open("rb") as f:
        return {c["id"]: c for c in tomllib.load(f)["commit"]}


def jobs_with_logs(con, run_id) -> tuple[list[int], int]:
    """Executed job ids (not skipped, with a duration) and how many of them have parsed logs."""
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM jobs WHERE run_id=? AND conclusion NOT IN ('skipped') AND started_at IS NOT NULL "
        "AND completed_at IS NOT NULL AND completed_at > started_at", (run_id,))]
    if not ids:
        return [], 0
    q = ",".join("?" * len(ids))
    fetched = con.execute(f"SELECT COUNT(*) FROM logs_fetched WHERE job_id IN ({q})", ids).fetchone()[0]
    return ids, fetched


def log_events(con, job_ids) -> list[tuple[str, str, float | None]]:
    if not job_ids:
        return []
    q = ",".join("?" * len(job_ids))
    return [(r["kind"], r["detail"], r["value"]) for r in
            con.execute(f"SELECT kind, detail, value FROM log_events WHERE job_id IN ({q})", job_ids)]


def extra_metrics(con, m: RunMetrics, run_created_at: str) -> dict:
    """Metrics cipro does not compute directly; each is derived from stored rows, None when not derivable."""
    out: dict = {}
    ids, fetched = jobs_with_logs(con, m.id)
    logs_complete = bool(ids) and fetched == len(ids)
    out["logs_complete"] = logs_complete
    out["jobs_executed"] = len(ids)
    out["jobs_with_logs"] = fetched
    ev = log_events(con, ids) if logs_complete else []
    out["cache_hit_rate"] = cache_hit_rate(ev) if logs_complete else None
    out["cache_lookups"] = sum(1 for k, _, _ in ev if k in ("cache_hit", "cache_miss")) if logs_complete else None
    tests = [v for k, _, v in ev if k.startswith("tests_") and v is not None]
    out["tests_total"] = sum(tests) if logs_complete else None
    total = sum(m.category_s.values())
    out["overhead_share"] = m.overhead_share
    out["install_share"] = ((m.category_s.get("install", 0) + m.category_s.get("toolchain", 0)) / total
                            if total else None)
    # Developer time-to-first-signal: run created -> first successful test job completed.
    created = ts(run_created_at)
    test_done = [ts(j.completed_at) for j in m.jobs
                 if j.completed_at and j.conclusion == "success" and j.billable_min and TEST_JOB_RE.search(j.name or "")]
    all_done = [ts(j.completed_at) for j in m.jobs if j.completed_at and j.billable_min]
    if created and test_done:
        out["ttfs_s"] = (min(test_done) - created).total_seconds()
        out["ttfs_basis"] = "first test job"
    elif created and all_done:
        # No test job ran (e.g. docs-only change under TIA): the first signal is the run's own result.
        out["ttfs_s"] = (max(all_done) - created).total_seconds()
        out["ttfs_basis"] = "run completion (no test job ran)"
    else:
        out["ttfs_s"] = None
        out["ttfs_basis"] = "not derivable"
    return out


# ---------------------------------------------------------------- pairing

def runs_on_round(con, workflow, rnd) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT * FROM runs WHERE workflow=? AND head_branch GLOB ? ORDER BY created_at, id",
        (workflow, f"exp/{rnd}/*")).fetchall()


def pair_stage(con, rnd, workflow) -> tuple[list[dict], list[dict], list[str]]:
    """Pair baseline and stage runs per branch on the same head SHA.

    Rule: per branch, among SHAs where both workflows have a completed run with conclusion 'success', take the
    SHA whose latest run was created last; within it the latest successful run of each workflow.
    Every other run of the two workflows on that round is returned as an exclusion with its reason."""
    base = runs_on_round(con, BASELINE, rnd)
    stage = runs_on_round(con, workflow, rnd)
    by_branch: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in list(base) + list(stage):
        by_branch[r["head_branch"]].append(r)
    pairs, excluded, unpaired_branches = [], [], []
    for branch in sorted(by_branch):
        rows = by_branch[branch]
        ok = lambda r: r["status"] == "completed" and r["conclusion"] == "success"  # noqa: E731
        shas: dict[str, dict[str, list]] = defaultdict(lambda: {"b": [], "s": []})
        for r in rows:
            shas[r["head_sha"]]["b" if r["workflow"] == BASELINE else "s"].append(r)
        good = [s for s, d in shas.items() if any(ok(r) for r in d["b"]) and any(ok(r) for r in d["s"])]
        chosen_sha = max(good, key=lambda s: max(r["created_at"] for r in shas[s]["b"] + shas[s]["s"])) if good else None
        chosen: set[int] = set()
        if chosen_sha:
            b = max((r for r in shas[chosen_sha]["b"] if ok(r)), key=lambda r: (r["created_at"], r["id"]))
            s = max((r for r in shas[chosen_sha]["s"] if ok(r)), key=lambda r: (r["created_at"], r["id"]))
            chosen = {b["id"], s["id"]}
            pairs.append({"branch": branch, "sha": chosen_sha, "baseline_run": b["id"], "stage_run": s["id"],
                          "baseline_created_at": b["created_at"], "stage_created_at": s["created_at"]})
        else:
            unpaired_branches.append(branch)
        for r in rows:
            if r["id"] in chosen:
                continue
            if r["status"] != "completed":
                reason = f"not completed (status {r['status']})"
            elif r["conclusion"] != "success":
                reason = f"conclusion {r['conclusion']}"
            elif chosen_sha and r["head_sha"] != chosen_sha:
                reason = f"superseded: branch re-pushed, pair taken on later SHA {chosen_sha[:8]}"
            elif chosen_sha:
                reason = "superseded: a later successful run of this workflow exists on the same SHA"
            else:
                other_wf = workflow if r["workflow"] == BASELINE else BASELINE
                others = [o for o in shas[r["head_sha"]]["s" if r["workflow"] == BASELINE else "b"]]
                if not others:
                    reason = (f"no `{other_wf}` run on this SHA in the database (not fetched yet, still running, "
                              "or never triggered)")
                else:
                    reason = (f"partner `{other_wf}` run(s) on this SHA did not succeed: "
                              + ", ".join(f"{o['id']} {o['conclusion'] or o['status']}" for o in others))
            excluded.append({"run_id": r["id"], "workflow": r["workflow"], "branch": branch,
                             "sha": r["head_sha"], "status": r["status"], "conclusion": r["conclusion"],
                             "created_at": r["created_at"], "reason": reason})
    return pairs, excluded, unpaired_branches


# ---------------------------------------------------------------- statistics

def med(xs):
    return percentile(xs, 50)


def p95(xs):
    return percentile(xs, 95)


def ratio_reduction(b, s):
    mb = med(b)
    return None if not mb else 1 - med(s) / mb


def paired_stats(base: list[float], stage: list[float], resamples: int, seed: int) -> dict:
    """Percentile bootstrap over commit pairs (indices resampled jointly)."""
    n = len(base)
    diffs = [s - b for b, s in zip(base, stage)]
    point = {
        "n": n,
        "baseline_p50": med(base), "baseline_p95": p95(base), "baseline_mean": statistics.fmean(base),
        "stage_p50": med(stage), "stage_p95": p95(stage), "stage_mean": statistics.fmean(stage),
        "diff_of_medians": med(stage) - med(base),
        "median_of_diffs": med(diffs),
        "diff_p95": p95(stage) - p95(base),
        "diff_mean": statistics.fmean(diffs),
        "reduction_ratio_of_medians": ratio_reduction(base, stage),
    }
    if n < 2:
        point["ci95"] = None
        return point
    rng = random.Random(seed)
    idx = range(n)
    acc: dict[str, list[float]] = defaultdict(list)
    for _ in range(resamples):
        k = rng.choices(idx, k=n)
        b = [base[i] for i in k]
        s = [stage[i] for i in k]
        acc["diff_of_medians"].append(med(s) - med(b))
        acc["median_of_diffs"].append(med([s[i] - b[i] for i in range(n)]))
        acc["diff_p95"].append(p95(s) - p95(b))
        acc["stage_p50"].append(med(s))
        acc["baseline_p50"].append(med(b))
        r = ratio_reduction(b, s)
        if r is not None:
            acc["reduction_ratio_of_medians"].append(r)
    point["ci95"] = {k: [percentile(v, 2.5), percentile(v, 97.5)] for k, v in acc.items()}
    point["ci95_resamples_used"] = {k: len(v) for k, v in acc.items()}
    return point


def wilcoxon(base, stage):
    try:
        from scipy.stats import wilcoxon as w  # type: ignore
    except ImportError:
        return {"computed": False, "reason": "scipy is not installed; no p-value is reported"}
    diffs = [s - b for b, s in zip(base, stage)]
    if all(d == 0 for d in diffs):
        return {"computed": False, "reason": "all paired differences are zero"}
    res = w(stage, base)
    return {"computed": True, "statistic": float(res.statistic), "p_value": float(res.pvalue)}


# ---------------------------------------------------------------- analysis

def analyse(con, resamples, seed) -> dict:
    pricing = load_pricing()
    manifest = load_manifest()
    pricing_meta = {"source": pricing["github_hosted"]["source"], "checked": pricing["github_hosted"]["checked"],
                    "ubuntu_latest_per_minute_usd": pricing["github_hosted"]["per_minute"]["ubuntu-latest"]}
    created_at = {r["id"]: r["created_at"] for r in con.execute("SELECT id, created_at FROM runs")}
    cache_runs: dict[int, dict] = {}

    def per_run(run_id):
        if run_id not in cache_runs:
            m = run_metrics(con, run_id, pricing)
            d = {"run_id": run_id, "wall_clock_s": m.wall_clock_s, "time_to_first_job_s": m.time_to_first_job_s,
                 "queue_total_s": m.queue_total_s, "billable_min": m.billable_min, "cost_usd": m.cost_usd,
                 "job_seconds": m.job_seconds}
            d.update(extra_metrics(con, m, created_at[run_id]))
            cache_runs[run_id] = d
        return cache_runs[run_id]

    out = {"stages": {}, "rounds_present": sorted({r[0] for r in con.execute(
        "SELECT DISTINCT substr(head_branch,5,1) FROM runs WHERE head_branch GLOB 'exp/?/*'")})}
    for key, rnd, wf, label in STAGES:
        pairs, excluded, unpaired = pair_stage(con, rnd, wf)
        st = {"key": key, "round": rnd, "workflow": wf, "label": label, "description": STAGE_DESC[key],
              "pairs": [], "excluded": excluded, "branches_without_pair": unpaired, "metrics": {},
              "by_category": {}}
        for p in pairs:
            m = BRANCH_RE.match(p["branch"])
            cid = int(m.group("id")) if m else None
            cat = manifest.get(cid, {}).get("category") if cid else None
            b, s = per_run(p["baseline_run"]), per_run(p["stage_run"])
            if b["tests_total"] and s["tests_total"] is not None:
                s = dict(s, tests_share=s["tests_total"] / b["tests_total"])
                b = dict(b, tests_share=1.0)
            else:
                s = dict(s, tests_share=None)
                b = dict(b, tests_share=None)
            st["pairs"].append(dict(p, commit_id=cid, category=cat, baseline=b, stage=s))
        st["pairs"].sort(key=lambda p: (p["commit_id"] or 0))
        for mkey in METRICS:
            xs = [(p["baseline"][mkey], p["stage"][mkey]) for p in st["pairs"]
                  if p["baseline"].get(mkey) is not None and p["stage"].get(mkey) is not None]
            if mkey == "cache_hit_rate":
                # Baseline has no cache steps (no lookups): report the stage alone, not a paired difference.
                vals = [p["stage"][mkey] for p in st["pairs"] if p["stage"].get(mkey) is not None]
                n_logs = sum(1 for p in st["pairs"] if p["stage"]["logs_complete"])
                base_lookups = [p["baseline"]["cache_lookups"] for p in st["pairs"]
                                if p["baseline"]["cache_lookups"] is not None]
                st["metrics"][mkey] = {
                    "n_stage_runs_with_logs": n_logs, "n_stage_runs_with_lookups": len(vals),
                    "n_pairs": len(st["pairs"]),
                    "stage_p50": med(vals) if vals else None,
                    "stage_pooled": None, "baseline_cache_lookups_total": sum(base_lookups) if base_lookups else None,
                    "baseline_runs_with_logs": len(base_lookups)}
                hits = misses = 0
                for p in st["pairs"]:
                    if p["stage"]["logs_complete"]:
                        ids, _ = jobs_with_logs(con, p["stage_run"])
                        ev = log_events(con, ids)
                        hits += sum(1 for k, _, _ in ev if k == "cache_hit")
                        misses += sum(1 for k, _, _ in ev if k == "cache_miss")
                st["metrics"][mkey].update({"hits": hits, "misses": misses,
                                            "stage_pooled": hits / (hits + misses) if hits + misses else None})
                continue
            if not xs:
                st["metrics"][mkey] = {"n": 0}
                continue
            base, stage = [x for x, _ in xs], [y for _, y in xs]
            stats = paired_stats(base, stage, resamples, seed)
            stats["wilcoxon"] = wilcoxon(base, stage) if mkey in ("wall_clock_s", "billable_min") else None
            if mkey == "cost_usd":
                stats["per_1000_runs"] = {k: (v * 1000 if v is not None else None) for k, v in stats.items()
                                          if k in ("baseline_p50", "stage_p50", "baseline_mean", "stage_mean",
                                                   "diff_of_medians", "diff_mean")}
                if stats.get("ci95"):
                    stats["per_1000_runs"]["ci95_diff_of_medians"] = [v * 1000 for v in stats["ci95"]["diff_of_medians"]]
            if mkey == "ttfs_s":
                stats["stage_runs_without_test_job"] = sum(
                    1 for p in st["pairs"] if p["stage"]["ttfs_basis"].startswith("run completion"))
                stats["baseline_runs_without_test_job"] = sum(
                    1 for p in st["pairs"] if p["baseline"]["ttfs_basis"].startswith("run completion"))
            if mkey == "tests_share":
                stats["pairs_without_complete_logs"] = len(st["pairs"]) - len(xs)
                bt = sum(p["baseline"]["tests_total"] for p in st["pairs"] if p["stage"]["tests_share"] is not None)
                stt = sum(p["stage"]["tests_total"] for p in st["pairs"] if p["stage"]["tests_share"] is not None)
                stats["pooled_share"] = stt / bt if bt else None
            st["metrics"][mkey] = stats
        cats: dict[str, list] = defaultdict(list)
        for p in st["pairs"]:
            cats[p["category"] or "unknown"].append(p)
        for cat, ps in sorted(cats.items()):
            row = {"n": len(ps)}
            for mkey in ("wall_clock_s", "billable_min", "tests_share"):
                xs = [(p["baseline"][mkey], p["stage"][mkey]) for p in ps
                      if p["baseline"].get(mkey) is not None and p["stage"].get(mkey) is not None]
                row[mkey] = paired_stats([x for x, _ in xs], [y for _, y in xs], resamples, seed) if xs else {"n": 0}
            st["by_category"][cat] = row
        out["stages"][key] = st
    out["pricing"] = pricing_meta
    out["tia_recall"] = tia_recall()
    out["total_resample_seed"] = seed
    return out


def tia_recall() -> dict | None:
    files = sorted((ROOT / "experiments/results").glob("tia-faults-*.json"))
    if not files:
        return None
    d = json.loads(files[-1].read_text(encoding="utf-8"))["summary"]
    det = sum(v["detected_by_full"] for v in d.values())
    miss = sum(len(v["hybrid_misses"]) for v in d.values())
    return {"file": files[-1].relative_to(ROOT).as_posix(), "detected_by_full_suite": det,
            "caught_by_selection": det - miss, "recall": (det - miss) / det if det else None}


# ---------------------------------------------------------------- formatting

def fmt(v, unit, signed=False):
    if v is None:
        return "n/a"
    sg = "+" if signed and v > 0 else ""
    if unit == "s":
        a = abs(v)
        neg = "-" if v < 0 else sg
        return f"{neg}{int(a // 60)}m {int(round(a % 60)):02d}s" if a >= 60 else f"{neg}{a:.0f}s"
    if unit == "min":
        return f"{sg}{v:.1f}"
    if unit == "usd":
        return f"{sg}${v:.4f}" if v >= 0 else f"-${-v:.4f}"
    if unit == "usd1000":
        return f"{sg}${v:.2f}" if v >= 0 else f"-${-v:.2f}"
    if unit == "share":
        return f"{sg}{v * 100:.1f}%"
    if unit == "pp":
        return f"{sg}{v * 100:.1f} pp"
    return f"{v}"


def ci(st, k, unit):
    c = (st.get("ci95") or {}).get(k)
    return "n/a" if not c else f"[{fmt(c[0], unit, True)}, {fmt(c[1], unit, True)}]"


def pct(v):
    return "n/a" if v is None else f"{v * 100:.1f}%"


def render_md(res: dict, json_rel: str, figs: list[str], png_ok: bool, args) -> str:
    S = res["stages"]
    L: list[str] = []
    a = L.append
    a("# Phase 6 results — controlled experiment and analysis")
    a("")
    a(f"Generated by `python scripts/analyze_experiment.py` at {res['generated_at']} from "
      f"`experiments/results/cipro.sqlite` (opened read-only). Every number below is computed by that script; the full "
      f"data (every pair, every excluded run, every statistic) is in `{json_rel}`.")
    a("")
    a("## Status of the data")
    a("")
    a("| Stage | Round | Workflow | Qualifying pairs | Excluded runs | Branches without a pair |")
    a("|---|---|---|---:|---:|---:|")
    for k, st in S.items():
        a(f"| {st['label']} | {st['round'].upper()} | `{st['workflow']}` | {len(st['pairs'])} | {len(st['excluded'])} | "
          f"{len(st['branches_without_pair'])} |")
    a("")
    a("The design target is 30 pairs per stage (ADR-0006 addendum). A stage with fewer pairs is incomplete; re-run "
      "`cipro fetch` for the round and then this script.")
    a("")
    a("## Method")
    a("")
    a("- **Pairing rule.** For each replay branch `exp/<round>/<NN>-<category>`, the baseline run "
      "(`ci-baseline.yml`) and the stage run are paired on the same head SHA. If the branch has several SHAs "
      "(re-pushed), the pair is taken on the latest SHA for which both runs completed with conclusion `success`; "
      "within that SHA the latest successful run of each workflow is used. Every other run of the two workflows on "
      "that round is excluded and listed below with its run id and reason. Stages are only compared with the "
      "baseline of their own round (A: cache, TIA; B: parallel; E: ephemeral).")
    a(f"- **Statistics.** Percentile bootstrap, {args.resamples:,} resamples of commit pairs (indices resampled "
      f"jointly, so pairing is preserved), fixed seed {args.seed} (`random.Random`, standard library). 95% CIs for "
      "the difference of medians (stage p50 − baseline p50), the median of per-commit differences, the p95 "
      "difference, and the relative reduction `1 − median(stage) / median(baseline)`. Percentiles use cipro's linear "
      "interpolation (`cipro.metrics.percentile`).")
    w = S["cache"]["metrics"].get("wall_clock_s", {}).get("wilcoxon") or {}
    a(f"- **Wilcoxon signed-rank test:** {'computed with scipy' if w.get('computed') else 'not computed — ' + w.get('reason', 'no data')}.")
    a("- **Per-run metrics** come from `cipro.metrics.run_metrics`: wall-clock = first job created → last job "
      "completed; queue time = first job created → first job started (cipro `time_to_first_job_s`), and the sum of "
      "all jobs' queue times; billable minutes = each job rounded up to a whole minute; cost = billable minutes × "
      f"the per-minute list price in `tools/cipro/src/cipro/pricing.toml` (ubuntu-latest "
      f"${res['pricing']['ubuntu_latest_per_minute_usd']}/min, source {res['pricing']['source']}, checked "
      f"{res['pricing']['checked']}). Cost per 1000 runs = cost per run × 1000.")
    a("- **Cache hit rate:** `cipro.logs.cache_hit_rate` over the `log_events` of the run's executed jobs "
      "(`Cache restored from key` vs `Cache not found`, i.e. actions/cache lookups; Docker layer-cache lines are not "
      "counted). Computed only for runs whose executed jobs all have parsed logs (`cipro logs`). Reported as the "
      "median per-run rate and the pooled rate (all hits / all lookups). The baseline has no cache steps.")
    a("- **% time in setup/install:** cipro's waste breakdown (`cipro.classify`): share of step time in the overhead "
      f"buckets {sorted(OVERHEAD)} (cipro's `overhead_share`). The narrower install + toolchain share is reported "
      "separately.")
    a("- **Developer time-to-first-signal:** cipro has no such metric, so it is defined here as the time from the "
      "run's `created_at` to the completion of the first successful test job (job name matching "
      f"`{TEST_JOB_RE.pattern}`; the baseline and cache stage run everything in the single `build-test-publish` "
      "job, so for them it is run created → that job completed). When no test job ran at all (e.g. TIA skips every "
      "test for a docs-only change) the signal is the run's own completion; how often that happened is stated "
      "in the table.")
    a("- **% tests executed:** sum of the test counts parsed from the stage run's logs (Maven, Vitest, Playwright, "
      "pytest summary lines) divided by the same sum for the paired baseline run; only pairs where both runs have "
      "complete logs. The by-category view for TIA is also in "
      "[phase-4-ci-by-category.md](phase-4-ci-by-category.md).")
    a("")

    # headline
    a("## Headline table (PLAN.md §4 Phase 6)")
    a("")
    a("Each stage cell: stage value; Δ vs its paired baseline with 95% CI. Baseline columns: the baseline runs paired "
      "with the cache stage (round A) and with the parallel stage (round B). The TIA stage is paired with the same "
      "round A baseline runs when its pair set is the same commits (see per-stage tables for its own baseline values).")
    a("")
    cols = [("Baseline (A)", "cache", "baseline"), ("+ Cache", "cache", "stage"), ("Baseline (B)", "parallel", "baseline"),
            ("+ Parallel/Shard", "parallel", "stage"), ("+ TIA", "tia", "stage"), ("+ Ephemeral", "ephemeral", "stage")]
    a("| Metric | " + " | ".join(c[0] for c in cols) + " |")
    a("|---|" + "---|" * len(cols))

    def cell(stage_key, side, mkey, kind):
        st = S[stage_key]
        if not st["pairs"]:
            return "not measured (no paired runs)" if stage_key != "ephemeral" else \
                "not measured (no `ci-ephemeral.yml` runs; Phase 5)"
        m = st["metrics"].get(mkey, {})
        unit = METRICS[mkey][1]
        if not m.get("n"):
            return "not measured"
        if kind == "p50p95":
            v = f"{fmt(m[side + '_p50'], unit)} / {fmt(m[side + '_p95'], unit)}"
            if side == "stage":
                v += (f"<br>Δp50 {fmt(m['diff_of_medians'], unit, True)} {ci(m, 'diff_of_medians', unit)}"
                      f"<br>Δp95 {fmt(m['diff_p95'], unit, True)} {ci(m, 'diff_p95', unit)}"
                      f"<br>reduction {pct(m['reduction_ratio_of_medians'])} {ci_pct(m)}")
            return v
        if kind == "p50":
            v = fmt(m[side + "_p50"], unit)
            if side == "stage":
                v += f"<br>Δ {fmt(m['diff_of_medians'], unit, True)} {ci(m, 'diff_of_medians', unit)}"
            return v
        if kind == "p50mean":
            v = f"p50 {fmt(m[side + '_p50'], unit)}, mean {fmt(m[side + '_mean'], unit)}"
            if side == "stage":
                v += f"<br>Δp50 {fmt(m['diff_of_medians'], unit, True)} {ci(m, 'diff_of_medians', unit)}"
            return v
        if kind == "cost":
            k = m["per_1000_runs"]
            v = (f"{fmt(m[side + '_p50'], 'usd')} (p50) / {fmt(k[side + '_p50'], 'usd1000')} (p50×1000), "
                 f"{fmt(k[side + '_mean'], 'usd1000')} (mean×1000)")
            if side == "stage":
                c = k.get("ci95_diff_of_medians")
                v += (f"<br>Δp50 per 1000 {fmt(k['diff_of_medians'], 'usd1000', True)} "
                      f"[{fmt(c[0], 'usd1000', True)}, {fmt(c[1], 'usd1000', True)}]" if c else "")
            return v
        return "?"

    def ci_pct(m):
        c = (m.get("ci95") or {}).get("reduction_ratio_of_medians")
        return "n/a" if not c else f"[{pct(c[0])}, {pct(c[1])}]"

    def row(label, mkey, kind):
        a(f"| {label} | " + " | ".join(cell(sk, side, mkey, kind) for _, sk, side in cols) + " |")

    row("Wall-clock p50 / p95", "wall_clock_s", "p50p95")
    row("Queue time p50", "time_to_first_job_s", "p50")
    row("Billable minutes per run", "billable_min", "p50mean")
    row("Cost per run / per 1000 runs", "cost_usd", "cost")

    def cache_cell(sk, side):
        st = S[sk]
        if not st["pairs"]:
            return cell(sk, side, "wall_clock_s", "p50")
        m = st["metrics"]["cache_hit_rate"]
        if side == "baseline":
            return ("n/a (no cache steps; " + f"{m['baseline_cache_lookups_total']} lookups in "
                    f"{m['baseline_runs_with_logs']} runs with logs)" if m["baseline_runs_with_logs"] else
                    "n/a (no cache steps)")
        if not m["n_stage_runs_with_logs"]:
            return f"not measured (job logs not parsed for any of the {m['n_pairs']} runs; run `cipro logs`)"
        return (f"p50 {pct(m['stage_p50'])}, pooled {pct(m['stage_pooled'])} ({m['hits']}/{m['hits'] + m['misses']} "
                f"lookups); {m['n_stage_runs_with_logs']} of {m['n_pairs']} runs with parsed logs, "
                f"{m['n_stage_runs_with_lookups']} of them with cache lookups")
    a("| Cache hit rate | " + " | ".join(cache_cell(sk, side) for _, sk, side in cols) + " |")

    def tests_cell(sk, side):
        st = S[sk]
        if not st["pairs"]:
            return cell(sk, side, "wall_clock_s", "p50")
        m = st["metrics"]["tests_share"]
        if not m.get("n"):
            return "not measured (job logs not parsed; run `cipro logs`)"
        if side == "baseline":
            return f"100% (by definition; {m['n']} pairs with logs)"
        return (f"p50 {pct(m['stage_p50'])}, pooled {pct(m['pooled_share'])} ({m['n']} pairs with logs)")
    a("| % tests executed (replay commits) | " + " | ".join(tests_cell(sk, side) for _, sk, side in cols) + " |")
    tr = res["tia_recall"]
    trc = (f"{pct(tr['recall'])} ({tr['caught_by_selection']} of {tr['detected_by_full_suite']} faults the full suite "
           f"detects; `{tr['file']}`)") if tr else "not measured"
    a(f"| TIA recall (fault injection) | n/a | n/a | n/a | n/a | {trc} | not measured |")

    def share_cell(sk, side, mkey):
        st = S[sk]
        if not st["pairs"]:
            return cell(sk, side, mkey, "p50")
        m = st["metrics"][mkey]
        v = f"p50 {pct(m[side + '_p50'])}"
        if side == "stage":
            c = (m.get("ci95") or {}).get("diff_of_medians")
            v += f"<br>Δ {m['diff_of_medians'] * 100:+.1f} pp" + (f" [{c[0] * 100:+.1f}, {c[1] * 100:+.1f}]" if c else "")
        return v
    a("| % time in setup/install | " + " | ".join(share_cell(sk, side, "overhead_share") for _, sk, side in cols) + " |")
    row("Developer time-to-first-signal p50", "ttfs_s", "p50")
    a("")
    a("Reduction = `1 − median(stage)/median(baseline)` on the paired sample; positive means the stage is faster/cheaper. "
      "Δ = stage − baseline; negative means the stage is lower.")
    a("")

    # per-stage detail
    a("## Per-stage paired tables")
    a("")
    for k, st in S.items():
        a(f"### {st['label']} — `{st['workflow']}` vs `{BASELINE}`, round {st['round'].upper()} "
          f"({st['description']})")
        a("")
        if not st["pairs"]:
            a("Not measured: the database contains no run of this workflow paired with a baseline run on "
              f"`exp/{st['round']}/*`." + (" See [Phase 5](phase-5-results.md)." if k == "ephemeral" else ""))
            a("")
            continue
        a(f"{len(st['pairs'])} pairs.")
        a("")
        a("| Metric | n | Baseline p50 | Stage p50 | Δ p50 (diff of medians) [95% CI] | Median of per-commit Δ [95% CI] "
          "| Baseline p95 | Stage p95 | Δ p95 [95% CI] | Reduction (ratio of medians) [95% CI] |")
        a("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for mkey, (label, unit) in METRICS.items():
            m = st["metrics"].get(mkey, {})
            if mkey == "cache_hit_rate":
                continue
            if not m.get("n"):
                a(f"| {label} | 0 | not measured | | | | | | | |")
                continue
            rc = (m.get("ci95") or {}).get("reduction_ratio_of_medians")
            du = "pp" if unit == "share" else unit
            red = ("n/a (a share; see Δ in percentage points)" if unit == "share" else
                   f"{pct(m['reduction_ratio_of_medians'])} {'n/a' if not rc else f'[{pct(rc[0])}, {pct(rc[1])}]'}")
            a(f"| {label} | {m['n']} | {fmt(m['baseline_p50'], unit)} | {fmt(m['stage_p50'], unit)} | "
              f"{fmt(m['diff_of_medians'], du, True)} {ci(m, 'diff_of_medians', du)} | "
              f"{fmt(m['median_of_diffs'], du, True)} {ci(m, 'median_of_diffs', du)} | "
              f"{fmt(m['baseline_p95'], unit)} | {fmt(m['stage_p95'], unit)} | "
              f"{fmt(m['diff_p95'], du, True)} {ci(m, 'diff_p95', du)} | {red} |")
        c = st["metrics"]["cost_usd"]
        if c.get("n"):
            k1 = c["per_1000_runs"]
            a("")
            a(f"Cost per 1000 runs: baseline {fmt(k1['baseline_p50'], 'usd1000')} (p50×1000) / "
              f"{fmt(k1['baseline_mean'], 'usd1000')} (mean×1000); stage {fmt(k1['stage_p50'], 'usd1000')} / "
              f"{fmt(k1['stage_mean'], 'usd1000')}. Means: wall-clock baseline "
              f"{fmt(st['metrics']['wall_clock_s']['baseline_mean'], 's')}, stage "
              f"{fmt(st['metrics']['wall_clock_s']['stage_mean'], 's')}; billable minutes baseline "
              f"{st['metrics']['billable_min']['baseline_mean']:.2f}, stage {st['metrics']['billable_min']['stage_mean']:.2f}.")
        ch = st["metrics"]["cache_hit_rate"]
        a("")
        a(f"Cache hit rate: " + (f"stage p50 {pct(ch['stage_p50'])}, pooled {pct(ch['stage_pooled'])} "
                                 f"({ch['hits']} hits, {ch['misses']} misses) over {ch['n_stage_runs_with_logs']} runs "
                                 f"with parsed logs, {ch['n_stage_runs_with_lookups']} of which made cache lookups "
                                 f"(the others ran no job with a cache step)." if ch["n_stage_runs_with_logs"] else
                                 f"not measured — none of the {ch['n_pairs']} stage runs has parsed job logs "
                                 f"(`cipro logs` not run for them yet)."))
        tt = st["metrics"].get("ttfs_s", {})
        if tt.get("n"):
            a(f"Time-to-first-signal: {tt['stage_runs_without_test_job']} stage runs and "
              f"{tt['baseline_runs_without_test_job']} baseline runs had no test job; their signal is run completion.")
        ts_ = st["metrics"].get("tests_share", {})
        if ts_.get("n"):
            a(f"Tests executed: {ts_['n']} pairs with complete logs ({ts_['pairs_without_complete_logs']} without); "
              f"pooled share {pct(ts_['pooled_share'])}.")
        else:
            a("Tests executed: not measured — job logs are not parsed for these runs (`cipro logs`).")
        ww = st["metrics"]["wall_clock_s"].get("wilcoxon") or {}
        if ww.get("computed"):
            a(f"Wilcoxon signed-rank (wall-clock): statistic {ww['statistic']}, p = {ww['p_value']:.3g}.")
        a("")
        a("**Per category** (n = 5 per category when the stage is complete; CIs on 5 pairs are coarse):")
        a("")
        a("| Category | n | Wall-clock p50 baseline → stage | Δ p50 [95% CI] | Reduction | Billable min p50 baseline → stage "
          "| Tests executed p50 |")
        a("|---|---:|---:|---:|---:|---:|---:|")
        for cat, r in st["by_category"].items():
            wc, bm, te = r["wall_clock_s"], r["billable_min"], r["tests_share"]
            a(f"| {cat} | {r['n']} | {fmt(wc['baseline_p50'], 's')} → {fmt(wc['stage_p50'], 's')} | "
              f"{fmt(wc['diff_of_medians'], 's', True)} {ci(wc, 'diff_of_medians', 's')} | "
              f"{pct(wc['reduction_ratio_of_medians'])} | "
              f"{bm['baseline_p50']:.1f} → {bm['stage_p50']:.1f} | "
              f"{pct(te['stage_p50']) if te.get('n') else 'not measured (no parsed logs)'} |")
        a("")

    # pairs and exclusions
    a("## Pairs used")
    a("")
    for k, st in S.items():
        if not st["pairs"]:
            continue
        a(f"<details><summary>{st['label']} ({len(st['pairs'])} pairs)</summary>")
        a("")
        a("| # | Category | SHA | Baseline run | Stage run | Wall-clock baseline → stage | Billable min |")
        a("|---:|---|---|---|---|---:|---:|")
        for p in st["pairs"]:
            a(f"| {p['commit_id']} | {p['category']} | `{p['sha'][:8]}` | {p['baseline_run']} | {p['stage_run']} | "
              f"{fmt(p['baseline']['wall_clock_s'], 's')} → {fmt(p['stage']['wall_clock_s'], 's')} | "
              f"{p['baseline']['billable_min']} → {p['stage']['billable_min']} |")
        a("")
        a("</details>")
        a("")
    a("## Excluded runs")
    a("")
    any_ex = False
    for k, st in S.items():
        if not st["excluded"] and not st["branches_without_pair"]:
            continue
        any_ex = True
        a(f"### {st['label']} (round {st['round'].upper()})")
        a("")
        if st["excluded"]:
            a("| Run id | Workflow | Branch | SHA | Conclusion | Reason |")
            a("|---|---|---|---|---|---|")
            for e in st["excluded"]:
                a(f"| {e['run_id']} | `{e['workflow']}` | `{e['branch']}` | `{(e['sha'] or '')[:8]}` | "
                  f"{e['conclusion']} | {e['reason']} |")
            a("")
        if st["branches_without_pair"]:
            a("Branches with runs but no qualifying pair: " + ", ".join(f"`{b}`" for b in st["branches_without_pair"]))
            a("")
    if not any_ex:
        a("None.")
        a("")
    a("## Figures")
    a("")
    if figs:
        a(f"In `docs/dissertation/figures/` ({'SVG and PNG' if png_ok else 'SVG only — matplotlib not installed, PNG not produced'}):")
        a("")
        for f in figs:
            a(f"- `{f}`")
        a("")
        a("![Paired wall-clock per commit](../dissertation/figures/fig6-phase6-paired-wallclock.svg)")
        a("")
        a("![Reduction with 95% CI](../dissertation/figures/fig7-phase6-reduction-ci.svg)")
        a("")
        a("![Wall-clock vs billable minutes](../dissertation/figures/fig8-phase6-time-vs-billable.svg)")
        a("")
        a("![Reduction by category](../dissertation/figures/fig9-phase6-category-reduction.svg)")
    else:
        a("Not generated in this run (`--no-figures`).")
    a("")
    a("## Not measured, and why")
    a("")
    nm = []
    if not S["ephemeral"]["pairs"]:
        nm.append("**Ephemeral stage** (`ci-ephemeral.yml`, round E): no runs in the database; see Phase 5.")
    for k, st in S.items():
        if st["pairs"] and not st["metrics"]["cache_hit_rate"]["n_stage_runs_with_logs"]:
            nm.append(f"**Cache hit rate and % tests executed, {st['label']}**: job logs for these runs are not "
                      "parsed in the database (`cipro logs` not run for them).")
        if st["pairs"] and len(st["pairs"]) < 30:
            nm.append(f"**{st['label']}**: {len(st['pairs'])} of 30 pairs qualify; the stage's numbers are provisional.")
    nm.append("**Wilcoxon signed-rank p-values**: scipy is not installed; none are reported." if not w.get("computed")
              else "Wilcoxon p-values are computed with scipy.")
    for x in nm:
        a(f"- {x}")
    a("")
    a("## Reproduce")
    a("")
    a("```bash")
    a("pip install -e tools/cipro")
    a("cipro rebuild                      # database from the archived raw JSON (offline)")
    a("# to add new runs first: cipro fetch --repo OWNER/REPO --workflow ci-baseline.yml --workflow ci-parallel.yml ...")
    a("# and, for cache hit rate / tests executed: cipro logs --repo OWNER/REPO --workflow ci-parallel.yml ...")
    a("python scripts/analyze_experiment.py                                     # SVG figures only")
    a("experiments/notebooks/.venv/Scripts/python scripts/analyze_experiment.py  # with PNG (see script docstring)")
    a("```")
    a("")
    return "\n".join(L)


# ---------------------------------------------------------------- figures

def figure_data(res):
    S = res["stages"]
    return [st for k, st in S.items() if st["pairs"]]


def make_figures(res, outdir: Path) -> tuple[list[str], bool]:
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return svg_fallback(res, outdir), False
    plt.rcParams.update({"font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 9, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.edgecolor": "#9ca3af", "axes.labelcolor": "#374151",
                         "xtick.color": "#374151", "ytick.color": "#374151", "svg.hashsalt": "phase6",
                         "axes.grid": True, "grid.color": "#e5e7eb", "grid.linewidth": 0.6,
                         "axes.axisbelow": True})
    stages = figure_data(res)
    made = []

    def save(fig, name):
        for ext in ("svg", "png"):
            kw = {"metadata": {"Date": None}} if ext == "svg" else {"dpi": 200, "metadata": {"Software": None}}
            fig.savefig(outdir / f"{name}.{ext}", bbox_inches="tight", facecolor="white", **kw)
            made.append(f"{name}.{ext}")
        plt.close(fig)

    # fig6: paired wall-clock per commit
    fig, axes = plt.subplots(len(stages), 1, figsize=(8, 2.6 * len(stages)), squeeze=False)
    for ax, st in zip(axes[:, 0], stages):
        ps = st["pairs"]
        x = [p["commit_id"] for p in ps]
        b = [p["baseline"]["wall_clock_s"] / 60 for p in ps]
        s = [p["stage"]["wall_clock_s"] / 60 for p in ps]
        for xi, bi, si in zip(x, b, s):
            ax.plot([xi, xi], [bi, si], color="#d1d5db", lw=1.2, zorder=1)
        ax.scatter(x, b, s=26, color=PALETTE["baseline"], marker=MARKER["baseline"], label="Baseline", zorder=2,
                   edgecolor="white", linewidth=0.8)
        ax.scatter(x, s, s=26, color=PALETTE[st["key"]], marker=MARKER[st["key"]], label=st["label"].lstrip("+ "),
                   zorder=3, edgecolor="white", linewidth=0.8)
        ax.set_yscale("log")
        ax.set_ylabel("wall-clock (min, log)")
        ax.set_title(f"{st['label']} vs baseline, round {st['round'].upper()} ({len(ps)} paired commits)",
                     loc="left", fontsize=10, color="#111827")
        ax.set_xticks(range(1, 31))
        ax.set_xlim(0.3, 30.7)
        ax.legend(loc="upper right", frameon=False, ncol=2)
        ax.yaxis.set_major_locator(matplotlib.ticker.FixedLocator([0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 40]))
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
        ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    axes[-1, 0].set_xlabel("replay commit number (category cycles every 6: frontend, backend, analytics, shared-lib, docs, config)")
    fig.tight_layout()
    save(fig, "fig6-phase6-paired-wallclock")

    # fig7: reduction with CI per stage, for wall-clock and billable minutes (two panels, one axis each)
    fig, axes = plt.subplots(1, 2, figsize=(9, 0.8 + 0.7 * len(stages)), sharey=True)
    for ax, mkey, title in ((axes[0], "wall_clock_s", "Wall-clock"), (axes[1], "billable_min", "Billable minutes")):
        for i, st in enumerate(stages):
            m = st["metrics"][mkey]
            r = m["reduction_ratio_of_medians"]
            c = m["ci95"]["reduction_ratio_of_medians"] if m.get("ci95") else None
            y = len(stages) - 1 - i
            ax.barh(y, r * 100, color=PALETTE[st["key"]], height=0.5, alpha=0.85)
            if c:
                ax.errorbar(r * 100, y, xerr=[[r * 100 - c[0] * 100], [c[1] * 100 - r * 100]], fmt="none",
                            ecolor="#111827", capsize=4, lw=1.4)
            ax.annotate(f"{r * 100:.1f}%" + (f"  [{c[0] * 100:.1f}, {c[1] * 100:.1f}]" if c else ""),
                        (max(r * 100, (c[1] * 100) if c else r * 100, 0), y), xytext=(6, 0),
                        textcoords="offset points", va="center", fontsize=8, color="#374151")
        ax.axvline(0, color="#6b7280", lw=1)
        ax.set_title(f"{title}: reduction of the median vs paired baseline", loc="left", fontsize=10)
        ax.set_xlabel("reduction (%), 95% bootstrap CI; negative = stage is higher")
        ax.grid(axis="y", visible=False)
        lo, hi = ax.get_xlim()
        ax.set_xlim(lo, hi + (hi - lo) * 0.45)
    axes[0].set_yticks(range(len(stages)))
    axes[0].set_yticklabels([f"{st['label']} (n={len(st['pairs'])})" for st in reversed(stages)])
    fig.tight_layout()
    save(fig, "fig7-phase6-reduction-ci")

    # fig8: wall-clock vs billable minutes per stage with bootstrap CI of each median
    fig, ax = plt.subplots(figsize=(6.4, 4.4))
    pts = []
    for st in stages:
        w, bmn = st["metrics"]["wall_clock_s"], st["metrics"]["billable_min"]
        pts.append((f"Baseline (round {st['round'].upper()})", "baseline", w["baseline_p50"] / 60, bmn["baseline_p50"],
                    w["ci95"]["baseline_p50"], bmn["ci95"]["baseline_p50"]))
        pts.append((st["label"].lstrip("+ "), st["key"], w["stage_p50"] / 60, bmn["stage_p50"],
                    w["ci95"]["stage_p50"], bmn["ci95"]["stage_p50"]))
    seen = set()
    for label, key, x, y, cx, cy in pts:
        if (label, round(x, 4), y) in seen:
            continue
        seen.add((label, round(x, 4), y))
        ax.errorbar(x, y, xerr=[[x - cx[0] / 60], [cx[1] / 60 - x]], yerr=[[y - cy[0]], [cy[1] - y]], fmt=MARKER[key],
                    color=PALETTE[key], ms=8, capsize=3, lw=1.2, mec="white", mew=1)
        off, ha = {"baseline": ((8, 6), "left") if "A)" in label else ((8, -14), "left"),
                   "cache": ((-8, -16), "right")}.get(key, ((8, 6), "left"))
        ax.annotate(label, (x, y), xytext=off, textcoords="offset points", fontsize=8, color="#111827", ha=ha)
    ax.set_xlabel("median wall-clock per run (minutes)")
    ax.set_ylabel("median billable minutes per run")
    ax.set_xlim(left=0)
    ax.set_ylim(bottom=0)
    ax.set_title("Speed vs billed compute, paired runs (bars: 95% bootstrap CI of each median)", loc="left", fontsize=10)
    fig.tight_layout()
    save(fig, "fig8-phase6-time-vs-billable")

    # fig9: wall-clock reduction by category, per stage (small multiples)
    cats = ["frontend", "backend", "analytics", "shared-lib", "docs", "config"]
    fig, axes = plt.subplots(1, len(stages), figsize=(3.2 * len(stages), 3.0), sharey=True, squeeze=False)
    for ax, st in zip(axes[0], stages):
        for i, cat in enumerate(cats):
            r = st["by_category"].get(cat)
            if not r or not r["wall_clock_s"].get("n"):
                ax.annotate("no pairs", (0, len(cats) - 1 - i), fontsize=7, color="#6b7280", va="center")
                continue
            m = r["wall_clock_s"]
            v = m["reduction_ratio_of_medians"] * 100
            y = len(cats) - 1 - i
            ax.barh(y, v, color=PALETTE[st["key"]], height=0.55, alpha=0.85)
            c = m["ci95"]["reduction_ratio_of_medians"] if m.get("ci95") else None
            if c:
                ax.errorbar(v, y, xerr=[[v - c[0] * 100], [c[1] * 100 - v]], fmt="none", ecolor="#111827",
                            capsize=3, lw=1)
            ax.annotate(f"{v:.0f}% (n={m['n']})", (0, y), xytext=(3, 9), textcoords="offset points", fontsize=7,
                        color="#374151")
        ax.axvline(0, color="#6b7280", lw=1)
        ax.set_title(st["label"], loc="left", fontsize=10)
        ax.set_xlabel("wall-clock reduction (%)")
        ax.grid(axis="y", visible=False)
    axes[0][0].set_yticks(range(len(cats)))
    axes[0][0].set_yticklabels(list(reversed(cats)))
    fig.tight_layout()
    save(fig, "fig9-phase6-category-reduction")
    return made, True


def svg_fallback(res, outdir: Path) -> list[str]:
    """Standard-library SVG (no PNG) when matplotlib is unavailable: figures 6-8 in simplified form."""
    stages = figure_data(res)
    font = "font-family='Segoe UI, Helvetica, Arial, sans-serif'"

    def svg(w, h, body):
        return (f"<svg xmlns='http://www.w3.org/2000/svg' width='{w}' height='{h}' viewBox='0 0 {w} {h}' {font}>"
                f"<rect width='100%' height='100%' fill='white'/>{body}</svg>")

    def t(x, y, s, size=11, anchor="start", color="#111827"):
        return f"<text x='{x:.1f}' y='{y:.1f}' font-size='{size}' text-anchor='{anchor}' fill='{color}'>{escape(str(s))}</text>"

    made = []
    # fig6
    W, PH = 760, 170
    body = ""
    for i, st in enumerate(stages):
        top = 20 + i * PH
        vals = [p[k]["wall_clock_s"] / 60 for p in st["pairs"] for k in ("baseline", "stage")]
        ymax = max(vals) * 1.1
        X = lambda c: 60 + (W - 80) * (c - 0.5) / 30  # noqa: E731
        Y = lambda v: top + PH - 30 - (PH - 60) * v / ymax  # noqa: E731
        body += t(60, top + 14, f"{st['label']} vs baseline, round {st['round'].upper()} (minutes)", 12)
        for p in st["pairs"]:
            x = X(p["commit_id"])
            yb, ys = Y(p["baseline"]["wall_clock_s"] / 60), Y(p["stage"]["wall_clock_s"] / 60)
            body += f"<line x1='{x:.1f}' x2='{x:.1f}' y1='{yb:.1f}' y2='{ys:.1f}' stroke='#d1d5db'/>"
            body += f"<circle cx='{x:.1f}' cy='{yb:.1f}' r='4' fill='{PALETTE['baseline']}'/>"
            body += f"<rect x='{x - 4:.1f}' y='{ys - 4:.1f}' width='8' height='8' fill='{PALETTE[st['key']]}'/>"
        body += f"<line x1='60' x2='{W - 20}' y1='{Y(0):.1f}' y2='{Y(0):.1f}' stroke='#9ca3af'/>"
    (outdir / "fig6-phase6-paired-wallclock.svg").write_text(svg(W, 20 + PH * len(stages), body), encoding="utf-8")
    made.append("fig6-phase6-paired-wallclock.svg")
    # fig7
    rs = [(st, st["metrics"]["wall_clock_s"]) for st in stages]
    lo = min(min(m["ci95"]["reduction_ratio_of_medians"][0], 0) for _, m in rs)
    hi = max(m["ci95"]["reduction_ratio_of_medians"][1] for _, m in rs)
    W, H = 760, 60 + 50 * len(rs)
    X = lambda v: 220 + (W - 400) * (v - lo) / ((hi - lo) or 1)  # noqa: E731
    body = t(20, 22, "Wall-clock reduction of the median vs paired baseline, 95% bootstrap CI", 13)
    for i, (st, m) in enumerate(rs):
        y = 50 + i * 50
        r = m["reduction_ratio_of_medians"]
        c = m["ci95"]["reduction_ratio_of_medians"]
        body += t(210, y + 4, f"{st['label']} (n={m['n']})", 11, "end")
        x0, x1 = sorted((X(0), X(r)))
        body += f"<rect x='{x0:.1f}' y='{y - 9}' width='{x1 - x0:.1f}' height='18' fill='{PALETTE[st['key']]}'/>"
        body += f"<line x1='{X(c[0]):.1f}' x2='{X(c[1]):.1f}' y1='{y}' y2='{y}' stroke='#111827' stroke-width='2'/>"
        body += t(W - 170, y + 4, f"{r * 100:.1f}% [{c[0] * 100:.1f}, {c[1] * 100:.1f}]", 11)
    (outdir / "fig7-phase6-reduction-ci.svg").write_text(svg(W, H, body), encoding="utf-8")
    made.append("fig7-phase6-reduction-ci.svg")
    # fig8
    pts = []
    for st in stages:
        w, b = st["metrics"]["wall_clock_s"], st["metrics"]["billable_min"]
        pts += [("Baseline " + st["round"].upper(), "baseline", w["baseline_p50"] / 60, b["baseline_p50"]),
                (st["label"], st["key"], w["stage_p50"] / 60, b["stage_p50"])]
    W, H = 640, 420
    xm, ym = max(p[2] for p in pts) * 1.3, max(p[3] for p in pts) * 1.3
    X = lambda v: 70 + (W - 100) * v / xm  # noqa: E731
    Y = lambda v: H - 60 - (H - 110) * v / ym  # noqa: E731
    body = t(70, 26, "Median wall-clock (min, x) vs median billable minutes (y), paired runs", 13)
    body += f"<line x1='70' x2='{W - 30}' y1='{H - 60}' y2='{H - 60}' stroke='#9ca3af'/><line x1='70' x2='70' y1='50' y2='{H - 60}' stroke='#9ca3af'/>"
    for label, key, x, y in pts:
        body += f"<circle cx='{X(x):.1f}' cy='{Y(y):.1f}' r='7' fill='{PALETTE[key]}'/>" + t(X(x) + 10, Y(y) + 4, label)
    (outdir / "fig8-phase6-time-vs-billable.svg").write_text(svg(W, H, body), encoding="utf-8")
    made.append("fig8-phase6-time-vs-billable.svg")
    return made


# ---------------------------------------------------------------- main

def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(ROOT / "experiments/results/cipro.sqlite"))
    ap.add_argument("--resamples", type=int, default=10_000)
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--no-figures", action="store_true")
    ap.add_argument("--md", default=str(ROOT / "docs/phase-results/phase-6-results.md"))
    ap.add_argument("--json-dir", default=str(ROOT / "experiments/results"), help="where the analysis JSON goes")
    ap.add_argument("--fig-dir", default=str(ROOT / "docs/dissertation/figures"))
    args = ap.parse_args()
    db = Path(args.db)
    if not db.exists():
        print(f"database not found: {db} (run `cipro rebuild` first)", file=sys.stderr)
        return 2
    con = connect_ro(db)
    t0 = time.time()
    res = analyse(con, args.resamples, args.seed)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    res["generated_at"] = stamp
    res["config"] = {"db": db.resolve().relative_to(ROOT).as_posix() if db.resolve().is_relative_to(ROOT) else str(db),
                     "resamples": args.resamples, "seed": args.seed, "rng": "python random.Random, choices()",
                     "ci": "percentile bootstrap, 95%", "pairing": "same head SHA per branch; latest SHA where both succeeded",
                     "test_job_regex": TEST_JOB_RE.pattern, "python": sys.version.split()[0]}
    jdir = Path(args.json_dir)
    out_json = jdir / f"phase6-analysis-{stamp}.json"
    n = 0
    while out_json.exists():  # never overwrite an earlier analysis
        n += 1
        out_json = jdir / f"phase6-analysis-{stamp}-{n}.json"
    figs, png_ok = ([], False) if args.no_figures else make_figures(res, Path(args.fig_dir))
    res["figures"] = figs
    out_json.write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    json_rel = out_json.resolve().relative_to(ROOT).as_posix() if out_json.resolve().is_relative_to(ROOT) else str(out_json)
    md = render_md(res, json_rel, figs, png_ok, args)
    Path(args.md).write_text(md, encoding="utf-8")
    print(f"wrote {json_rel}")
    print(f"wrote {args.md}")
    print("figures:", ", ".join(figs) if figs else "none", "" if png_ok or not figs else "(PNG skipped: no matplotlib)")
    for k, st in res["stages"].items():
        w = st["metrics"].get("wall_clock_s", {})
        if w.get("n"):
            c = w["ci95"]
            print(f"{st['label']:>17}: {len(st['pairs'])} pairs, {len(st['excluded'])} excluded; wall p50 "
                  f"{w['baseline_p50']:.0f}s -> {w['stage_p50']:.0f}s, diff {w['diff_of_medians']:+.0f}s "
                  f"[{c['diff_of_medians'][0]:+.0f}, {c['diff_of_medians'][1]:+.0f}], reduction "
                  f"{w['reduction_ratio_of_medians'] * 100:.1f}% [{c['reduction_ratio_of_medians'][0] * 100:.1f}, "
                  f"{c['reduction_ratio_of_medians'][1] * 100:.1f}]")
        else:
            print(f"{st['label']:>17}: no pairs")
    print(f"done in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
