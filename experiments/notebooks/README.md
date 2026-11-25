# Notebooks

There are no notebooks here. The Phase 6 analysis (pairing, bootstrap confidence intervals, headline table,
figures) is done by a re-runnable script so that every number can be regenerated from a clean clone:

```bash
pip install -e tools/cipro
cipro rebuild                                   # database from experiments/results/raw (offline)
python scripts/analyze_experiment.py            # stats, markdown, JSON; SVG figures only if matplotlib is absent
```

PNG figures (required by PLAN.md alongside SVG) need matplotlib. Install it in a local, git-ignored venv here:

```bash
python -m venv experiments/notebooks/.venv
experiments/notebooks/.venv/Scripts/python -m pip install matplotlib==3.11.2   # Windows
experiments/notebooks/.venv/bin/python -m pip install matplotlib==3.11.2       # Linux/macOS
experiments/notebooks/.venv/Scripts/python scripts/analyze_experiment.py
```

Outputs: `experiments/results/phase6-analysis-<UTCstamp>.json` (a new file per run),
`docs/phase-results/phase-6-results.md`, and `docs/dissertation/figures/fig6..fig9-phase6-*.svg/.png`.
The statistics use only the Python standard library with a fixed seed, so they are identical with or without the venv.
