# KEPLER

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

## Explore the Solar System and Milky Way in 3D

Click **Solar System** or press **⌘U** in the workstation. Start **Zoom out tour** to pull back continuously until the whole disk fits. Press **5** to jump there, **2** for the full planetary system or **1** for the inner planets. Keys **3** and **4** show the estimated Oort cloud boundaries and nearby catalogue stars. You can also launch the explorer directly with `uv run --frozen kepler universe`. Install a dedicated **Kepler Atlas** launcher on macOS with `.venv/bin/python tools/install.py --atlas`.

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

1. Choose **(15) Eunomia** and **Retrieve**. This fetches photometry, credits and the published comparison files. Inspect the source URLs and hashes in **Atlas**. The solver only receives measured light curves.
2. Choose **Parallax → Run analysis**. The default fits an ellipsoid. Open **Settings**, enable **Convex refinement**, choose 10 group resamples and run again. Select either experiment in History to compare. Each run takes tens of seconds on the test Mac.
3. Select a held curve. Blue points are measured intensity and the amber line joins model evaluations at actual sample times. The lower panel shows observed minus computed intensity. Click a point or press Space. Playback advances one observation per tick so gaps are compressed. Drag to orbit, scroll to zoom, and reset to return to the observer.
4. Enable **Draws** to compare local resamples and **Reference** for a principal-frame outline from DAMIT model 112. The reference overlay is scaled and aligned for shape comparison. Open **Evidence** for alternatives, objective values and assumptions. Use **Export package** for geometry, tables, plots, source snapshot and replay configuration.

The development run used **9,842 samples in 103 dense relative curves** from [DAMIT](https://damit.cuni.cz/asteroids/view/108). The convex fit returned approximately **6.08275 hours**, a pole about **4°** from the [comparison model](https://damit.cuni.cz/asteroid_models/view/112) and an RMS of **0.02587** in held relative intensity. A constant model gave **0.13699**. The inferred short-to-middle axis ratio was **0.61** versus **0.92** for the reference. Thickness and volume remain poorly constrained. The narrow period spread among local resamples misses alias and model uncertainty.

![Uncertainty and published silhouette over the fit](docs/Comparison.png)

### 2. Recover a known transit

Select **TrES-2 b**, then **Transit → Run analysis**. This retrieves Kepler Q1 PDCSAP photometry and a NASA Exoplanet Archive record. Inspect the folded box fit, residual scatter, time series and periodogram. The run recovered 2.47184 days versus 2.47063 days in the saved default archive record. Read quality cuts and warnings under Evidence. Repeat with a zero-day median window to disable detrending. Choose **Anomaly** to examine isolated and consecutive excursions. The known transits themselves trigger this detector.

![Transit recovery](docs/Transit.png)

### 3. Follow (108) Hecuba

Select **(108) Hecuba**, then **Track → Run analysis**. Five public ZTF cutouts are registered with their WCS. Press Space to blink frames. Four centroids link across the field. Frame 2 saturates and is omitted from the fit. Compare separations against the cached Palomar I41 Horizons prediction in Evidence. The field and comparison target were selected in advance. The association is a known-object check. No orbit was inferred.

![Hecuba in registered ZTF images](docs/Track.png)

## Run a campaign

Retrieve **TrES-2 b**, **HAT-P-7 b** and **WASP-18 b**. Click **Discovery → Start local scan** to search all cached stellar series including imports. Refresh to see task states and ranked box scores. Double-click to inspect a run. Record a review and note in Discovery. No results are submitted. A detached worker can continue after the window closes while this Mac is awake. Pause and cancel take effect between tasks. To recover from interruption select the campaign and Resume. See the [CLI guide](docs/CLI.md) for other objectives.

Use **⌘K** for commands, **⌘J** for a JPL orbit lookup and **⌘⇧S** to save a dock layout. Dock titles can be dragged or detached. The Workspace menu reopens closed panels.

## Evidence and limits

- [Methods, assumptions and sources](docs/Science.md)
- [Benchmark results and reproduction](benchmarks/README.md) · [Numerical results](benchmarks/results.json) · [Dataset hashes](benchmarks/manifest.json)
- [Architecture and implementation ledger](docs/Ledger.md) · [Commands and imports](docs/CLI.md)
- [Contributing](CONTRIBUTING.md) · [Attribution](NOTICE.md) · [MIT software license](LICENSE)

This is a development release. There is no survey-scale validation, automatic discovery claim, orbit determination or automatic reporting. The benchmark targets influenced development. Use independent data before making scientific claims.
