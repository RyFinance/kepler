# Outer sky

Open **Outer sky** (⌘9) in the Kepler desktop. The left plot marks field centres. Select a field and an arc to see the observing dates, searchable starting area, detections and injected-source recovery. When there is no fitted path the right plot shows a labelled 500 AU example. For real proposals the image strip shows a 9 × 9 pixel filtered residual around each predicted position, including the two test dates. The pixel at the centre is the one scored. Grey can mean zero or masked. The score is explicitly missing at a masked central pixel.

**Scan next field** runs one job in a separate process. **Pause patrol** affects this search alone. The shared survey and download pauses, resource checks and transfer reservations apply too. Keep the workstation awake for continuous processing. Closing the app leaves the installed timer in place.

## Running the search

From the checkout, use the same Python installation for the desktop and timer.

```sh
.venv/bin/kepler distant status
.venv/bin/kepler distant resume
.venv/bin/python tools/survey_agent.py install --distant
.venv/bin/kepler distant tick
.venv/bin/kepler distant pilot 78 25 --season 1
.venv/bin/kepler distant local --low 200 --high 1000 --calibrate /path/to/arc/*.fits
.venv/bin/kepler distant pause
.venv/bin/python tools/survey_agent.py remove --distant
```

The macOS user timer runs on load and every 15 minutes when logged in and awake. Its 48 jobs cover 24 small fields, each with two possible seasons. One process holds the patrol lock. It skips finished work and prioritizes the other season of a field with a surviving track. Transient failures get up to three attempts with increasing delays. Storage holds cost no attempts. An interrupted field starts over on the next tick. The timer idles once the finite list is exhausted. A manual pilot can revisit an error or try another centre and returns the saved evidence for a completed job. A pilot runs independently of the patrol toggle and respects the shared controls.

The pilot accepts ICRS RA and Dec in degrees. Arc 0 is the highest-ranked sequence. Arc 1 is an alternative 150–1,080 days away, which can be earlier in time. A job can end with no suitable archive coverage. This differs from a searched field with zero matches.

A local search accepts 6–10 small, same-band FITS cutouts with a celestial WCS and dated exposures, each 40–512 pixels on a side and 0.5–2 arcsec/pixel. Provide one observation per night over 4–15 days. It writes JSON to standard output and makes no archive queries. Split large grids into smaller intervals if the 4,500-template limit is reached. Custom grids can span 60–5,000 AU, subject to measurable motion, common image area and the limits of the short-arc approximation.

Evidence lives under `$KEPLER_HOME/distant` or `~/Library/Application Support/Kepler/distant`. Open the JSON from the field selector to see the observation metadata, URLs, SHA-256 hashes, timestamps, control counts, injection trials and predicted positions. A surviving track includes its catalogue check and any cross-season consistency check in the later processed record. Up to five rejected predictions are also kept. FITS bytes stay in memory. Each remote response is capped at 1 MiB. One shared transfer reservation covers the job.

## What is tested

The patrol samples the northern ecliptic near the Galactic plane, with a few surrounding fields. This choice is motivated by the remaining search regions in [Brown et al., 2024](https://arxiv.org/abs/2401.17977). The grid is a pilot and carries no estimate of Planet Nine probability. The live provider is [ZTF at NASA/IPAC IRSA](https://irsa.ipac.caltech.edu/docs/program_interface/ztf_api.html), using public Palomar science exposures from JD 2458350–2460350. The reference studies use different inputs and much larger areas. [The ZTF linking study](https://arxiv.org/abs/2110.13117) motivates parallax correction. [WISE and NEOWISE work](https://arxiv.org/abs/1712.04950) uses time-resolved infrared coadds. Those coadds and Pan-STARRS are research references here, outside the live ingestion pipeline.

1. Select individual exposures with good metadata, then rank same-band windows by depth, seeing, cadence and projected motion. Require at least 10 arcseconds of expected net Earth reflex displacement at 1,000 AU. Request 0.08° cutouts and verify the epoch, dimensions, FITS length and WCS.
2. Register images against the first WCS. Subtract background, normalize by available zero points, and remove a median sky template built from training dates only. Mask saturated regions, bright stationary cores and incomplete edges. Smooth with a Gaussian of width 1.15 pixels and scale by the median absolute deviation.
3. Project Earth's displacement onto the local east and north axes. Shift and stack along trial paths separated by about one pixel of total displacement. Scan cross-track drift up to an approximate solar escape speed. Along-track drift is largely degenerate with distance over a short interval, so the bank extends the endpoints. The default range is 200–1,000 AU. This model neglects topocentric corrections, radial motion, curvature of the object's orbit and field-dependent distortion of the parallax vector.
4. Softly limit each training contribution. Require a summed score of at least 6.5 times the square root of the training count, at least three strong nights and at most one night below 2, with none below −1. Keep at most 30 peaks per path and 40 distinct proposals per field. Merge paths whose median training separation is under four pixels. Freeze these predictions before evaluating the last two nights.
5. Require both held scores to reach 3 and their sum after capping each at 6 to reach 7. A masked prediction cannot pass. Repeat the search with reversed motion as an artifact control. Counts are descriptive. The scores do not give a false-alarm probability after searching many correlated paths. Searchable area is the union of starting pixels with at least one geometrically covered path and valid training pixels. It does not guarantee sensitivity to every distance or valid test pixels. Repeated seasons cover overlapping sky.
6. For up to five surviving proposals, query [SkyBoT](https://ssp.imcce.fr/webservices/skybot/api/conesearch/) at the first predicted position and Palomar epoch. Retain possible overlaps within the larger of four arcseconds and three catalogue error units, subject to the 36 arcsecond query radius. An unchecked result or a blank cone cannot establish novelty. Compare independently detected tracks in the same field across seasons by fitting position, constant angular drift and inverse range, holding out two dates again. A consistent link still needs independent observations and a physical orbit solution.
7. Independently add up to 18 artificial sources on a copy of each registered stack, with fractional positions, off-grid ranges, random directions, and Gaussian peaks of 2.5, 4 or 6 times each image's pixel noise. Count a recovery only when the predicted path stays within 2.5 pixels on every date and passes both holdouts. These are implementation checks on a small sample. The artificial profile, crowding, fixed random seed and calibration on the first field limit their interpretation.

See the [five-arc pilot record](../benchmarks/outer-sky-pilot.md) and the [ZTF acknowledgement guidance](https://irsa.ipac.caltech.edu/Missions/ztf.html) before using results in further work.

## Offline observing windows

For a separate fixed-target experiment, Kepler can read the position from a locally retained TESS light curve or take coordinates directly. Give the observing site as latitude and east-positive longitude, followed by an IANA time zone. Vancouver is an example site.

```sh
.venv/bin/kepler observe --dataset hatp7 --site 49.28 -123.12 --zone America/Vancouver --evening 2026-12-26
.venv/bin/kepler observe --position 292.24728 47.969519 --site 49.28 -123.12 --zone America/Vancouver --altitude 35 --twilight -18 --moon-gap 30
```

The planner samples five-minute intervals from local noon to the next local noon, including clock changes. Defaults require a target elevation of at least 30°, Sun elevation at or below −12°, and at least 25° separation from the Moon when it is above the horizon. It returns local times with UTC offsets, peak elevation, azimuth and lunar separation. Times are approximate and use bundled Earth orientation data. The planner does not predict moving bodies, weather, terrain or refraction.
