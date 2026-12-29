# Adaptive period search · 25 December 2026

Kepler can now run a faster exploratory fit with `grid="adaptive"`. Keep the full grid for survey work and recheck interesting fits. The denser adaptive search reproduced the same 42 recoveries as the full grid on 120 stars, using 42.55 instead of 183.88 fit CPU seconds. Seven selected periods differed by at least 0.5% across the 360 input curves.

## What changed

For each sign of the light curve, score every fifth point on the original log-period grid, including both endpoints. Find the 24 strongest samples and evaluate the skipped points on either side of each. Overlapping neighborhoods share evaluations. Pick the highest score in original grid order, then run the usual 61-point Astropy refinement between the original grid neighbors. The legacy stride-four method refines around a single winner on its own grid.

An earlier stride-seven pilot missed a 500 ppm injection lasting about 45 minutes. That result motivated the denser grid. The two studies used separate stars. These are development results. Comparing recovery percentages across cohorts would confound grid spacing with differences among stars.

| Study | Method | Recovered | Short dips | Wrong repeats | Original | Inverted | Fit CPU, s | Speed vs full |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Pilot | Full grid | 52/144 | 28/72 | 23 | 31 | 29 | 218.39 | 1.00× |
| Pilot | Legacy stride 4 | 50/144 | 26/72 | 23 | 32 | 29 | 57.91 | 3.77× |
| Pilot | Adaptive stride 7 | 51/144 | 27/72 | 23 | 31 | 29 | 40.12 | 5.44× |
| Pilot | Stride 7 with timing fit | 51/144 | 27/72 | 23 | 32 | 28 | 45.78 | 4.77× |
| Second study | Full grid | 42/120 | 22/60 | 17 | 21 | 20 | 183.88 | 1.00× |
| Second study | Legacy stride 4 | 41/120 | 22/60 | 17 | 20 | 18 | 48.37 | 3.80× |
| Second study | Adaptive stride 5 | 42/120 | 22/60 | 17 | 21 | 20 | 42.55 | 4.32× |
| Second study | Stride 5 with timing fit | 42/120 | 22/60 | 18 | 23 | 18 | 46.90 | 3.92× |

The stride-five method matched the full grid's repeat versus no-repeat decisions on all 360 inputs. One injected curve and one original curve switched between insufficient coverage and a weak signal. Period disagreements occurred on three injected, three original and one inverted curve. The additional source-only timing fit gained no recoveries and added one incorrect repeat in the second study. It remains a separate experimental comparison.

## Evidence and limits

- Each subject was selected from a closed filter study with three consecutive cached sectors. The manifests exclude the previous joint studies and the entire 3,344-star long-period plan. The pilot and second study have zero TIC overlap. All 792 compressed inputs passed the ordinary reconstruction, identity and source-hash checks. Both groups finished without errors or pending inputs.
- Each study used equal numbers of rapid and slow variables. The injected period was 3–9.7 days and the search covered 1–10 days. Short events were 0.025–0.045 days and longer events 0.045–0.095 days. Depth choices were 1,500, 3,000 and 6,000 ppm for rapid variables, and 250, 500 and 1,000 ppm for slow variables. Rotation and depth effects are confounded.
- Only the first two sectors entered the search and optional timing refinement. The third tested each frozen fit. Recovery required period error below 0.5%, drift below half an injected duration at both verification edges, and a repeat. Wrong repeats failed period or timing. Original and inverted counts are repeats on controls. Real variability may generate them. These tests do not establish a false-positive rate or count planets passing final review.
- CPU time covers both fitted signs across all three inputs. The optional timing row includes the adaptive fit cost. Shared preparation, file access, recurrence checks and scheduling are excluded. Execution order rotates through six permutations. Ratios divide total full-grid CPU seconds by the alternative's total. Shared-machine timing varies. The [numerical record](adaptive-grid.json) includes software versions, paired disagreements, subgroup results and manifest digests.
- The local implementation uses the existing optional native periodogram on Apple Silicon. The reference path uses Astropy. This cache-selected sample is too small to establish equivalence. Check additional stars, weaker signals, gaps and different period ranges before changing a survey default.

## Research queue

An index on the measured variability period, TIC, sector and transit run covers completed, unrecycled observations without known entries. On an in-memory copy of 71,299 completed records, the median of 11 alternating comparisons fell from 25.96 to 2.19 ms for rapid variables and 25.87 to 3.18 ms for slow variables. Ratios were 11.83× and 8.13×. The two rapid and six slow candidates matched the previous ordering in every run. A separate read on the live database also returned identical candidates. The copy needed 1,261,568 bytes for the index. These measurements cover selection alone.

## Reproduce locally

Run from the checkout with its Python environment. The prior joint manifests, long-period ledger, closed filter rounds and cached sector files are prerequisites for selecting new disjoint samples. Existing summaries can be read without the original observations.

~~~sh
.venv/bin/kepler research status
.venv/bin/python -m tools.bench_adaptive --pilot --report
.venv/bin/python -m tools.bench_adaptive --report
.venv/bin/python -m tools.bench_research_queue
~~~

Omit `--report` to run or resume. Generate the pilot before the second study. The default folders are `exports/joint-adaptive-v1` and `exports/joint-adaptive-v2`. Each holds the frozen plan, one JSON record per completed star and the summary. For a fresh timing run on the same sample, copy only the corresponding plan into an empty folder and specify it with `--out`. The runner checks the protocol, engine and inputs, respects pauses and resource guards, and leaves missing local files pending. It never fetches archived sectors or submits alerts.
