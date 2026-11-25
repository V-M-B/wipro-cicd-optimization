"""Paired comparison of two workflows over the same commits."""
from __future__ import annotations

from .metrics import RunMetrics, bootstrap_ci, median, percentile

METRICS = [
    ("wall_clock_s", "Wall-clock (s)"),
    ("time_to_first_job_s", "Time to first job (s)"),
    ("job_seconds", "Compute used (job-seconds)"),
    ("billable_min", "Billable minutes"),
    ("cost_usd", "Cost per run (USD)"),
]


def pair(a_runs: list[RunMetrics], b_runs: list[RunMetrics]) -> list[tuple[RunMetrics, RunMetrics]]:
    """Pair by head_sha. If a sha ran several times, keep the latest run of each workflow."""
    def latest(runs):
        out: dict[str, RunMetrics] = {}
        for r in sorted(runs, key=lambda r: r.created_at):
            out[r.head_sha] = r
        return out

    la, lb = latest(a_runs), latest(b_runs)
    return [(la[s], lb[s]) for s in sorted(set(la) & set(lb))]


PAIRING_MODES = ("branch", "sha")


def _ok(r: RunMetrics, require_success: bool) -> bool:
    return r.conclusion == "success" if require_success else r.conclusion is not None


def pair_with_exclusions(
    a_runs: list[RunMetrics], b_runs: list[RunMetrics], mode: str = "branch", require_success: bool = True,
) -> tuple[list[tuple[RunMetrics, RunMetrics]], list[dict]]:
    """Pair A and B runs on the same head SHA and account for every run that is not used.

    mode="branch": per head branch, use the latest SHA (by run creation time) on which both workflows have a
    usable run; older SHAs on the branch are excluded as superseded. This is the rule for replay branches,
    where one branch is one experiment commit that may have been re-pushed.
    mode="sha": every SHA on which both workflows have a usable run is one pair (for `main`).
    Within a SHA the latest usable run of each workflow is used. A run is usable when it concluded `success`
    (or, with require_success=False, when it completed at all).
    Returns (pairs sorted by SHA, excluded runs as dicts with run_id, side, workflow, head_branch, head_sha,
    conclusion and reason).
    """
    if mode not in PAIRING_MODES:
        raise ValueError(f"mode must be one of {PAIRING_MODES}")
    tagged = [("A", r) for r in a_runs] + [("B", r) for r in b_runs]
    groups: dict[str, list[tuple[str, RunMetrics]]] = {}
    for side, r in tagged:
        key = (r.head_branch or "") if mode == "branch" else r.head_sha
        groups.setdefault(key, []).append((side, r))

    pairs: list[tuple[RunMetrics, RunMetrics]] = []
    excluded: list[dict] = []
    for key in sorted(groups):
        members = groups[key]
        by_sha: dict[str, dict[str, list[RunMetrics]]] = {}
        for side, r in members:
            by_sha.setdefault(r.head_sha, {"A": [], "B": []})[side].append(r)
        last_seen = {sha: max(r.created_at for rs in d.values() for r in rs) for sha, d in by_sha.items()}
        usable = {sha: {s: sorted((r for r in rs if _ok(r, require_success)), key=lambda r: r.created_at)
                        for s, rs in d.items()} for sha, d in by_sha.items()}
        candidates = [sha for sha, d in usable.items() if d["A"] and d["B"]]
        chosen = max(candidates, key=lambda s: (last_seen[s], s)) if candidates else None
        if chosen:
            pairs.append((usable[chosen]["A"][-1], usable[chosen]["B"][-1]))
        used = {id(p) for p in pairs[-1]} if chosen else set()
        for side, r in members:
            if id(r) in used:
                continue
            other = "B" if side == "A" else "A"
            others = by_sha[r.head_sha][other]
            if not _ok(r, require_success):
                reason = f"conclusion {r.conclusion or 'none (not completed)'}"
            elif r.head_sha == chosen:
                reason = "older usable run of the same workflow on the same SHA"
            elif chosen is not None and r.head_sha in candidates:
                reason = f"superseded: branch is paired on later SHA {chosen[:7]}"
            elif not others:
                reason = f"no {other} run on the same SHA"
            else:
                desc = ", ".join(f"{o.id} {o.conclusion or 'not completed'}" for o in others)
                reason = f"{other} run on the same SHA not usable ({desc})"
            excluded.append({"run_id": r.id, "side": side, "workflow": r.workflow, "head_branch": r.head_branch,
                             "head_sha": r.head_sha, "conclusion": r.conclusion, "reason": reason})
    pairs.sort(key=lambda p: p[0].head_sha)
    excluded.sort(key=lambda e: (e["head_branch"] or "", e["side"], e["run_id"]))
    return pairs, excluded


def _rows(pairs: list[tuple[RunMetrics, RunMetrics]], seed: int) -> list[dict]:
    rows = []
    for attr, label in METRICS:
        xs = [(getattr(a, attr), getattr(b, attr)) for a, b in pairs
              if getattr(a, attr) is not None and getattr(b, attr) is not None]
        if not xs:
            continue
        a_vals, b_vals = [x for x, _ in xs], [y for _, y in xs]
        diff, lo, hi = bootstrap_ci(a_vals, b_vals, seed=seed)
        a50 = median(a_vals)
        rows.append({
            "metric": attr, "label": label, "n_pairs": len(xs),
            "a_p50": a50, "a_p95": percentile(a_vals, 95),
            "b_p50": median(b_vals), "b_p95": percentile(b_vals, 95),
            "diff_p50": diff, "diff_ci95": [lo, hi],
            "reduction_pct": (-diff / a50 * 100) if a50 else None,
        })
    return rows


def compare(a_runs: list[RunMetrics], b_runs: list[RunMetrics], seed: int = 20261025) -> dict:
    """Pair by SHA (latest run of each workflow per SHA) over runs the caller already filtered."""
    pairs = pair(a_runs, b_runs)
    return {"pairs": len(pairs), "shas": [a.head_sha for a, _ in pairs], "rows": _rows(pairs, seed)}


def compare_runs(
    a_runs: list[RunMetrics], b_runs: list[RunMetrics], mode: str = "branch", require_success: bool = True,
    seed: int = 20261025,
) -> dict:
    """Like `compare`, but takes runs of every conclusion, pairs them with `pair_with_exclusions` and reports
    the runs it did not use."""
    pairs, excluded = pair_with_exclusions(a_runs, b_runs, mode=mode, require_success=require_success)
    return {
        "pairs": len(pairs), "shas": [a.head_sha for a, _ in pairs], "rows": _rows(pairs, seed),
        "pairing": mode, "require_success": require_success,
        "paired_runs": [{"head_branch": a.head_branch, "head_sha": a.head_sha, "a_run_id": a.id, "b_run_id": b.id}
                        for a, b in pairs],
        "excluded": excluded,
    }


def fmt(v, metric: str) -> str:
    if v is None:
        return "n/a"
    if metric == "cost_usd":
        return f"${v:.4f}"
    if metric == "billable_min":
        return f"{v:.1f}"
    return f"{v:,.0f}"


def to_markdown(result: dict, a_name: str, b_name: str) -> str:
    lines = [
        f"Paired comparison on **{result['pairs']}** commits: `{a_name}` (A) vs `{b_name}` (B).",
        "",
        "| Metric | A p50 | A p95 | B p50 | B p95 | Δ p50 (B−A) | 95% CI | Reduction |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in result["rows"]:
        m = r["metric"]
        lo, hi = r["diff_ci95"]
        red = f"{r['reduction_pct']:.1f}%" if r["reduction_pct"] is not None else "n/a"
        lines.append(
            f"| {r['label']} | {fmt(r['a_p50'], m)} | {fmt(r['a_p95'], m)} | {fmt(r['b_p50'], m)} | "
            f"{fmt(r['b_p95'], m)} | {fmt(r['diff_p50'], m)} | [{fmt(lo, m)}, {fmt(hi, m)}] | {red} |"
        )
    lines.append("")
    lines.append("CI: paired bootstrap of the median difference, 5000 resamples, fixed seed.")
    excluded = result.get("excluded") or []
    if excluded:
        n_a = sum(1 for e in excluded if e["side"] == "A")
        lines += [
            "",
            f"Excluded runs: **{len(excluded)}** (A: {n_a}, B: {len(excluded) - n_a}); "
            f"pairing rule: `{result.get('pairing', 'sha')}`.",
            "",
            "| Run | Side | Workflow | Branch | SHA | Conclusion | Reason |",
            "|---:|---|---|---|---|---|---|",
        ]
        for e in excluded:
            lines.append(f"| {e['run_id']} | {e['side']} | `{e['workflow']}` | `{e['head_branch']}` | "
                         f"`{(e['head_sha'] or '')[:7]}` | {e['conclusion'] or 'not completed'} | {e['reason']} |")
    return "\n".join(lines)
