# ADR-0008: Completing round B, re-pushed commits, analysis by script, and recorded exceptions

**Status:** accepted (2026-11-25)

## Context
1. Replay round B (baseline and `ci-parallel.yml` on the same 30 commits) stopped on 2026-10-26 after 22 commits.
   Of those, seven `ci-parallel.yml` runs did not succeed: five were cancelled when a `web-e2e` job reached its
   20-minute timeout inside the step "Install Playwright system dependencies", one was cancelled two minutes after
   it started together with its baseline pair (cause not exposed by the API), and one failed on a transient
   download of the Maven wrapper distribution from Maven Central.
2. GitHub allows a run to be re-run for 30 days only, and a re-run would have paired a fresh stage run with a
   month-old baseline run.
3. PLAN.md asks for analysis notebooks in `experiments/notebooks/`.
4. The conventions in CLAUDE.md ask for `concurrency` on every workflow and for self-hosted runners to run only for
   the repository owner.

## Decision
1. **Round B was completed on 2026-11-25** from the same base commit as commits 12–22 (`65c6dff`): commits 23–30
   were pushed for the first time, and the commits without a successful pair were pushed again as new SHAs on the
   same branch names. Each re-push triggers both the baseline and the parallel workflow, so every pair is still
   one commit, both pipelines, same time. Runs on `main` were allowed to finish first so that caches were warm.
2. **Pairing rule.** Per branch, the pair is taken from the latest SHA on which both workflows succeeded.
   `cipro compare` implements this (`--pairing branch`, the default with `--branch-glob`) and prints every excluded
   run with its id and reason. Non-success runs are reported in the phase results as reliability findings; they
   are not hidden and not counted as timings.
3. **Round B spans two dates** (2026-10-26 and 2026-11-25). This is a threat to validity for absolute times, not
   for the paired differences, because both sides of each pair ran together.
4. **Analysis is a script, not a notebook:** `scripts/analyze_experiment.py` (bootstrap confidence intervals,
   headline table, figures) and `scripts/report_phase3.py`. A script runs from a clean clone with one command and
   its output can be diffed; `experiments/notebooks/README.md` points to it.
5. **Exceptions recorded.**
   - `ci-baseline.yml` has no `concurrency:` block. It is frozen at `baseline-v1`, and adding one would change its
     behaviour, so it stays as it is.
   - `ci-ephemeral.yml` keeps `workflow_dispatch` for a smoke test, has no `pull_request` trigger, and its root job
     now also requires `github.actor == github.repository_owner`.
   - Tag order: `opt-tia-v1` was created before `opt-parallel-v1`, because round A (cache and test impact
     analysis) was measured before round B. With one workflow per stage (ADR-0006) the tags mark when a stage was
     measured, not a sequence of edits to one file.
6. **Phase 5 remains not measured** and is reported as future work (PLAN.md §5 allows Phases 0–4 + 6 as the
   minimum). The machine still has too little free disk space to run it safely.

## Consequences
- Branches `exp/b/07, 10, 13, 15, 16, 18, 20` carry more than one SHA in the run history; the analysis uses the
  latest fully successful one and lists the others.
- Modeled cost uses the list price for a Linux 2-core runner, while public-repository runners have 4 vCPUs
  (ADR-0006). Dollar figures are therefore list-price estimates of the billed minutes, not a bill, and a private
  repository on 2-core runners would see longer durations. Stated in the report's threats to validity.
