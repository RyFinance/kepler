# Outer sky pilot · 26 December 2026

Five eight-night ZTF sequences at four distinct field centres produced four training proposals. None passed the two withheld nights. No reverse-motion control survived. These fields are too small and the recovery too uneven to draw a conclusion about the existence of Planet Nine.

| ICRS RA, Dec | UTC nights spanning | Filter | Forward templates | Training proposals | Held passes | Planted recoveries |
|---|---|---|---:|---:|---:|---:|
| 78°, +25° | 2023 Oct 11–22 | g | 1,954 | 0 | 0 | 9/18 |
| 78°, +25° | 2022 Oct 20–31 | r | 2,227 | 1 | 0 | 11/18 |
| 83°, +25° | 2018 Nov 1–10 | g | 1,663 | 0 | 0 | 10/18 |
| 90°, +25° | 2018 Nov 6–17 | g | 2,466 | 3 | 0 | 9/18 |
| 96°, +25° | 2023 Oct 14–27 | r | 1,968 | 0 | 0 | 7/18 |
| Total | 40 images | | 10,278 | 4 | 0 | 46/90 |

The four distinct first-arc training footprints cover about 0.02089 square degrees of searchable starting positions. The second 78° arc revisits the same field. Template counts exclude translations across the frame and the reversed bank.

Each sequence used six training images and two test images. At RA 90°, the three withheld score pairs were (−0.64, masked), (−1.15, −0.59), and (0.29, −2.64). Even the strongest training score of 13.2 failed on the first test date. The search preserved filtered image stamps and predicted positions for review.

The initial 78° calibration recovered 1/18 simulated paths. Reducing the bright-star mask and replacing hard saturation with a smooth score limit raised recovery to 9/18 on those images. This field was used during tuning. An independent synthetic check also caught multiple predictions for one bright track. Deduplication now compares the entire training arc. Replaying the 78° and 90° first arcs verified all 16 exposure hashes.

Across the five sequences the search recovered 4/30, 21/30 and 21/30 planted paths at peak strengths of 2.5, 4 and 6 times pixel noise. The low recovery at the faintest level and the small sky footprint make this a pipeline test. No magnitude limit, population constraint or orbital identification follows.

The [method and commands](../docs/outer-sky.md) document the search and its limits. Full local evidence includes the metadata and archive URLs. The [ZTF archive](https://irsa.ipac.caltech.edu/Missions/ztf.html) supplies the science images.
