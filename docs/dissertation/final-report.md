# Performance Optimization of CI/CD Pipelines Using Parallelization, Caching, and Automated Resource Management

*Dissertation draft. M.Tech Computing Systems and Infrastructure (WIMS), research area: Cloud Computing. Carried out at Wipro. Student and supervisor details are in the submitted outline, not in this public repository.*
*Every number in this draft is taken from a file under `docs/phase-results/` or `experiments/results/` in the
project repository and can be regenerated from the archived GitHub API data (README, "Reproduce the numbers").*

## Abstract

Continuous Integration pipelines in enterprise delivery are often a single sequential job that downloads every
dependency, runs every test and rebuilds every container image on every change. This project measures four common
optimizations on a realistic polyglot workload: dependency and Docker layer caching, parallel jobs with
duration-balanced test sharding, test impact analysis (TIA), and ephemeral autoscaled runners. The workload is a
Java/Spring Boot API, a React/TypeScript web app, a Python/FastAPI service and a shared schema library, with 1,868
automated tests. Each stage was implemented as its own GitHub Actions workflow and run on the same 30 realistic
commits as a frozen baseline, giving paired measurements.

Against a baseline median of 6m 05s, caching reduced median wall-clock by 13.8% and cut the 95th percentile from
27m 04s to 6m 35s, lowering mean cost per 1,000 runs by 42%. Parallel jobs with sharding alone, measured against a
6m 12s baseline median in a second round, reduced median wall-clock by 41.7% but raised median billable minutes from
7 to 23 and missed the planned target of 40% of the baseline (measured: 58.3%). Parallelization with test impact analysis reduced median
wall-clock by 62.5%, to 2m 17s, but billed one more minute per run at the median, because many short jobs are each
rounded up to a whole minute. In a 60-fault injection study, test selection caught all 47 faults that the full suites
detect. One unsafe rule was found by the study itself and corrected. The ephemeral-runner stage was built but not
measured, because the author's machine ran out of disk space. The results show that the right optimization depends on
whether a team pays for waiting time or for compute minutes, and that the tail of the build-time distribution, not the
median, drives cost.

## 1. Introduction

**Problem.** Slow pipelines lengthen the feedback loop for developers, encourage large batched changes and consume
shared build capacity whose cost is passed to clients. Optimization advice is plentiful, but it is rarely measured on
one workload, under one method, with its costs as well as its benefits.

**Objectives.**
1. Build a profiler that locates waste in CI pipelines from the provider's API data.
2. Build a representative workload with a frozen, legacy-style baseline.
3. Apply and measure caching, parallelization with sharding, test impact analysis and ephemeral runners, one at a time.
4. Quantify build-time and cost changes with paired measurements and confidence intervals.
5. Evaluate the safety of test impact analysis by fault injection.
6. Produce a portability playbook for Jenkins, Azure DevOps and GitLab CI.

**Contributions.** Three reusable tools: `cipro` (profiler), `shardkit` (sharder) and `tia` (test impact analysis).
A stage-per-workflow experiment design that pairs every stage with the baseline on identical commits. A measured
account of the speed versus cost trade-off. A documented failure and fix of a test-selection rule. A portability
playbook.

## 2. Background and related work

Empirical studies show that CI is widely adopted and valued but costly in build time and developer waiting
(Hilton et al., 2016; Vasilescu et al., 2015). Shahin et al. (2017) review the approaches, tools and challenges of CI/CD practice. Long build durations have multiple causes, including dependency
resolution and test execution (Ghaleb et al., 2019). Industrial reports from Google (Memon et al., 2017), Facebook
(Machalica et al., 2019) and Microsoft (Herzig et al., 2015) describe running fewer tests with acceptable risk.
Regression test selection has a long academic history, from safe selection (Rothermel and Harrold, 1997) to file-level
dynamic dependencies (Gligoric et al., 2015) and static selection at scale (Legunsen et al., 2016). Yoo and Harman
(2012) survey the area, and Elbaum et al. (2014) study selection and prioritization specifically in CI environments. Mutation-based evaluation (Jia and Harman, 2011) is the standard way to estimate whether a test
subset would have caught a fault. The DevOps literature (Humble and Farley, 2010; Forsgren et al., 2018) links lead
time and deployment frequency to delivery performance, which motivates fast feedback.

## 3. Method

### 3.1 Workload

| App | Stack | Tests |
|---|---|---|
| orders-api | Java 21, Spring Boot 3.5, Maven, PostgreSQL via Testcontainers | 375 unit, 45 integration |
| web | React 18, TypeScript, Vite 7 | 728 Vitest, 35 Playwright × 3 browsers |
| analytics | Python 3.12, FastAPI | 615 pytest |
| shared-schemas | JSON Schema → Java/TS/Python codegen | — |

Generated test tables are a minority (48 Java and 65 web invocations) and use independent reference implementations
for expected values.

### 3.2 Pipelines (one workflow per stage, ADR-0006)

| Stage | Workflow | Adds |
|---|---|---|
| 0 | `ci-baseline.yml` | One sequential job, no caches, everything on every push. Cross-browser e2e and coverage reports included as realistic enterprise stages. Frozen at tag `baseline-v1`. |
| 1 | `ci-cache.yml` | Maven/npm/pip caches, Playwright browser cache, BuildKit `type=gha` layer cache with dependency-first Dockerfiles |
| 2 | `ci-parallel.yml` | Stage 1 + a DAG of parallel jobs + duration-balanced shards (`shardkit`) |
| 3 | `ci-optimized.yml` | Stage 2 + test impact analysis (`tia`) gating every job; full suites on `main` |
| 4 | `ci-ephemeral.yml` | Stage 3 on autoscaled ARC runners with a warm image (built, not measured) |

### 3.3 Experiment design

Thirty commits in six categories (frontend, backend, analytics, shared-lib, docs, config; five each) were authored as
realistic developer changes and verified green. Each round pushes every commit once to a round-specific branch, so the
baseline and the round's stages run on identical inputs. Caches are read from `main`, as for pull requests. Round A
ran the cache and optimized stages, and round B the parallel stage. Splitting the stages into rounds keeps each commit at
or near the 20 concurrent-job limit of the GitHub Free plan (round A can reach 21 jobs when every app is impacted;
queue time is reported separately).

### 3.4 Metrics and statistics

Metrics come from the GitHub Actions REST API via `cipro`. **Wall-clock:** first job queued to last job completed.
**Billable minutes:** each job rounded up to a whole minute, GitHub's billing rule. **Cost:** billable minutes × the
list price of $0.006/min for Linux 2-core runners (checked 2026-10-25). Comparisons pair runs by commit and report
the median paired difference with a 95% bootstrap confidence interval (5,000 resamples, fixed seed). Means are reported
for cost, because the bill follows the mean.

### 3.5 Safety evaluation of test impact analysis

Sixty single-site mutations (20 per app, seed 7) were injected into production code. For each fault, the full suite
was run, and the fault was counted as caught by the selection if any failing test unit was in the `tia` selection for
the changed file. Hybrid selection (static graph + nightly coverage map) and static-only selection were both scored.

## 4. Implementation

- **cipro** (standard library only): fetches runs, jobs and steps; archives raw API JSON; parses logs for cache events
  and test counts; computes metrics, a heuristic critical path and paired bootstrap comparisons; renders HTML
  dashboards. 63 tests, 97% coverage.
- **shardkit:** longest-processing-time-first bin packing over per-class or per-file durations from JUnit XML, using
  suite time where class set-up time is otherwise lost. 16 tests, 98% coverage.
- **tia:** static dependency graphs for Java, TypeScript and Python; dynamic per-test coverage maps from JaCoCo,
  Istanbul and coverage.py contexts, built nightly; safety rules (full-suite triggers, integration and e2e suites in
  full on any source change, mirrored-package fallback, fixture-aware handling of pytest `conftest.py` hubs).
  25 tests.

## 5. Results

### 5.1 Baseline profile (10 runs, `phase-0-1-baseline-tables.md`)

Median 6m 13s, p95 39m 03s, mean 14m 30s. Tests take 52.6% of median step time, image builds 18.3% and
dependency/browser installs 18.1%. Three of ten runs took 25–40 minutes, all in the browser and system-package install
step.

### 5.2 Caching (round A, 30 paired commits, `phase-2-results.md`)

| Metric | Baseline | Cache |
|---|---:|---:|
| Wall-clock p50 | 6m 05s | 5m 14s (−13.8%, CI [−62, −38] s) |
| Wall-clock p95 | 27m 04s | 6m 35s |
| Cost per 1,000 runs (mean) | $59.80 | $34.80 |

Docker layer caching is the largest single saving (−44 s at the median). Dependency caches save little on fast hosted
runners, and cache restore and save cost about 12 s. Cache hit rate: 100%.

### 5.3 Parallelization and sharding (round B, `phase-3-results.md`)

| Metric (30 paired commits) | Baseline | Parallel |
|---|---:|---:|
| Wall-clock p50 | 6m 12s | 3m 37s (−41.7%, CI of the median difference [−195, −132] s) |
| Wall-clock p95 | 7m 35s | 13m 28s |
| Billable minutes p50 | 7 | 23 |
| Cost per run p50 | $0.0420 | $0.1380 |

The parallel stage's median wall-clock is 58.3% of the baseline's. The planned target of at most 40% was **not met**.
Billable minutes more than tripled, because the run is split into about 19 jobs and each is rounded up to a whole
minute. The 95th percentile is worse than the baseline's: six of the 30 paired parallel runs took 9 to 18 minutes,
each with a browser end-to-end job spending between 6m 59s and 16m 08s in "Install Playwright system dependencies".

**Reliability.** Nine parallel runs on round B branches did not succeed and were replaced by re-pushing the commit
(ADR-0008): six were cancelled when an end-to-end job reached its 20-minute timeout in the same install step, two
failed on a transient download of the Maven wrapper distribution, and one was cancelled two minutes after it started
for a reason the API does not record. One baseline run failed on the same Maven download. More jobs mean more
independent downloads, so more chances for one of them to fail. All excluded runs are listed in `phase-3-results.md`.

**Shard count** (three successful runs per point, `workflow_dispatch` on `main`):

| Shards | Wall-clock p50 | Billable minutes p50 |
|---:|---:|---:|
| 1 | 3m 48s | 20 |
| 2 | 3m 41s | 23 |
| 4 | 3m 41s | 30 |
| 8 | 3m 28s | 44 |

Going from one shard to eight saves 20 seconds and more than doubles the billed minutes. The sharded suites take
8 to 43 seconds in total, so job start-up dominates, and the critical path runs through the end-to-end jobs, which
this experiment does not shard.

**Balance.** At two shards, the planned imbalance (longest minus shortest shard) is 2.7 s, 0.0 s and 0.0 s for the
integration, web unit and analytics suites with `shardkit`, against 17.9 s, 1.6 s and 28.5 s for a round-robin split
of the same units. The round-robin figures are computed from the duration snapshot and were not measured in CI. The
measured median imbalance of the `shardkit` shards in the 30 paired runs is 16 s, 2 s and 4 s (test step only).

### 5.4 Test impact analysis (`phase-4-results.md`, `phase-4-tia-safety.md`)

Against the baseline, median wall-clock fell 62.5%, from 365 s to 137 s (CI [−291, −204] s), while median billable
minutes rose from 7 to 8. Tests executed, as a median share of the baseline's 1,868: docs 0%, backend 5%,
analytics 9%, frontend 11%, config 33%, shared-lib 70%.

**Safety.** All 47 faults that the full suites detect were caught, by both hybrid and static-only selection.
Static-only selection ran 1.3–2.5× more test units. An earlier rule that pruned pytest fixture hubs missed one fault: a
default value in an API model, reached only through a `client` fixture. Coverage attributes import-time code to no test,
and the rule had cut the only static path. The fixture-aware rule fixed it, raising the analytics selection share from
25% to 43%.

### 5.5 Ephemeral runners (`phase-5-results.md`)

Not measured. The runner image and cluster were built and the controller installed, but the author's disk filled
twice, and the phase was stopped on the repository owner's instruction. The infrastructure is ready to run.

### 5.6 All stages with confidence intervals (`phase-6-results.md`)

Each stage is compared with the baseline runs of its own round, on the same 30 commits (10,000 bootstrap resamples of
commit pairs, seed 20261125).

| Metric | + Cache (round A) | + Parallel/Shard (round B) | + TIA (round A) |
|---|---:|---:|---:|
| Baseline wall-clock p50 / p95 | 6m 05s / 27m 04s | 6m 12s / 7m 35s | 6m 05s / 27m 04s |
| Stage wall-clock p50 / p95 | 5m 14s / 6m 35s | 3m 37s / 13m 28s | 2m 17s / 3m 12s |
| Reduction of the median [95% CI] | 13.8% [10.3%, 17.1%] | 41.7% [36.1%, 48.2%] | 62.5% [56.2%, 79.1%] |
| Δ p95 [95% CI] | −20m 29s [−30m 32s, −6m 45s] | +5m 54s [−8m 18s, +10m 51s] | −23m 52s [−27m 13s, −9m 44s] |
| Billable minutes p50 / mean (baseline → stage) | 7 / 10.0 → 6 / 5.8 | 7 / 7.3 → 23 / 23.6 | 7 / 10.0 → 8 / 9.6 |
| Cost per 1,000 runs, mean (baseline → stage) | $59.80 → $34.80 | $43.80 → $141.40 | $59.80 → $57.80 |
| Time in setup/install p50 (baseline → stage) | 19.1% → 26.1% | 24.2% → 60.4% | 19.1% → 51.8% |
| Time-to-first-signal p50 (baseline → stage) | 6m 06s → 5m 14s | 6m 12s → 31s | 6m 06s → 34s |
| Cache hit rate (pooled) | 100% (120/120) | 100% (480/480) | 100% (212/212) |
| Tests executed, p50 share of baseline | 100% | 100% | 10.1% |

Ephemeral stage: not measured. Queue time before the first job was 2–3 s at the median in every stage. A Wilcoxon
signed-rank test was not computed (scipy is not installed), so no p-value is reported. Figures 6–9 in
`docs/dissertation/figures/` show the paired runs, the reductions with their intervals, wall-clock against billable
minutes, and the reduction by change category.

## 6. Discussion

**Speed versus cost.** Parallelism buys wall-clock with billed minutes. On GitHub-hosted runners, every job is
rounded up to a whole minute, so splitting a 6-minute job into nine short jobs raised a frontend change's bill from 7
to 12 minutes even with test selection. Teams that pay for developer waiting time should parallelize. Teams that pay
per compute minute should cache first and parallelize only suites long enough to amortize job start-up.

**Parallelism alone versus parallelism with selection.** Without selection, the parallel stage cut the median by
41.7% and more than tripled billed minutes (7 to 23). With selection, the median fell by 62.5% and billed minutes
stayed near the baseline's (7 to 8). The two stages were measured in different rounds, each against its own baseline,
so the difference between them is indicative, not a paired result. Both give a first test signal in about half a
minute, against about six minutes for the baseline.

**The tail drives cost.** The cache stage improved the median by 13.8% but cut mean cost by 42%, because it nearly
removed the 25–40-minute runs. Reports that quote only the median understate the value of eliminating external
dependencies from the critical path.

**Selection is the largest lever, and the riskiest.** The safety net (full suites on `main` and nightly), the
always-full suites, and the fault-injection study are what make it acceptable. The miss that was found shows why both
static and dynamic analysis are needed.

**Applicability to Wipro engagements.** The playbook (`docs/playbook/`) maps each technique onto Jenkins, Azure
DevOps and GitLab CI. One finding is that Azure DevOps' built-in TIA supports only .NET Framework VSTest, so a
`tia`-style approach is needed for polyglot estates.

## 7. Threats to validity

- **Workload:** synthetic, though structured like a real estate and small in absolute size (6-minute baseline).
- **Runners:** GitHub-hosted runner variance; paired design and bootstrap CIs mitigate but do not remove it.
- **Tail mechanism:** the slow system-package installs were concentrated in the baseline. The paired runs show the
  effect, but its mechanism was not identified.
- **Replay artefacts:** in round A, commits 2–20 carried an extra one-line file outside every app (a script bug). It
  was verified not to affect any pipeline input. One baseline run was re-run after a transient registry error.
- **Faults:** mutations are single-site and synthetic.
- **Round B dates:** round B ran on two dates (2026-10-26 and 2026-11-25). Both sides of every pair ran together, so
  paired differences are unaffected, but absolute times mix two periods (ADR-0008).
- **Parallel-stage tail:** the parallel stage's p95 (13m 28s) comes from slow system-package installs in the
  end-to-end jobs; the interval on its p95 difference spans zero.
- **Cost:** list prices for a 2-core runner applied to billed minutes; public-repository minutes are free, so no
  figure is an actual bill.
- **Phase 5:** not measured, so the ephemeral-runner question is open.

## 8. Conclusion and future work

Caching is the low-risk first step: it cut median wall-clock by 13.8% and mean cost by 42% on this workload.
Parallel jobs with sharding alone cut it by 41.7% but more than tripled billed minutes and missed the 40% target.
Parallelization with test impact analysis cut median wall-clock by 62.5% at a modest cost increase, with selection
safety verified by fault injection. Future work: run Phase 5 on a managed Kubernetes cluster, add a Jenkins and Azure
DevOps adapter to `cipro`, study coverage-map staleness, and evaluate predictive (ML-based) test selection against the
static + dynamic approach.

## References

Every entry was checked online on 25 November 2026; sources and caveats per entry are in `references.md`.

1. M. Hilton, T. Tunnell, K. Huang, D. Marinov and D. Dig. Usage, costs, and benefits of continuous integration in open-source projects. In Proc. 31st IEEE/ACM Int. Conf. Automated Software Engineering (ASE), 2016, pp. 426–437. doi:10.1145/2970276.2970358
2. T. A. Ghaleb, D. A. da Costa and Y. Zou. An empirical study of the long duration of continuous integration builds. Empirical Software Engineering 24(4):2102–2139, 2019. doi:10.1007/s10664-019-09695-9
3. A. Memon, Z. Gao, B. Nguyen, S. Dhanda, E. Nickell, R. Siemborski and J. Micco. Taming Google-scale continuous testing. ICSE-SEIP 2017, pp. 233–242. doi:10.1109/ICSE-SEIP.2017.16
4. M. Machalica, A. Samylkin, M. Porth and S. Chandra. Predictive test selection. ICSE-SEIP 2019, pp. 91–100. doi:10.1109/ICSE-SEIP.2019.00018
5. K. Herzig, M. Greiler, J. Czerwonka and B. Murphy. The art of testing less without sacrificing quality. ICSE 2015, pp. 483–493. doi:10.1109/ICSE.2015.66
6. M. Gligoric, L. Eloussi and D. Marinov. Practical regression test selection with dynamic file dependencies. ISSTA 2015, pp. 211–222. doi:10.1145/2771783.2771784
7. O. Legunsen, F. Hariri, A. Shi, Y. Lu, L. Zhang and D. Marinov. An extensive study of static regression test selection in modern software evolution. FSE 2016, pp. 583–594. doi:10.1145/2950290.2950361
8. S. Yoo and M. Harman. Regression testing minimization, selection and prioritization: a survey. Software Testing, Verification and Reliability 22(2):67–120, 2012. doi:10.1002/stvr.430
9. G. Rothermel and M. J. Harrold. A safe, efficient regression test selection technique. ACM Trans. Software Engineering and Methodology 6(2):173–210, 1997. doi:10.1145/248233.248262
10. S. Elbaum, G. Rothermel and J. Penix. Techniques for improving regression testing in continuous integration development environments. FSE 2014, pp. 235–245. doi:10.1145/2635868.2635910
11. B. Vasilescu, Y. Yu, H. Wang, P. Devanbu and V. Filkov. Quality and productivity outcomes relating to continuous integration in GitHub. ESEC/FSE 2015, pp. 805–816. doi:10.1145/2786805.2786850
12. M. Shahin, M. Ali Babar and L. Zhu. Continuous integration, delivery and deployment: a systematic review on approaches, tools, challenges and practices. IEEE Access 5:3909–3943, 2017. doi:10.1109/ACCESS.2017.2685629
13. Y. Jia and M. Harman. An analysis and survey of the development of mutation testing. IEEE Trans. Software Engineering 37(5):649–678, 2011. doi:10.1109/TSE.2010.62
14. J. Humble and D. Farley. Continuous Delivery: Reliable Software Releases through Build, Test, and Deployment Automation. Addison-Wesley Professional, 2010. ISBN 978-0-321-60191-9.
15. N. Forsgren, J. Humble and G. Kim. Accelerate: The Science of Lean Software and DevOps: Building and Scaling High Performing Technology Organizations. IT Revolution Press, 2018. ISBN 978-1-942788-33-1.
16. GitHub Docs. Dependency caching reference. https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching. Accessed 25 November 2026.
17. GitHub Docs. Actions runner pricing. https://docs.github.com/en/billing/reference/actions-runner-pricing. Accessed 25 November 2026.
18. GitHub Docs. Actions Runner Controller. https://docs.github.com/en/actions/concepts/runners/actions-runner-controller. Accessed 25 November 2026.
19. Docker Docs. GitHub Actions cache (BuildKit `type=gha` backend). https://docs.docker.com/build/cache/backends/gha/. Accessed 25 November 2026.
20. Playwright. Sharding. https://playwright.dev/docs/test-sharding. Accessed 25 November 2026.
21. pytest documentation. Managing pytest's output: creating JUnitXML format files. https://docs.pytest.org/en/stable/how-to/output.html. Accessed 25 November 2026.
22. Vitest. Reporters. https://vitest.dev/guide/reporters. Accessed 25 November 2026.
23. Apache Maven. Maven Surefire Plugin. https://maven.apache.org/surefire/maven-surefire-plugin/. Accessed 25 November 2026.

## Appendices

A. Decision records ADR-0001 to ADR-0008 (`docs/decisions/`). B. Replay patches and manifest (`experiments/commits/`).
C. Injected faults (`experiments/faults/`). D. Per-run tables (`docs/phase-results/round-a-tables.md`).
E. Figures (`docs/dissertation/figures/`).
