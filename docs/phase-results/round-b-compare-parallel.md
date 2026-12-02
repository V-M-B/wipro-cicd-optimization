Paired comparison on **30** commits: `ci-baseline.yml` (A) vs `ci-parallel.yml` (B).

| Metric | A p50 | A p95 | B p50 | B p95 | Δ p50 (B−A) | 95% CI | Reduction |
|---|---:|---:|---:|---:|---:|---:|---:|
| Wall-clock (s) | 372 | 455 | 217 | 808 | -156 | [-195, -132] | 41.7% |
| Time to first job (s) | 3 | 3 | 2 | 3 | -1 | [-1, 0] | 33.3% |
| Compute used (job-seconds) | 370 | 452 | 842 | 1,432 | 472 | [424, 536] | -127.9% |
| Billable minutes | 7.0 | 8.0 | 23.0 | 32.0 | 16.0 | [14.5, 17.0] | -228.6% |
| Cost per run (USD) | $0.0420 | $0.0480 | $0.1380 | $0.1920 | $0.0960 | [$0.0870, $0.1020] | -228.6% |

CI: paired bootstrap of the median difference, 5000 resamples, fixed seed.

Excluded runs: **20** (A: 10, B: 10); pairing rule: `branch`.

| Run | Side | Workflow | Branch | SHA | Conclusion | Reason |
|---:|---|---|---|---|---|---|
| 40286702654 | A | `ci-baseline.yml` | `exp/b/07-frontend` | `be4079f` | success | B run on the same SHA not usable (40286702642 cancelled) |
| 40286702642 | B | `ci-parallel.yml` | `exp/b/07-frontend` | `be4079f` | cancelled | conclusion cancelled |
| 40291894149 | A | `ci-baseline.yml` | `exp/b/10-shared-lib` | `1a042c0` | cancelled | conclusion cancelled |
| 40292191965 | A | `ci-baseline.yml` | `exp/b/10-shared-lib` | `ee3d818` | success | B run on the same SHA not usable (40292191960 cancelled) |
| 40291894300 | B | `ci-parallel.yml` | `exp/b/10-shared-lib` | `1a042c0` | cancelled | conclusion cancelled |
| 40292191960 | B | `ci-parallel.yml` | `exp/b/10-shared-lib` | `ee3d818` | cancelled | conclusion cancelled |
| 40307011297 | A | `ci-baseline.yml` | `exp/b/13-frontend` | `51bf9b5` | success | B run on the same SHA not usable (40307011307 failure) |
| 40307011307 | B | `ci-parallel.yml` | `exp/b/13-frontend` | `51bf9b5` | failure | conclusion failure |
| 40310759493 | A | `ci-baseline.yml` | `exp/b/15-analytics` | `033b8ff` | success | B run on the same SHA not usable (40310759570 cancelled) |
| 40310759570 | B | `ci-parallel.yml` | `exp/b/15-analytics` | `033b8ff` | cancelled | conclusion cancelled |
| 40313484846 | A | `ci-baseline.yml` | `exp/b/16-shared-lib` | `dd80e4d` | success | B run on the same SHA not usable (40313485006 cancelled) |
| 40313485006 | B | `ci-parallel.yml` | `exp/b/16-shared-lib` | `dd80e4d` | cancelled | conclusion cancelled |
| 40317013041 | A | `ci-baseline.yml` | `exp/b/18-config` | `c6d713b` | success | B run on the same SHA not usable (40317012967 cancelled) |
| 45601607204 | A | `ci-baseline.yml` | `exp/b/18-config` | `1ae2110` | success | B run on the same SHA not usable (45601607061 failure) |
| 45611787079 | A | `ci-baseline.yml` | `exp/b/18-config` | `1a7dc6e` | failure | conclusion failure |
| 40317012967 | B | `ci-parallel.yml` | `exp/b/18-config` | `c6d713b` | cancelled | conclusion cancelled |
| 45601607061 | B | `ci-parallel.yml` | `exp/b/18-config` | `1ae2110` | failure | conclusion failure |
| 45611787041 | B | `ci-parallel.yml` | `exp/b/18-config` | `1a7dc6e` | success | A run on the same SHA not usable (45611787079 failure) |
| 40322254875 | A | `ci-baseline.yml` | `exp/b/20-backend` | `53cf333` | success | B run on the same SHA not usable (40322255130 cancelled) |
| 40322255130 | B | `ci-parallel.yml` | `exp/b/20-backend` | `53cf333` | cancelled | conclusion cancelled |
