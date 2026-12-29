# Stellar survey operations

Use the repository environment from the project root.

```sh
.venv/bin/python -m kepler.fleet
.venv/bin/python -m tools.bench_fleet
.venv/bin/python -m pytest -q
```

The first command shows worker process IDs, lease health, heartbeat ages, session CPU seconds, queue outcomes, recovery counts and stage times. Stage times in milliseconds come from the latest 4,096 sequence slots within 15 minutes. Slot collisions can replace earlier samples. The task count includes review work and attempts. Use the queue's done count for completed observations.

## Operation

- The survey LaunchAgent runs at login and roughly once a minute. It supervises the existing worker IDs. Each process owns its worker lock for its lifetime. A 30-second heartbeat updates between jobs. After 15 minutes without loop progress the worker watchdog exits that process so the timer can replace it. The watchdog requires a responsive Python interpreter. A scan older than five minutes can be requeued only if the corresponding file lock is free. Checkpointed run IDs survive requeueing.
- With `adaptive_workers` enabled, the scan cap depends on available transfer space, logical CPUs, AC power and compression backlog. On this 10-core Mac it allows nine simultaneous scans on AC and three on battery. Any of the 13 workers can take another job. Workers 10–13 prefer deferred checks, with more reviewers as the queue grows. The full period grid stays enabled.
- Transient failures have priority once the retry delay expires. Three exhausted network failures within two minutes trigger a shared two-minute stellar intake cooldown. During a cooldown or storage hold, eligible workers can use cached, checksum-verified sources. Inputs with fewer than 40 usable samples stay in the error list for review. Repeated scans of the same immutable input cannot add coverage.
- The live installation uses 35,000,000,000 data bytes, a combined 40,000,000,000 bytes and a 15 GiB system reserve. The checkout and data store share the combined cap. Smaller configured limits still apply. Allocated usage is sampled and transfers are reserved in 64 MiB units above 320 MiB of working room. External writers can change free space between samples. A full protected archive eventually pauses intake. No automatic deletion of protected sources is authorized by the new checks.
- Retained stream inputs go directly to KLC2 with zlib level 6. A smaller file must decode byte-for-byte and match the original SHA-256 before the original can be replaced. Existing KLC1 and KLC2 files remain readable. Saved bytes in the new compression counter are allocated blocks reclaimed since the upgrade.
- On macOS, `awake_until` is a one-time Unix deadline. While enabled and on AC, a successful survey tick requests up to 140 seconds of idle-sleep prevention, bounded by the deadline. The display may sleep. The timer never overrides lid closure, manual sleep, logout or shutdown. To end the hold early, set `awake_until` to zero and allow the current short assertions to expire. Workers resume on wake or after login. Power, thermal, memory and storage checks still apply.

## Research interpretation

With `stellar_followup` enabled, the planner freezes the first flagged fit for a TIC. It selects up to two resident sectors and one unattempted queued sector by sector-number distance. It stores the run ID, period, epoch, duration, depth, source SHA-256, planning time and comparison sector. Prospective means selected before the survey attempted that sector. It does not establish that no one has previously viewed those data. Catalog and survey selection effects remain.

The fixed-time test uses the test sector without refitting the period or epoch. It checks opposite-phase eclipses after masking the primary and compares alternating depths. The original result remains in `stellar_checks.state`. Additional tests store smooth-variability residuals, source cautions and cycle warnings under `evidence.validation`. Prospective repeats also receive up to six same-detector comparison checks. Neither a repeat nor an inspection label confirms a planet. Weak results can arise through timing drift or gaps.

Spare workers examine 8, 24 and 60 minute windows on locally retained curves. They compare both signs of residual flux against the observed scatter at each width and quoted errors. Windows crossing gaps or dominated by one cadence are excluded. The strongest excursions are diagnostic leads in `stellar_anomalies`. Overlapping windows and correlated noise prevent interpreting contrast as a false-alarm probability.

## Reproduction

The [benchmark output](../benchmarks/stellar-fleet.json) includes the input digests and TIC/sector pairs. The benchmark needs twelve completed retrospective checks with resident data. It compares current classifications to saved results, checks in-memory FITS reconstruction, and measures encoded payload sizes. The 12 files occupied 25,764,480 original bytes, 10,647,496 bytes at level 2 and 10,472,272 bytes at level 6. Filesystem block savings depend on allocation.

The fixed seed generates 32 simple examples per condition. All injected primary dips repeated, all added secondary eclipses raised cautions, and all noise controls were weak. All 32 spike controls stayed quiet and all 32 added sustained dips were flagged. These are regression controls with strong injections and white noise. They do not measure real-sky sensitivity or survey-wide false-positive rates.
