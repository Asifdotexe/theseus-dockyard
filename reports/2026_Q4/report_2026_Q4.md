# State of Software Entropy (2026 Q4)

By Asif Sayyed ([hello@sayyedasif.com](mailto:hello@sayyedasif.com) | [GitHub](https://github.com/Asifdotexe) | [LinkedIn](https://www.linkedin.com/in/sayyedasif/))

Software rarely stands still. Like the Ship of Theseus, active open-source projects replace their own planks every month through bug fixes, refactors, and new features. This report measures how long a line of code actually survives before someone rewrites or deletes it.

Tracking code lifespan helps teams tell healthy iteration apart from throwaway churn, see whether AI coding tools are speeding up rewrites, and spot which languages or project layers age fastest. This edition covers 285 repositories (263 completed, 37 partial) stratified across five language groups (Python, TypeScript/JS, Rust, Go, and C/C++/Java) and three repository creation eras (`pre_2018`, `2019_2022`, `2023_2026`) so no single ecosystem dominates the averages. Snapshots span `1972-07` to `2026-12` and cover 2054.83M source lines (4502.10M lines overall).

## 1. Summary
These are the top-level numbers across the dataset.

Across 285 open-source repositories (2054.83M source lines), the pooled source half-life is 191.33 months (median cohort half-life: 20.83 months). Code written in 2019-2022 has a median cohort half-life of 17.89 months, compared to 6.74 months for 2023-2026 code (Mann-Whitney p = `0.0048`).

### How to read the tables below
- `Series`: Number of `(repository, author_year)` code cohorts tracked in that group.
- `Pooled Half-Life (mo)`: Months until the average survival curve across all cohorts drops to 50%. If a group shows `N/A`, the overall average has stayed above 50% within our observation window.
- `Median Cohort Half-Life (mo)`: Looking only at cohorts that have already crossed 50%, the typical time it took them to lose half their lines. This catches fast-churning projects even when `Pooled Half-Life` is `N/A`.
- `12m / 24m Survival`: Share of original lines still standing 1 and 2 years after their peak.

## 2. Era comparison
This section compares code written before widespread LLM adoption (2019-2022) against recent AI-era code (2023-2026). Higher survival means fewer lines were rewritten; a shorter half-life means code turns over faster.

| Cohort | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival | 24m Survival |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Pre-LLM (2019–2022) | 571 | N/A | 17.89 | 96.8% | 94.4% |
| AI-Era (2023–2026) | 828 | N/A | 6.74 | 98.2% | 97.0% |

Among cohorts that already crossed the 50% mark, 2023-2026 code hit half-life in 6.74 months compared to 17.89 months for 2019-2022 code (p = `0.0048`). Pooled averages stay above 50% because many newer repositories are still growing.

![Macro Entropy Era Survival](charts/era_survival.svg)

When a curve slopes downward more steeply, code written in that era is replaced sooner after it is authored. The log scale makes the early months easier to compare even when overall survival stays high.

### Era Velocity (Clean Non-Bulk Months)
Monthly activity averages after excluding flagged bulk-formatter commits, grouped by when the repository was created.

| Era Cohort | Repos | Avg Commits/Mo | Avg Authors/Mo | Avg Lines Added/Mo |
| :--- | ---: | ---: | ---: | ---: |
| `2019_2022` | 94 | 78.81 | 13.37 | 13310 |
| `2023_2026` | 88 | 234.56 | 29.25 | 91845 |
| `pre_2018` | 94 | 86.66 | 14.49 | 10565 |

Newer repositories (`2023_2026`) ship far more commits, contributors, and lines per month than older ones, adding short-term volume alongside faster churn.

## 3. Language and dependency shifts
Different ecosystems move at different speeds. This section ranks languages by how many cohorts we observed and how long their source lines typically survive, alongside key package shifts between 2020 and 2026.

| Language | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
| `shell` | 1074 | 178.81 | 18.81 | 94.7% |
| `javascript` | 921 | 181.85 | 17.64 | 94.7% |
| `python` | 828 | 191.35 | 26.56 | 96.7% |
| `html` | 774 | N/A | 14.81 | 93.0% |
| `css` | 670 | 176.54 | 21.66 | 95.8% |
| `typescript` | 597 | 107.32 | 10.75 | 93.2% |
| `go` | 393 | 155.20 | 12.99 | 98.3% |
| `c` | 374 | 165.79 | 32.59 | 96.4% |
| `rust` | 334 | 121.77 | 20.16 | 96.6% |
| `cpp` | 283 | 203.79 | 14.51 | 95.7% |
| `json` | 263 | 143.42 | 13.85 | 94.9% |
| `powershell` | 161 | 109.00 | 18.60 | 92.9% |
| `sql` | 120 | 132.00 | 14.75 | 95.9% |
| `java` | 119 | 218.69 | 13.73 | 97.8% |
| `vue` | 108 | 70.71 | 20.78 | 96.0% |

Languages with shorter half-lives (like frontend and scripting stacks) replace code more frequently than systems or infrastructure languages.

![Language Half-Life](charts/language_halflife.svg)

### Selected Dependency Shifts (2020 vs. 2026)
Counts how many repositories declared each package in their manifests in 2020 versus 2026.

| Package | Repos (2020) | Repos (2026) |
| :--- | ---: | ---: |
| `requests` | 11 | 46 |
| `ruff` | 0 | 31 |
| `pandas` | 5 | 30 |
| `httpx` | 0 | 28 |
| `black` | 5 | 17 |
| `dayjs` | 1 | 17 |
| `moment` | 8 | 7 |
| `polars` | 1 | 5 |

Newer tools (`httpx`, `ruff`, `dayjs`) picked up fast between 2020 and 2026, while older packages (`moment`) shrank.

## 4. Core vs. periphery
Not all files in a repository age the same way. Here we separate application source code from tests, documentation, and CI/build configuration to see which layers stay stable and which get rewritten most often.

| Category | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
| `source` | 1877 | 191.33 | 20.83 | 96.8% |
| `test` | 1573 | 195.20 | 22.59 | 97.9% |
| `docs` | 1934 | 191.77 | 21.55 | 95.7% |
| `config_ci` | 1840 | 179.81 | 29.29 | 96.7% |

Tests and CI configuration usually outlast application source code, showing that teams rewrite implementation details more often than their test suites and build pipelines.

![Core vs Periphery Survival](charts/category_survival.svg)

## 5. Largest non-bulk rewrites
These are the five biggest single-month line swings across the full history outside flagged bulk-formatter events. Each row shows the repository, month, commit volume, contributor count, and whether its full history scrape completed.

| Repo | Month | Commits | Authors | Lines Added | Lines Deleted | Scrape Status |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `DeusData/codebase-memory-mcp` | `2026-11` | 877 | 58 | 10036008 | 2567708 | `completed` |
| `colbymchenry/codegraph` | `2026-12` | 109 | 1 | 5369288 | 612197 | `completed` |
| `ethereum/go-ethereum` | `2015-05` | 479 | 16 | 2078033 | 1437168 | `completed` |
| `DeusData/codebase-memory-mcp` | `2026-12` | 454 | 28 | 1651580 | 1629323 | `completed` |
| `colbymchenry/codegraph` | `2026-11` | 233 | 11 | 1729931 | 1262001 | `completed` |

Even after filtering out bulk formatter sweeps, major rewrites and code-generation commits can add or replace millions of lines in a single month.

## 6. Methodology and caveats
To measure code survival without hand-picking examples, we built a four-stage pipeline from GitHub discovery through DuckDB survival math:

1. We query GitHub GraphQL for active, non-fork, non-archived repositories across five language groups (Python, TypeScript/JS, Rust, Go, and C/C++/Java) and three creation eras (`pre_2018`, `2019_2022`, `2023_2026`).
2. For each repository, `theseus-engine` steps through monthly snapshots, runs `git blame` on tracked files, attributes every surviving line to the year it was authored, and sorts paths into `source`, `test`, `docs`, and `config_ci` (skipping lockfiles and vendored directories).
3. Each `(repo, author_year)` cohort is normalized to 1.0 at its peak line count (`age_months = 0`) and tracked forward month by month. From that we compute the pooled mean curve, per-cohort half-life (months until survival hits 50%), and a two-sided Mann-Whitney U test comparing Pre-LLM vs. AI-Era cohorts.
4. Months where a single commit touches an unusually large share of files are flagged (`is_bulk_event_suspected = TRUE`). Dropping those flagged months shifts the overall source half-life by -35.36 months. Because `git blame` tracks line-level commits, reformatting or moving code across files can look like a rewrite even when logic stays similar, and timed-out monorepos (`partial`) only contribute months captured before their cutoff.

The underlying Parquet tables, Zenodo archive, Hugging Face dataset, and observatory index (`observatory_export/index.json`) are generated from the same DuckDB run.
