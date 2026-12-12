# theseus-dockyard

Auxiliary data-processing repository for [Theseus](https://github.com/Asifdotexe/Theseus) — currently a work in progress 🚧.

`theseus-dockyard` runs the high-throughput Rust `libgit2` blame engine (`theseus-engine`), manages the 300-repo corpus pipeline, and builds the DuckDB/Parquet warehouse that feeds Theseus.

---

## Where Should You Start?

| Goal | Guide |
| :--- | :--- |
| **Start as a Developer** (already have Git, Rust, `uv`, `just`) | [Quick Developer Setup](#start-as-a-developer) below |
| **First-time tool installation** (macOS, Windows, Linux) | [Local Setup Guide](docs/LOCAL_SETUP.md) |
| **Run on a Server / VPS / Container** (complete headless or Docker setup) | [Server Setup Guide](docs/SERVER_SETUP.md) |

---

## Start as a Developer

1. **Clone and enter the repo:**
   ```bash
   git clone https://github.com/Asifdotexe/theseus-dockyard.git
   cd theseus-dockyard
   ```

2. **Create your `.env` file** (tokens can stay blank for local builds; add `GITHUB_TOKEN` when running GitHub API scripts):
   ```bash
   cp .env.example .env
   ```

3. **Install dependencies and build `theseus-engine`:**
   ```bash
   just setup
   ```

4. **Verify everything works:**
   ```bash
   just doctor
   just check
   ```

> **Don't have `git`, `rust`, `uv`, or `just` yet?** Follow the step-by-step [Local Setup Guide](docs/LOCAL_SETUP.md) for your OS.

---

## Repository Layout

- `engine/` — Rust `libgit2` incremental blame engine (`theseus-engine`)
- `scripts/` — Python orchestration, warehouse, and diagnostic scripts
- `tests/` — Python `pytest` test suite
- `docs/` — OS-specific local setup and server deployment guides
- `data/` — Architecture & implementation specifications
- `.github/workflows/` — GitHub Actions CI checks
