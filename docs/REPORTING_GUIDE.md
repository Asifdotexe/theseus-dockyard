# Reporting guide (Quarterly & Annual)

Generate **The Theseus Index** Markdown reports and 300-DPI PNG charts from your local Parquet warehouse (`warehouse/`). Both report scripts automatically filter to the frozen longitudinal cohort ([`samples/base_sample.json`](../samples/base_sample.json)) whenever it exists.

---

## Which script should I run?

| Edition | When to publish | Command | Output |
| :--- | :--- | :--- | :--- |
| **Quarterly Report** | Q1, Q2, Q3 | `uv run python scripts/generate_quarterly_report.py --quarter 2026_Q1` | `warehouse/reports/report_2026_Q1.md` + `charts/*.png` |
| **Annual Report** | December | `uv run python scripts/generate_annual_report.py --year 2026` | `warehouse/reports/annual_report_2026.md` + `wrapped_charts/*.png` |
| **Hypotheses Only** | Any time | `uv run python scripts/evaluate_hypotheses.py` | `warehouse/hypothesis_results.json` |

Or via `just`:

```bash
just report
just wrapped
```

---

## 1. Quarterly report (Q1, Q2, Q3)

The quarterly report's only job is to show **what changed from the previous quarter to the target quarter** (plus notable rewrites from the latest 3 months).

Generate a Q1 2026 report:

```bash
uv run python scripts/generate_quarterly_report.py --quarter 2026_Q1
```

You do **not** need a saved JSON file from Q4 2025. The script automatically reconstructs both the prior quarter (`2025-12`) and the target quarter (`2026-03`) directly from `warehouse/snapshots.parquet`.

If you are publishing to an Eleventy or Obsidian site and storing chart PNGs in a custom folder, pass `--asset-prefix`:

```bash
uv run python scripts/generate_quarterly_report.py \
  --quarter 2026_Q1 \
  --asset-prefix ../assets/notes_assets/theseus-index-2026-q1
```

---

## 2. Annual report (December)

The annual report covers the full multi-decade history back to 1970 alongside two year-end comparisons:
1. Equal-horizon 12-month **Wrapped** (`Dec-Nov` of `year - 1` vs. `year`, excluding incomplete December data).
2. The six confirmatory hypotheses (`H1`-`H6`) evaluated at matched 12-month cohort age.

Generate the 2026 annual report:

```bash
uv run python scripts/generate_annual_report.py --year 2026
```

With a custom Eleventy/Obsidian image path:

```bash
uv run python scripts/generate_annual_report.py \
  --year 2026 \
  --asset-prefix ../assets/notes_assets/theseus-index-2026-wrapped
```

---

## 3. Common flags explained

| Flag | Applies to | Default | Plain-English meaning |
| :--- | :--- | :--- | :--- |
| `--quarter` | Quarterly | Current UTC quarter | Target quarter in `YYYY_QN` format (for example, `2026_Q1`). |
| `--year` | Annual | `2026` | Target year for the `Dec-Nov` Wrapped comparison. |
| `--warehouse-dir` | Both | `warehouse` | Folder containing `snapshots.parquet`, `snapshot_activity.parquet`, `dependencies.parquet`, and `repos_metadata.parquet`. |
| `--output-dir` | Both | `warehouse/reports` | Folder where the `.md` report and chart subfolder (`charts/` or `wrapped_charts/`) are saved. |
| `--base-sample` | Both | `samples/base_sample.json` | Keeps the repository panel identical across editions. Pass `--base-sample none` only if you intentionally want the full un-filtered warehouse. |
| `--asset-prefix` | Both | `charts` / `wrapped_charts` | Image path prefix written into Markdown links (`![...](<prefix>/era_survival.png)`). |
| `--prev-analysis` | Quarterly | Auto-reconstructed | Optional path to a previously saved `entropy_analysis.json` if you want to override automatic prior-quarter reconstruction. |
