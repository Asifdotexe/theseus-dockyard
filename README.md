<p align="center">
  <img src="theseus-seal.png" alt="The Theseus Index Seal" width="136" />
</p>

<h1 align="center">theseus-dockyard</h1>

<p align="center">
  Data engine, Parquet warehouse, and automated publication pipeline for <strong>The Theseus Index</strong> and the <a href="https://github.com/Asifdotexe/Theseus">Theseus Web Observatory</a>.
</p>

<p align="center">
  <a href="https://asifdotexe.github.io/Theseus/"><img src="https://img.shields.io/badge/Docs-Zensical-101B26?style=flat&logo=readthedocs&logoColor=white" alt="Documentation"></a>
  <a href="https://doi.org/10.5281/zenodo.25393776"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.25393776.svg" alt="DOI"></a>
  <a href="https://huggingface.co/datasets/AsifSayyed/theseus-warehouse"><img src="https://img.shields.io/badge/Hugging%20Face-theseus--warehouse-FFD21E?logo=huggingface&logoColor=000" alt="Hugging Face Dataset"></a>
</p>

---

`theseus-dockyard` runs the Rust `libgit2` incremental blame engine (`theseus-engine`), manages stratified GitHub corpus scraping with SQLite/Zstd checkpointing, builds the DuckDB/Parquet warehouse, evaluates confirmatory hypotheses (`H1`-`H6`), and publishes **The Theseus Index** reports, charts, Zenodo DOIs, and Hugging Face dataset releases.

## Where to start

| Goal | Guide |
| :--- | :--- |
| Set up locally (macOS, Windows, Linux) | [Local setup guide](docs/LOCAL_SETUP.md) |
| Deploy on a server, VPS, or Docker | [Server setup guide](docs/SERVER_SETUP.md) |
| Generate quarterly & annual reports | [Reporting guide](docs/REPORTING_GUIDE.md) |
| Trace where data & artifacts go | [Data flow & artifact map](docs/DATA_FLOW.md) |
| Inspect corpus metadata fields | [Data dictionary](docs/DATA_DICTIONARY.md) |

---

## Quickstart

1. Clone and configure environment:
   ```bash
   git clone https://github.com/Asifdotexe/theseus-dockyard.git
   cd theseus-dockyard
   cp .env.example .env
   ```
   Leave tokens blank for local builds; add `GITHUB_TOKEN`, `HF_TOKEN`, or `ZENODO_TOKEN` when running API/publish workflows.

2. Install dependencies, build `theseus-engine`, and run diagnostics:
   ```bash
   just setup
   just doctor
   just check
   ```

---

## Repository layout

- `engine/`: Rust `libgit2` incremental blame, file-taxonomy, and dependency-manifest engine (`theseus-engine`)
- `scripts/`: Corpus discovery, parallel batch runner, DuckDB/Parquet builder, hypothesis evaluator, report generators, and Zenodo/HF publisher
- `samples/`: Frozen longitudinal cohort (`base_sample.json`) for bias-free edition-to-edition comparisons
- `tests/`: Automated `pytest` suite
- `docs/`: Setup, reporting, data-flow, and schema guides
- `.github/workflows/`: CI checks, monthly scraping/HF sync, and Zenodo -> Hugging Face release workflows

---

## Dataset Downloads

<!-- DOWNLOAD_STATS_START -->
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/downloads_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/downloads_light.svg" />
    <img alt="Dataset Downloads (Hugging Face & Zenodo)" src="docs/downloads_light.svg" />
  </picture>
</p>

| Source | Recent / 30d | Cumulative All-Time | Updated |
| :--- | ---: | ---: | :--- |
| Hugging Face (`theseus-warehouse`) | 126 | 126 | 2026-12-25 |
| Zenodo (`25393776`) | 23 (wk Δ) | 23 | 2026-12-25 |
| **Combined** | — | **149** | 2026-12-25 |
<!-- DOWNLOAD_STATS_END -->

---

## Citation

If you use the dataset or **The Theseus Index** reports in your work, please cite:

```text
Sayyed, A. (2026) "The Theseus Index Dataset (v2026.Q4.1)". Zenodo. 
Available at: https://doi.org/10.5281/zenodo.25393776.
```
