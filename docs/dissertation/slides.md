---
marp: true
paginate: true
size: 16:9
title: CI/CD Pipeline Optimization
style: |
  section { font-size: 24px; }
  table { font-size: 19px; }
  .src { font-size: 14px; color: #555; }
---

<!-- Every number on these slides is copied from a file under docs/phase-results/ or experiments/results/.
     The source file is on each slide. PENDING-P3 and PENDING-P6 tokens are filled in when replay
     round B and the Phase 6 analysis are complete. Figures are regenerated with `python scripts/make_figures.py`. -->

# Performance Optimization of CI/CD Pipelines Using Parallelization, Caching, and Automated Resource Management

[Student name] · [Student ID]
BITS Pilani WILP, carried out at Wipro
Supervisor: [Supervisor name] · Examiner: [Examiner name]
[Viva date]

---

## Problem and objectives

**Problem.** Many enterprise pipelines are one sequential job that downloads every dependency, runs every test and
rebuilds every image on every change. Optimization advice is common; measurements of its benefits *and* costs on one
workload, under one method, are not.

**Objectives**
1. A profiler that locates waste from the CI provider's API data (`cipro`)
2. Apply caching, parallelization + sharding, test impact analysis, ephemeral runners
3. Quantify time and cost with a paired experiment
4. Evaluate TIA safety by fault injection
5. A portability playbook for Jenkins, Azure DevOps, GitLab CI

---

## Workload and baseline pipeline

| App | Stack | Tests |
|---|---|---|
| orders-api | Java 21, Spring Boot 3.5, Maven, Testcontainers | 375 unit, 45 integration |
| web | React 18, TypeScript, Vite 7 | 728 Vitest, 35 Playwright × 3 browsers |
| analytics | Python 3.12, FastAPI | 615 pytest |
| shared-schemas | JSON Schema → Java/TS/Python codegen | — |

Baseline `ci-baseline.yml`: one job on `ubuntu-latest`, no caches, no matrix, no path filters, every suite on every
push, three images built and pushed. Frozen at tag `baseline-v1`. Baseline runs all 1,868 tests on every commit.

<p class="src">Sources: docs/phase-results/phase-0-results.md; docs/phase-results/phase-4-results.md; ADR-0002</p>

---

## Where the baseline's time goes (10 runs)

| Metric | Value |
|---|---:|
| Wall-clock p50 / p95 | 6m 13s / 39m 03s |
| Wall-clock mean | 14m 30s |
| Cost per 1000 runs, p50 / mean | $42.00 / $89.40 |

| Step category (median run) | Share |
|---|---:|
| test | 52.6% |
| image-build | 18.3% |
| install | 18.1% |
| publish | 5.7% |

3 of 10 runs took 25–40 minutes, all in `npx playwright install --with-deps` (apt mirror). **The tail, not the median,
drives the bill.**

<p class="src">Sources: docs/phase-results/phase-0-1-baseline-tables.md; docs/phase-results/phase-0-results.md</p>

---

## Method: stage-per-workflow, paired replay

| Stage | Workflow | Adds |
|---|---|---|
| 0 | `ci-baseline.yml` | nothing (frozen) |
| 1 | `ci-cache.yml` | dependency + browser + Docker layer caches |
| 2 | `ci-parallel.yml` | + DAG of parallel jobs + `shardkit` shards |
| 3 | `ci-optimized.yml` | + test impact analysis (`tia`) |
| 4 | `ci-ephemeral.yml` | + ARC ephemeral runners (built, not measured) |

- 30 realistic commits, 6 categories × 5, pushed once per round; every stage runs on the same SHA
- Rounds A (baseline, cache, optimized) and B (baseline, parallel) keep jobs near the 20-concurrent-job limit
- `cipro compare`: median paired difference, 95% paired bootstrap CI (5,000 resamples, fixed seed)
- Billable minutes: each job rounded up to a whole minute (GitHub's rule)

<p class="src">Sources: ADR-0006; tools/cipro/README.md; docs/phase-results/phase-2-results.md</p>

---

## Optimization 1: caching (round A, 30 paired commits)

| Metric | Baseline | Cache |
|---|---:|---:|
| Wall-clock p50 | 6m 05s | 5m 14s |
| Wall-clock p95 | 27m 04s | 6m 35s |
| Median paired difference | | −50 s, CI [−62, −38] (13.8%) |
| Cost per 1000 runs (mean) | $59.80 | $34.80 (−42%) |
| Cache hit rate | n/a | 100% |

- Largest single saving: Docker layer cache, −44 s at the median
- Dependency caches: −1 s each for npm and pip; restore + save cost back +4 s and +8 s
- The median moved 13.8%; the tail almost disappeared

<p class="src">Sources: docs/phase-results/phase-2-results.md; round-a-compare-cache.md; phase-2-step-deltas.md</p>

---

## Optimization 2: parallel DAG + duration-balanced sharding (round B)

| Metric | Baseline (round B) | Parallel + shards |
|---|---:|---:|
| Wall-clock p50 | [PENDING-P3: round B baseline wall-clock p50] | [PENDING-P3: ci-parallel.yml wall-clock p50] |
| Median paired difference, 95% CI | | [PENDING-P3: median paired difference, CI, % reduction] |
| Billable minutes p50 | [PENDING-P3: round B baseline billable p50] | [PENDING-P3: ci-parallel.yml billable p50] |
| Cost per 1000 runs (mean) | [PENDING-P3: round B baseline cost per 1000 runs] | [PENDING-P3: ci-parallel.yml cost per 1000 runs] |

- `shardkit`: longest-processing-time-first bin packing over JUnit durations
- Shard imbalance, LPT vs round-robin: [PENDING-P3: max − min shard time per suite, LPT vs round-robin]
- Acceptance (p50 ≤ 40% of baseline): [PENDING-P3: measured ratio, met / not met]

<p class="src">Source: [PENDING-P3: docs/phase-results/phase-3-results.md and round B compare file]</p>

---

## Shard count: speed vs billed minutes

[PENDING-P3: shard-count curve figure path (1, 2, 4, 8 shards), from `scripts/shard_curve.py summarize`]

| Shards | Wall-clock p50 | Billable minutes p50 |
|---:|---:|---:|
| 1 | [PENDING-P3: wall-clock, 1 shard] | [PENDING-P3: billable, 1 shard] |
| 2 | [PENDING-P3: wall-clock, 2 shards] | [PENDING-P3: billable, 2 shards] |
| 4 | [PENDING-P3: wall-clock, 4 shards] | [PENDING-P3: billable, 4 shards] |
| 8 | [PENDING-P3: wall-clock, 8 shards] | [PENDING-P3: billable, 8 shards] |

<p class="src">Source: [PENDING-P3: experiments/results/shard-curve-*.json]</p>

---

## Optimization 3: test impact analysis in CI (round A)

`ci-optimized.yml` = cache + parallel + shards + `tia` selection (full suites on `main` and nightly).

| Category | Tests run (median share) | Wall p50 baseline → TIA | Billable min p50 |
|---|---:|---:|---:|
| docs | 0% | 6m 14s → 0m 08s | 7 → 1 |
| backend | 5% | 6m 00s → 2m 25s | 6 → 8 |
| analytics | 9% | 5m 52s → 1m 07s | 6 → 6 |
| frontend | 11% | 6m 25s → 2m 45s | 7 → 12 |
| config | 33% | 6m 07s → 2m 01s | 7 → 8 |
| shared-lib | 70% | 6m 02s → 2m 48s | 6 → 21 |

Overall: 365 s → 137 s, −228 s, CI [−291, −204] (62.5%). Billable minutes 7 → 8.

<p class="src">Sources: docs/phase-results/phase-4-ci-by-category.md; round-a-compare-optimized.md</p>

---

## TIA safety: fault-injection study

60 single-site mutations (20 per app, seed 7); full suite run per fault; caught if any failing unit is selected.

| App | Detected by full suite | Hybrid recall | Static-only recall | Selected, hybrid / static |
|---|---:|---:|---:|---:|
| orders-api | 17 of 20 | 100.0% | 100.0% | 36.2% / 45.6% |
| web | 15 of 20 | 100.0% | 100.0% | 31.2% / 77.6% |
| analytics | 15 of 20 | 100.0% | 100.0% | 43.2% / 63.2% |

- **The first run failed:** hybrid recall 93.3%, one miss (`analytics-19`, a default in `api_models.py`)
- Coverage attributes import-time code to no test; a hub rule cut the only static path
- Fix: fixture-aware hubs (ADR-0005 addendum 2). Cost: analytics share 25.3% → 43.2%
- 13 of 60 mutations survive the *full* suites: test gaps, not TIA misses

<p class="src">Sources: docs/phase-results/phase-4-tia-safety.md; phase-4-tia-safety-tables.md</p>

---

## The cost/speed trade-off

![w:620](figures/fig3-time-vs-billable.svg)

- Cache vs combined stage, paired: 56.4% faster, **33.3% more billable minutes** at the median
- Cost per 1000 runs (mean): baseline $59.80, cache $34.80, combined $57.80
- Per-job minute rounding: a frontend change bills 12 min as ~9 jobs vs 7 min as 1 job
- Pay for waiting time → parallelize. Pay per compute minute → cache first.

<p class="src">Sources: round-a-compare-cache-vs-optimized.md; round-a-tables.md; phase-4-results.md. Figure from scripts/make_figures.py (regenerate after round B)</p>

---

## What did not work, or was not measured

- **Baseline far below plan:** target p50 ≥ 18 min; measured 6m 13s. Realistic weight only, no padding (ADR-0006)
- **Ephemeral runners (Phase 5): not measured.** Warm image ~6.5 GB, a second copy in k3d, DinD storage; the disk
  filled to zero twice. Image built, cluster and ARC controller installed; scale set never installed
- **Combined stage bills more** than the baseline at the median (8 vs 7 min)
- **One unsafe TIA rule**, found by our own study
- **Caches measured together**, not one PR per cache type; per-cache effect from step attribution
- **Mechanism of the baseline tail not identified**

<p class="src">Sources: phase-0-results.md; phase-5-results.md; ADR-0007; phase-2-results.md; phase-4-tia-safety.md</p>

---

## Threats to validity

- **Workload:** synthetic, small in absolute size; generated tests are a minority (48 Java, 65 web invocations)
- **Runners:** GitHub-hosted variance; paired design and bootstrap CIs reduce but do not remove it
- **Tail:** the slow apt installs were concentrated in the baseline; effect measured, mechanism unknown
- **Replay artefacts:** one baseline run re-run after a GHCR error; an extra log file on commits 2–20 (read by no
  pipeline input)
- **Faults:** single-site synthetic mutations; one coverage map; staleness not studied
- **Cost:** list prices, modeled (public-repo minutes are free)
- **Confidence intervals on p95 differences:** [PENDING-P6: bootstrap CI on p95 differences per stage]

<p class="src">Sources: phase-0-results.md; phase-2-results.md; phase-4-tia-safety.md; ADR-0004</p>

---

## Portability: Jenkins, Azure DevOps, GitLab CI

| Technique | Jenkins | Azure DevOps | GitLab CI |
|---|---|---|---|
| Dependency cache | Job Cacher, PVC workspace | `Cache@2` | `cache:key:files` |
| DAG / fan-out | `parallel { stage }` | `dependsOn:` | `needs:` |
| Sharding | matrix axis + `shardkit` | `strategy: parallel` + `shardkit` | `parallel: N` + `shardkit` |
| Selection / TIA | `when { expression }` on `tia` output | output variables + `condition:` | `rules: changes:` or child pipeline from `tia` |
| Ephemeral agents | Kubernetes plugin pod per build | VMSS tear-down / Managed DevOps Pools | Kubernetes executor |

`shardkit` and `tia` are platform-independent; `cipro` is GitHub-only today. Azure DevOps' built-in TIA covers only
.NET Framework VSTest.

<p class="src">Source: docs/playbook/README.md and the three platform files</p>

---

## Conclusion and future work

- **Caching** is the low-risk first step: −13.8% median wall-clock, −42% mean cost, tail almost removed
- **Parallel + TIA** cut median wall-clock 62.5%, at +1 billable minute per run at the median
- **Parallel alone:** [PENDING-P3: one-line round B result vs baseline]
- **TIA** caught 47 of 47 detectable faults, after a measured miss changed the design
- Headline table with CIs for every stage: [PENDING-P6: final headline table location]

**Future work:** Phase 5 on a managed cluster; `cipro` adapters for Jenkins and Azure DevOps; coverage-map staleness;
predictive test selection.

Reproduce: `pip install -e tools/cipro -e tools/shardkit -e tools/tia` → `cipro rebuild` → `cipro compare ...`
(README, "Reproduce the numbers")

<p class="src">Sources: phase-2-results.md; phase-4-results.md; phase-4-tia-safety.md</p>
