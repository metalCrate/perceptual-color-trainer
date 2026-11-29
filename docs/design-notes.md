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
