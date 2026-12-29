# KEPLER

![Kepler local astronomy workstation with a stylized orbital diagram](docs/Kepler-Banner.png)

Local astronomical research on macOS · **0.2.0 experimental**

Select an asteroid and fit a rotating surface to its observed brightness. Drag the model, click a measurement to reconstruct the viewing geometry, and compare predictions with observations withheld from fitting. A separate stellar workflow searches for periodic dimming and a FITS workflow links moving sources. The desktop and command line share one local Python library with a C facet integrator.

![Kepler displaying a local fit to Eunomia and a held light curve](docs/Parallax.png)

## Start on Apple Silicon

Install the Apple command line tools and [uv](https://docs.astral.sh/uv/). Use a local checkout on a writable disk. The first sync needs network access.

~~~sh
git clone https://github.com/RyFinance/kepler.git
cd kepler
uv sync --frozen --python 3.12
.venv/bin/kepler doctor
.venv/bin/python tools/install.py
open ~/Applications/Kepler.app
~~~

The unsigned launcher uses this checkout. Keep it and its virtual environment in place. Rerun the installer if you move the folder. For terminal launch use `uv run --frozen kepler desktop`. This build was exercised on arm64 macOS with Python 3.12. It requires no paid service, LLM, account or discrete GPU. Raw observations and run history live under `~/Library/Application Support/Kepler`. Override with `KEPLER_HOME` before launching. Initial data acquisition contacts public archives. Cached runs and campaigns work offline.

## Connect an AI client to Kepler

After syncing the project, run the command for each client you use from the checkout root. These register a local stdio server for your user account. Restart an already open client session if its tools have not refreshed.

```sh
codex mcp add kepler -- "$PWD/.venv/bin/python" -I -m kepler.mcp_server
opencode mcp add --global kepler -- "$PWD/.venv/bin/python" -I -m kepler.mcp_server
claude mcp add --scope user --transport stdio kepler -- "$PWD/.venv/bin/python" -I -m kepler.mcp_server
```

Try asking “Use Kepler to show survey progress, list the review queue and compare each candidate across sectors.” The server exposes nine read-only tools.

- `survey_status` summarizes live progress and field coverage.
- `research_status` compares simulated injections and controls. Choose `benchmark`, `pilot`, `long` or `filters`. Grid studies can be split by dip duration or stellar variability.
- `survey_rows` pages through review flags, unmatched peaks, errors, recent queue rows or waiting targets.
- `target_history` compares survey observations by TIC number.
- `repeat_checks` reads held-out search results when the local research exports exist.
- `check_transit` tests a fixed period in days, epoch in BJD TDB, duration in hours and fractional depth against a cached sector. Pick a sector excluded from the original fit. A timing match triggers checks on up to six cached stars from the same camera, detector and sector by default. Set `field_limit` from 0 to 16.
- `fit_transits` searches one to four cached sectors together over a span up to 150 days. It compares dips with brightenings and can test the fitted timing in a separate `holdout` sector. Its scores assume white noise and do not correct for the number of periods searched. For an exploratory fit set `grid` to `adaptive`. Recheck leads with the default full grid.
- `screen_candidate` checks a survey fit for smooth variations, similar stellar periods, brightenings and large implied sizes. The size estimate assumes an unblended, uniformly bright host with the radius in the FITS header. The 22 Earth radius warning is a review heuristic.
- `inspect_field` returns the cached stack and Gaia matches. Supply both `ra_deg` and `dec_deg` to check a sky position in another sector. A local maximum alone is insufficient to identify a star.

The reports timer checks up to three new flags and up to 36 timing pairs on battery or 60 on power per invocation, with a 150-second cutoff for starting pairs, including light curves cached outside the survey queue. It shows the remaining follow-up list and compares unmatched peaks in up to four other fields for each of the first five flagged observations. Original flags remain in Autonomy. The pixel worker prioritizes other sectors of a flagged field. If the Gaia service is unavailable it keeps a small image and coordinates for retry, subject to the three-attempt limit.

The server opens no listening port and cannot change the survey queue. Results returned to a client can enter that client's model context. A review flag or repeat alone cannot establish a discovery. If you move the checkout, update the absolute Python path in each client.

## One workstation

**Guide** offers six starting points. Choose a worked example to load its target and method. Check **Parameters** before running it. The first launch with an empty experiment history opens Guide. **Settings** (⌘,) lets you choose the starting workspace, control density, Atlas labels, paths, playback speed, campaign refresh interval, transit cutoff and export folder.

| Workspace | How to use it |
|---|---|
| Research · ⌘1 | Open a dataset or past run. Inspector shows fitted values, Parameters sets up the next analysis and Evidence includes limitations and provenance. |
| 3D Atlas · ⌘2 | Orbit a planet, examine a small body's path or zoom out to the Milky Way. Animation pauses when leaving this view. |
| Discovery · ⌘3 | Build a local campaign, inspect task progress, review ranked results and export a shortlist. |
| Autonomy · ⌘4 | Run a nearby-first TESS search, check candidate evidence and connect optional local models. |
| Reports · ⌘5 | Read six-hour snapshots, local search results and cautions. |
| Instances · ⌘6 | Start parallel searches, see which star each worker is fitting and pause or close individual workers. |
| Outer sky · ⌘9 | Search small ZTF fields for distant motion, inspect held-out nights and compare planted sources with recovered tracks. |
| Guide · ⌘/ | Set up an example and learn which checks matter for each method. |

In **Instances**, choose a period range and press **+ New instance**. Each row is a separate low-priority process using cached TESS sectors. The middle column shows the target and the data used for fitting and testing. **Cooling** is the delay between fits. Workers and the review timer lock each star while fitting, then save results by observation set and period range. A star can appear again for a different range or new observations.

Pause or close takes effect after the current fit. Closing the desktop leaves searches running. **Autonomy** controls the global survey pause and the normal power, memory, temperature and storage guards still apply. The reports timer and desktop startup recover active searches after interruption. **Reports** includes the latest results.

Press **⌘K** to find commands, targets and previous runs by name, method or ID. Terms can appear in any order. The installer backs up the previous Atlas-only launcher if it matches this checkout. Both desktop commands now open the same application.

![Worked examples in the Guide](docs/Guide.png)

## Search for distant motion

Open **Outer sky** (⌘9) for the ZTF patrol. The [search guide](docs/outer-sky.md) covers the background timer, local FITS analysis, evidence and an offline observing-window planner for fixed targets. The [initial pilot](benchmarks/outer-sky-pilot.md) reports the held-out results and injection recovery.

## Explore the Solar System and Milky Way in 3D

Click **3D Atlas** or press **⌘2** in the workstation. Start **Zoom out tour** to pull back continuously until the whole disk fits. Press **5** to jump there, **2** for the full planetary system or **1** for the inner planets. Keys **3** and **4** show the estimated Oort cloud boundaries and nearby catalogue stars. Use `uv run --frozen kepler universe` to open Kepler on the Atlas page.

From Research, choose **JPL orbit** (⌘J). Enter a small-body designation, such as 15 for Eunomia. The first lookup contacts JPL. A mint path appears in Atlas. **At epoch** returns to the catalogue time and **Orbit details** shows the original elements. The path is an approximate two-body orbit, unsuitable for pointing a telescope.

![Eunomia in the Solar System](docs/Orbit.png)

![Solar System at two scales](docs/Solar-System.png)

- Choose **Focus body… → Saturn** or double-click a planet to follow it. Drag to orbit the planet. Try moving from above the rings to below them, then start the tour from that same position.
- Scroll, pinch or move the logarithmic slider to zoom. Shift-drag to pan. Reset recentres the Solar System. In the Milky Way view, drag vertically to a tilt of 90° to see the disk edge-on.
- Click Play or press Space for planetary motion. Set the simulation speed and direction beside Play. Now restores the clock. Time playback and camera travel are independent.
- Select a planet or a labelled nearby star to inspect its distance. Inner planets are magnified in the inset. Markers are enlarged. At galactic scales the mint ring locates the Solar System.
- Planet positions use Astropy's built-in ephemeris. The local neighbourhood uses a [credited HYG catalogue sample](NOTICE.md). The Milky Way is a **schematic 3D density model**. Its spiral arms show context only. See [projection and assumptions](docs/Science.md#scale-explorer).

![Saturn and the rings casting shadows in the 3D Atlas](docs/Saturn.png)

![Milky Way schematic with the Solar System marked](docs/Milky-Way.png)

## Three recovery tutorials

### 1. Reconstruct (15) Eunomia

1. Choose **(15) Eunomia** and **Retrieve**. This fetches photometry, credits and the published comparison files. Inspect the source URLs and hashes in **Sources**. The solver only receives measured light curves.
2. Choose **Parallax → Run analysis**. The default fits an ellipsoid. Open **Parameters**, enable **Convex refinement**, choose 10 group resamples and run again. Select either experiment in History to compare. Each run takes tens of seconds on the test Mac.
3. Select a held curve. Blue points are measured intensity and the amber line joins model evaluations at actual sample times. The lower panel shows observed minus computed intensity. Click a point or press Space. Playback advances one observation per tick so gaps are compressed. Drag to orbit, scroll to zoom, and reset to return to the observer.
4. Enable **Draws** to compare local resamples and **Reference** for a principal-frame outline from DAMIT model 112. The reference overlay is scaled and aligned for shape comparison. Open **Evidence** for alternatives, objective values and assumptions. Use **Export package** for geometry, tables, plots, source snapshot and replay configuration.

For a faster first look, switch the method to **Period** to compare Lomb–Scargle power, Fourier residuals and phase dispersion. Shape fitting runs its own search on the training data.

The development run used **9,842 samples in 103 dense relative curves** from [DAMIT](https://damit.cuni.cz/asteroids/view/108). The convex fit returned approximately **6.08275 hours**, a pole about **4°** from the [comparison model](https://damit.cuni.cz/asteroid_models/view/112) and an RMS of **0.02587** in held relative intensity. A constant model gave **0.13699**. The inferred short-to-middle axis ratio was **0.61** versus **0.92** for the reference. Thickness and volume remain poorly constrained. The narrow period spread among local resamples misses alias and model uncertainty.

![Uncertainty and published silhouette over the fit](docs/Comparison.png)

### 2. Recover a known transit

Select **TrES-2 b**, then **Transit → Run analysis**. This retrieves Kepler Q1 PDCSAP photometry and a NASA Exoplanet Archive record. Inspect the folded box fit, residual scatter, time series and periodogram. The run recovered 2.47184 days versus 2.47063 days in the saved default archive record. Read quality cuts and warnings under Evidence. Repeat with a zero-day median window to disable detrending. Choose **Anomaly** to examine isolated and consecutive excursions. The known transits themselves trigger this detector.

Use **Search outside dips** on a transit result to set up a second search. Check the exclusion period under **Parameters**, then choose **Run analysis**. Kepler keeps both runs. The second search excludes the fitted events from its box fit. Period aliases, residual structure and instrument noise can survive this step.

![Transit recovery](docs/Transit.png)

### Search TESS for flares

In **Research → TESS…**, enter a TIC number and sector with a SPOC light curve. Select the optional fast cadence only if the archive has a 20-second product. Kepler reads product names from the [MAST manifests](https://archive.stsci.edu/tess/bulk_downloads.html), checks the downloaded FITS identifiers and stores each cadence separately. Run **Flare**, then use the selector above the plot to switch peaks. **Parameters → Use in Discovery** applies the same settings to a campaign. Each row represents one light curve and can contain multiple events.

Kepler divides quality-zero corrected flux by a running median. A trigger needs at least three consecutive elevated samples, a sharp rise and a resolved decline. Gaps inside or touching a candidate veto it. Nearby gaps are flagged. Standard requires a peak score of 8. Sensitive lowers this to 6, which can recover weaker events and admit more noise. The score uses the larger of robust scatter and the quoted uncertainty. Inverted triggers help diagnose artifacts. Neither diagnostic provides a false alarm probability.

Check the original aperture, sky background, other stars on the same detector and target pixels before attributing a signal to a star. Two cadences share exposures. A strong event can be missed in one cadence if quality flags interrupt it. The Python helpers in `tools/flare_audit.py` accept a target pixel file, neighbouring light curves and a Gaia CSV for manual follow-up.

### 3. Follow (108) Hecuba

Select **(108) Hecuba**, then **Track → Run analysis**. Five public ZTF cutouts are registered with their WCS. Press Space to blink frames. Four centroids link across the field. Frame 2 saturates and is omitted from the fit. Compare separations against the cached Palomar I41 Horizons prediction in Evidence. The field and comparison target were selected in advance. The association is a known-object check. No orbit was inferred.

![Hecuba in registered ZTF images](docs/Track.png)

## Background survey

Open **Autonomy (⌘4)** and choose **Resume**. The worker scans continuously while targets remain. Use **Pause** to stop after the active step, including any download already in progress. You can close the app during a scan. The queue, fit IDs, input manifests and progress live in the local Kepler store. **Inspect transit** opens the selected run in Research. **Second fit** appears on targets that passed the first screen. **Flares** opens the light curve's separate stellar activity search.

To run continuously on macOS, install the per-user timer from this checkout with its virtual environment. The timer checks every minute while logged in and awake. It respects the pause switch and resumes after login. Without the timer, Start runs until a rest condition or an empty queue.

```sh
.venv/bin/python tools/survey_agent.py install
.venv/bin/python tools/survey_agent.py install --fields
.venv/bin/python tools/survey_agent.py install --reports
.venv/bin/python tools/survey_agent.py install --cleanup
.venv/bin/kepler auto start
.venv/bin/kepler auto status
```

For a full JSON queue use `kepler auto status --full`. To disable the timer, pause first, wait for the active step to finish and remove it.

```sh
.venv/bin/kepler auto pause
.venv/bin/python tools/survey_agent.py remove
.venv/bin/python tools/survey_agent.py remove --fields
.venv/bin/python tools/survey_agent.py remove --reports
.venv/bin/python tools/survey_agent.py remove --cleanup
```

- The [survey source list](kepler/survey-sources.txt) points to NASA HEASARC TESS target programs. Kepler checks it as soon as the queue drains and every six hours while waiting for published products. It queues available two-minute light curves, skips TIC and sector pairs already in the queue, and downloads each observation as its scan starts. Each batch starts with the nearest targets. To customize the feeds, copy the list to the Kepler data folder and edit the HTTPS URLs there.
- One worker waits six seconds between targets on battery or two on power. It rests at 25% battery, elevated memory pressure or reported thermal throttling. macOS notifications and the latest lead banner flag planet review rows and unmatched sources. Notification delivery depends on Script Editor notification permissions and Focus settings. Use Planet review and Unmatched peaks to see all leads. An atomic claim protects each queue row from simultaneous scans. Failed rows get two retries after first attempts. **Retry errors** requeues exhausted survey and image failures while retaining completed observations and pending catalog comparisons. Kepler keeps a per-installation reserve (default 10 GiB, minimum 2 GiB) plus a 128 MiB buffer. Downloads rest within 256 MiB of that reserve and resume with at least 384 MiB of headroom. The survey also respects its growth budget (default 3.5 GiB), resting downloads with less than 64 MiB left. Cached analysis can continue until the reserve or budget is reached. A step already in progress may cross a threshold. The timers check again automatically while enabled. A manual pause stays in effect. Only the scientific archives need internet access.
- The transit screen checks repeated dips, parity, secondary events, duty cycle, depth, variability harmonics and NASA planet and [TOI](https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html) period matches by TIC at queue creation. It reruns promising fits with a shorter median filter. Both fits share exposures. These conservative heuristics can reject genuine planets or admit artifacts. A flagged row is a lead for review. Detection and priority require separate validation.
- A second low-priority worker searches every completed target field, including previously skipped fields. New raw pixel files are temporary. The median stack, coordinates, archive URL and checksum remain available. Each new field may require around 45 MB of network traffic. A persistent interior peak in two time spans more than 1.5 pixels from the nearest proper-motion-adjusted Gaia DR3 entry is highlighted. The two stacks can share systematics. Blends, motion, saturation and pixel sampling limit interpretation. This does not cover the entire sky.
- **Local models** has separate reasoning and vision profiles. Use a trusted, locally hosted OpenAI-compatible server with cloud routing disabled. Select its port and **List models**, then save the exact installed model ID for each role. Only a manual **Review selected transit** sends a fit summary and, for vision, a PNG to the selected loopback service. No automatic model downloads, model-controlled actions or submissions occur. The server's own network behavior depends on its configuration.

**MiniCPM on Apple silicon** also works on demand without a server. If `mlx_lm.generate` is on the path or in `~/miniforge3/bin` and weights are installed under `~/Models/MiniCPM5-2B-MLX`, choose **Reasoning → List models → MiniCPM5-2B-MLX**. A local process chooses among five follow-up checks. Kepler keeps any conflicting warnings visible and rejects unsupported responses. Closing the process after each request frees the model memory.

### Compare R&D results

Open **Instances → R&D / Injection studies** to compare methods on the same stars. Select an experiment and a group of stars. Hover over gains and losses to see how often period or repeat decisions changed. Missing local inputs stay pending. A trial error is excluded from both methods. Filter studies use the late part of a single sector and include a review gate. The grid studies train on two sectors and test the third, before final review. Keep their totals separate.

```sh
.venv/bin/kepler research status
.venv/bin/python -m tools.bench_adaptive --report
```

Both commands read existing results. The first returns active filter rounds, the long-period ledger and saved grid summaries when available. The second rebuilds the detailed comparison from local trial records. See the [R&D benchmark](benchmarks/adaptive-grid.md) for reproduction, limitations and controls. The full period grid remains the survey default. For a single cached target, see [manual research fits](docs/CLI.md#fit-cached-sectors-manually).

### Planning a week of local searches

Run `python tools/prepare_week.py` in the project environment after acquiring TESS sector manifests. This checks the NASA Exoplanet Archive TOI and confirmed-planet tables and stages up to 6,000 additional observations. It selects follow-up sectors of flagged stars first, then groups nearby observing sectors to support independent tests. The batch stores its manifest and catalog references. The queue stores target IDs, not downloaded FITS files. Network access is needed as scans proceed.

Queue replenishment uses the busiest recent hour to estimate seven days of work. Scanners claim rows independently. When the cache is growing near the storage floor, scanners limit concurrent intake. A separate disk guard stops downloads before the reserve is exhausted. The survey retries automatically when space becomes available.

### Cache maintenance

With `stream_pipeline` enabled, all 13 workers scan and check their own observations. Workers 10–13 prioritize deferred checks. Each scan saves the transit fit and a phase check on the same observations. A phase check alone cannot establish a discovery. For unflagged observations the scanner runs an additional blind period search with a different detrending window while the data is still in memory. The result is bound to the star, sector and source checksum. The scan and the request for review are committed together. The scanner tries to finish the review immediately. When other workers are scanning the same star, the recycler waits for those sectors. An active injection study temporarily protects its input sector. Once the study ends the recycler checks that observation again. Only clear negatives with verified, recoverable sources are eligible for removal. Promising measurements stay local. The cleanup agent compresses retained light curves after verifying that it can reconstruct the original bytes. Older recycled sectors are restored on demand.

The streaming intake limit covers allocated files under Kepler’s data directory. The configured 35 GB data budget reserves 320 MiB for working space and books each transfer in 64 MiB increments. Intake slows as space falls. All workers can review when 26 observations await cleanup or the storage guard blocks intake. Workers resume automatically once room returns. An explicit download pause remains in effect until cleared. The one-minute survey agent also measures the checkout configured by `stream_workspace` and reduces the data budget as needed to keep the combined project under 40 GB (decimal). Same-name hard links shared with the data folder count once. A failed checkout measurement suspends intake until it succeeds. These application checks cannot limit unrelated writers or keep downloads running if protected data fills the budget. During streaming, the reports timer records health and recovers workers. Run `python -m kepler.fleet` for live metrics. See [stellar worker operations and controls](docs/stellar-fleet.md) for the follow-up queues and validation limits.

The optional `cold_unflagged` policy is off by default. When enabled, streaming cleanup starts when either the survey budget or the free space above the Mac’s reserve falls below 1.5 GiB. It stops once both have at least 2 GiB of headroom. Automatic download holds allow cleanup to continue while at least 2 GiB plus the working buffer remains free on disk. A manual download pause also pauses this cleanup. It can remove the local source for an unflagged strict-screen observation even if the blind refit was inconclusive. It preserves the screening decision, results, original checksum and public archive URL. Observations must be at least 24 hours old and have a completed anomaly screen without excursions. Review flags, active studies, pending stellar checks and repeat candidates remain protected. Reopening a removed source needs network access, available storage and identical archive bytes. Disabling the option stops further removals and does not restore past ones. Protected data and the index still grow, so this policy cannot guarantee unlimited intake.

The macOS cleanup agent runs independently of reports. It follows the survey pause switch, power checks and the `recycle_enabled` setting. Use **Reports** for recent cache size, approximate inflow, retired bytes and net change. The optional settings `reserve_target_gib` and `growth_target_gib` progressively tighten the limits as historical data clears.

New survey fits can save summaries and a full result digest instead of redundant plotting arrays. After five minutes the cleanup agent can remove older survey plot files after an exact replay, including a checksum-verified temporary download for previously released measurements. Reviewed runs, manual tasks, flagged sectors, follow-ups and flares are excluded. A later change to analysis libraries can prevent exact replay.

The separate measurement pass requires completed weak screens, verified source identity, retained output evidence and no blocking review or pending comparison. With `cold_future` enabled, untouched nonpriority batch entries for future sectors do not pin all older observations. Kepler restores the original measurements before scanning a later sector. Reopening a recycled observation requires internet access and the original public archive bytes. Hash mismatches stop restoration. Keep separate copies for any research requiring permanent offline access.

### Unattended review

Search instances prioritize independent sectors. When those are exhausted, the workers screen stars with a single observation. A fit uses the first 55% of the observation span. After a six-hour gap, Kepler tests the unchanged timing on the remaining data. The longest trial period is limited by coverage on both sides. **Reports → Single-sector screens** distinguishes those checks from independent measurements. A recheck is exploratory and never triggers a discovery alert.

The reports timer checks up to one shortlisted target per cycle against the [Villanova TESS eclipsing binary catalog](https://tessebs.villanova.edu/). A matching period or harmonic adds a caution. If a single-sector recheck has no listed binary and a second light curve is in a local MAST manifest, Kepler can fetch one follow-up sector per cycle under its normal storage and power limits. Depth changes, alternating events, a strong opposite-phase signal, every-third-cycle dips, crowding and a very large implied radius are grounds for inspection. Tests are heuristic. A catalog miss never establishes novelty.

When these manifests have no follow-up, the existing reports service can use [MAST TESSCut](https://astroquery.readthedocs.io/en/latest/api/astroquery.mast.TesscutClass.html) coverage and up to three [MIT QLP](https://archive.stsci.edu/hlsp/qlp) light curves per shortlisted fit. This route supports the aperture products before sector 94. It checks the predicted timing before any new fit. When the source and an independent period agree on a cycle count, the worker freezes an updated prediction for the remaining sectors. A deeper dip in larger apertures raises a blend caution, following the [TESS vetting approach](https://iopscience.iop.org/article/10.3847/1538-4365/abefe1). The 15% aperture threshold is a local heuristic. Period agreement and aperture trends alone cannot identify the host or confirm a planet.

To measure sensitivity, run `.venv/bin/python tools/recovery_check.py --sample 16`. This inserts simulated transits into copies of real measurements and records the input hash, period and recovery outcome. The diagnostic routing audit in `tools/diagnostic_audit.py` compares the local model with check priorities on existing observations. Its agreement rate does not measure planet detection accuracy.


**Reports (⌘5)** saves a snapshot every six hours. The local timer runs about every five minutes while logged in and awake. It updates the top of the latest report, including time, storage headroom and review backlog. **Recent searches** shows the latest 50 local period searches. **Matches and errors** filters for follow-up and interrupted fits. No external AI client needs to stay open.

Each cycle tests one additional period range on cached TESS light curves with no known queue catalog entry. It uses the latest close triple when possible, otherwise a pair. Kepler fits the earlier sector or sectors and tests the last one at fixed times. The two searches cover 0.30–1 and 1–10 days. An inspection alert requires repeat timing plus support from the fit and comparison checks. Periods near stellar variability or its first harmonics, broad events, questionable depth, similar brightenings and limited controls prompt caution. Alerts still need independent validation.

Up to three cached image stacks per cycle are searched at lower contrast. Positions beyond 1.5 pixels from the nearest Gaia entry are compared across different sectors of the same field. Agreement within 10 arcseconds goes in Reports for catalog and blend checks. This secondary screen does not change the main image flags.

## Run a campaign

1. Open **Discovery** and choose Transit, Flare, Anomaly, Period, Parallax or Track. Select the local snapshots to use. **Retrieve** adds compatible built-in targets if any are missing. Alternatively, use **Parameters → Use in Discovery** in Research to copy one local dataset and its settings.
2. Name the campaign and review **Search parameters**. The cutoff is strict and specific to the method. For example, Transit uses box signal-to-noise and Parallax uses the improvement in held RMS over a constant model. Scores are screening statistics. They do not measure discovery probability.
3. Choose **Start campaign**. **All tasks** shows errors, work in progress and completed runs, including those below the cutoff. A detached worker can continue after the window closes while the Mac is awake. Pause and cancel take effect between tasks. **Resume** continues interrupted work. **Retry errors** creates a separate campaign from failed tasks.
4. Use **Review queue** to sort and filter results. Select a row for a diagnostic plot. Choose **Inspect in Research** for all evidence. Return to Discovery to save an append-only review, then choose **Next unreviewed**. **Export CSV** saves the visible rows in display order with run IDs, latest decisions and review history. For a complete run use **Export package** in Research. No results are submitted.

![Discovery showing three known transiting systems](docs/Discovery.png)

Use **⌘K** for commands, **⌘J** for a JPL orbit lookup and **⌘⇧S** to save a dock layout. Dock titles can be dragged or detached. The Workspace menu reopens closed panels.

## Evidence and limits

- [Methods, assumptions and sources](docs/Science.md)
- [Benchmark results and reproduction](benchmarks/README.md) · [Numerical results](benchmarks/results.json) · [Dataset hashes](benchmarks/manifest.json)
- [Architecture and implementation ledger](docs/Ledger.md) · [Commands and imports](docs/CLI.md)
- [Contributing](CONTRIBUTING.md) · [Attribution](NOTICE.md) · [MIT software license](LICENSE)

This is a development release. There is no survey-scale validation, automatic discovery claim, orbit determination or automatic reporting. The benchmark targets influenced development. Use independent data before making scientific claims.

### Continuous survey maintenance

The streaming reports timer checks flagged transit fits against other completed sectors using cached, checksum-verified photometry. It stores each source screen and sector test once, including inconclusive outcomes. The fixed-ephemeris follow-up queue remains separate. A retrospective match is preliminary. Sparse survey inputs stay visible as errors. The live survey report shows screening coverage.

With `archive_small_results` enabled, the timer packs compact survey documents older than ten minutes into `survey-results.sqlite` in the Kepler data directory. Back up this database together with the index, raw observations and other evidence. The packer checks the original SHA-256, commits the original gzip bytes, compares the saved bytes, then removes the unchanged loose copy. The normal run reader verifies the same SHA-256 and rebuilds plots as before. Disabling packing leaves the archive readable. The data ceiling, project ceiling, system reserve and 24-hour retention policy still apply. Protected evidence grows over time. At capacity, intake waits for cleanup and eligible cached checks continue.

On macOS, `awake_on_ac` lets the enabled survey renew a short idle-sleep assertion while plugged in and within the power and temperature limits. Disable the setting to stop renewals. Login agents resume at login and after wake. They cannot run through shutdown or lid sleep.
