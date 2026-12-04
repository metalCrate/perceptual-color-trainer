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

### Compact training export for an LLM

Run from the repository root with standard-library Python. The command reads
a consistent snapshot of the local database and writes one JSON file.

    python scripts/summarize_training.py --db experiment.db --out exports/training-summary.json --levels

Share that JSON for a mid-study review. Use `--since YYYY-MM-DD` and/or
`--until YYYY-MM-DD` to select inclusive local session dates. Omitting
`--levels` produces the smallest report. With the flag, repeated binary
responses at the same difficulty become one triple (level, correct, total).
This preserves the counts for a psychometric fit conditional on the
requested level or display duration, within each session and track.

Sessions stay separate, including multiple sessions on a single date.
Each carries its study day, protocol, anonymous device number, session
status and trial-quality counts. Training staircases A-D keep their
presented and achieved difficulty, first and last requested levels,
reversals, accuracy counts and response-time distributions. Anchors are
counted separately. Matching stays grouped by context and picker, memory
by set size and delay. Quick search retains display and response times,
accuracy and stored estimates from finished training blocks.

The JSON explains its statistics, including the sample count, mean, sample
standard deviation and quartiles. Counts are exact and descriptive statistics
are rounded. Practice, baseline and checkpoint sessions appear only as counts
of excluded sessions. The summary omits trial-by-trial order, colour identities
and raw captures. Keep the database for sequence, fatigue or transfer analyses.

### Results page

http://127.0.0.1:8010/results shows interactive charts (hover for values,
zoom, camera icon or **Save all charts as PNG** for images):

* **Training progress**, available during the study: the four training
  staircases (labelled A-D; colours and regions are not named), daily
  levels with exponential trend fits (change per week), training accuracy,
  and the training blocks of matching, colour memory and quick search.
* **Measurements**, locked (HTTP 423) until `unblind --confirm` has been run
  after Day 28: baseline, Day 14 and Day 28 Psi thresholds per region with
  95% intervals, each run's fitted psychometric function with its data,
  trained versus held-out pairs (percent change from baseline and the
  transfer ratio), and the task measurements.

To try the page before real data exist, simulate a 28-day study into a
separate database and serve it:

    python scripts/simulate_study.py --db sim.db --skip-days 3
    python -m ctrainer serve --db sim.db --port 8011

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
| `ctrainer/results.py`, `static/results.*` | Results page: training progress (blind) and measurements (after unblinding) |
| `scripts/simulate_study.py` | Simulated 28-day study into a fresh database, for checking the results page |
| `ctrainer/tasks/` | Matching, delayed estimation and speeded search: trial design, scoring, summaries |
| `ctrainer/__main__.py` | `serve`, `assign`, `verify`, `status`, `export`, `unblind` |

See `docs/design-notes.md` for interpretations of registered rules and the
engineering defaults that still need research-lead confirmation.
