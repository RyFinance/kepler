# Development benchmarks

Reproduce with `uv run --frozen kepler benchmark run --out work/benchmarks`. Use a new KEPLER_HOME for fresh downloads. The [manifest](manifest.json) contains observation URLs and digests. Archive revisions and the generation time in Horizons output can change hashes. For exact replay keep exported packages. [Machine results](results.json) include runtime, versions, orbital references, bootstrap samples, injection outcomes and astrometric measurements. The arm64 Mac timings below include cached input verification and analysis, excluding acquisition, final serialization, plotting and export.

## Rotation and shape

Known-target recovery using 109 DAMIT curves, 103 admitted. The entire set has 9,886 samples. The pipeline excluded six short groups, used 83 curves to fit and kept 20 for modulation checks. [Group residuals for the ellipsoid](curves-ellipsoid.csv) and [group residuals for the convex fit](curves-convex.csv) give per-curve errors. Pooled RMS weights individual measurements. The objective weights curves equally. See [methods](../docs/Science.md) for selection and scale alignment.

| Fit | Period (h) | Pole separation | Training RMS | Held RMS | Support RMS | Scaled volume / reference | Seconds |
|---|---:|---:|---:|---:|---:|---:|---:|
| Constant | — | — | — | 0.13699 | — | — | — |
| Ellipsoid | 6.082754 | 4.89° | 0.02789 | 0.03028 | 0.04125 | 0.776 | 20.38 |
| Restricted convex | 6.082754 | 4.00° | 0.02302 | 0.02587 | 0.05714 | 0.624 | 22.52 |

DAMIT 112 reports 6.082753 h and (3°, −67°). The reference shares photometric history with this dataset. Its shape, pole and period were excluded from the objective and initialization. Its values were visible during development. A plain peak and harmonic search originally selected about 6.08177 h with a poor pole. The geometry-aware search was developed after inspecting that failure. These are exploratory results. The convex solution predicts held modulation better yet has larger geometric discrepancies. Photometry alone is insufficient to establish thickness. A short-period synthetic test also exposed an alias before the search width was changed. Local bootstrap spans omit those failures.

## Stellar recovery

| Target | Instrument | Recovered (d) | Archive default (d) | Sampled events | Seconds |
|---|---|---:|---:|---:|---:|
| TrES-2 b | Kepler Q1 | 2.471842 | 2.470630 | 14 | 0.55 |
| HAT-P-7 b | Kepler Q1 | 2.203527 | 2.204740 | 14 | 0.68 |
| WASP-18 b | TESS S2 | 0.941336 | 0.941452 | 28 | 3.27 |

All three selected targets match the default ps period within 1%. HAT-P-7 and WASP-18 trigger an opposite-phase warning. Neither the flag nor the score determines the astrophysical class. Removing the fitted TrES-2 transit windows leaves a control with an above-threshold peak near 9.95 days and fewer than three sampled events. The control can still contain astrophysical and instrumental signals. Both positive box injections are recovered near their input periods with and without a second median filter. Five positive impulses on the masked real series yield five matched peaks and one additional trigger. On the original data the anomaly detector groups 15 events. This small exercise cannot estimate survey completeness, specificity or catalogue purity.

The [controlled window comparison](windows.json) found no period recovery improvement by disabling median filtering. All targets were already known to development. No change was promoted.

## Motion

One targeted ZTF sequence, 2019-01-28, contains a link across frames 1, 3, 4 and 5. Frame 2 saturates. A strict five-frame requirement originally missed this source. The revised fit gives −18.20″/h east and +5.37″/h north, linear RMS 0.043″ and maximum distance to Horizons 0.130″. The test took 0.38 seconds with cached data. This is a targeted positive example with a deliberately chosen field. No blind survey precision or orbital prediction accuracy follows.

## Open validation work

The [Helsinki Asteroid Challenge](https://fips.fi/data-challenges/helsinki-asteroid-challenge-2026/) measures physical laboratory targets. Its binary volume evaluation, calibration and experimental geometry need a distinct adapter. No challenge score is claimed. Independent asteroids, dedicated sparse photometry, classified variable stars, eclipsing binary and false-positive controls, multi-observatory sequences, moving-source injections on real frames and resource stress tests remain necessary.
