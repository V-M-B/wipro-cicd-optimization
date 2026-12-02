# Mid-Semester Progress Report

**Performance Optimization of CI/CD Pipelines Using Parallelization, Caching, and Automated Resource Management**

| | |
|---|---|
| Programme | [M.Tech programme name], BITS Pilani Work Integrated Learning Programmes |
| Course | [Course code]: Dissertation / Project Work |
| Student | [Student name] |
| BITS ID | [Student ID] |
| Organisation | Wipro |
| Supervisor | [Supervisor name, designation] |
| Additional examiner | [Examiner name, designation] |
| Semester | [Semester and academic year] |
| Date of submission | [Date] |

*Scope of this report: Phases 0 to 4 of `PLAN.md` §4. Every number below is copied from a file under
`docs/phase-results/` or `experiments/results/`; the source file is given next to each table or in a footnote.
The Phase 3 (replay round B) and Phase 6 values, which were placeholders in the first version of this report, were
filled in on 2026-12-02 from `docs/phase-results/phase-3-results.md` and `docs/phase-results/phase-6-results.md`.
Nothing has been estimated to fill a gap.*

---

## Abstract

Enterprise CI pipelines are often a single sequential job that downloads every dependency, runs every test and
rebuilds every container image on every change. This project builds a realistic polyglot workload ("RetailOps": a
Java/Spring Boot API, a React/TypeScript web app, a Python/FastAPI service and a shared schema library), gives it a
deliberately conventional baseline pipeline on GitHub Actions, and measures four optimizations one at a time:
dependency and Docker layer caching, parallel jobs with duration-balanced test sharding, test impact analysis (TIA),
and ephemeral autoscaled runners. Each stage is a separate workflow that runs on the same commits as the frozen
baseline, so every comparison is paired.

At mid-semester, the workload, the frozen baseline, the profiler (`cipro`), the caching stage and the TIA stage are
complete and measured on 30 paired replay commits. Against a baseline median of 6m 05s, caching reduced median
wall-clock by 13.8% and the 95th percentile from 27m 04s to 6m 35s. The combined parallel + sharding + TIA stage
reduced median wall-clock by 62.5%, but billed one more minute per run at the median than the baseline. In a
fault-injection study, test selection caught all 47 of the 47 faults that the full suites detect. The parallel-only
stage is being measured now. The ephemeral-runner stage was built but not measured, because the author's machine ran
out of disk space.[^roundA][^p4safety][^p5]

## 1. Problem statement and objectives

### 1.1 Problem

Slow CI pipelines lengthen the developer feedback loop, encourage large batched changes, and consume shared build
capacity whose cost is passed on to clients. Optimization advice for CI (cache dependencies, parallelize, run fewer
tests, autoscale runners) is widely available, but it is rarely measured on one workload under one method, and it is
rarely reported with its costs as well as its benefits. In particular, parallelization can reduce waiting time while
increasing billed compute, and test selection can reduce test time while risking missed regressions. A delivery team
needs to know both sides before adopting either.

### 1.2 Objectives

From `PLAN.md` §6:

1. Build a profiler that locates waste in CI pipelines from the CI provider's own API data.
2. Apply caching, parallelization with sharding, test impact analysis and ephemeral runners to a representative
   polyglot workload.
3. Quantify build-time and cost changes with a controlled paired experiment.
4. Evaluate the safety of test impact analysis by fault injection.
5. Produce a reusable portability playbook for Jenkins, Azure DevOps and GitLab CI, the platforms most Wipro
   engagements use.

Out of scope: deployment to production, security scanning, multi-cloud.

## 2. Methodology

### 2.1 Reference workload

The workload is a synthetic but realistic monorepo (ADR-0001). Test counts are taken from the JUnit XML of a CI run
and local verification.

| Component | Stack | Tests |
|---|---|---|
| `apps/orders-api` | Java 21, Spring Boot 3.5.16, Maven, JPA, Flyway, PostgreSQL | 375 unit tests (33 classes), 45 Testcontainers integration tests (7 classes) |
| `apps/web` | React 18, TypeScript, Vite 7 | 728 Vitest tests (44 files), 35 Playwright tests × 3 browsers (6 specs) |
| `apps/analytics` | Python 3.12, FastAPI, pydantic v2 | 615 pytest tests (33 modules) |
| `libs/shared-schemas` | 6 JSON Schemas, generator for Java/TS/Python types | — |

Source: `docs/phase-results/phase-0-results.md`.

Generated test tables are a minority: 48 invocations in orders-api and 65 in web; analytics has none. Their expected
values come from independent implementations in the generator scripts, not from the code under test.[^p0] In the CI
results the baseline runs all 1,868 tests on every commit.[^p4ci]

### 2.2 Stage-per-workflow design (ADR-0006)

`PLAN.md` originally had one `ci-optimized.yml` that would change from phase to phase. That design can only measure
each stage at the time it exists, on different commits from the other stages, so the final comparison across stages
could not be paired. ADR-0006 replaced it with one workflow per stage, all present at the same time:

| Stage | Workflow | Adds |
|---|---|---|
| 0 | `ci-baseline.yml` | Nothing. One sequential job, no caches, every suite on every push. Frozen at tag `baseline-v1`. |
| 1 | `ci-cache.yml` | Maven, npm, pip and Playwright browser caches; BuildKit `type=gha` Docker layer cache with dependency-first `Dockerfile.ci` |
| 2 | `ci-parallel.yml` | Stage 1 + a DAG of parallel jobs + duration-balanced sharding (`shardkit`) |
| 3 | `ci-optimized.yml` | Stage 2 + path filtering + test impact analysis (`tia`) |
| 4 | `ci-ephemeral.yml` | Stage 3 on autoscaled ephemeral self-hosted runners (ARC) |

Source: `docs/decisions/ADR-0006-experiment-design-and-baseline-weight.md`.

Each stage runs the same build and test commands as the baseline; only the optimization differs.

### 2.3 Paired replay experiment

Thirty commits in six change categories (frontend, backend, analytics, shared-lib, docs, config; five each) are
stored as patches in `experiments/commits/`. `scripts/replay.py` pushes each commit once to a round-specific branch
(`exp/a/NN-<category>` for round A), so the baseline and the round's stages run on identical inputs. Caches are read
from `main`, as they would be for a pull request.[^p2]

One push to every stage at once would start more jobs than the GitHub Free plan's limit of 20 concurrent Linux jobs,
and queueing would then inflate the parallel stages' wall-clock for reasons unrelated to the pipeline. The
experiment is therefore split into rounds (ADR-0006 addendum):

| Round | Branch prefix | Workflows | Status |
|---|---|---|---|
| A | `exp/a/**` | baseline, cache, optimized | Complete, 30 paired commits |
| B | `exp/b/**` | baseline, parallel | Complete, 30 paired commits (22 pushed on 2026-10-26, the rest and the re-pushed commits on 2026-11-25; 20 runs excluded and listed, ADR-0008) |
| E | `exp/e/**` | baseline, optimized (hosted), ephemeral (ARC) | Not run (Section 5.3) |

Source: `docs/decisions/ADR-0006-experiment-design-and-baseline-weight.md`; round A status from
`docs/phase-results/phase-2-results.md`.

### 2.4 Profiler and metrics (`cipro`)

`cipro` is a standard-library-only Python CLI (ADR-0004) with the commands `fetch`, `logs`, `summary`, `report`,
`compare`, `export` and `rebuild`. It archives each run's raw API responses under
`experiments/results/raw/<workflow>/<run_id>-<attempt>.json`; these files are the evidence, and the SQLite database is
a cache rebuilt from them by `cipro rebuild`. Metric definitions are in `tools/cipro/README.md`:

- **Wall-clock:** first job created to last job completed (includes queueing).
- **Billable minutes:** each executed job rounded up to a whole minute, GitHub's per-job rule. Computed from job
  durations because the run timing endpoint reports zero for public repositories (ADR-0004).
- **Cost:** billable minutes × the per-minute list price in `tools/cipro/src/cipro/pricing.toml`, which cites
  `https://docs.github.com/en/billing/reference/actions-runner-pricing`, checked 2026-10-25.
- **Overhead share:** time in runner overhead, checkout, cache, toolchain setup and dependency install, divided by
  all step time.
- **Paired comparison:** runs of two workflows are paired by commit SHA. `cipro compare` reports p50 and p95 per side
  and the median paired difference with a 95% paired bootstrap confidence interval (5,000 resamples, fixed seed).

`cipro` has 52 unit tests at 96% statement coverage and was smoke-tested on a well-known public repository,
`pallets/flask`.[^p1]

### 2.5 TIA safety method

`scripts/inject_faults.py --per-app 20 --seed 7` generated 60 single-site mutations in production code (relational,
logical and boolean flips, off-by-one, constant changes, negation removal). `scripts/eval_tia_faults.py` applies each
fault in an isolated worktree, runs the app's full suite once, and checks whether any failing test unit is in the
`tia` selection for the changed file. Two selection modes are scored: **hybrid** (static import graph + nightly
coverage map + safety rules) and **static-only** (no coverage map). Faults that no test detects are excluded from
recall, because no selection can do better than the full suite.[^p4safety]

## 3. Work completed, by phase

### 3.1 Phase 0: workload and frozen baseline

The three applications, the shared schema library, multi-stage Dockerfiles and the baseline workflow were built.
`ci-baseline.yml` is one sequential job on `ubuntu-latest` with no caches, no matrix and no path filters; it builds and
pushes three images to GHCR with naive layer ordering (ADR-0002). Before freezing, cross-browser e2e tests (Chromium,
Firefox, WebKit) and coverage reports were added as realistic enterprise stages; no sleeps or artificial work were
added (ADR-0006).

Ten runs of the frozen workflow on commit `b17eecf` were all green. Tag `baseline-v1` = `b17eecf`.[^p0]

| Metric (10 baseline runs) | Value |
|---|---:|
| Wall-clock p50 | 6m 13s |
| Wall-clock p95 | 39m 03s |
| Wall-clock min / max | 5m 08s / 40m 02s |
| Wall-clock mean | 14m 30s |
| Billable minutes p50 / mean | 7 / 14.9 |
| Cost per 1000 runs, p50 × 1000 / mean × 1000 | $42.00 / $89.40 |
| Overhead share p50 | 20.6% |

Source: `docs/phase-results/phase-0-1-baseline-tables.md` (export
`experiments/results/phase0-baseline-10runs-20261025T182227Z`).

The most important early finding is the heavy tail. Three of the ten runs took 25 to 40 minutes, and in every slow
run the time was spent in `npx playwright install --with-deps` waiting on Ubuntu's apt mirror. The mean is more than
double the median, so the tail, not the typical run, dominates the bill.[^p0]

An initial prediction in the Phase 0 notes, that caching browser binaries would not remove this tail, was
contradicted by the round A data and has been corrected in `phase-0-results.md`. Over all runs collected, 11 of 48
successful baseline install steps took longer than 5 minutes (493 to 2,066 s), against 2 of 101 for the stages with a
browser cache (434 s and 447 s). Both commands install the same 181 apt packages. The cause of the difference was
not identified, and it is reported as an observation, not a mechanism.[^p0]

### 3.2 Phase 1: profiler and baseline profile

`cipro` was built and tested (Section 2.4), and `cipro report` produced the baseline dashboard
(`docs/dashboard/index.html`). Two defects found while profiling real logs were fixed: ANSI colour codes hid the
Vitest summary line, and JUnit per-test times exclude class set-up, so `shardkit` now uses the suite time when it is
larger.[^p1]

Median step time by category in the 10-run baseline:

| Category | p50 (s) | Share of p50 total |
|---|---:|---:|
| test | 194.5 | 52.6% |
| image-build | 67.5 | 18.3% |
| install | 67.0 | 18.1% |
| publish | 21.0 | 5.7% |
| lint | 6.0 | 1.6% |
| build | 5.0 | 1.4% |
| toolchain | 5.0 | 1.4% |
| runner-overhead | 2.5 | 0.7% |
| checkout | 1.0 | 0.3% |

Source: `docs/phase-results/phase-0-1-baseline-tables.md`.

The plan expected dependency installs and Docker builds to dominate. They do not: tests are about half of the median
run, and image builds and installs are about a fifth each. In the three slow runs, the overhead share was 80.7% to
88.0%.[^p1] Because the baseline is one sequential job, its critical path is the job itself; the first lever is
removing repeated work, not parallelism.

### 3.3 Phase 2: caching (`ci-cache.yml`)

The cache stage keeps the baseline's single job and commands and adds dependency caches, a Playwright browser cache
(only `playwright install-deps` runs on a hit), and BuildKit layer caching with dependency-first Dockerfiles. Tag
`opt-cache-v1` marks the commit at which `ci-cache.yml` was frozen for round A.[^p2]

| Metric (round A, 30 paired commits) | Baseline | Cache |
|---|---:|---:|
| Wall-clock p50 | 6m 05s | 5m 14s |
| Wall-clock p95 | 27m 04s | 6m 35s |
| Wall-clock mean | 9m 33s | 5m 17s |
| Billable minutes p50 / mean | 7 / 10.0 | 6 / 5.8 |
| Cost per 1000 runs (mean × 1000) | $59.80 | $34.80 |
| Median paired wall-clock difference | | −50 s, 95% CI [−62, −38] s (13.8% reduction) |

Sources: `docs/phase-results/round-a-tables.md`, `docs/phase-results/round-a-compare-cache.md`,
`docs/phase-results/phase-2-results.md` (export `experiments/results/roundA-30commits-20261026T071508Z/`).

Attribution of the median saving to step groups (median per-run seconds, same 30 commits):

| Step group | Baseline | Cache | Median paired difference |
|---|---:|---:|---:|
| Docker image build, push and registry login | 84 | 42 | −44 |
| orders-api build and tests (Maven dependencies) | 72 | 60 | −12 |
| Playwright browsers and system packages | 46 | 36 | −10 |
| web `npm ci` | 4 | 2 | −1 |
| analytics `pip install` | 7 | 6 | −1 |
| Toolchain setup (cache restore) | 5 | 9 | +4 |
| Post-job cache save and cleanup | 0 | 8 | +8 |

Source: `docs/phase-results/phase-2-step-deltas.md`
(`experiments/results/step-deltas-ci-baseline-vs-ci-cache-20261026T073810Z.json`).

Docker layer caching is the largest single saving. Dependency caches are small wins on GitHub-hosted runners,
because `npm ci` and `pip install` take only a few seconds even without a cache, and cache restore and save cost some
of that back. The cache hit rate on round A was 100%, computed by `cipro report` from parsed job logs. The larger
effect is on the tail: the median improves by 13.8%, but the mean cost per 1000 runs falls by 42%.[^p2]

### 3.4 Phase 3: parallelization and duration-balanced sharding (`ci-parallel.yml`)

Built: `ci-parallel.yml` restructures the cached pipeline into a DAG of parallel jobs with `needs:` only where a real
dependency exists, and shards the test suites using `shardkit`. `shardkit` uses longest-processing-time-first greedy
bin packing over per-class or per-file durations from JUnit XML, falls back to round-robin when there is no history,
and has 16 tests at 98% coverage (`tools/shardkit/README.md`). A committed durations snapshot is in
`experiments/durations/`. `scripts/shard_curve.py` dispatches 1-, 2-, 4- and 8-shard runs for the shard-count curve.

Measured in replay round B on 30 paired commits:

| Metric (round B, paired with baseline) | Baseline | Parallel + shards |
|---|---:|---:|
| Wall-clock p50 | 6m 12s | 3m 37s |
| Wall-clock p95 | 7m 35s | 13m 28s |
| Billable minutes p50 / mean | 7 / 7.3 | 23 / 23.6 |
| Cost per 1000 runs (mean × 1000) | $43.80 | $141.40 |
| Median paired wall-clock difference | | −156 s [−195, −132], 41.7% reduction |

Source: `docs/phase-results/phase-3-results.md`, `docs/phase-results/round-b-compare-parallel.md`; means and cost per 1000 runs from
`docs/phase-results/phase-6-results.md`. The parallel stage's median is 58.3% of the baseline's, so the Phase 3 target
(at most 40%) is **not met**. Nine parallel runs on round B branches did not succeed (six job timeouts in
"Install Playwright system dependencies", two transient Maven wrapper download failures, one cancellation of unknown
cause); they are listed in the Phase 3 results and were replaced by re-pushing the commit.

Shard-count curve (1, 2, 4, 8 shards):
wall-clock p50 / billable minutes p50 over three successful runs per point: 1 shard 3m 48s / 20; 2 shards
3m 41s / 23; 4 shards 3m 41s / 30; 8 shards 3m 28s / 44 (`experiments/results/shard-curve-20261125T123949Z.json`,
figure `docs/dissertation/figures/fig-shard-curve.svg`).
Shard imbalance, `shardkit` vs round-robin:
planned max − min shard time at 2 shards, LPT vs round-robin: orders-api integration tests 2.7 s vs 17.9 s;
web unit tests 0.0 s vs 1.6 s; analytics tests 0.0 s vs 28.5 s. Round-robin was not measured in CI; it is computed
from the duration snapshot. Measured median test-step imbalance of the `shardkit` shards in the 30 paired runs:
16 s, 2 s and 4 s (`docs/phase-results/phase-3-results.md`).

### 3.5 Phase 4: test impact analysis (`ci-optimized.yml`)

`tia` combines a static dependency graph per language (Java imports and same-package references, TypeScript imports
and `vi.mock`, Python imports including `conftest.py`) with a dynamic per-test coverage map built nightly by
`nightly-full.yml`, plus safety rules (ADR-0005): CI files, build files, lockfiles, Dockerfiles and the shared-schema
codegen force a full run; Spring Boot integration tests and Playwright e2e run in full on any source change; `main`
and the nightly run always execute everything. `ci-optimized.yml` adds a `select` job (`scripts/ci_select.py`) that
gates every other job, on top of the parallel DAG and shards. Tag `opt-tia-v1` = `6000c9e`, the base of round A.[^p4ci]

**Safety (fault injection).**

| App | Faults the full suite detects | Recall, hybrid | Recall, static-only | Mean share of unit/IT test units selected, hybrid | Static-only |
|---|---:|---:|---:|---:|---:|
| orders-api | 17 of 20 | 100.0% | 100.0% | 36.2% | 45.6% |
| web | 15 of 20 | 100.0% | 100.0% | 31.2% | 77.6% |
| analytics | 15 of 20 | 100.0% | 100.0% | 43.2% | 63.2% |
| all | 47 of 60 | 100.0% | 100.0% | | |

Sources: `docs/phase-results/phase-4-tia-safety.md`, `docs/phase-results/phase-4-tia-safety-tables.md`
(`experiments/results/tia-faults-20261025T183611Z.json`).

The study did not pass the first time, and the history is kept as evidence. In the regenerated analytics run
(`experiments/results/tia-faults-20261025T174819Z.json`) hybrid recall was 93.3%: one miss, `analytics-19`, a
changed default in `app/api_models.py`. Two blind spots acted together: the coverage map attributes import-time code
(defaults, constants) to no test, and the hub rule then in place cut the only static path, through the `client`
fixture in `conftest.py`. The rule was replaced by fixture-aware hub resolution (ADR-0005, addendum 2). The fix cost
selection efficiency: the analytics mean selected share rose from 25.3% to 43.2%.[^p4safety]

Static-only selection was also safe on these faults, but it selected 1.3 to 2.5 times more test units than hybrid.
Separately, 13 of the 60 mutations survive the full suites; this is a finding about test-suite gaps, not about
TIA.[^p4safety]

**In CI (round A, 30 paired commits).**

| Metric | Baseline p50 | TIA stage p50 | Median paired difference | 95% CI |
|---|---:|---:|---:|---:|
| Wall-clock | 365 s | 137 s | −228 s (−62.5%) | [−291, −204] s |
| Compute used (job-seconds) | 363 | 269 | −94 | [−219, −6] |
| Billable minutes | 7 | 8 | +1 | [−1, +5] |

Source: `docs/phase-results/round-a-compare-optimized.md`.

| Category | Tests executed (median share of baseline) | Wall p50 baseline → TIA | Jobs (median) | Billable min p50 baseline → TIA |
|---|---:|---:|---:|---:|
| docs | 0% | 6m 14s → 0m 08s | 1 | 7 → 1 |
| backend | 5% | 6m 00s → 2m 25s | 7 | 6 → 8 |
| analytics | 9% | 5m 52s → 1m 07s | 6 | 6 → 6 |
| frontend | 11% | 6m 25s → 2m 45s | 9 | 7 → 12 |
| config | 33% | 6m 07s → 2m 01s | 7 | 7 → 8 |
| shared-lib | 70% | 6m 02s → 2m 48s | 19 | 6 → 21 |

Source: `docs/phase-results/phase-4-ci-by-category.md` (`experiments/results/tia-ci-a-20261026T081157Z.json`).

Wall-clock falls in every category; billable minutes do not. A frontend change now runs about nine short jobs instead
of one long one, each rounded up to a whole minute, so it bills 12 minutes against 7. Only docs-only and analytics
changes are cheaper. Paired with caching alone, the TIA stage is 56.4% faster at the median but bills 33.3% more
(`docs/phase-results/round-a-compare-cache-vs-optimized.md`). Because `ci-optimized.yml` includes parallelism, round A
cannot separate the contribution of selection from that of parallelism; round B (parallel without selection) is
designed to do that.[^p4ci]

## 4. Results to date

| Metric | Baseline | + Cache | + Parallel/Shard | + TIA (includes parallel) | + Ephemeral |
|---|---|---|---|---|---|
| Wall-clock p50 | 6m 05s | 5m 14s | 3m 37s (round B baseline 6m 12s) | 2m 17s | not measured (disk space) |
| Wall-clock p95 | 27m 04s | 6m 35s | 13m 28s (round B baseline 7m 35s) | 3m 12s | not measured (disk space) |
| Median paired wall-clock difference vs baseline, 95% CI | — | −50 s [−62, −38] | −156 s [−195, −132] | −228 s [−291, −204] | not measured (disk space) |
| Billable minutes p50 / mean | 7 / 10.0 | 6 / 5.8 | 23 / 23.6 (round B baseline 7 / 7.3) | 8 / 9.6 | not measured (disk space) |
| Cost per 1000 runs (mean × 1000) | $59.80 | $34.80 | $141.40 (round B baseline $43.80) | $57.80 | not measured (disk space) |
| Overhead share p50 | 19.1% | 26.1% | 60.4% (round B baseline 24.2%) | 51.8% | not measured (disk space) |
| Cache hit rate | n/a | 100% | 100% (480 of 480 lookups) | 100% (212 of 212 lookups) | not measured (disk space) |
| TIA recall (fault injection) | n/a | n/a | n/a | 47 of 47 (100.0%) | not measured |
| Δ wall-clock p95 vs paired baseline, 95% CI | — | −20m 29s [−30m 32s, −6m 45s] | +5m 54s [−8m 18s, +10m 51s] | −23m 52s [−27m 13s, −9m 44s] | not measured (disk space) |

Sources: baseline, cache and TIA columns from `docs/phase-results/round-a-tables.md`,
`docs/phase-results/round-a-compare-cache.md`, `docs/phase-results/round-a-compare-optimized.md`; cache hit rate from
`docs/phase-results/phase-2-results.md`; recall from `docs/phase-results/phase-4-tia-safety.md`; ephemeral column from
`docs/phase-results/phase-5-results.md`. Baseline and cache values are round A; the parallel column will come from
round B, paired with the round B baseline runs.

Figures generated by `python scripts/make_figures.py` are in `docs/dissertation/figures/`
(`fig1-wallclock-strip.svg`, `fig2-paired-reduction.svg`, `fig3-time-vs-billable.svg`). The versions currently in the
repository include partial round B data and will be regenerated when round B completes.

## 5. Deviations from the plan

### 5.1 Baseline far shorter than the 18-minute target

`PLAN.md` required a baseline p50 of at least 18 minutes, and said to add realistic weight if it was lower. The first
real baseline run took 4 min 52 s (ADR-0006). After adding cross-browser e2e and coverage reports, the 10-run p50 was
6m 13s.[^p0] GitHub-hosted `ubuntu-latest` runners for public repositories have 4 vCPUs, and the RetailOps workload,
while realistic in structure, is small in absolute size. ADR-0006 replaced the criterion with: *the baseline contains
only realistic stages; its measured p50 is reported as is.* Adding sleeps or artificial work to reach 18 minutes was
rejected, because it would make the savings meaningless.

Consequences, stated plainly: absolute savings are measured in seconds and minutes, not tens of minutes; fixed
per-job overheads (start-up, checkout, toolchain setup, per-job minute rounding) are relatively large, which works
against parallelization; and the results should be read mainly as relative reductions, with the final report
discussing how they would scale on larger workloads.

### 5.2 Stage-per-workflow instead of one evolving workflow

Described in Section 2.2 (ADR-0006). It also means the git tags do not follow the plan's order: `opt-tia-v1` was
created at the base of round A, before Phase 3 (the parallel-only stage) was measured.[^p4ci] Tag `opt-parallel-v1`:
created on 2026-12-02 at commit `dff97c2`, the commit that adds the Phase 3 results.

### 5.3 Phase 5 (ephemeral runners) not measured

The infrastructure was built: a warm runner image (built successfully on 2026-10-26), a k3d cluster (created twice,
node Ready), and the ARC controller 0.15.0 (installed and rolled out). The runner scale set was never installed, and
no ephemeral-runner pipeline run was executed. The reason is disk space. The warm image is about 6.5 GB, the k3d image
import stores a second copy, and Docker-in-Docker needs several more GB at run time. The C: drive filled to zero twice
during the attempt, Docker Desktop's storage failed with read-only and I/O errors, and a background replay process
lost writes. On the repository owner's instruction, local Phase 5 was stopped and the image, build cache and cluster
were removed. Tag `opt-ephemeral-v1` was not created. All Phase 5 acceptance criteria are unmet, and no Phase 5
number is reported anywhere.[^p5]

The lessons recorded are themselves relevant: disk is part of the cost of warm images, because a warm image moves
download time out of every job into stored bytes and a local cluster doubles them; and laptop-hosted runners are
fragile (idle-sleep, a full disk and Docker Desktop restarts each interrupted the work). Phase 5 is now planned as
future work on a machine or managed cluster with about 15 GB free; `docs/phase-results/phase-5-results.md` lists the
exact commands.[^p5]

### 5.4 Other deviations

- **Caches measured as one stage, not one PR per cache type.** The per-cache contribution is attributed from step
  durations on the same commits (Section 3.3), not measured separately.[^p2]
- **`cipro` uses only the standard library** (ADR-0004), not the libraries listed in `PLAN.md` §2, so that it runs in
  any CI job with no installs. Pricing is in TOML rather than YAML.
- **Replay artefacts in round A.** One baseline run (commit 23) failed in `Push images` with a transient GHCR error
  after all tests passed and was re-run; commits 2 to 20 carried an extra one-line log file under
  `experiments/results/` because of a replay-script bug. No workflow, test selection or Docker build context reads that
  path.[^p2]
- **Toolchain:** `winget` was not available on the author machine, so the JDK and Maven were installed from
  checksum-verified zips (ADR-0003).

## 6. Work remaining and plan

| Item | Phase | Status / plan |
|---|---|---|
| Finish replay round B (`ci-parallel.yml` vs baseline, 30 commits) | 3 | Done (2026-11-25), 30 paired commits |
| Shard-count curve (1, 2, 4, 8) and shard imbalance vs round-robin | 3 | Done: 13 dispatches, 3 successful runs per shard count (`docs/phase-results/phase-3-results.md`) |
| Phase 3 results file and acceptance check (wall-clock p50 ≤ 40% of baseline) | 3 | Done: 58.3% of baseline, **not met** |
| Separate the effect of selection from parallelism (round B vs round A, each against its own baseline) | 4/6 | After round B |
| Bootstrap CIs on p95 differences; headline table with CIs for every stage | 6 | Done: `docs/phase-results/phase-6-results.md` (`python scripts/analyze_experiment.py`, 10,000 resamples, seed 20261125) |
| Regenerate figures and dashboard from final data | 6/7 | `python scripts/make_figures.py`, `cipro report` |
| Phase 5 on adequate hardware, or reported as future work | 5 | Future work unless hardware becomes available |
| Final report, slides, demo video, verified references | 7 | Draft report in `docs/dissertation/final-report.md` |
| Portability playbook (Jenkins, Azure DevOps, GitLab CI) | 7 | Done: `docs/playbook/` |

Timeline for the remaining weeks follows `PLAN.md` §5 with real dates: [Week/date: round B and Phase 3 results],
[Week/date: Phase 6 analysis], [Week/date: final report draft to supervisor], [Date: final submission and viva].

## 7. Risks

| Risk | Status at mid-semester | Mitigation |
|---|---|---|
| Baseline too fast to show gains | Occurred: p50 about 6 minutes | Reported as is (ADR-0006); relative reductions and CIs; discussion of scaling |
| GitHub-hosted runner variance hides effects | Visible: heavy tail in the baseline | Paired design, 30 commits, bootstrap CIs, means reported alongside medians |
| Concurrent-job limit inflates parallel wall-clock | Managed | Rounds A/B/E, one commit at a time; queue time reported separately |
| Parallelism raises billed minutes | Occurred in round A | Reported as a finding; round B and the shard curve quantify it |
| TIA misses a real failure | One miss found and fixed during the study | Safety rules, full suite on `main` and nightly, fault-injection recall |
| Local hardware insufficient for ARC | Occurred (disk) | Phase 5 deferred; infrastructure and instructions kept in the repository |
| Generated tests look artificial | Open | Generated tests are a minority and checked against independent implementations; stated as a threat to validity |
| Mechanism of the baseline tail unknown | Open | Reported as an observation only |

## 8. References

The literature review and the full, verified reference list are in [`references.md`](references.md).

---

[^roundA]: `docs/phase-results/round-a-tables.md`, `docs/phase-results/round-a-compare-cache.md`,
    `docs/phase-results/round-a-compare-optimized.md`.
[^p0]: `docs/phase-results/phase-0-results.md`, `docs/phase-results/phase-0-1-baseline-tables.md`,
    `docs/decisions/ADR-0006-experiment-design-and-baseline-weight.md`.
[^p1]: `docs/phase-results/phase-1-results.md`, `tools/cipro/README.md`.
[^p2]: `docs/phase-results/phase-2-results.md`.
[^p4ci]: `docs/phase-results/phase-4-results.md`, `docs/phase-results/phase-4-ci-by-category.md`.
[^p4safety]: `docs/phase-results/phase-4-tia-safety.md`, `docs/phase-results/phase-4-tia-safety-tables.md`.
[^p5]: `docs/phase-results/phase-5-results.md`, `docs/decisions/ADR-0007-ephemeral-runners.md`.
