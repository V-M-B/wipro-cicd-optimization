"""Pairing rule for replay branches: same SHA, latest SHA per branch where both succeeded, exclusions reported."""
from __future__ import annotations

import json

import pytest

from cipro import cli, store
from cipro.compare import compare_runs, pair, pair_with_exclusions, to_markdown
from cipro.metrics import RunMetrics

from .conftest import dag_jobs, iso, make_run, sequential_jobs


def rm(run_id, wf, sha, branch, created, conclusion="success", wall=100.0):
    return RunMetrics(
        id=run_id, workflow=wf, head_sha=sha, head_branch=branch, conclusion=conclusion, created_at=iso(created),
        wall_clock_s=wall, exec_span_s=wall, time_to_first_job_s=1.0, queue_total_s=1.0, job_seconds=wall,
        billable_min=2, cost_usd=0.012, cost_usd_self_hosted_fee=0.0,
    )


A, B = "ci-baseline.yml", "ci-parallel.yml"


def test_single_sha_per_branch_matches_old_pairing():
    a = [rm(1, A, "s1", "exp/b/01", 0), rm(2, A, "s2", "exp/b/02", 10)]
    b = [rm(11, B, "s1", "exp/b/01", 0), rm(12, B, "s2", "exp/b/02", 10)]
    pairs, excluded = pair_with_exclusions(a, b)
    assert [(x.id, y.id) for x, y in pairs] == [(x.id, y.id) for x, y in pair(a, b)]
    assert excluded == []


def test_repush_after_cancelled_side_uses_new_sha_and_reports_old():
    a = [rm(1, A, "old", "exp/b/07", 0), rm(3, A, "new", "exp/b/07", 100)]
    b = [rm(2, B, "old", "exp/b/07", 0, conclusion="cancelled"), rm(4, B, "new", "exp/b/07", 100)]
    pairs, excluded = pair_with_exclusions(a, b)
    assert [(x.id, y.id) for x, y in pairs] == [(3, 4)]
    reasons = {e["run_id"]: e["reason"] for e in excluded}
    assert reasons[2] == "conclusion cancelled"
    assert reasons[1] == "B run on the same SHA not usable (2 cancelled)"


def test_latest_sha_wins_when_several_shas_fully_succeeded():
    a = [rm(1, A, "aaa1111", "exp/b/10", 0), rm(3, A, "bbb2222", "exp/b/10", 100)]
    b = [rm(2, B, "aaa1111", "exp/b/10", 0), rm(4, B, "bbb2222", "exp/b/10", 100)]
    pairs, excluded = pair_with_exclusions(a, b)
    assert [(x.id, y.id) for x, y in pairs] == [(3, 4)]
    assert {e["run_id"] for e in excluded} == {1, 2}
    assert all(e["reason"] == "superseded: branch is paired on later SHA bbb2222" for e in excluded)


def test_latest_sha_without_pair_falls_back_to_earlier_successful_sha():
    # a re-push whose parallel run failed again: the earlier fully successful SHA is still the pair
    a = [rm(1, A, "s1", "exp/b/13", 0), rm(3, A, "s2", "exp/b/13", 100)]
    b = [rm(2, B, "s1", "exp/b/13", 0), rm(4, B, "s2", "exp/b/13", 100, conclusion="failure")]
    pairs, excluded = pair_with_exclusions(a, b)
    assert [(x.id, y.id) for x, y in pairs] == [(1, 2)]
    reasons = {e["run_id"]: e["reason"] for e in excluded}
    assert reasons == {3: "B run on the same SHA not usable (4 failure)", 4: "conclusion failure"}


def test_branch_without_any_pair_and_missing_counterpart():
    a = [rm(1, A, "s1", "exp/b/15", 0), rm(5, A, "s9", "exp/b/20", 0, conclusion=None)]
    b = [rm(2, B, "s1", "exp/b/15", 0, conclusion="cancelled")]
    pairs, excluded = pair_with_exclusions(a, b)
    assert pairs == []
    reasons = {e["run_id"]: e["reason"] for e in excluded}
    assert reasons[5] == "conclusion none (not completed)"
    assert reasons[1].startswith("B run on the same SHA not usable")
    b2: list[RunMetrics] = []
    _, ex2 = pair_with_exclusions([rm(1, A, "s1", "exp/b/15", 0)], b2)
    assert ex2[0]["reason"] == "no B run on the same SHA"


def test_duplicate_runs_on_same_sha_keep_latest():
    a = [rm(1, A, "s1", "exp/b/01", 0), rm(2, A, "s1", "exp/b/01", 50)]
    b = [rm(3, B, "s1", "exp/b/01", 0)]
    pairs, excluded = pair_with_exclusions(a, b)
    assert [(x.id, y.id) for x, y in pairs] == [(2, 3)]
    assert excluded[0]["run_id"] == 1
    assert excluded[0]["reason"] == "older usable run of the same workflow on the same SHA"


def test_sha_mode_pairs_every_common_sha_on_one_branch():
    a = [rm(1, A, "s1", "main", 0), rm(2, A, "s2", "main", 10)]
    b = [rm(3, B, "s1", "main", 0), rm(4, B, "s2", "main", 10)]
    pairs, excluded = pair_with_exclusions(a, b, mode="sha")
    assert len(pairs) == 2 and excluded == []
    branch_pairs, branch_ex = pair_with_exclusions(a, b, mode="branch")
    assert len(branch_pairs) == 1 and len(branch_ex) == 2


def test_include_failed_pairs_completed_runs_and_bad_mode():
    a = [rm(1, A, "s1", "exp/b/01", 0)]
    b = [rm(2, B, "s1", "exp/b/01", 0, conclusion="failure")]
    pairs, _ = pair_with_exclusions(a, b, require_success=False)
    assert len(pairs) == 1
    with pytest.raises(ValueError):
        pair_with_exclusions(a, b, mode="nope")


def test_compare_runs_and_markdown_lists_exclusions():
    a = [rm(1, A, "old", "exp/b/07", 0), rm(3, A, "new", "exp/b/07", 100, wall=300.0)]
    b = [rm(2, B, "old", "exp/b/07", 0, conclusion="cancelled"), rm(4, B, "new", "exp/b/07", 100, wall=120.0)]
    res = compare_runs(a, b)
    assert res["pairs"] == 1 and res["pairing"] == "branch"
    assert res["paired_runs"] == [{"head_branch": "exp/b/07", "head_sha": "new", "a_run_id": 3, "b_run_id": 4}]
    wall = next(r for r in res["rows"] if r["metric"] == "wall_clock_s")
    assert wall["a_p50"] == 300.0 and wall["b_p50"] == 120.0
    md = to_markdown(res, A, B)
    assert "Excluded runs: **2** (A: 1, B: 1)" in md and "| 2 | B |" in md
    # no exclusions -> no extra section (published round A output format is unchanged)
    clean = compare_runs([rm(1, A, "s", "x", 0)], [rm(2, B, "s", "x", 0)])
    assert "Excluded" not in to_markdown(clean, A, B)


def _db_with_repush(path):
    con = store.connect(path)
    # branch exp/b/07: first push, parallel cancelled; re-push, both succeed
    for i, (sha, b_concl) in enumerate((("old", "cancelled"), ("new", "success"))):
        off = i * 3600
        ra = make_run(100 + i, sha, offset=off, branch="exp/b/07")
        store.upsert_run(con, A, ra)
        store.upsert_jobs(con, ra["id"], sequential_jobs(1000 + i * 10, off))
        rb = make_run(200 + i, sha, offset=off, branch="exp/b/07", conclusion=b_concl)
        store.upsert_run(con, B, rb)
        store.upsert_jobs(con, rb["id"], dag_jobs(2000 + i * 10, off))
    con.commit()
    con.close()


def test_cli_compare_branch_pairing(tmp_path, capsys):
    db = tmp_path / "c.sqlite"
    _db_with_repush(db)
    j = tmp_path / "cmp.json"
    assert cli.main(["--db", str(db), "compare", "--a", A, "--b", B, "--branch-glob", "exp/b/*",
                     "--json", str(j)]) == 0
    res = json.loads(j.read_text())
    assert res["pairing"] == "branch" and res["pairs"] == 1
    assert res["paired_runs"][0]["a_run_id"] == 101
    assert sorted(e["run_id"] for e in res["excluded"]) == [100, 200]
    assert "Excluded runs: **2**" in capsys.readouterr().out
    # explicit sha pairing: still only one usable pair, and the same two exclusions
    assert cli.main(["--db", str(db), "compare", "--a", A, "--b", B, "--pairing", "sha", "--json", str(j)]) == 0
    res = json.loads(j.read_text())
    assert res["pairing"] == "sha" and res["pairs"] == 1 and len(res["excluded"]) == 2
