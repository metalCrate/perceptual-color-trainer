# Perceptual colour trainer (N=1)

A local tool for a single-participant colour perceptual-learning experiment:
sequential-reference 2IFC discrimination in CIELAB, 3-down/1-up staircases,
shared-Bayer spatially dithered patches, SQLite storage.

**Status: M1 (practice only).** One practice staircase runs end to end on a
colour that is not part of the experiment. Registered sessions (baseline,
training, checkpoints), the assignment and the day schedule arrive in M2.

## Run (Windows PowerShell)

    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .venv\Scripts\python.exe -m ctrainer serve --db practice.db

Open http://127.0.0.1:8010/ in Chrome or Edge at 100% zoom. Press `1` or `2`
to answer, `Esc` to stop. Afterwards:

    .venv\Scripts\python.exe -m ctrainer status --db practice.db
    .venv\Scripts\python.exe -m ctrainer export --db practice.db --out trials.csv

Tests: `.venv\Scripts\python.exe -m pytest -q`

## Layout

| Path | Role |
| --- | --- |
| `protocol/protocol_v1.json` | Registered parameters; its SHA-256 is stored on every session |
| `ctrainer/color.py` | CIELAB/D65/sRGB/CIEDE2000 (ported from ColorTrainingV2) |
| `ctrainer/deviant.py` | Finds the deviant at a requested dE00 along one axis (ported) |
| `ctrainer/dither.py` | 16x16 shared Bayer tile, linear-light split, achieved colour from pixels |
| `ctrainer/staircase.py` | 3-down/1-up controller, rebuilt by replaying the trial log |
| `ctrainer/engine.py` | Sessions, trial generation, validation, atomic commit |
| `ctrainer/store.py` | SQLite schema with append-only and commit-once triggers |
| `ctrainer/api.py`, `ctrainer/static/` | Participant page and its JSON API |
| `ctrainer/__main__.py` | `serve`, `status`, `export` |

See `docs/m1-notes.md` for interpretations of registered rules and the
engineering defaults that still need research-lead confirmation.
