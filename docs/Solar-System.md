# Solar System

Open **Solar System** in the workstation with **⌘7**. Start and Pause control only the asteroid service. The service uses a single low-priority process to run the archive, catalogue and follow-up jobs in sequence. It checks Kepler's global pause, power, thermal, memory and storage settings. No new daemon, login item or system power setting is required. Closing the desktop leaves the started process running. After a reboot or process exit, use Start again. The queue resumes from SQLite and reclaims interrupted jobs on the next step.

## Inspect a result

- **Moving sources** shows the selected night's track, measured centroids, gaps and image stamps. Blue shows the fitted path. Gold marks the withheld detection when available. The stamps are independent 25 × 25 pixel display stretches in detector orientation centred on each prediction. Use the original FITS for quantitative work.
- **Earth approaches** shows the latest [JPL CAD](https://ssd-api.jpl.nasa.gov/doc/cad.html) snapshot within 0.05 AU, from the current UTC date through 30 days. Times in the approach table use TDB. The distance bounds and time uncertainty are JPL's three-sigma values. Double-click a row for the orbit. The watchlist makes no impact assessment.
- **Orbit inspector** uses [JPL SBDB](https://ssd-api.jpl.nasa.gov/doc/sbdb.html) elements, uncertainties and observation history. Bound J2000 ellipses are displayed at the solution epoch. Open conics and incompatible elements retain the table. **Search predicted path** uses the selected designation and the UTC date at the top of the page. It obtains a Palomar prediction at 09 UTC to choose a field, moves the cutout centre to each exposure-start prediction and compares measured positions to the actual midpoints. This is a targeted search. Fast objects can cross detector boundaries or leave the initial footprint.
- **Validation** runs injection tests on copies of the five cached Hecuba images or checks the orbit model against five nights of calculated JPL positions. A model comparison cannot establish real-world astrometric precision.
- **Photometry** reports Gaussian-weighted flux using the local background, with a width estimated from the ZTF seeing. The local contrast divides the difference from the median of nearby measurements by their scaled median absolute deviation. Up to 32 displaced apertures are used at radii of 24 and 42 pixels, with at least 20 required. Saturated cores are excluded. Crowding, trails and variable background can bias this diagnostic. No photometric measurement promotes a track.
- **Queue** shows recent jobs, exceptions and pending work. Double-click a waiting or failed job to retry. Details and provenance remain available by job ID.

## CLI

From the project directory, use the installed environment. Commands print JSON. A job may be queued while another request is in progress. Check its state with `show`. Equivalent inputs reuse the saved job until explicitly refreshed. Refresh replaces its latest snapshot. Use shell redirection to retain a historical copy before refreshing.

```sh
.venv/bin/kepler solar status
.venv/bin/kepler solar start
.venv/bin/kepler solar watch --refresh
.venv/bin/kepler solar inspect 2P
.venv/bin/kepler solar cached hecuba
.venv/bin/kepler solar scan --params '{"ra":163.344,"dec":9.137,"start":"2019-01-28","days":1}'
.venv/bin/kepler solar recover 108 --params '{"start":"2019-01-28"}'
.venv/bin/kepler solar calibrate
.venv/bin/kepler solar benchmark 15
.venv/bin/kepler solar history
.venv/bin/kepler solar show JOB_ID
.venv/bin/kepler solar retry JOB_ID
.venv/bin/kepler solar tick
.venv/bin/kepler solar pause
```

History returns up to 200 jobs. Pass the last numeric cursor to `solar history` for the next page. Tick runs one due job. Explicit requests can run with the automatic service paused. Power and disk checks still apply. A manual scan saves its detections first. Catalogue checks run on subsequent ticks or automatically while the service is active. Each saved source includes its URL or origin, acquisition time and SHA-256 digest. New downloads stay in memory. Public image URLs may change, so verify the digest before replay.

To test a proposed association of detections across nights, substitute actual job IDs and zero-based track indexes in the following example. The user proposes the association. Kepler never merges different nights on the basis of position alone.

```sh
.venv/bin/kepler solar fit --params '{"tracks":[["JOB_A",0],["JOB_B",0],["JOB_C",0],["JOB_D",0]],"sigma_arcsec":0.5}'
```

The preliminary fit accepts 8–80 distinct Palomar I41 centroids across at least four UTC dates. It uses six or more training measurements spanning at least five days, with a total arc no longer than 60 days. The last date supplies at least two withheld positions. Five initial range guesses feed nonlinear least squares in a heliocentric Cartesian frame. The fit uses a solar point mass, a topocentric observer, UTC to TDB conversion and iterated light travel time. It rejects poor conditioning, large residuals and competing solutions found by those seeds. The covariance is local to the solution with an assumed one-axis error. Perturbations, systematics, other possible solutions and non-gravitational forces are unmodelled. A failed withheld test remains labelled failed. Do not use the result for impact assessment or precision ephemerides.

## Search and limits

The service schedules a new ecliptic field near the approximate historical opposition season every 30 minutes and a CAD refresh every six hours. It prioritizes catalogue work and follows up the next three encounters ranked by time and fractional distance uncertainty. Fields use the [IRSA ZTF archive](https://irsa.ipac.caltech.edu/docs/program_interface/ztf_api.html), zero data-quality bits, distinct visits, seeing between 0.8 and 4 and limiting magnitudes between 17 and 25. It chooses the highest-ranked eligible night in the supplied date range by cadence, baseline, depth and seeing. A query without a suitable night is recorded as zero cutouts.

The selected night supplies 3–8 cutouts of width 0.075 degrees. Each HTTP response is limited to 1 MiB and uses Kepler's shared transfer reservations. The service serializes queries, observes a one-second minimum gap and backs off on rate limits. Capacity holds do not spend the four-attempt failure budget. After a crash, the active field may be requested again. No existing FITS or other research is evicted.

The detector compares a compact filter with four trail orientations, removes stationary coincidences and links tangent-plane centroids across 4.8 minutes to 12 hours. It considers up to 120 peaks per image. At least three training detections are required, with up to one gap. Seeds need five arcseconds of displacement and speeds up to 1,800 arcseconds per hour. The largest allowed residual is 1.35 arcseconds, with RMS at most 0.7 arcseconds. For five or more visits the final image contributes only to validation. The review score gives 10 points per detection, adds 20 for withheld recovery, subtracts 15 for a missed holdout and subtracts 10 times the training RMS in arcseconds. It is a ranking heuristic. Up to 12 tracks are retained. The short linear prediction includes an assumed 0.3 arcsecond scatter floor and omits acceleration.

[SkyBoT](https://ssp.imcce.fr/webservices/skybot/api/conesearch/) screens both endpoints for asteroid and comet overlaps. A unique common match is compared against [Horizons](https://ssd-api.jpl.nasa.gov/doc/horizons.html) at each measured epoch. A known-object recovery requires at least three detections and every separation below 1.5 arcseconds. Ambiguous overlaps, service errors and missing catalogues cannot establish novelty. A track with two completed negative checks and no failed holdout schedules one exploratory pointing on each neighbouring night. Those pointings use approximate linear motion, may easily miss the object, and cannot themselves verify identity. Slow motion, crowding, saturation, acceleration, long trails and poor cadence all reduce sensitivity.

## Pilot on 2026-12-26 UTC

Five live searches requested 20 ZTF cutouts from eight distinct exposure times. The two nights each supplied four timestamps. Separate pointings and repeated requests share the same underlying exposures.

| UTC date | Field or target | Result |
| --- | --- | --- |
| 2019-01-28 | 163.344°, +9.137° | Three usable Hecuba detections in four quality-screened images. SkyBoT and Horizons agree. |
| 2019-01-28 | 163.450°, +9.137° | Four cutouts, no linked track. |
| 2019-01-20 | 148.000°, +12.000° | Four cutouts, no linked track. |
| 2019-01-28 | Targeted (108) Hecuba | Four moving cutouts, same recovery. |
| 2019-01-20 | Targeted (331377) 2012 DO83 | Four moving cutouts, no recovered track. Forced flux alone is insufficient. |

An additional metadata query at 166.188377°, +5.909196° starting 2019-07-22 found no eligible night. The cached five-frame benchmark includes one more timestamp than the live Hecuba selection. Frame 2 saturated. Frames 1, 3 and 4 predicted frame 5 within 0.121 arcseconds. Maximum Horizons separation across four measured positions was 0.130 arcseconds. These are known-object checks on overlapping data.

On six fixed synthetic paths, including three with one gap, the unmodified control and two-sigma peak injections each returned zero recoveries. Four-sigma and eight-sigma peaks returned five and six respectively. The test uses Gaussian profiles with one-pixel standard deviation. The small sample and fixed field do not estimate survey-wide completeness. Separate model checks with calculated Horizons positions gave maximum withheld residuals of 0.0011 arcseconds for Hecuba and 0.0072 arcseconds for Eunomia. No multi-night orbit was fitted to real pilot image measurements.
