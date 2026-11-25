# Demo video script (5 minutes)

**Purpose:** a 5-minute screen recording for the final viva that shows the pipeline stages, the profiler, the paired
comparison, test impact analysis and the safety study, all reproduced from the committed raw data.

**Rules for the recording**
- Every number spoken is copied from a file under `docs/phase-results/` or `experiments/results/`; the source is
  listed for each shot. Do not ad-lib numbers.
- Shots containing a PENDING-P3 token are recorded only after replay round B is complete and the Phase 3 results file
  exists. If round B is not finished at recording time, skip shot 6 and say "the parallel-only stage is still being
  measured".
- Replace `OWNER` with the repository owner's GitHub account when recording. Do not show tokens, e-mail addresses
  or personal details on screen; close any terminal that has run `gh auth`.

## Preparation (before recording, not shown)

```bash
git clone https://github.com/OWNER/wipro-cicd-optimization.git
cd wipro-cicd-optimization
git fetch origin 'refs/heads/exp/a/*:refs/remotes/origin/exp/a/*'   # replay branches, used in shot 7
pip install -e tools/cipro -e tools/shardkit -e tools/tia
cipro rebuild                 # rebuilds experiments/results/cipro.sqlite offline from the archived raw JSON
python scripts/make_figures.py
```

Open in browser tabs: `https://github.com/OWNER/wipro-cicd-optimization/actions`,
`docs/dashboard/round-a/index.html`, `docs/dissertation/figures/index.html`. Terminal font large enough to read
at 1080p.

## Shot list

| Time | On screen | Narration (what is said) | Command / URL | Source of every number spoken |
|---|---|---|---|---|
| 0:00–0:20 | Title card: dissertation title, [Student name], [Student ID], "BITS Pilani WILP, carried out at Wipro" | "This project measures caching, parallelization with test sharding, test impact analysis and ephemeral runners on one realistic CI workload, each against the same frozen baseline on the same commits." | — | — |
| 0:20–0:50 | Repository tree in the editor: `apps/`, `libs/shared-schemas`, `tools/cipro`, `tools/shardkit`, `tools/tia`, `.github/workflows/ci-*.yml` | "The workload is a Java Spring Boot API, a React web app, a Python FastAPI service and a shared schema library: 1,868 tests in total. There is one workflow per stage: baseline, cache, parallel, optimized, and ephemeral." | Open `.github/workflows/` in the editor (view only) | `docs/phase-results/phase-4-results.md` (1,868 tests); ADR-0006 (stages) |
| 0:50–1:20 | GitHub Actions page filtered to one `exp/a/*` branch, showing baseline, cache and optimized runs of the same commit | "Each replay commit is pushed once, and every stage in the round runs on that exact commit. That is what makes the comparison paired. Thirty commits, six categories, five each." | `https://github.com/OWNER/wipro-cicd-optimization/actions` | `docs/phase-results/phase-2-results.md` (30 commits, 5 per category) |
| 1:20–1:50 | Terminal | "All measurements come from GitHub's API. `cipro` archived every raw response, so the database is rebuilt offline from the committed files." Show the end of the output. | `cipro rebuild` | — |
| 1:50–2:25 | Browser: `docs/dashboard/round-a/index.html`, scroll to the waste breakdown and the per-run chart | "The baseline median on these commits is 6 minutes 5 seconds, but the 95th percentile is 27 minutes 4 seconds. The slow runs were all in the browser and system-package install step. In the 10-run baseline profile, tests were 52.6% of the median run." | `docs/dashboard/round-a/index.html` | `docs/phase-results/round-a-tables.md` (6m 05s, 27m 04s); `docs/phase-results/phase-0-1-baseline-tables.md` (52.6%); `docs/phase-results/phase-0-results.md` (slow step) |
| 2:25–2:55 | Terminal: Markdown table printed by `cipro compare` | "Caching alone: the median falls by 50 seconds, with a 95% confidence interval of minus 62 to minus 38 seconds, a 13.8% reduction. The tail almost disappears: p95 goes from 27 minutes to 6 minutes 35. Mean cost per thousand runs falls from 59.80 to 34.80 dollars." | `cipro compare --a ci-baseline.yml --b ci-cache.yml --branch-glob 'exp/a/*'` | `docs/phase-results/round-a-compare-cache.md`; `docs/phase-results/phase-2-results.md` |
| 2:55–3:20 | Terminal: `shardkit compare` output, then [PENDING-P3: round B compare table on screen] | "For parallel jobs, `shardkit` splits suites by measured duration, not by count. Here is its plan against naive round-robin for the Java unit tests. Measured on round B, the parallel stage alone changes the median by [PENDING-P3: median paired wall-clock difference and 95% CI for ci-parallel.yml vs baseline] and bills [PENDING-P3: billable minutes p50, ci-parallel.yml vs baseline]." | `shardkit compare --framework junit --durations experiments/durations/orders-unit.json --units 'apps/orders-api/src/test/java/**/*Test.java' --shards 4`, then `cipro compare --a ci-baseline.yml --b ci-parallel.yml --branch-glob 'exp/b/*'` | `shardkit compare` output is read off screen, not narrated as a figure; [PENDING-P3: docs/phase-results/phase-3-results.md] |
| 3:20–3:50 | Terminal: `tia select` on a frontend replay commit, then `tia show` | "Test impact analysis takes the git diff and decides, per app and suite, whether to run nothing, a subset, or everything. Here is the mode it chose for the web app and for the analytics app on this frontend change. [Read the two modes off the screen; do not script them in advance.] Across the five frontend commits the median was 11% of the baseline's tests." | `tia select --config tia.toml --base origin/main --head origin/exp/a/19-frontend --out selection.json`, then `tia show --selection selection.json --app web --field mode` and `tia show --selection selection.json --app analytics --field mode` | `docs/phase-results/phase-4-ci-by-category.md` (11%) |
| 3:50–4:20 | Terminal: `cipro compare` for the optimized stage; highlight the wall-clock and billable-minutes rows | "With parallel jobs, shards and selection together, the median falls from 365 to 137 seconds, 62.5%. But billable minutes rise from 7 to 8, because GitHub rounds each job up to a whole minute. A shared-library change bills 21 minutes against 6. Faster is not cheaper." | `cipro compare --a ci-baseline.yml --b ci-optimized.yml --branch-glob 'exp/a/*'` | `docs/phase-results/round-a-compare-optimized.md`; `docs/phase-results/phase-4-ci-by-category.md` (21 vs 6) |
| 4:20–4:45 | Terminal: fault-injection tables | "Is selection safe? We injected 60 faults. The full suites catch 47, and the selected tests caught all 47. The first run did not pass: one fault was missed, and the selection rule was redesigned. That history is kept in the repository." | `python scripts/report_faults.py experiments/results/tia-faults-20261025T183611Z.json` | `docs/phase-results/phase-4-tia-safety.md`; `docs/phase-results/phase-4-tia-safety-tables.md` |
| 4:45–5:00 | `docs/phase-results/phase-5-results.md` open in the editor, then the README "Reproduce the numbers" section | "The ephemeral-runner stage is built but was not measured: the machine ran out of disk space, so there are no numbers for it. Everything else can be regenerated from a clean clone with the commands in the README." | Open `docs/phase-results/phase-5-results.md`, then `README.md` | `docs/phase-results/phase-5-results.md` |

## Fallbacks

- If `tia select` cannot resolve `origin/exp/a/19-frontend` (branch not fetched), run the preparation `git fetch`
  line again, or show the per-category table in `docs/phase-results/phase-4-ci-by-category.md` instead.
- If the GitHub Actions page is slow to load, use a screenshot taken during preparation.
- If round B is not complete, drop the second half of the 2:55–3:20 shot and give the time to the cost/speed shot.

## Commands used in this script

All exist in the repository: `cipro rebuild`, `cipro compare` (`tools/cipro/README.md`, `README.md`);
`shardkit compare` (`tools/shardkit/README.md`); `tia select`, `tia show` (`tools/tia/README.md`);
`python scripts/report_faults.py` (`scripts/report_faults.py`, `README.md`); `python scripts/make_figures.py`
(`scripts/make_figures.py`, `README.md`).
