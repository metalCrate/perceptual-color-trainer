# Perceptual colour trainer (N=1)

A local tool for a single-participant colour perceptual-learning experiment:
sequential-reference 2IFC discrimination in CIELAB, 3-down/1-up staircases,
shared-Bayer spatially dithered patches, SQLite storage.

**Status: M3.** Practice, baseline, training and Day 14/28 checkpoint sessions
for 2IFC discrimination plus three daily tasks on the same engine: colour
matching by adjustment, delayed estimation of hue, and speeded odd-one-out
(see `docs/design-notes.md`).

## Run (Windows PowerShell)

    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .venv\Scripts\python.exe -m ctrainer assign      # once, before the first real session
    .venv\Scripts\python.exe -m ctrainer serve

Open http://127.0.0.1:8010/ in Chrome or Edge at 100% zoom. The page offers
today's session (baseline, training or checkpoint) and practice for each
task. In discrimination press `1` or `2`; each task explains itself when it
starts. **Preferences** on the page switches colour matching between
L\*/C\*/h sliders and a hue ring with a saturation/value triangle, and
makes either control larger; each matching response records which control
was used (`picker` in the score). `Esc` pauses. Long sessions run in parts of up to 15 minutes
with a break of at least a minute; an unfinished baseline continues the next
day. Researcher commands (all default to `experiment.db`):

    python -m ctrainer status            # progress, flags; never names regions or roles
    python -m ctrainer verify            # re-derive the assignment, integrity checks
    python -m ctrainer export --out trials.csv   # also writes trials_tasks.csv; colours blanked unless --include-regions
    python -m ctrainer unblind --confirm # prints roles; logged

### More than one computer

Install the app on each computer, then open **Devices and sync** on the page
and enter a folder that a cloud service already syncs (OneDrive, Dropbox,
Google Drive), e.g. `C:\Users\you\OneDrive\ctrainer`, and a name for the
computer. Run `assign` on the first computer only; the others receive the
assignment through the folder. Each computer writes only its own
`ctrainer-<name>-<id>.ctsync` file there and merges the others' files when
the page loads and before every session, so staircases and the daily schedule
continue across computers. The same panel downloads this computer's data as
one file and imports a file by hand (no shared folder needed). CLI
equivalent: `python -m ctrainer sync --folder <path> --name <name>`.

Run the baseline and both checkpoints on the same computer: different screens
show the same colour differently. The page warns if a checkpoint is about to
run on another computer. Let the cloud service finish uploading before
switching computers; if two computers run a session on the same day anyway,
both are kept and flagged.

Back up `experiment.db` (with its -wal file, or after stopping the server)
regularly: the assignment seed exists only there.

Tests: `.venv\Scripts\python.exe -m pytest -q`

## Layout

| Path | Role |
| --- | --- |
| `protocol/protocol.json` | Registered parameters; its SHA-256 is stored on every session |
| `ctrainer/color.py` | CIELAB/D65/sRGB/CIEDE2000 (ported from ColorTrainingV2) |
| `ctrainer/deviant.py` | Finds the deviant at a requested dE00 along one axis (ported) |
| `ctrainer/dither.py` | 16x16 shared Bayer tile, linear-light split, achieved colour from pixels |
| `ctrainer/staircase.py` | 3-down/1-up controller, rebuilt by replaying the trial log |
| `ctrainer/engine.py` | Sessions, trial generation, validation, atomic commit |
| `ctrainer/store.py` | SQLite schema with append-only and commit-once triggers |
| `ctrainer/api.py`, `ctrainer/static/` | Participant page and its JSON API |
| `ctrainer/assignment.py` | Seeded holdout / matched-training assignment (amendment A1) |
| `ctrainer/psi.py`, `scripts/compare_psi.py` | Psi method (baseline and checkpoint thresholds) and its simulated comparison with the staircase |
| `ctrainer/tasks/` | Matching, delayed estimation and speeded search: trial design, scoring, summaries |
| `ctrainer/__main__.py` | `serve`, `assign`, `verify`, `status`, `export`, `unblind` |

See `docs/design-notes.md` for interpretations of registered rules and the
engineering defaults that still need research-lead confirmation.
