# CI/CD Pipeline Performance Optimization

Registered dissertation title: *Performance Optimization of CI/CD Pipelines Using Parallelization, Caching, and Automated Resource Management* (research area: Cloud Computing).

Dissertation project (BITS Pilani WILP, carried out at Wipro). It profiles a realistic CI pipeline, then reduces its
build time and cost with caching, parallelization and duration-balanced sharding, and test impact analysis. Every
technique is measured against a frozen baseline on the same commits. An ephemeral-runner stage is built but was not
measured (see [Phase 5](docs/phase-results/phase-5-results.md)).

Every number in this repository is computed from GitHub Actions API data archived in `experiments/results/raw/`.
None was typed by hand.

## Results at a glance

30 realistic commits in six change categories, run through the frozen baseline and each stage on the same pushes.
Round A measured the cache and optimized stages, round B the parallel-only stage; each stage is compared with the
baseline runs of its own round. All values are from
[phase-6-results.md](docs/phase-results/phase-6-results.md), which also has the 95% confidence intervals.

| Stage | Wall-clock p50 | Wall-clock p95 | Billable min p50 | Cost / 1000 runs (mean) |
|---|---:|---:|---:|---:|
| Baseline (frozen, `baseline-v1`) | 6m 05s | 27m 04s | 7 | $59.80 |
| + caching (`ci-cache.yml`) | 5m 14s | 6m 35s | 6 | $34.80 |
| + parallel jobs + sharding + test impact analysis (`ci-optimized.yml`) | 2m 17s | 3m 12s | 8 | $57.80 |
| Baseline, round B | 6m 12s | 7m 35s | 7 | $43.80 |
| + caching + parallel jobs + sharding (`ci-parallel.yml`, round B) | 3m 37s | 13m 28s | 23 | $141.40 |

Median wall-clock reduction against the paired baseline: caching 13.8%, parallel 41.7%, parallel + test impact
analysis 62.5%. Test impact analysis caught 47 of 47 injected faults that the full suites catch
([Phase 4](docs/phase-results/phase-4-tia-safety.md)).

What did not go to plan, stated plainly:
- The parallel stage's median is 58.3% of the baseline's; the Phase 3 target was at most 40%
  ([Phase 3](docs/phase-results/phase-3-results.md)). It also bills more than three times the baseline's minutes.
- Phase 5 (ephemeral runners) was built but not measured, so the project's definition of complete (PLAN.md §9, item 5)
  is not fully met.
- The baseline median is about 6 minutes, below the 18 minutes PLAN.md asked for (ADR-0006).

Dashboard: <https://v-m-b.github.io/wipro-cicd-optimization/> (rebuilt nightly by `profile.yml`).

## Where things are

| Path | What |
|---|---|
| `apps/orders-api` | Java 21, Spring Boot 3.5, Maven, JUnit 5, Testcontainers (375 unit + 45 integration tests) |
| `apps/web` | React 18, TypeScript, Vite 7, Vitest, Playwright (728 unit + 35 e2e tests × 3 browsers) |
| `apps/analytics` | Python 3.12, FastAPI, pytest (615 tests) |
| `libs/shared-schemas` | JSON Schemas + generator for Java/TS/Python types |
| `tools/cipro` | CI profiler: fetch, logs, summary, report, compare, export, rebuild |
| `tools/shardkit` | Duration-balanced test sharding from JUnit XML |
| `tools/tia` | Test impact analysis: static graphs + coverage maps + safety rules |
| `.github/workflows/ci-*.yml` | One workflow per stage (ADR-0006); `nightly-full.yml` builds coverage maps |
| `infra/` | Warm runner image and ARC on k3d (Phase 5, ready to run) |
| `experiments/commits` | The 30 replay patches and manifest |
| `experiments/faults` | The 60 injected faults (seed 7) |
| `experiments/results` | Raw API JSON (`raw/`), immutable exports, comparison and study outputs |
| `docs/phase-results` | Results per phase, with the commands that produced them |
| `docs/decisions` | ADR-0001 … ADR-0008 |
| `docs/playbook` | Porting each technique to Jenkins, Azure DevOps and GitLab CI |
| `docs/dissertation` | Outline (BITS template), mid-semester report, final report draft, slides, demo script, verified references, figures |

## Reproduce the numbers

```bash
pip install -e tools/cipro -e tools/shardkit -e tools/tia

# 1. Rebuild the database from the archived raw API JSON and the archived parsed log events (offline)
cipro rebuild

# 2. Baseline (Phase 0/1)
cipro export --workflow ci-baseline.yml --label phase0-baseline-10runs --since 2026-10-25T16:57:00Z
python scripts/report_export.py experiments/results/<the new export directory>

# 3. Replay round A comparisons (Phases 2 and 4)
cipro compare --a ci-baseline.yml --b ci-cache.yml --branch-glob 'exp/a/*'
cipro compare --a ci-baseline.yml --b ci-optimized.yml --branch-glob 'exp/a/*'
python scripts/report_step_deltas.py --a ci-baseline.yml --b ci-cache.yml --branch-glob 'exp/a/*'

# 4. Test impact analysis safety study (local; needs JDK 21, Node 20+, Python 3.12, Docker)
python scripts/eval_tia_faults.py
python scripts/report_faults.py experiments/results/tia-faults-20261025T183611Z.json

# 5. Replay round B (Phase 3): parallel stage, shard-count curve, shard imbalance
cipro compare --a ci-baseline.yml --b ci-parallel.yml --branch-glob 'exp/b/*'
python scripts/shard_curve.py summarize
python scripts/report_phase3.py

# 6. Phase 6: headline table with bootstrap confidence intervals, figures 6-9
python scripts/analyze_experiment.py        # see the script docstring for the PNG figure environment

# 7. Figures and dashboard
python scripts/make_figures.py
cipro report --workflow ci-baseline.yml --workflow ci-cache.yml --workflow ci-parallel.yml --workflow ci-optimized.yml \
  --branch-glob 'exp/*' --out docs/dashboard
```

To collect fresh data on your own fork: push, then run `python scripts/replay.py --label a --workflows
ci-baseline.yml ci-cache.yml ci-optimized.yml` and `cipro fetch --repo OWNER/REPO --workflow ...`, then
`cipro logs --repo OWNER/REPO --workflow ...` and `cipro logs-export` (GitHub deletes job logs after its retention
period; the export keeps cache hit rates and test counts reproducible).

## Status

| Phase | Status | Results |
|---|---|---|
| 0 Workload and baseline | Done (`baseline-v1`) | [phase-0-results.md](docs/phase-results/phase-0-results.md) |
| 1 Profiler | Done | [phase-1-results.md](docs/phase-results/phase-1-results.md) |
| 2 Caching | Done (`opt-cache-v1`) | [phase-2-results.md](docs/phase-results/phase-2-results.md) |
| 3 Parallelization and sharding | Done (`opt-parallel-v1`); wall-clock target not met (58.3% vs ≤ 40%) | [phase-3-results.md](docs/phase-results/phase-3-results.md) |
| 4 Test impact analysis | Done (`opt-tia-v1`) | [phase-4-results.md](docs/phase-results/phase-4-results.md), [phase-4-tia-safety.md](docs/phase-results/phase-4-tia-safety.md) |
| 5 Ephemeral runners | Not measured (disk space); infrastructure ready | [phase-5-results.md](docs/phase-results/phase-5-results.md) |
| 6 Experiment and analysis | Done (`experiment-v1`) for the three measured stages, 30 pairs each; ephemeral column not measured | [phase-6-results.md](docs/phase-results/phase-6-results.md) |
| 7 Playbook and dissertation | Playbook, outline, mid-semester report, final report draft, slides and demo script done; student, supervisor and date fields are left for the author | [docs/playbook](docs/playbook), [docs/dissertation](docs/dissertation) |
