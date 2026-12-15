# Contributing

Use the Python version and pinned environment in the README. Build the extension with uv sync. Small, focused pull requests should explain the observable, coordinate system, units, assumptions and a way to disprove the proposed method. Record limitations and update the ledger.

~~~sh
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen pytest -q
uv run --frozen kepler benchmark run --out work/benchmarks
~~~

The first three commands work after a local installation. The final command retrieves any missing public fixtures. Keep observations out of git and record hashes, query parameters, versions and citations. Never tune a model on a split described as untouched. Label injections, report negative outcomes, distinguish numerical precision from uncertainty, and keep human review separate from catalogue truth. Do not add automatic external submissions. Check screenshots for private targets, paths and notes before sharing.
