<p align="center">
  <img src="theseus-seal.png" alt="The Theseus Index Seal" width="140" />
</p>

# theseus-dockyard

Auxiliary data-processing repository for [Theseus](https://github.com/Asifdotexe/Theseus) (work in progress).

`theseus-dockyard` runs the Rust `libgit2` blame engine (`theseus-engine`), manages the 300-repo corpus pipeline, and builds the DuckDB and Parquet warehouse that feeds Theseus.

---

## Where to start

| Goal | Guide |
| :--- | :--- |
| Start as a developer (already have Git, Rust, `uv`, `just`) | [Start as a developer](#start-as-a-developer) below |
| First-time tool installation (macOS, Windows, Linux) | [Local setup guide](docs/LOCAL_SETUP.md) |
| Run on a server, VPS, or container | [Server setup guide](docs/SERVER_SETUP.md) |
| Generate quarterly & annual reports | [Reporting guide](docs/REPORTING_GUIDE.md) |
| Understand which data goes where | [Data flow & artifact map](docs/DATA_FLOW.md) |
| Inspect corpus metadata fields | [Data dictionary](docs/DATA_DICTIONARY.md) |
| Review architecture & design decisions | [Decision log](docs/decision-list.md) |

---

## Start as a developer

1. Clone and enter the repo:
   ```bash
   git clone https://github.com/Asifdotexe/theseus-dockyard.git
   cd theseus-dockyard
   ```

2. Create your `.env` file (leave tokens blank for local builds; add `GITHUB_TOKEN` when running GitHub API scripts):
   ```bash
   cp .env.example .env
   ```

3. Install dependencies and build `theseus-engine`:
   ```bash
   just setup
   ```

4. Verify everything works:
   ```bash
   just doctor
   just check
   ```

If you do not have `git`, `rust`, `uv`, or `just` installed yet, follow the [Local setup guide](docs/LOCAL_SETUP.md) for your OS.

---

## Repository layout

- `engine/`: Rust `libgit2` incremental blame engine (`theseus-engine`)
- `scripts/`: Python orchestration, warehouse, and diagnostic scripts
- `tests/`: Python `pytest` test suite
- `docs/`: OS-specific local setup, server deployment, and data dictionary docs
- `data/`: Architecture and implementation specifications
- `.github/workflows/`: GitHub Actions CI checks
