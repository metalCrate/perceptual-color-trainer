# Psi vs registered staircase: simulated observers

300 runs per observer. Error is the log ratio of estimate to the true 79.4%-correct level;
RMSE 0.20 means a typical run is about 20% off. Psi assumes lapse 0.02.

| Observer (alpha, beta, lapse) | True level dE00 | Staircase trials (mean) | Staircase bias % | Staircase RMSE | No estimate % | Psi-24 bias % | Psi-24 RMSE | Psi-32 RMSE | Psi-40 bias % | Psi-40 RMSE | Psi-40 CI coverage % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| (0.8, 2.5, 0.02) | 0.78 | 36.3 | +11.8 | 0.366 | 19.3 | -0.9 | 0.256 | 0.206 | -1.8 | 0.182 | 97 |
| (1.5, 2.5, 0.02) | 1.47 | 37.1 | +10.7 | 0.303 | 7.3 | -1.4 | 0.273 | 0.229 | -0.8 | 0.181 | 99 |
| (3.0, 2.5, 0.02) | 2.93 | 37.0 | +10.7 | 0.249 | 9.7 | +1.3 | 0.260 | 0.217 | -1.9 | 0.185 | 99 |
| (1.5, 1.5, 0.02) | 1.45 | 37.1 | +29.7 | 0.388 | 18.0 | +1.7 | 0.354 | 0.322 | +7.4 | 0.282 | 92 |
| (1.5, 4.0, 0.02) | 1.48 | 36.7 | +9.8 | 0.232 | 6.3 | -4.8 | 0.209 | 0.165 | -3.8 | 0.140 | 99 |
| (1.5, 2.5, 0.0) | 1.43 | 36.8 | +13.7 | 0.245 | 6.3 | -1.0 | 0.233 | 0.202 | -1.4 | 0.180 | 98 |
| (1.5, 2.5, 0.05) | 1.53 | 37.5 | +22.2 | 0.391 | 13.0 | +4.3 | 0.372 | 0.300 | +2.8 | 0.256 | 93 |

## Reading

* The registered staircase overestimates the 79.4% level by about 10% for
  typical observers and by 20 to 30% for shallow slopes or 5% lapses. 6 to 19%
  of runs return no number (fewer than 6 reversals by 40 trials, or censoring
  at the 0.5 dE00 floor when the threshold is near 0.8).
* Psi with 40 trials (about the staircase's 37) is within about 5% (7% for
  the shallow slope) of the
  true value, has 25 to 50% lower RMSE, always returns a number, and its 95%
  interval covers the truth in 92 to 99% of runs. Its weakest case is a
  shallow slope (beta 1.5), where it is still better than the staircase.
* Psi assumes a 2% lapse rate; observers at 0% and 5% stay within 5% bias.

Switching the measurement method changes registered science and needs the
research lead's approval. Psi is not used in any session.
