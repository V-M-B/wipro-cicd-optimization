"""Generate docs/phase-results/phase-3-results.md (parallelization and duration-balanced sharding).

Everything in the document is computed here from:
  - experiments/results/cipro.sqlite         (replay round B: ci-baseline.yml vs ci-parallel.yml on exp/b/*)
  - experiments/durations/*.json             (duration snapshots shardkit plans with in CI)
  - experiments/results/shard-curve-*.json   (latest output of `python scripts/shard_curve.py summarize`)
  - experiments/results/shard-curve-dispatches.jsonl (dispatch log of `shard_curve.py run`)
The script works on partial data and states in the document what is still missing. It only reads the database.

Usage:
    python scripts/report_phase3.py                 # writes the document, the figure and a results JSON
    python scripts/report_phase3.py --no-archive    # do not write experiments/results/phase3-report-*.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools/cipro/src"))
sys.path.insert(0, str(ROOT / "tools/shardkit/src"))
from cipro.compare import compare_runs, to_markdown  # noqa: E402
from cipro.metrics import median, percentile, run_metrics, seconds, workflow_runs  # noqa: E402
from shardkit import core as shardkit  # noqa: E402

A_WF, B_WF = "ci-baseline.yml", "ci-parallel.yml"
GLOB = "exp/b/*"
RESULTS = ROOT / "experiments/results"
DB = ROOT / "experiments/results/cipro.sqlite"
DISPATCH_LOG = ROOT / "experiments/results/shard-curve-dispatches.jsonl"
DOC = ROOT / "docs/phase-results/phase-3-results.md"
FIG_DIR = ROOT / "docs/dissertation/figures"
FIG_SVG = FIG_DIR / "fig-shard-curve.svg"
WORKFLOW = ROOT / ".github/workflows/ci-parallel.yml"
TARGET_RATIO = 0.40
CURVE_SHARDS = [1, 2, 4, 8]
CI_DEFAULT_SHARDS = 2  # `inputs.shards || '2'` in ci-parallel.yml; push events use the default

# Suites that ci-parallel.yml splits with shardkit: same globs and options as the workflow.
SUITES = [
    {"suite": "orders-api integration tests", "job": "orders-it", "framework": "junit",
     "durations": "experiments/durations/orders-it.json",
     "units": ["apps/orders-api/src/test/java/**/*IT.java"], "strip": None,
     "step": "orders-api - integration tests (shard"},
    {"suite": "web unit tests (Vitest)", "job": "web-unit", "framework": "vitest",
     "durations": "experiments/durations/web-unit.json",
     "units": ["apps/web/src/**/*.test.ts", "apps/web/src/**/*.test.tsx"], "strip": "apps/web",
     "step": "web - unit tests with coverage (shard"},
    {"suite": "analytics tests (pytest)", "job": "analytics-test", "framework": "pytest",
     "durations": "experiments/durations/analytics.json",
     "units": ["apps/analytics/tests/**/test_*.py"], "strip": "apps/analytics",
     "step": "analytics - tests with coverage (shard"},
]


def rel(p: Path) -> str:
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except ValueError:  # test outputs outside the repository
        return p.as_posix()


def mmss(s: float | None) -> str:
    if s is None:
        return "n/a"
    s = round(s)
    sign = "-" if s < 0 else ""
    s = abs(s)
    return f"{sign}{s // 60}m {s % 60:02d}s"


def num(v: float | None, nd: int = 0) -> str:
    return "n/a" if v is None else f"{v:,.{nd}f}"


def mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


# ---------------------------------------------------------------- round B pairing

def manifest_commits() -> list[dict]:
    with (ROOT / "experiments/commits/manifest.toml").open("rb") as f:
        return tomllib.load(f)["commit"]


def round_b(con: sqlite3.Connection) -> dict:
    a_all = workflow_runs(con, A_WF, branch_glob=GLOB, success_only=False)
    b_all = workflow_runs(con, B_WF, branch_glob=GLOB, success_only=False)
    res = compare_runs(a_all, b_all, mode="branch")
    by_id = {r.id: r for r in a_all + b_all}
    pairs = [(by_id[p["a_run_id"]], by_id[p["b_run_id"]]) for p in res["paired_runs"]]
    branches = sorted({r.head_branch for r in a_all + b_all})
    paired_branches = {a.head_branch for a, _ in pairs}
    return {"res": res, "pairs": pairs, "branches": branches,
            "unpaired_branches": [b for b in branches if b not in paired_branches],
            "a_all": a_all, "b_all": b_all}


def paired_table(pairs) -> tuple[list[dict], dict]:
    def col(side, attr):
        return [getattr(p[side], attr) for p in pairs if getattr(p[side], attr) is not None]

    metrics = [
        ("wall_clock_s", "Wall-clock", mmss),
        ("time_to_first_job_s", "Time to first job (queue before first job)", lambda v: num(v) + " s"),
        ("queue_total_s", "Queue time, sum over jobs", lambda v: num(v) + " s"),
        ("job_seconds", "Compute used (job-seconds)", num),
        ("billable_min", "Billable minutes", lambda v: num(v, 1)),
        ("cost_usd", "Cost per run (USD, GitHub-hosted list price)", lambda v: "n/a" if v is None else f"${v:.4f}"),
    ]
    rows, raw = [], {}
    for attr, label, f in metrics:
        a, b = col(0, attr), col(1, attr)
        if not a or not b:
            continue
        diffs = [getattr(y, attr) - getattr(x, attr) for x, y in pairs
                 if getattr(x, attr) is not None and getattr(y, attr) is not None]
        r = {"metric": attr, "n": len(a), "a_p50": median(a), "a_p95": percentile(a, 95), "a_mean": mean(a),
             "b_p50": median(b), "b_p95": percentile(b, 95), "b_mean": mean(b), "paired_diff_p50": median(diffs)}
        raw[attr] = r
        rows.append([label, f(r["a_p50"]), f(r["a_p95"]), f(r["a_mean"]), f(r["b_p50"]), f(r["b_p95"]),
                     f(r["b_mean"]), f(r["paired_diff_p50"])])
    return rows, raw


# ---------------------------------------------------------------- shard imbalance

def planned_imbalance() -> list[dict]:
    os.chdir(ROOT)  # the workflow's globs are relative to the repository root
    out = []
    for s in SUITES:
        durations = json.loads((ROOT / s["durations"]).read_text(encoding="utf-8"))
        units = shardkit.discover(s["units"], s["framework"], strip_prefix=s["strip"])
        missing = sorted(u for u in units if u not in durations)
        for n in CURVE_SHARDS:
            lpt = shardkit.imbalance(shardkit.plan_lpt(durations, units, n), durations)
            rr = shardkit.imbalance(shardkit.plan_round_robin(units, n), durations)
            out.append({"suite": s["suite"], "job": s["job"], "shards": n, "units": len(units),
                        "units_missing_from_snapshot": len(missing), "missing": missing,
                        "total_s": round(sum(lpt["loads_s"]), 3),
                        "largest_unit_s": max((durations.get(u, 0.0) for u in units), default=0.0),
                        "lpt": lpt, "round_robin": rr})
    return out


def measured_imbalance(con: sqlite3.Connection, run_ids: list[int]) -> dict:
    """Per suite: max - min shard job duration and test-step duration in each run, then median over runs."""
    out = {}
    for s in SUITES:
        job_spreads, step_spreads, n_shards = [], [], set()
        for rid in run_ids:
            jobs = con.execute("SELECT id, name, conclusion, started_at, completed_at FROM jobs WHERE run_id=? "
                               "AND name LIKE ?", (rid, s["job"] + " (%")).fetchall()
            if len(jobs) < 2 or any(j["conclusion"] != "success" for j in jobs):
                continue
            n_shards.add(len(jobs))
            jd = [seconds(j["started_at"], j["completed_at"]) for j in jobs]
            sd = []
            for j in jobs:
                st = con.execute("SELECT started_at, completed_at FROM steps WHERE job_id=? AND name LIKE ?",
                                 (j["id"], s["step"] + "%")).fetchone()
                sd.append(seconds(st["started_at"], st["completed_at"]) if st else None)
            if None not in jd:
                job_spreads.append(max(jd) - min(jd))
            if None not in sd:
                step_spreads.append(max(sd) - min(sd))
        out[s["job"]] = {"suite": s["suite"], "runs": len(job_spreads), "shards_per_run": sorted(n_shards),
                         "job_spread_p50_s": median(job_spreads), "job_spread_max_s": max(job_spreads, default=None),
                         "test_step_spread_p50_s": median(step_spreads),
                         "test_step_spread_max_s": max(step_spreads, default=None)}
    return out


# ---------------------------------------------------------------- shard curve

def shard_curve(con: sqlite3.Connection) -> dict:
    dispatches = []
    if DISPATCH_LOG.exists():
        dispatches = [json.loads(l) for l in DISPATCH_LOG.read_text(encoding="utf-8").splitlines() if l.strip()]
    for d in dispatches:
        d["in_db"] = con.execute("SELECT 1 FROM runs WHERE id=?", (d["run_id"],)).fetchone() is not None
    summaries = sorted(RESULTS.glob("shard-curve-2*.json"))
    summary = json.loads(summaries[-1].read_text(encoding="utf-8")) if summaries else None
    points = summary["points"] if summary else []
    # wall-clock p95 / billable mean and measured imbalance per shard count, from the same run ids
    for p in points:
        ms = [run_metrics(con, rid) for rid in p["run_ids"]]
        p["wall_p95_s"] = percentile([m.wall_clock_s for m in ms if m.wall_clock_s is not None], 95)
        p["billable_mean"] = mean([m.billable_min for m in ms])
        p["imbalance"] = measured_imbalance(con, p["run_ids"]) if p["shards"] > 1 else None
    return {"dispatches": dispatches, "summary_file": rel(summaries[-1]) if summaries else None, "points": points}


def curve_svg(points: list[dict]) -> str:
    """Two panels (one measure each, no dual axis): wall-clock p50 and billable minutes p50 vs shard count."""
    W, H, PW, T, B, L = 760, 300, 300, 56, 46, 64
    color, font = "#d97706", "font-family='Segoe UI, Helvetica, Arial, sans-serif'"
    xs = [p["shards"] for p in points]

    def panel(x0, key, title, unit, fmt):
        vals = [p[key] for p in points]
        raw_step = (max(vals) * 1.15 if max(vals) > 0 else 1) / 4
        mag = 10 ** len(str(int(raw_step))) / 10 if raw_step >= 1 else 1
        step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw_step)
        top = step * 4
        X = lambda n: x0 + L + (CURVE_SHARDS.index(n) if n in CURVE_SHARDS else 0) * (PW - L) / (len(CURVE_SHARDS) - 1)
        Y = lambda v: T + (H - T - B) * (1 - v / top)
        g = [f"<text x='{x0 + L}' y='{T - 18}' font-size='13' font-weight='bold' fill='#111827'>{escape(title)}</text>"]
        for i in range(5):
            v = top * i / 4
            g.append(f"<line x1='{x0 + L}' x2='{x0 + PW}' y1='{Y(v):.1f}' y2='{Y(v):.1f}' stroke='#e5e7eb'/>")
            g.append(f"<text x='{x0 + L - 6}' y='{Y(v) + 4:.1f}' font-size='10' text-anchor='end' fill='#6b7280'>"
                     f"{fmt(v)}</text>")
        for n in CURVE_SHARDS:
            g.append(f"<text x='{X(n):.1f}' y='{H - B + 16}' font-size='10' text-anchor='middle' fill='#374151'>{n}</text>")
        g.append(f"<text x='{x0 + (L + PW) / 2:.0f}' y='{H - 10}' font-size='11' text-anchor='middle' fill='#374151'>"
                 f"shards per sharded suite</text>")
        g.append(f"<text x='{x0 + 14}' y='{(T + H - B) / 2:.0f}' font-size='11' text-anchor='middle' fill='#374151' "
                 f"transform='rotate(-90 {x0 + 14} {(T + H - B) / 2:.0f})'>{escape(unit)}</text>")
        pts = " ".join(f"{X(p['shards']):.1f},{Y(p[key]):.1f}" for p in points)
        g.append(f"<polyline points='{pts}' fill='none' stroke='{color}' stroke-width='2'/>")
        for p in points:
            g.append(f"<circle cx='{X(p['shards']):.1f}' cy='{Y(p[key]):.1f}' r='4.5' fill='{color}' "
                     f"stroke='white' stroke-width='2'><title>{p['shards']} shards: {fmt(p[key])} "
                     f"(n={p['n']})</title></circle>")
            g.append(f"<text x='{X(p['shards']):.1f}' y='{Y(p[key]) - 10:.1f}' font-size='10' text-anchor='middle' "
                     f"fill='#111827'>{fmt(p[key])}</text>")
        return "".join(g)

    ns = ", ".join(f"{p['shards']}: n={p['n']}" for p in points)
    body = (panel(0, "wall_p50_s", "Wall-clock p50", "seconds", lambda v: f"{v:.0f}")
            + panel(W // 2, "billable_p50", "Billable minutes p50", "minutes per run", lambda v: f"{v:.0f}"))
    missing = [n for n in CURVE_SHARDS if n not in xs]
    note = f"ci-parallel.yml workflow_dispatch runs on main; successful runs per shard count ({ns})"
    if missing:
        note += f"; no data for {', '.join(map(str, missing))} shards"
    return (f"<svg xmlns='http://www.w3.org/2000/svg' width='{W}' height='{H + 18}' viewBox='0 0 {W} {H + 18}' {font}>"
            f"<rect width='100%' height='100%' fill='white'/>{body}"
            f"<text x='{L}' y='{H + 12}' font-size='10' fill='#6b7280'>{escape(note)}</text></svg>")


# ---------------------------------------------------------------- non-success runs

def job_timeouts() -> dict[str, int]:
    """timeout-minutes per job key, read from ci-parallel.yml (2-space job keys, 4-space properties)."""
    out, cur = {}, None
    for line in WORKFLOW.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if m:
            cur = m.group(1)
        m = re.match(r"^    timeout-minutes:\s*(\d+)", line)
        if m and cur:
            out[cur] = int(m.group(1))
    return out


def non_success(con: sqlite3.Connection) -> list[dict]:
    timeouts = job_timeouts()
    rows = con.execute("SELECT id, head_branch, head_sha, conclusion, created_at FROM runs WHERE workflow=? AND "
                       "head_branch GLOB ? AND (conclusion IS NULL OR conclusion != 'success') ORDER BY created_at",
                       (B_WF, GLOB)).fetchall()
    out = []
    for r in rows:
        jobs = con.execute("SELECT id, name, conclusion, started_at, completed_at FROM jobs WHERE run_id=? AND "
                           "conclusion NOT IN ('success','skipped')", (r["id"],)).fetchall()
        findings = []
        for j in jobs:
            dur = seconds(j["started_at"], j["completed_at"])
            limit = timeouts.get(j["name"].split(" (")[0])
            st = con.execute("SELECT name, conclusion, started_at, completed_at FROM steps WHERE job_id=? AND "
                             "conclusion NOT IN ('success','skipped') ORDER BY number", (j["id"],)).fetchone()
            hit = limit is not None and dur is not None and dur >= limit * 60 - 60
            findings.append({"job": j["name"], "conclusion": j["conclusion"], "job_s": dur, "timeout_min": limit,
                             "at_timeout": hit, "step": st["name"] if st else None,
                             "step_s": seconds(st["started_at"], st["completed_at"]) if st else None})
        timeout_jobs = [f for f in findings if f["at_timeout"]]
        if timeout_jobs:
            kind = "job timeout"
        elif r["conclusion"] == "failure":
            kind = "step failure"
        elif r["conclusion"] == "cancelled":
            kind = "cancelled before any job reached its timeout"
        else:
            kind = r["conclusion"] or "not completed"
        out.append({"run_id": r["id"], "branch": r["head_branch"], "sha": r["head_sha"], "conclusion": r["conclusion"],
                    "kind": kind, "jobs": findings})
    return out


def slowest_job(con: sqlite3.Connection, run_id: int) -> str:
    jobs = con.execute("SELECT id, name, started_at, completed_at FROM jobs WHERE run_id=?", (run_id,)).fetchall()
    timed = [(seconds(j["started_at"], j["completed_at"]) or 0, j) for j in jobs]
    if not timed:
        return "n/a"
    d, j = max(timed, key=lambda t: t[0])
    steps = [(seconds(a, b) or 0, n) for n, a, b in con.execute(
        "SELECT name, started_at, completed_at FROM steps WHERE job_id=?", (j["id"],)).fetchall()]
    sd, sn = max(steps, default=(0, "n/a"))
    return f"`{j['name']}` {mmss(d)} (“{sn}” {mmss(sd)})"


def failed_log_line(run_id: int) -> str | None:
    """First error-looking line of `gh run view <id> --log-failed` (read-only); None if gh is unavailable."""
    if not shutil.which("gh"):
        return None
    try:
        r = subprocess.run(["gh", "run", "view", str(run_id), "--log-failed"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        msg = line.split("\t")[-1]
        msg = re.sub(r"^﻿?\d{4}-\d\d-\d\dT[\d:.]+Z\s*", "", msg)
        if re.search(r"Failed to fetch|ERROR|Error:|error:", msg) and "Process completed with exit code" not in msg:
            return msg.strip()[:240]
    return None


def step_baseline(con: sqlite3.Connection, run_ids: list[int], step: str) -> dict:
    if not run_ids:
        return {"n": 0, "p50_s": None, "max_s": None}
    q = ",".join("?" * len(run_ids))
    ds = [seconds(a, b) for a, b in con.execute(
        f"SELECT s.started_at, s.completed_at FROM steps s JOIN jobs j ON j.id=s.job_id WHERE j.run_id IN ({q}) "
        f"AND s.name=? AND s.conclusion='success'", [*run_ids, step]).fetchall()]
    ds = [d for d in ds if d is not None]
    return {"n": len(ds), "p50_s": median(ds), "max_s": max(ds, default=None)}


# ---------------------------------------------------------------- document

def table(header: list[str], rows: list[list], align: str | None = None) -> list[str]:
    align = align or "|" + "|".join("---" if i == 0 else "---:" for i in range(len(header))) + "|"
    return ["| " + " | ".join(header) + " |", align] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]


def main() -> int:
    global RESULTS, DISPATCH_LOG, DOC, FIG_SVG
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--no-archive", action="store_true", help="do not write experiments/results/phase3-report-*.json")
    ap.add_argument("--results-dir", default=str(RESULTS),
                    help="where shard-curve-*.json, the dispatch log and the archive JSON live (testing)")
    ap.add_argument("--doc", default=str(DOC))
    ap.add_argument("--fig", default=str(FIG_SVG))
    ap.add_argument("--no-gh", action="store_true", help="do not call `gh run view --log-failed` (read-only)")
    args = ap.parse_args()
    RESULTS, DOC, FIG_SVG = Path(args.results_dir), Path(args.doc), Path(args.fig)
    DISPATCH_LOG = RESULTS / "shard-curve-dispatches.jsonl"
    con = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro", uri=True)  # read-only
    con.row_factory = sqlite3.Row

    commits = manifest_commits()
    rb = round_b(con)
    pairs, res = rb["pairs"], rb["res"]
    n_expected, n_paired = len(commits), len(pairs)
    rows, raw = paired_table(pairs)
    wall = raw.get("wall_clock_s")
    ratio = wall["b_p50"] / wall["a_p50"] if wall and wall["a_p50"] else None
    pair_ratios = [b.wall_clock_s / a.wall_clock_s for a, b in pairs if a.wall_clock_s and b.wall_clock_s]
    planned = planned_imbalance()
    measured = measured_imbalance(con, [b.id for _, b in pairs])
    curve = shard_curve(con)
    bad = non_success(con)
    b_ok_ids = [r.id for r in rb["b_all"] if r.conclusion == "success"]
    pw_step = step_baseline(con, b_ok_ids, "Install Playwright system dependencies")

    partial = []
    if n_paired < n_expected:
        partial.append(f"{n_paired} of {n_expected} commits paired")
    n_disp, n_disp_db = len(curve["dispatches"]), sum(d["in_db"] for d in curve["dispatches"])
    expected_disp = len(CURVE_SHARDS) * 3
    if not curve["dispatches"]:
        partial.append("shard curve: no dispatches yet")
    elif n_disp < expected_disp or n_disp_db < n_disp:
        partial.append(f"shard curve: {n_disp} of {expected_disp} dispatches recorded, {n_disp_db} fetched into the database")
    if curve["dispatches"] and not curve["points"]:
        partial.append("shard curve: `shard_curve.py summarize` has not been run")
    covered = {p["shards"] for p in curve["points"]}
    if curve["points"] and covered != set(CURVE_SHARDS):
        partial.append(f"shard curve summary covers shards {sorted(covered)} only")
    status = "PARTIAL DATA: " + "; ".join(partial) if partial else "complete data"
    print(status)

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    fig_written = False
    if curve["points"]:
        FIG_SVG.parent.mkdir(parents=True, exist_ok=True)
        FIG_SVG.write_text(curve_svg(curve["points"]), encoding="utf-8")
        fig_written = True

    archive = None if args.no_archive else RESULTS / f"phase3-report{'-partial' if partial else ''}-{stamp}.json"

    def write_archive() -> None:
        if archive is None:
            return
        archive.write_text(json.dumps({
            "generated_at": stamp, "status": status, "commits_expected": n_expected, "commits_paired": n_paired,
            "compare": res, "paired_table": raw, "wall_p50_ratio": ratio,
            "planned_imbalance": planned, "measured_imbalance_round_b": measured,
            "shard_curve": curve, "non_success_parallel_runs": bad,
            "playwright_system_deps_step_successful_runs": pw_step,
        }, indent=2, default=str), encoding="utf-8")

    L: list[str] = []
    L += ["# Phase 3 results — DAG parallelization and duration-balanced sharding (`ci-parallel.yml`)", ""]
    L += [f"_Generated by `python scripts/report_phase3.py` at {stamp}. Do not edit by hand; re-run the script._", ""]
    if partial:
        L += [f"> **Status: partial data.** {'; '.join(partial)}. Every number below is computed from the data "
              "available at generation time; tables are not final until this notice is gone.", ""]
    else:
        L += ["**Status:** all 30 round B commits paired and shard-curve data present.", ""]

    L += ["## What the stage changes", "",
          "Compared with `ci-cache.yml` (Phase 2), `ci-parallel.yml` keeps the same caches and runs the same build "
          "and test commands, but as a DAG of parallel jobs: `static-checks`, `orders-unit`, `orders-it` (sharded), "
          "`web-unit` (sharded), `web-build` → `web-e2e` (one job per browser), `analytics-test` (sharded) and "
          "`images` (matrix over three apps, build only) run in parallel, and `publish` pushes the images after every "
          "test job passed. The three sharded suites are split by `shardkit plan` (longest-processing-time first) "
          "using the duration snapshots in `experiments/durations/`. Push events use the default of "
          f"{CI_DEFAULT_SHARDS} shards; the `shards` input of `workflow_dispatch` drives the shard-count curve. "
          "Every job has `timeout-minutes`, matrices use `fail-fast: false`, and the workflow has a per-ref "
          "`concurrency` group with `cancel-in-progress`.", ""]

    L += ["## Commands run", "", "```bash",
          "# replay round B: the 30 patches on exp/b/NN-<category>; ci-baseline.yml and ci-parallel.yml run on each push",
          "python scripts/replay.py --label b --workflows ci-baseline.yml ci-parallel.yml",
          "# shard-count curve: workflow_dispatch of ci-parallel.yml on main, one at a time",
          "python scripts/shard_curve.py run --shards 1 2 4 8 --repeats 3",
          "cipro fetch --repo OWNER/REPO --workflow ci-baseline.yml --workflow ci-parallel.yml",
          "python scripts/shard_curve.py summarize",
          "cipro compare --a ci-baseline.yml --b ci-parallel.yml --branch-glob 'exp/b/*' --json <out.json>",
          "python scripts/report_phase3.py", "```", ""]

    L += ["## Raw data", "",
          f"- Database: `{rel(Path(args.db))}` (rebuildable offline with `cipro rebuild` from `experiments/results/raw/`)",
          f"- Raw API JSON: `experiments/results/raw/{A_WF}/`, `experiments/results/raw/{B_WF}/`",
          f"- Shard-curve dispatch log: `{rel(DISPATCH_LOG)}`" + ("" if DISPATCH_LOG.exists() else " (does not exist yet)"),
          f"- Shard-curve summary: " + (f"`{curve['summary_file']}`" if curve["summary_file"] else "none yet "
                                         "(`shard_curve.py summarize` not run)"),
          "- Duration snapshots: " + ", ".join(f"`{s['durations']}`" for s in SUITES),
          "- This report's numbers: " + (f"`{rel(archive)}`" if archive else "not archived (`--no-archive`)"), ""]

    L += [f"## Round B: baseline vs parallel on the same commits", ""]
    L += [f"Pairing (cipro `--pairing branch`): per branch, the baseline and parallel runs on the same head SHA; "
          "if a branch was re-pushed, the latest SHA on which both runs succeeded. "
          f"**{n_paired} of {n_expected}** manifest commits are paired; "
          f"{len(rb['branches'])} `exp/b/*` branches are in the database."]
    if rb["unpaired_branches"]:
        L += [f" Branches in the database without a usable pair: "
              + ", ".join(f"`{b}`" for b in rb["unpaired_branches"]) + "."]
    L += [""]
    if rows:
        L += table(["Metric (paired runs)", "Baseline p50", "Baseline p95", "Baseline mean", "Parallel p50",
                    "Parallel p95", "Parallel mean", "Median paired diff (P−B)"], rows)
        L += ["", "Wall-clock is first job created → last job completed (includes queueing). Billable minutes round "
              "each job up to a whole minute (GitHub rule); cost uses the per-minute rate in "
              "`tools/cipro/src/cipro/pricing.toml`. Queue time: time to first job is the wait before the first job "
              "starts; the sum over jobs adds every job's wait, which grows with the number of jobs.", ""]
        L += ["`cipro compare` output (bootstrap CI of the median paired difference, and the excluded runs):", ""]
        L += [to_markdown(res, A_WF, B_WF), ""]
        L += ["Per commit:", ""]
        L += table(["Branch", "SHA", "Baseline run", "Parallel run", "Baseline wall", "Parallel wall", "Ratio",
                    "Billable B / P", "Parallel: slowest job (longest step)"],
                   [[f"`{a.head_branch}`", f"`{a.head_sha[:7]}`", a.id, b.id, mmss(a.wall_clock_s), mmss(b.wall_clock_s),
                     f"{b.wall_clock_s / a.wall_clock_s:.2f}" if a.wall_clock_s and b.wall_clock_s else "n/a",
                     f"{a.billable_min} / {b.billable_min}", slowest_job(con, b.id)]
                    for a, b in sorted(pairs, key=lambda p: p[0].head_branch)], "|---|---|---:|---:|---:|---:|---:|---:|---|")
        L += [""]
    else:
        L += ["No paired commits yet.", ""]

    L += ["### Wall-clock criterion", ""]
    if ratio is not None:
        met = ratio <= TARGET_RATIO
        L += [f"Wall-clock p50 parallel / baseline = {mmss(wall['b_p50'])} / {mmss(wall['a_p50'])} = "
              f"**{ratio * 100:.1f}%** against the target ≤ {TARGET_RATIO * 100:.0f}% → "
              f"**{'met' if met else 'not met'}**{' (on partial data)' if partial else ''}. "
              f"Median of the per-commit ratios: {median(pair_ratios) * 100:.1f}% (n={len(pair_ratios)}).", ""]
    else:
        L += ["Not computable yet: no paired commits.", ""]

    L += ["## Shard-count curve (1, 2, 4, 8 shards)", ""]
    if curve["dispatches"]:
        by_n: dict[int, list] = {}
        for d in curve["dispatches"]:
            by_n.setdefault(d["shards"], []).append(d)
        L += [f"Dispatches recorded in `{rel(DISPATCH_LOG)}`: {n_disp} ({n_disp_db} in the database)."]
        L += [""] + table(["Shards", "Dispatches", "Success", "Other conclusions", "In database"],
                          [[n, len(ds), sum(d["conclusion"] == "success" for d in ds),
                            ", ".join(f"{d['run_id']} {d['conclusion']}" for d in ds if d["conclusion"] != "success") or "—",
                            sum(d["in_db"] for d in ds)] for n, ds in sorted(by_n.items())]) + [""]
    else:
        L += [f"**No dispatches yet**: `{rel(DISPATCH_LOG)}` "
              + ("is empty." if DISPATCH_LOG.exists() else "does not exist."), ""]
    if curve["points"]:
        L += [f"From `{curve['summary_file']}` (successful runs only; p95 and mean recomputed from the same run ids):", ""]
        L += table(["Shards", "Runs", "Wall-clock p50", "Wall-clock p95", "Billable min p50", "Billable min mean",
                    "Job-seconds p50", "Run ids"],
                   [[p["shards"], p["n"], mmss(p["wall_p50_s"]), mmss(p["wall_p95_s"]), num(p["billable_p50"]),
                     num(p["billable_mean"], 1), num(p["job_seconds_p50"]), ", ".join(map(str, p["run_ids"]))]
                    for p in curve["points"]]) + [""]
        L += [f"![Wall-clock and billable minutes vs shards](../dissertation/figures/{FIG_SVG.name})", "",
              f"Figure: `{rel(FIG_SVG)}`. PNG: not produced here (no plotting library is installed); the PNG export "
              "is produced by the Phase 6 figure script owner.", ""]
    else:
        L += ["No shard-curve summary yet, so no table and no figure. "
              f"`{rel(FIG_SVG)}` is written when `shard_curve.py summarize` output exists.", ""]

    L += ["## Shard imbalance: shardkit vs naive round-robin", "",
          "Imbalance = max shard time − min shard time.", "",
          "### Planned, from the duration snapshots", "",
          "Computed with shardkit's own planner (`plan_lpt`, as used in CI) and with `plan_round_robin` on the same "
          "units: the test files/classes discovered with the workflow's globs, timed from the snapshot. "
          "**Round-robin was not measured in CI; its numbers are computed from the duration snapshot.**", ""]
    prow = []
    for p in planned:
        prow.append([p["suite"], p["shards"], p["units"], p["units_missing_from_snapshot"], num(p["total_s"], 1),
                     num(p["largest_unit_s"], 1),
                     num(p["lpt"]["max_s"], 1), num(p["lpt"]["spread_s"], 1),
                     num(p["round_robin"]["max_s"], 1), num(p["round_robin"]["spread_s"], 1)])
    L += table(["Suite", "Shards", "Units", "Units not in snapshot", "Total (s)", "Largest unit (s)",
                "shardkit max shard (s)", "shardkit imbalance (s)", "Round-robin max shard (s)",
                "Round-robin imbalance (s)"], prow, "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    miss = [p for p in planned if p["units_missing_from_snapshot"] and p["shards"] == CURVE_SHARDS[0]]
    if miss:
        L += ["", "Units without a snapshot duration are given the median snapshot duration (shardkit's rule): "
              + "; ".join(f"{p['suite']}: " + ", ".join(f"`{u}`" for u in p["missing"]) for p in miss) + "."]
    L += ["", "With one shard the imbalance is 0 by definition. No split can make the largest shard shorter than "
          "the largest unit, so once total / shards falls below the largest unit the imbalance grows again; with "
          "more shards than units some shards are empty and the imbalance equals the largest shard.", ""]

    L += ["### Measured in round B CI runs (shardkit plans, 2 shards)", ""]
    mrows = [[m["suite"], m["runs"], ",".join(map(str, m["shards_per_run"])) or "—", num(m["job_spread_p50_s"]),
              num(m["job_spread_max_s"]), num(m["test_step_spread_p50_s"]), num(m["test_step_spread_max_s"])]
             for m in measured.values()]
    L += table(["Suite", "Runs", "Shards", "Job-duration imbalance p50 (s)", "Job imbalance max (s)",
                "Test-step imbalance p50 (s)", "Test-step imbalance max (s)"], mrows)
    L += ["", "From the jobs and steps tables of the paired parallel runs. Job duration includes checkout, toolchain "
          "setup and cache restore; the test step is the framework run alone. Round-robin: not measured in CI; "
          "computed from the duration snapshot (table above).", ""]
    meas_curve = [p for p in curve["points"] if p.get("imbalance")]
    if meas_curve:
        L += ["Measured imbalance in the shard-curve runs (test-step imbalance p50 in s, per suite):", ""]
        L += table(["Shards"] + [s["suite"] for s in SUITES],
                   [[p["shards"]] + [num(p["imbalance"][s["job"]]["test_step_spread_p50_s"]) for s in SUITES]
                    for p in meas_curve]) + [""]

    L += ["## Timeouts, cancellations and transient failures", ""]
    if bad:
        L += [f"Every `{B_WF}` run on `exp/b/*` in the database that did not conclude `success`:", ""]
        brow = []
        for b in bad:
            det = "; ".join(f"`{j['job']}` {j['conclusion']} after {mmss(j['job_s'])}"
                            + (f" (timeout {j['timeout_min']} min)" if j["at_timeout"] else "")
                            + (f", step “{j['step']}” {mmss(j['step_s'])}" if j["step"] else "")
                            for j in b["jobs"] if j["at_timeout"] or j["step"]) or "all unfinished jobs cancelled"
            if b["kind"] == "step failure" and not args.no_gh:
                b["log_line"] = failed_log_line(b["run_id"])
                det += (f"; log: `{b['log_line']}` (from `gh run view {b['run_id']} --log-failed`)" if b["log_line"]
                        else "; failed-step log not available")
            brow.append([b["run_id"], f"`{b['branch']}`", f"`{b['sha'][:7]}`", b["conclusion"], b["kind"], det])
        L += table(["Run", "Branch", "SHA", "Conclusion", "Classification", "Detail"], brow,
                   "|---:|---|---|---|---|---|")
        n_to = sum(b["kind"] == "job timeout" for b in bad)
        L += ["", f"{n_to} of {len(bad)} runs were cancelled because a job reached its `timeout-minutes`. "
              f"For comparison, “Install Playwright system dependencies” took p50 {num(pw_step['p50_s'])} s "
              f"(max {num(pw_step['max_s'])} s, n={pw_step['n']} jobs) in the successful parallel runs. "
              "A cancelled run is classified as a timeout only when a cancelled job ran to within one minute of "
              "its limit; other cancellations are listed as such. The API does not record who or what cancelled a "
              "run.", "",
              "Re-pushed commits get a new SHA on the same branch; the pairing rule above uses the latest SHA on "
              "which both runs succeeded, and lists the earlier runs as excluded.", ""]
    else:
        L += ["No non-successful parallel runs on `exp/b/*` in the database.", ""]

    L += ["## Acceptance criteria (PLAN.md §4 Phase 3)", ""]
    crit = []
    if ratio is not None:
        crit.append(["Wall-clock p50 of the parallel stage ≤ 40% of baseline on the same commits",
                     ("**Met**" if ratio <= TARGET_RATIO else "**Not met**") + (" (partial data)" if partial else ""),
                     f"{ratio * 100:.1f}% ({mmss(wall['b_p50'])} vs {mmss(wall['a_p50'])}, {n_paired} paired commits)"])
    else:
        crit.append(["Wall-clock p50 ≤ 40% of baseline", "**Not measured yet**", "no paired commits"])
    if fig_written and covered == set(CURVE_SHARDS):
        crit.append(["Chart of wall-clock and billable minutes vs shards 1, 2, 4, 8", "**Met**", f"`{rel(FIG_SVG)}`"])
    elif fig_written:
        crit.append(["Chart of wall-clock and billable minutes vs shards 1, 2, 4, 8", "**Not met yet**",
                     f"chart covers shards {sorted(covered)} only"])
    else:
        crit.append(["Chart of wall-clock and billable minutes vs shards 1, 2, 4, 8", "**Not met yet**",
                     "no shard-curve data"])
    lpt2 = [p for p in planned if p["shards"] == CI_DEFAULT_SHARDS]
    crit.append(["Shard imbalance shardkit vs round-robin reported", "**Met (planned); CI measurement for shardkit only**",
                 "; ".join(f"{p['suite']}: {num(p['lpt']['spread_s'], 1)} s vs {num(p['round_robin']['spread_s'], 1)} s "
                           f"planned at {CI_DEFAULT_SHARDS} shards" for p in lpt2)])
    crit.append(["Tag `opt-parallel-v1`", "not checked by this script", "see `git tag`"])
    L += table(["Criterion", "Status", "Measured value"], crit, "|---|---|---|") + [""]

    L += ["## Open issues", ""]
    issues = list(partial)
    if any(b["kind"] == "job timeout" for b in bad):
        issues.append("`web-e2e` jobs intermittently hang in “Install Playwright system dependencies” "
                      "(`npx playwright install-deps`, apt) until the 20-minute job timeout; the cause is not visible "
                      "in the jobs API. The same step family was where the slow baseline runs spent their time in "
                      "Phase 2 ([phase-2-results.md](phase-2-results.md)).")
    for b in bad:
        if b["kind"] == "step failure":
            issues.append(f"Run {b['run_id']} failed in a test shard"
                          + (f" with `{b['log_line']}`" if b.get("log_line") else "")
                          + "; the workflow has no retry for downloads in `./mvnw` and similar steps.")
    slow_pw = [b.id for _, b in pairs if "Install Playwright system dependencies" in slowest_job(con, b.id)]
    if slow_pw:
        issues.append(f"In {len(slow_pw)} of {n_paired} paired parallel runs the slowest job's longest step is "
                      "“Install Playwright system dependencies” (per-commit table); the slowest of these drive the "
                      "parallel stage's p95 and mean.")
    if ratio is not None and ratio > TARGET_RATIO:
        issues.append(f"The ≤ 40% wall-clock target is not met on the current data ({ratio * 100:.1f}%).")
    issues.append("Billable minutes rise with parallelism because each job is rounded up to a whole minute; "
                  "see the paired table and the shard curve.")
    L += [f"- {i}" for i in issues] + [""]

    DOC.write_text("\n".join(L), encoding="utf-8")
    write_archive()
    print(f"{n_paired} of {n_expected} commits paired; excluded runs: {len(res['excluded'])}")
    if ratio is not None:
        print(f"wall-clock p50: baseline {wall['a_p50']:.0f} s, parallel {wall['b_p50']:.0f} s, ratio "
              f"{ratio * 100:.1f}% (target <= {TARGET_RATIO * 100:.0f}%: {'met' if ratio <= TARGET_RATIO else 'NOT met'})")
    print("shard curve: " + (f"{len(curve['points'])} shard counts summarised" if curve["points"]
                             else f"{n_disp} dispatches recorded, no summary yet" if n_disp else "no dispatches yet"))
    print(f"non-success parallel runs: {len(bad)} ({sum(b['kind'] == 'job timeout' for b in bad)} job timeouts)")
    print(f"wrote {rel(DOC)}" + (f", {rel(FIG_SVG)}" if fig_written else "") + (f", {rel(archive)}" if archive else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
