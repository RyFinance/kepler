# KEPLER

![Kepler local astronomy workstation with a stylized orbital diagram](docs/Kepler-Banner.png)

Local astronomical research on macOS · **0.1.0 experimental**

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

Try asking “Use Kepler to show survey progress, list the review queue and compare each candidate across sectors.” The server exposes five read-only tools.

- `survey_status` summarizes live progress and field coverage.
- `survey_rows` pages through review flags, unmatched peaks, errors, recent queue rows or waiting targets.
- `target_history` compares survey observations by TIC number.
- `repeat_checks` reads held-out search results when the local research exports exist.
- `check_transit` tests a fixed period in days, epoch in BJD TDB, duration in hours and fractional depth against a cached sector. Pick a sector excluded from the original fit.

The server opens no listening port and cannot change the survey queue. Results returned to a client can enter that client's model context. A review flag or repeat alone cannot establish a discovery. If you move the checkout, update the absolute Python path in each client.

## One workstation

**Guide** offers six starting points. Choose a worked example to load its target and method. Check **Parameters** before running it. The first launch with an empty experiment history opens Guide. **Settings** (⌘,) lets you choose the starting workspace, control density, Atlas labels, paths, playback speed, campaign refresh interval, transit cutoff and export folder.

| Workspace | How to use it |
|---|---|
| Research · ⌘1 | Open a dataset or past run. Inspector shows fitted values, Parameters sets up the next analysis and Evidence includes limitations and provenance. |
| 3D Atlas · ⌘2 | Orbit a planet, examine a small body's path or zoom out to the Milky Way. Animation pauses when leaving this view. |
| Discovery · ⌘3 | Build a local campaign, inspect task progress, review ranked results and export a shortlist. |
| Autonomy · ⌘4 | Run a nearby-first TESS search, check candidate evidence and connect optional local models. |
| Guide · ⌘/ | Set up an example and learn which checks matter for each method. |

Press **⌘K** to find commands, targets and previous runs by name, method or ID. Terms can appear in any order. The installer backs up the previous Atlas-only launcher if it matches this checkout. Both desktop commands now open the same application.

![Worked examples in the Guide](docs/Guide.png)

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
.venv/bin/kepler auto start
.venv/bin/kepler auto status
```

For a full JSON queue use `kepler auto status --full`. To disable the timer, pause first, wait for the active step to finish and remove it.

```sh
.venv/bin/kepler auto pause
.venv/bin/python tools/survey_agent.py remove
.venv/bin/python tools/survey_agent.py remove --fields
```

- The feed is NASA's [TESS G09004 program](https://heasarc.gsfc.nasa.gov/docs/tess/data/approved-programs/cycle9/G09004.txt). When the queue empties Kepler polls every six hours for additional sectors with complete two-minute product lists. Each new sector starts at the nearest TIC distance in parsecs. Missing distances and relative uncertainties of 25% or more sort last. One target can occur in multiple sectors.
- One worker waits six seconds between targets on battery or two on power. It rests at 25% battery, elevated memory pressure or reported thermal throttling. macOS notifications and the latest lead banner flag planet review rows and unmatched sources. Notification delivery depends on Script Editor notification permissions and Focus settings. Use Planet review and Unmatched peaks to see all leads. A lock excludes competing workers. Failed rows get two retries after first attempts. **Retry errors** requeues failures. Kepler checks disk space between targets and pauses below 10 GiB free plus a 128 MiB download buffer or once the store has grown by 3.5 GiB from its initial survey baseline. A single step can cross a threshold. Only the scientific archives need internet access.
- The transit screen checks repeated dips, parity, secondary events, duty cycle, depth, variability harmonics and NASA planet and [TOI](https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html) period matches by TIC at queue creation. It reruns promising fits with a shorter median filter. Both fits share exposures. These conservative heuristics can reject genuine planets or admit artifacts. A flagged row is a lead for review. Detection and priority require separate validation.
- A second low-priority worker searches every completed target field, including previously skipped fields. New raw pixel files are temporary. The median stack, coordinates, archive URL and checksum remain available. Each new field may require around 45 MB of network traffic. A persistent interior peak in two time spans more than 1.5 pixels from the nearest proper-motion-adjusted Gaia DR3 entry is highlighted. The two stacks can share systematics. Blends, motion, saturation and pixel sampling limit interpretation. This does not cover the entire sky.
- **Local models** has separate reasoning and vision profiles. Use a trusted, locally hosted OpenAI-compatible server with cloud routing disabled. Select its port and **List models**, then save the exact installed model ID for each role. Only a manual **Review selected transit** sends a fit summary and, for vision, a PNG to the selected loopback service. No automatic model downloads, model-controlled actions or submissions occur. The server's own network behavior depends on its configuration.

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
