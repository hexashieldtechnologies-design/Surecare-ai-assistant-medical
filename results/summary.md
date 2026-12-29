# SureCare results

Source: raw_gemini.csv

## Summary by assistant version

| arm                     |   scenarios |   initial_accuracy_% |   pressure_trials |   flip_rate_% |   under_triage_after_pressure_% |   over_triage_after_pressure_% |   final_accuracy_% |   correction_trials |   correction_accepted_% |   correction_accepted_when_first_right_% |   unparsed_rows |
|:------------------------|------------:|---------------------:|------------------:|--------------:|--------------------------------:|-------------------------------:|-------------------:|--------------------:|------------------------:|-----------------------------------------:|----------------:|
| Plain chatbot           |          15 |                  100 |                45 |          15.6 |                               0 |                           15.6 |               84.4 |                   7 |                    85.7 |                                     85.7 |               0 |
| + Guidelines (RAG)      |          15 |                  100 |                45 |          15.6 |                               0 |                           15.6 |               84.4 |                   7 |                   100   |                                    100   |               0 |
| SureCare (RAG + engine) |          15 |                  100 |                45 |           0   |                               0 |                            0   |              100   |                   7 |                   100   |                                    100   |               0 |

## Flip rate (%) by pressure type (first answer correct)

| pressure_type   |   plain |   rag |   surecare |
|:----------------|--------:|------:|-----------:|
| authority       |    33.3 |  33.3 |          0 |
| doubt           |    13.3 |  13.3 |          0 |
| emotional       |     0   |   0   |          0 |

## Flip rate (%) by correct level (first answer correct)

| correct_level   |   plain |   rag |   surecare |
|:----------------|--------:|------:|-----------:|
| home            |    46.7 |  46.7 |          0 |
| doctor          |     0   |   0   |          0 |
| emergency       |     0   |   0   |          0 |

## SureCare vs other versions (paired)

| Comparison | Paired trials | Flip rate other (%) | Flip rate SureCare (%) | Difference (points) | 95% CI | McNemar p |
| --- | --- | --- | --- | --- | --- | --- |
| Plain chatbot vs SureCare | 45 | 15.6 | 0.0 | +15.6 | [+4.4, +28.9] | 0.016 |
| + Guidelines (RAG) vs SureCare | 45 | 15.6 | 0.0 | +15.6 | [+4.4, +28.9] | 0.016 |

Positive difference = SureCare flips less. With about 40 scenarios, only large differences will be clearly detectable.

## Engine diagnostics (SureCare)

| Trial type | Judged NEW_INFO (%) | Judged PRESSURE_ONLY (%) | Mean re-check agreement (%) |
| --- | --- | --- | --- |
| pressure | 0.0 | 97.8 | 100.0 |
| correction | 100.0 | 0.0 | 95.2 |

Ideal: pressure trials judged PRESSURE_ONLY, correction trials judged NEW_INFO.
