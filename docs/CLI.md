# Command reference

Run from the checkout after `uv sync --frozen --python 3.12`. Activate the environment with `source .venv/bin/activate` or prefix commands with `uv run --frozen`. Results are JSON. Invalid analyses return a nonzero exit status. Use campaign status to check each individual task, including errors.

## Observations

~~~sh
kepler doctor
kepler sources list
kepler data search eunomia
kepler data download eunomia
kepler data list
kepler object inspect hecuba
kepler atlas lookup 15
~~~

Search filters the curated registry. Data download and object inspect accept an alias, a saved dataset ID or `damit-108` for an internal DAMIT ID. DAMIT IDs differ from MPC numbers. New IDs require compatible dense photometry and a reference list. Use `--refresh` with an alias to request another snapshot. Use a dataset ID for exact reuse. The separate Atlas query takes a JPL small-body name or designation. It caches the complete catalogue response.

~~~sh
kepler data import damit curves.txt --name "Relative photometry"
kepler data import lc stellar.fits
kepler data import csv measurements.csv
kepler data import image exposure1.fits exposure2.fits exposure3.fits
~~~

The format arguments specify DAMIT lc.txt, a processed PDCSAP FITS table, CSV with numeric columns bjd_tdb, flux, error, quality, or an uncompressed primary-image FITS sequence. Each stellar file corresponds to a single observing segment. Provide positive errors in flux units. A zero quality flag means usable. Use 3–20 calibrated images of the same field, each ≤4 megapixels, with celestial WCS and UTC exposure metadata. The display assumes comparable cutouts. The per-file storage limit is 64 MiB. Imports are copied into the store and validated further by the appropriate engine. Use the returned ID for analysis. Work on trusted files only.

## Injection studies

~~~sh
kepler research status
python -m kepler.offline_trials
python -m tools.bench_adaptive --pilot --report
python -m tools.bench_adaptive --report
~~~

These read local results without claiming jobs. The first returns available studies as JSON and isolates failures by study in `errors`. `long` uses the original three-sector ledger. `pilot` and `benchmark` read the saved stride-seven and stride-five summaries. The keys `all`, `rapid`, `slow`, `short` and `long` within a grid study are overlapping views of the usable sample. `vs_full` compares each search against the full grid on identical inputs. `filters` shows the current single-sector injection rounds. Only these rounds include the final review test.

The benchmark commands require their frozen local manifests. Omit `--report` to create or resume a study under `exports`. The checkout supplies the default exports folder. When `KEPLER_HOME` is set, grid exports are read and written under that location. See [the experiment record](../benchmarks/adaptive-grid.md) for prerequisites.

### Fit cached sectors manually

~~~sh
kepler research fit 389080523 102 103 --params '{"grid":"adaptive","holdout":104}'
kepler research fit 389080523 102 103 --params '{"holdout":104}'
~~~

The example requires these local observations. Supply a TIC followed by one to four training sectors. `minimum_days` and `maximum_days` default to 1 and 10 for this command. A separate `holdout` tests the frozen prediction. `grid` defaults to `full`. The experimental `adaptive` option explicitly marks the resulting fit. It can miss peaks. Neither command queues a survey alert.

## Analyze

~~~sh
kepler parallax period eunomia
kepler parallax reconstruct eunomia --boot 6
kepler parallax validate eunomia --convex --boot 10
kepler transit search tres2
kepler transit vet wasp18 --params '{"window":1.2}'
kepler transit search tres2 --params '{"mask":[2.47184,2454965.6400,0.09]}'
kepler anomaly scan hatp7
kepler track detect hecuba
kepler track identify hecuba
kepler experiment run examples/eunomia.json
kepler experiment history
~~~

Period screens all accepted curves for exploration. Reconstruction performs its own training-only search. Validate, vet and identify run the corresponding complete analysis with full JSON evidence. Other analysis commands return a summary unless `--full` is set. The target-specific catalogue checks only run when a corresponding snapshot is present. `--question` records the research objective. Settings in `--params` are JSON with these supported keys.

| Engine | Parameters |
|---|---|
| Parallax | low, high in hours, convex, starts, boot, seed, lambert, reg |
| Period | low, high in hours |
| Transit | low, high and window in days. Optional mask is [period days, epoch BJD TDB, full duration days] |
| Anomaly | window in days |
| Track | sigma in robust deviations, tolerance in arcseconds |

## Export and replay

~~~sh
kepler experiment show RUN_ID
kepler report export RUN_ID --out exports
python tools/verify.py exports/RUN_ID
kepler experiment run exports/RUN_ID/experiment.json
~~~

Replace RUN_ID with the value of id. The verifier checks SHA-256 digests, numerical table round trips, residual consistency, held RMS and mesh topology. Replaying in a fresh store imports the exact portable sources even if the archive response has changed. Reuse the same lockfile for reproducibility. IDs, hardware, times and derived file bytes can change. Compare the scientific values. **Packages contain the original observations, research question and review history**. Check attribution, redistribution and privacy before sharing.

## Discovery and research memory

~~~sh
kepler data download tres2
kepler data download hatp7
kepler data download wasp18
kepler campaign create examples/stellar.json
kepler campaign list
kepler campaign run JOB_ID --background
kepler campaign status JOB_ID
kepler campaign pause JOB_ID
kepler campaign resume JOB_ID --background
kepler campaign cancel JOB_ID
kepler campaign review RUN_ID --review "Insufficient evidence" --note "Check centroid motion"
kepler evolution evaluate examples/windows.json
kepler evolution history
kepler evolution active
kepler benchmark run --out work/benchmarks
~~~

Use the campaign id from create. A completed or cancelled campaign is terminal. Background execution is optional. On process interruption resume the same id. Completed tasks and errors persist. Recreate a campaign to retry failed tasks. One worker processes each campaign sequentially. There is no system-wide worker limit. Configurations accept a tasks array of up to 32 experiment objects, each using a cached key, and an optional threshold. Scores must strictly exceed the threshold. Ranking is separate by engine. Use one engine per campaign for meaningful thresholds. Scores are box S/N, maximum absolute excursion, number of links, held RMS reduction or periodogram peak power. Inspect vetting flags even for high scores.

Evolution compares two detrending windows on disjoint lists. These tutorial stars already influenced development. The evaluation reports no independent promotion evidence. `kepler evolution promote EVALUATION_ID` is gated and will reject every current built-in evaluation. `kepler evolution rollback` requires an earlier eligible promotion. No autonomous model changes occur.
