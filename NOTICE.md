# Credits and data terms

Kepler is independent of NASA, JPL, ESA, Charles University, Caltech and the observing projects. This software's MIT license applies to original code and documentation. Data, plotted observational points, images, reference models and external libraries retain their own terms.

## Cite the measurements

- [DAMIT](https://damit.cuni.cz/) at the Astronomical Institute of Charles University, Ďurech, Sidorin & Kaasalainen (2010), A&A 513 A46. Database material is identified as [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The example mesh, plots and screen captures present normalized observations, new numerical fits and an aligned outline. Cite the [observational list](https://damit.cuni.cz/light_curves/lcRef/108) and [model 112 papers](https://damit.cuni.cz/asteroid_models/view/112) by Kaasalainen et al. (2002), A. Nathues (2005) and Hanuš et al. (2013). Some source reference fields are blank. Preserve the original list and resolve missing credits before publication.
- NASA Kepler and TESS mission data obtained from MAST at the Space Telescope Science Institute. Acknowledge the mission and archive, identify observing program and products and obtain the relevant dataset DOI. See [MAST data attribution](https://archive.stsci.edu/publishing/data-attributions) and [mission acknowledgements](https://archive.stsci.edu/publishing/mission-acknowledgements).
- Stellar comparison values from the NASA Exoplanet Archive, operated by Caltech under contract with NASA. Cite the saved ps reference for each planet as well as [the archive](https://exoplanetarchive.ipac.caltech.edu/). The development run used Stassun et al. (2017) and Cortés-Zuleta et al. (2020).
- Zwicky Transient Facility observations obtained with the Samuel Oschin Telescope at Palomar Observatory. Data from the NASA/IPAC Infrared Science Archive, operated by Caltech under contract with NASA. The Track screenshot shows a stretched ZTF cutout with a new astrometric overlay. Follow the [ZTF release and acknowledgement guidance](https://irsa.ipac.caltech.edu/Missions/ztf.html) before publication.
- Ephemerides and orbital data from NASA/JPL Solar System Dynamics [Horizons](https://ssd.jpl.nasa.gov/horizons/) and [SBDB](https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html). Preserve solution epochs, reference frames and observatory locations.

The repository distributes small derived examples, acquisition links, hashes and results. Do not add raw archive mirrors. An exported private package includes original files. Review the relevant data terms and any private inputs before redistribution.

## Components

Dependencies are separately installed from the lockfile. NumPy, SciPy and Astropy are BSD-family projects. Trimesh and pyqtgraph use MIT. Requests uses Apache-2.0. Matplotlib uses its own PSF-derived license. PySide6 Essentials and Shiboken are dynamically loaded, separately replaceable Qt for Python packages under their applicable LGPLv3/GPL terms. See [Qt licensing](https://www.qt.io/licensing/open-source-lgpl-obligations) and the notices in the installed packages before bundling. No Qt binaries are distributed in this repository. pytest and Ruff are MIT-licensed development tools. Consult installed distribution metadata for transitive licenses and bundled third-party notices.

## Nearby-star catalogue

The file `kepler/hyg40.csv.gz` contains a modified subset of David Nash / Astronexus, [HYG Stellar Database version 4.0](https://github.com/astronexus/HYG-Database/tree/main/hyg/CURRENT), under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). This catalogue adaptation remains under that same license. The software license does not replace the data license. Original [catalogue documentation](https://github.com/astronexus/HYG-Database/blob/main/hyg/README.md) credits the underlying Hipparcos, Yale Bright Star and Gliese sources.

The subset retains positive distances below the missing-distance sentinel, including entries with proper names, those closer than 20 pc, brighter than magnitude 6 or with HYG IDs divisible by 20. The script selects coordinates, magnitude, colour index, ID and a display name and records whether a proper name was available. Reproduce with `python tools/hyg_sample.py hygdata_v40.csv.gz` on the [original gzip file](https://raw.githubusercontent.com/astronexus/HYG-Database/main/hyg/CURRENT/hygdata_v40.csv.gz). The source hash is pinned in the script.

## 3D Atlas

Made with [Natural Earth](https://www.naturalearthdata.com/downloads/110m-physical-vectors/). The public-domain land polygons in `kepler/land.geojson.gz` are a gzip-compressed copy of [ne_110m_land.geojson](https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_110m_land.geojson). SHA-256 before compression is `9e0729ee253ca7d7a5c4ae9395fb1902264c5377c52e224d13dd85010e2835d9`. Kepler rasterizes the polygons locally.

Planet orientation constants and radii are drawn from the [NAIF generic planetary constants kernel pck00011](https://naif.jpl.nasa.gov/pub/naif/generic_kernels/pck/pck00011.tpc). See the [IAU Working Group report](https://d9-wret.s3.us-west-2.amazonaws.com/assets/palladium/production/s3fs-public/atoms/files/WGCCRE2009reprint.pdf) for rotational conventions. The kernel itself is not bundled.

## Transit periodogram

The optional Rust implementation in `native/bls.rs` adapts the algorithm from Astropy 8.0.3, `astropy/timeseries/periodograms/bls/bls.c`. Copyright (c) 2011-2026, Astropy Developers. See [the complete three-clause BSD notice](native/ASTROPY-LICENSE.rst). Retain this notice and license with source and binary redistributions.
