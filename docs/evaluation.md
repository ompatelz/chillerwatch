# Evaluation

36 buildings. Trained on 2016-01 to 2017-06, calibrated on 2017-07 to 09, tested on 2017-10 to 12.
Two baselines need no model: **median of past loads** (the median of the loads 24 h, 168 h and 336 h earlier
and the 4-week median, all of which the model is also given) and **seasonal naive** ("same hour last week").
Each gets its own band and its own alert rule, chosen on the calibration quarter the same way.
The model clearly improves forecast error and only modestly improves detection. Errors are a percentage of each building's mean
training-period use; values are the median over buildings.

| Forecast, test quarter | MAE | CV(RMSE) |
|---|---|---|
| ChillerWatch | **8.0%** | **12.4%** |
| Median of past loads | 10.6% | 15.9% |
| Seasonal naive | 11.9% | 18.3% |

The model has lower MAE than the median in 33 of 36 buildings and than seasonal naive in 35. The nominal 90%
band covered **86.5%** of test hours on average, but it can run narrow: under 80% in 7 of the 36 buildings, 52% in
the worst.

### Anomaly detection (on synthetic anomalies)

The dataset has no fault labels. To measure detection, **synthetic** excess-use events (+20, +40 or +70%
for 4 to 24 hours, one per building per 10 days, 324 in total) were added to the real test data. The
threshold and the number of hours were chosen on 2017-07 to 09 only, separately for each forecast.

| Test quarter | Recall | Precision* | Unmatched alerts per building-week |
|---|---|---|---|
| ChillerWatch | **64%** | **63%** | 0.29 |
| Median of past loads | 57% | 64% | 0.24 |
| Seasonal naive | 52% | 52% | 0.36 |
| ChillerWatch, previous rule (one band per building, 3 hours) | 68% | 53% | 0.47 |

| Recall by size | +20% | +40% | +70% |
|---|---|---|---|
| ChillerWatch | 39% | 70% | 83% |
| Median of past loads | 31% | 59% | 81% |
| Seasonal naive | 26% | 51% | 78% |
| Previous rule | 45% | 71% | 85% |

The current rule is a trade: fewer false alarms, and some small (+20%) events that the previous rule caught
are now missed. Averaged over ten sets of injected events (seeds 0 to 9) instead of one, the previous rule gives
67% recall and 52% precision, the current one 65% and 62%, and the median of past loads 56% and 63%. So the
model's gain over the median is in faults caught, mostly small ones, not in precision.

Replaying the test quarter without injected events and without anyone touching the orders, a building had
an open order 73% of the time under the previous version and 11% now. Most of that drop comes from clearing
old orders, not from better detection: clearing alone takes the previous rule to 18%, while the current rule
without clearing is at 51%.

The hour-of-day band was chosen on the calibration quarter, which also fits the bands, and the rule is the best
F1 there of 28 threshold and hour combinations, so validation scores (F1 0.67) are optimistic next to test
(0.63). The test quarter took no part in the choice, but results for the previous rule on it had already been
seen.

The previous-rule rows, the ten-seed averages, the open-order shares and the validation F1 are recomputed by
[scripts/reproduce_readme.py](../scripts/reproduce_readme.py) (needs `fetch`; about 90 s on a laptop).

\*An alert counts as correct only if it overlaps an injected event. Some "unmatched" alerts are probably
real unusual use in the raw data, but that cannot be verified, so they count against precision.

Full numbers: [metrics.json](../src/chillerwatch/artifacts/metrics.json).

### Buildings the model never saw

The same model on 50 other buildings from the dataset, with scale and band learned per building from the quarter before
the test quarter, as the file check does. Some are on the same sites as training buildings.

| Test quarter, 50 untrained buildings | ChillerWatch | Median of past loads | Seasonal naive |
|---|---|---|---|
| Forecast MAE (% of mean use, median) | **9.4%** | 11.7% | 13.9% |
| Recall on synthetic anomalies | **60%** | 51% | 49% |
| Precision on synthetic anomalies | 54% | **55%** | 48% |

So nearly half of alerts match no injected event. Without outdoor temperature: recall 58%, precision 56%. The page
checks 30 days with the same quarter of history; a shorter history (8 weeks is the minimum) was not measured.
Full numbers: [unseen.json](../src/chillerwatch/artifacts/unseen.json), written by
[scripts/evaluate_unseen.py](../scripts/evaluate_unseen.py).

## Limitations

- More than a third of alerts did not match an injected event. This is a triage aid, not a fault diagnosis.
- Injected events are simple multipliers; real faults can be subtler or shaped differently.
- A fault lasting more than a day enters the lag features and slowly looks normal. Low use is never flagged.
- Holidays are not modelled. The forecast uses the observed outdoor temperature; a true day-ahead forecast
  would have to use a weather forecast and would likely do worse.
- New buildings need about four weeks of history plus calibration. The file check does this from your CSV; the intake
  API only accepts the buildings loaded at startup.
- One process with SQLite. The default database is in memory, so a restart starts the replay again.
- Work order buttons have no authentication; `API_KEY` protects only the intake endpoint. With the default
  in-memory database (the public demo) **acknowledge and close change only the clicking browser's view**,
  for the 200 most recently active browsers, and are forgotten when the replay restarts. A visitor can
  push others out of that list but cannot change what they see otherwise. With `DB_PATH` set to a file the
  buttons change the shared database for everyone: put real authentication in front before doing that. (They
  require an `X-Session` header, which stops another website from pressing them through your browser, nothing more.)
- There is no request rate limit.
- The meter data is the dataset's `cleaned` file, with outliers already removed by its authors, and only
  buildings with more than 97% of hours present were sampled. A raw meter feed would be noisier.


Screen of the alert-rule panel on the live demo:

![Alert rule sliders with faults caught and missed, false alarms and cost](try-rule.png)
