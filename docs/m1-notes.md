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
