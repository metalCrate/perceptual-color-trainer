# M1 notes: interpretations and defaults

## Interpretations of registered rules (staircase)

* Reversal = change of direction between two consecutive level moves. Its
  recorded level is the level presented on the trial that triggered the
  turning move.
* The step in force when reversal 2, 4 or 6 happens is already the reduced
  step for that turning move.
* Bound hit = a level move that ends on a bound after clamping. Three
  consecutive moves ending on the same bound censor the run; a move ending
  elsewhere resets the count. Censored runs report no numeric threshold.
* Run ends at: censoring; or >= 8 reversals and >= 24 valid trials; or 40
  valid trials. Estimate = median of the last 6 reversal levels; fewer than 6
  reversals gives no number.
* Only valid, non-anchor responses update the controller. The controller is
  rebuilt from the trial log on every request, so duplicates, crashes and
  invalid trials cannot alter it.

## Trial validity

A trial is invalid (logged, not scored, not repeated, no staircase update) if:
no response within 5,000 ms; window focus or visibility lost during the trial;
any phase duration off nominal by more than 20 ms (about one frame at 60 Hz);
the browser's read-back of any drawn patch does not match the server's SHA-256
of the expected pixels, or alpha is not 255.

## Stimulus

* Achieved colour of each patch = Lab of the linear-light mean of all 65,536
  pixels; achieved dE00 is computed between the two patch means and stored
  with the requested value and the gap. Generation refuses any stimulus whose
  gap exceeds 0.05 dE00. Computed gaps on a 0.05 dE00 grid from 0.5 to 12 are
  at most 0.0042 dE00 across all 16 regions and P1 (solver tolerance 0.002).
  This is a software re-check only, not a replacement for the lost formal
  sweep evidence.
* Change from ColorTrainingV2: the two-code split per channel is now computed
  in linear light, matching the charter's definition of achieved colour.
* The browser capture shows what the canvas holds, not what the display emits.
  The dither texture limitation stands and is recorded in the protocol file.

## Engineering defaults needing confirmation

* Background and blank screens: neutral L* = 50 (sRGB 119,119,119).
* Inter-trial interval 500 ms; feedback display 500 ms.
* Feedback is colour-coded, not written: a 12 px frame at the screen edge, lit
  for at most 400 ms after the response (the rest of the feedback period and the
  inter-trial interval are neutral grey). Green solid = correct or close, amber =
  roughly right, red dashed = wrong or far, dark dotted = timeout. Grades also
  differ in lightness against the L* = 50 background, so they do not rely on hue.
  Bands: matching < 3 / > 6 dE00 (`FEEDBACK_DE00` in tasks/matching.py); colour
  memory uses the training rule's 20 / 40 deg. Feedback only appears in training
  and practice, never in measurement blocks, so the coloured frame cannot touch
  baseline or checkpoint data. Matching also fills the left half of the match
  with the target; colour memory fills the cued square with its colour and marks
  the true hue on the wheel (dark notch plus a dot in that colour outside the
  ring), the click (small white-rimmed dot in the picked colour inside the ring)
  and the miss between them (arc in the grade's frame colour); quick search
  outlines the odd one.
* Practice region P1 = L* 30, C* 12, h 270 deg, hue axis, +1. Chosen far from
  all registered regions; still, keep practice short to limit exposure.
* Anchors: 1 per 10 trials at 10 dE00, position within each group of 10 drawn
  from the session seed.

## M2: registered sessions

* **Assignment (amendment A1).** `python -m ctrainer assign` draws a 256-bit
  seed and derives the assignment with `assignment-v1` (see the module
  docstring). Seed, assignment and plan are stored once; triggers refuse
  changes and deletion. `verify` re-derives it from the seed.
* **Blinding.** The participant page and API never name regions, axes,
  levels or roles. `status` and `export` hide region identities for
  registered trials, because the number of baseline staircases per region
  would reveal which regions are in the assignment. `unblind --confirm`
  prints roles and is logged. Training sessions necessarily show the trained
  colours; this is inherent to self-training and should be noted in reports.
* **Plan.** Baseline: all 16 regions once in seeded order, then the 8
  assignment regions again in a second seeded order (24 staircases). Each
  checkpoint: the 8 assignment regions once, seeded order. Up to 5
  staircases run interleaved, never the same one twice in a row.
* **Parts.** A part ends after 15 minutes of active time; the participant
  can also pause with Esc. Continuing needs a break of at least 60 s.
  Sessions left open are closed at the next day's first request; their
  unfinished staircases restart from scratch next time and their trials stay
  in the database marked as belonging to a stopped block.
* **Phases.** Baseline until all 24 are done; then training; from day 14 the
  Day 14 checkpoint until done; from day 28 the Day 28 checkpoint, after which
  the experiment is complete. A Day 14 checkpoint never started by day 28 is
  logged as missed, not made up. Days without a registered session between
  the start date and today are logged in `missed_days`.
* **Training.** 150 trials (anchors and invalid trials included) on the 4
  matched-training regions. Each region's staircase follows the registered
  3-down/1-up rule and step schedule continuously across sessions, with no
  termination or censoring.
* **Background.** Each trial stores the smallest dE00 between either patch
  and the L*=50 surround. L2's darker deviant reaches the surround grey near
  4 dE00; a 4 px black frame around the patch (amendment A4) keeps its
  edge distinct.

## Measurement method (amendment A5)

Baseline, checkpoint and practice runs use Psi (`ctrainer/psi.py`) for 40
valid non-anchor trials. The controller is rebuilt from the stored
(level shown, correct) pairs, so it is reproducible from the trial log. The
block result stores the estimated 79.4%-correct level and its 95% interval.
Training keeps the registered 3-down/1-up staircase.

## Interruptions

* Same day: if a running part has had no trial activity for 60 s (crash,
  closed tab, sleep), the next request closes the part as `interrupted` at
  the time of the last activity. A trial handed out but never answered is
  voided (`interrupted:inactive`, `interrupted:reloaded`,
  `interrupted:paused`) and never re-shown. Continue requires the normal
  break; every run then carries on where it stopped.
* Next day: an open session is closed (`day_over`). Unfinished measurement
  runs restart from scratch next time (their trials remain in the database);
  training starts a fresh day's session.
* The page reports `page_hidden`, `page_visible`, `page_closing`,
  `window_blur` and `window_focus` to the event log (best effort).
* Voided trials do not count toward the 150 training trials.

## M3: secondary tasks (amendment A6)

All three tasks run every day after discrimination, on one shared engine
(`ctrainer/tasks/`, tables `task_blocks` and `task_trials` with the same
commit-once and no-delete rules as 2IFC trials).

| Task | What it measures | Measurement block (baseline, Day 14, Day 28) | Training block (other days) |
| --- | --- | --- | --- |
| Matching by adjustment | Colour reproduction error (dE00), split into L*, C*, hue; isolated vs coloured surround | 16 trials, half on a coloured surround | 12 trials, error shown after each |
| Delayed estimation of hue | Colour working-memory precision (Zhang & Luck 2008) | 24 trials, set sizes 1 and 3, 1 s delay | 30 trials; set size 1-4 and delay 0.5-4 s adapt every 6 trials |
| Speeded odd-one-out | Shortest display time to find a 5 dE00 odd patch among four (70.7% point) | 40 to 80 trials, until an estimate (A8) | 60 trials, duration carries over across days |

Rules shared by all tasks:

- No task colour lies within 10 dE00 of a holdout region, so the tasks cannot
  train the holdouts. Exports blank task colours by default because the gaps
  in the colours shown would outline the holdouts.
- Measurement blocks are fixed (no adaptation within days for matching and
  delayed; speeded restarts at 500 ms), so Day 14 and Day 28 compare like with like.
- Training adapts from the whole log of valid training trials of that task,
  rebuilt on every request, so closing the tab loses nothing.
- Validity: timeout, focus lost, read-back of every drawn patch, and frame
  timing within 20 ms for the timed phases (memory display, delay, flash).
- A phase (baseline or checkpoint) is complete only when all discrimination
  runs and all three task measurements are finished. Unfinished task
  measurements carry over to the next day, like discrimination runs.
- Interruptions void the pending task trial and do not count towards a
  block; the trial is replaced.

Simulated active time with rough trial lengths (2IFC 4 s, matching 20 s,
memory 5 s, search 2 s): training about 19 min, baseline about 80 min in 6
parts. Real timings will tell; parameters are in `protocol.json` under
`tasks` and are proposed defaults pending the research lead's review.

## Several devices (cloud-folder sync)

Chosen by the research lead: a folder the participant already syncs with a
cloud service, no new account or server. Rules are in `ctrainer/sync.py`:

- Each device keeps its own database and writes a consistent snapshot of it
  (`ctrainer-<name>-<id>.ctsync`) into the folder after each part, at the end
  of a session and every 2 minutes during one. No two devices write the same file.
- Other devices' files are copied, integrity-checked and merged when the page
  loads and before every registered session. A session, its blocks, parts and
  trials are trusted only from the owning device's own file, so a stale copy
  passed on by a third device cannot overwrite newer data. Trials are only
  added (or a locally pending one completed); nothing is deleted or edited.
- The assignment is copied to a device that has none; two devices with
  different assignments refuse to merge (logged as `sync_refused`).
- One registered session per local day across devices: a device that sees a
  session running elsewhere today offers none. If two run anyway (no sync in
  between), both are kept and a `duplicate_day` event marks the day for the
  analysis to decide (proposed rule: use the session that started first).
- A day logged as missed on one device is withdrawn, with an event, once a
  session from another device on that day arrives.
- Screens differ, so each session records its device and `today` warns when a
  checkpoint would run on a device other than the one that ran most of the
  baseline. Analysis can stratify training by device.

## Study day (amendment A7)

A study day runs from 04:00 to 04:00 local time (`session.day_rollover_hour`).
A Day-1 baseline started in the evening was closed at midnight after two
parts; with the 04:00 rollover such a session can finish, and the next
session still cannot start before the following morning. Sessions recorded
before the update keep their dates.

## Speeded measurement to an estimate (proposed A8)

The Day-1 baseline odd-one-out run ended after 40 trials with 5 reversals,
one short of the 6 the estimate needed, so it stored no threshold. Starting
at 500 ms with 15% steps spent most of the run descending.

* Until the first reversal the duration moves in larger steps (x0.7 down,
  x1.4286 up), then x0.85 / x1.1765 as before. Each new trial stores its
  unrounded track value (`track_ms`), and the replay resynchronises on it,
  so trials from before the change replay with the steps they were run with.
* Estimate: geometric mean of the last 6 reversal durations after discarding
  the first 2 (needs 8 reversals). Training summaries use the same rule.
* A measurement block ends when it has an estimate and at least 40 valid
  trials, or at 80 valid trials (then it is complete without an estimate).
* A measurement block that finished without an estimate before 80 trials
  (the Day-1 run) does not complete the phase. The next session adds a block
  that continues it: its history includes the earlier block's trials, and it
  has the remaining trials up to 80.
* If today's registered session is already done and the only thing missing
  for the phase is such a continuation, the page offers one extra session
  today ("Finish the measurement"), logged as `measurement_topup`. It holds
  only the unfinished task measurement.
* Mouse input: clicking one of the four numbered boxes answers, as does
  pressing 1 to 4.

## Results page

Chosen by the research lead: show training progress during the study, keep
measurements hidden until unblinding (`ctrainer/results.py`, `/results`).

* **Training progress** (always available) uses only training sessions:
  training staircase levels per trial and per day, training accuracy, and the
  training blocks of matching, colour memory and quick search. Staircases are
  labelled A-D in order of first use; no region id, axis, colour or role is
  sent. The participant sees the trained colours anyway, so this reveals
  nothing new about which regions are held out.
* **Trend fits** are least-squares fits of log(value) = a + b·day, reported as
  percent change per week with R²; descriptive only, not a registered analysis.
* **Measurements** (baseline, Day 14, Day 28 Psi thresholds with 95%
  intervals, each run's posterior-predictive psychometric function and its
  data, trained-vs-holdout change per matched pair, transfer ratio =
  holdout change / trained change, task measurements) answer 423 until an
  `unblinded` event exists, i.e. after `unblind --confirm` on any device.
  Checkpoints measure only the 8 assignment regions, so there is no
  unassigned comparison group after baseline.
* Charts use Plotly, served from the installed `plotly` Python package so the
  page works offline. Each chart has a PNG download; the page can save all.
* `scripts/simulate_study.py` runs a whole 28-day study with a simulated
  observer into a fresh database for checking the page.
