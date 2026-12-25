# Cross-platform task runner for theseus-dockyard
[windows]
set shell := ["powershell.exe", "-NoLogo", "-Command"]

# List available recipes
default:
    @just --list

# Install Python deps via uv and build the Rust engine in release mode
setup:
    uv sync
    cargo build --release --manifest-path engine/Cargo.toml

# Run Rust and Python test suites
test:
    cargo test --manifest-path engine/Cargo.toml
    uv run pytest

# Verify toolchain, binaries, DuckDB, and GitHub API connectivity
doctor:
    uv run python scripts/doctor.py

# Discover and stratify the 300-repo corpus into warehouse/
corpus:
    uv run python scripts/build_corpus.py

# Validate and stage open repo-request issues (dry run)
ingest-requests-dry-run:
    uv run python scripts/ingest_repo_requests.py --dry-run

# Merge delta Parquet tables from warehouse/delta into warehouse/
merge-delta:
    uv run python scripts/merge_warehouse_delta.py --base-dir warehouse/base --delta-dir warehouse/delta --out-dir warehouse

# Run parallel theseus-engine batch scrape across corpus_manifest.json
scrape:
    uv run python scripts/run_batch.py

# Consolidate raw JSONL outputs into Zstd Parquet warehouse tables
warehouse:
    uv run python scripts/build_warehouse.py

# Audit scrape completion rate, failure reasons, and bulk-event spikes
audit:
    uv run python scripts/audit_warehouse.py --report-out warehouse/audit_report.md

# Compute survival curves, code half-life, and era comparisons
analyze:
    uv run python scripts/analyze_entropy.py

# Generate the 6-section Quarterly Report Markdown and ggplot charts
report:
    uv run python scripts/generate_quarterly_report.py

# Generate the Year-End Software Entropy Wrapped report and 4 SWD charts
wrapped:
    uv run python scripts/generate_annual_report.py --year 2026

# Export compact deterministic JSONs for Theseus Web Observatory
export-ui:
    uv run python scripts/export_observatory_json.py

# Validate and package a versioned dataset release bundle (dry run)
publish-dry-run:
    uv run python scripts/publish_dataset.py --dry-run

# Run saved DuckDB analytics queries against warehouse/*.parquet
analytics:
    uv run python -c "import duckdb, pathlib; sql=pathlib.Path('queries/analytics.sql').read_text(encoding='utf-8'); conn=duckdb.connect(); [print('\n===', q.splitlines()[0], '===\n', conn.sql(q)) for q in sql.split(';\n\n') if q.strip()]"

# Format and lint Python and Rust code
lint:
    uv run ruff check scripts tests
    uv run ruff format --check scripts tests
    cargo fmt --manifest-path engine/Cargo.toml -- --check
    cargo clippy --manifest-path engine/Cargo.toml --all-targets -- -D warnings

# Auto-format Python and Rust code
fmt:
    uv run ruff format scripts tests
    cargo fmt --manifest-path engine/Cargo.toml

# Run all linters and tests
check: lint test
