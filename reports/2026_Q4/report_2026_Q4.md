# State of Software Entropy (2026 Q4)

By Asif Sayyed ([hello@sayyedasif.com](mailto:hello@sayyedasif.com) | [GitHub](https://github.com/Asifdotexe) | [LinkedIn](https://www.linkedin.com/in/sayyedasif/))

Software rarely stands still. Like the Ship of Theseus, active open-source projects replace their own planks every month through bug fixes, refactors, and new features. This report measures how long a line of code actually survives before someone rewrites or deletes it.

Tracking code lifespan helps teams tell healthy iteration apart from throwaway churn, see whether AI coding tools are speeding up rewrites, and spot which languages or project layers age fastest. This edition covers 285 repositories (223 completed, 64 partial) stratified across five language groups (Python, TypeScript/JS, Rust, Go, and C/C++/Java) and three repository creation eras (`pre_2018`, `2019_2022`, `2023_2026`) so no single ecosystem dominates the averages. Snapshots span `1972-07` to `2026-12` and cover 1530.59M source lines (3282.13M lines overall).

## 1. Summary
These are the top-level numbers across the dataset.

Across 285 open-source repositories (1530.59M source lines), the pooled source half-life is 170.60 months (median cohort half-life: 20.04 months). Code written in 2019-2022 has a median cohort half-life of 17.02 months, compared to 6.74 months for 2023-2026 code (Mann-Whitney p = `0.0148`).

### How to read the tables below
- `Series`: Number of `(repository, author_year)` code cohorts tracked in that group.
- `Pooled Half-Life (mo)`: Months until the average survival curve across all cohorts drops to 50%. If a group shows `N/A`, the overall average has stayed above 50% within our observation window.
- `Median Cohort Half-Life (mo)`: Looking only at cohorts that have already crossed 50%, the typical time it took them to lose half their lines. This catches fast-churning projects even when `Pooled Half-Life` is `N/A`.
- `12m / 24m Survival`: Share of original lines still standing 1 and 2 years after their peak.

## 2. Era comparison
This section compares code written before widespread LLM adoption (2019-2022) against recent AI-era code (2023-2026). Higher survival means fewer lines were rewritten; a shorter half-life means code turns over faster.

| Cohort | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival | 24m Survival |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Pre-LLM (2019–2022) | 541 | N/A | 17.02 | 96.6% | 94.3% |
| AI-Era (2023–2026) | 751 | N/A | 6.74 | 97.9% | 96.7% |

Among cohorts that already crossed the 50% mark, 2023-2026 code hit half-life in 6.74 months compared to 17.02 months for 2019-2022 code (p = `0.0148`). Pooled averages stay above 50% because many newer repositories are still growing.

![Macro Entropy Era Survival](charts/era_survival.svg)

When a curve slopes downward more steeply, code written in that era is replaced sooner after it is authored. The log scale makes the early months easier to compare even when overall survival stays high.

### Era Velocity (Clean Non-Bulk Months)
Monthly activity averages after excluding flagged bulk-formatter commits, grouped by when the repository was created.

| Era Cohort | Repos | Avg Commits/Mo | Avg Authors/Mo | Avg Lines Added/Mo |
| :--- | ---: | ---: | ---: | ---: |
| `2019_2022` | 94 | 73.07 | 12.36 | 10546 |
| `2023_2026` | 88 | 229.05 | 28.12 | 89993 |
| `pre_2018` | 94 | 74.32 | 11.88 | 8360 |

Newer repositories (`2023_2026`) ship far more commits, contributors, and lines per month than older ones, adding short-term volume alongside faster churn.

## 3. Language and dependency shifts
Different ecosystems move at different speeds. This section ranks languages by how many cohorts we observed and how long their source lines typically survive, alongside key package shifts between 2020 and 2026.

| Language | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
| `shell` | 968 | 160.95 | 18.78 | 94.8% |
| `javascript` | 856 | N/A | 14.08 | 94.5% |
| `python` | 751 | 179.06 | 24.04 | 96.4% |
| `html` | 730 | 137.66 | 13.64 | 92.4% |
| `css` | 619 | 145.86 | 19.61 | 95.8% |
| `typescript` | 557 | 113.32 | 6.64 | 92.8% |
| `go` | 344 | 155.02 | 12.45 | 97.9% |
| `c` | 328 | 139.57 | 25.96 | 95.8% |
| `rust` | 312 | 121.77 | 20.31 | 96.8% |
| `cpp` | 239 | 183.21 | 11.51 | 95.0% |
| `json` | 238 | 143.42 | 13.85 | 94.5% |
| `powershell` | 151 | 109.00 | 17.50 | 92.3% |
| `sql` | 115 | 132.00 | 17.23 | 95.7% |
| `java` | 111 | N/A | 13.73 | 98.0% |
| `vue` | 101 | 70.60 | 17.06 | 96.7% |

Languages with shorter half-lives (like frontend and scripting stacks) replace code more frequently than systems or infrastructure languages.

![Language Half-Life](charts/language_halflife.svg)

### Selected Dependency Shifts (2020 vs. 2026)
Counts how many repositories declared each package in their manifests in 2020 versus 2026.

| Package | Repos (2020) | Repos (2026) |
| :--- | ---: | ---: |
| `requests` | 9 | 43 |
| `httpx` | 0 | 28 |
| `ruff` | 0 | 28 |
| `pandas` | 4 | 25 |
| `black` | 5 | 17 |
| `dayjs` | 1 | 13 |
| `moment` | 7 | 4 |
| `polars` | 1 | 1 |

Newer tools (`httpx`, `ruff`, `dayjs`) picked up fast between 2020 and 2026, while older packages (`moment`) shrank.

## 4. Core vs. periphery
Not all files in a repository age the same way. Here we separate application source code from tests, documentation, and CI/build configuration to see which layers stay stable and which get rewritten most often.

| Category | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
| `source` | 1755 | 170.60 | 20.04 | 96.5% |
| `test` | 1458 | 190.44 | 23.19 | 97.7% |
| `docs` | 1812 | 203.96 | 20.91 | 95.4% |
| `config_ci` | 1718 | 172.63 | 26.82 | 96.5% |

Tests and CI configuration usually outlast application source code, showing that teams rewrite implementation details more often than their test suites and build pipelines.

![Core vs Periphery Survival](charts/category_survival.svg)

## 5. Largest non-bulk rewrites
These are the five biggest single-month line swings across the full history outside flagged bulk-formatter events. Each row shows the repository, month, commit volume, contributor count, and whether its full history scrape completed.

| Repo | Month | Commits | Authors | Lines Added | Lines Deleted | Scrape Status |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `DeusData/codebase-memory-mcp` | `2026-11` | 877 | 58 | 10036008 | 2567708 | `completed` |
| `colbymchenry/codegraph` | `2026-12` | 109 | 1 | 5369288 | 612197 | `completed` |
| `ethereum/go-ethereum` | `2015-05` | 479 | 16 | 2078033 | 1437168 | `partial` |
| `DeusData/codebase-memory-mcp` | `2026-12` | 454 | 28 | 1651580 | 1629323 | `completed` |
| `colbymchenry/codegraph` | `2026-11` | 233 | 11 | 1729931 | 1262001 | `completed` |

Even after filtering out bulk formatter sweeps, major rewrites and code-generation commits can add or replace millions of lines in a single month.

## 6. Methodology and caveats
To measure code survival without hand-picking examples, we built a four-stage pipeline from GitHub discovery through DuckDB survival math:

1. We query GitHub GraphQL for active, non-fork, non-archived repositories across five language groups (Python, TypeScript/JS, Rust, Go, and C/C++/Java) and three creation eras (`pre_2018`, `2019_2022`, `2023_2026`).
2. For each repository, `theseus-engine` steps through monthly snapshots, runs `git blame` on tracked files, attributes every surviving line to the year it was authored, and sorts paths into `source`, `test`, `docs`, and `config_ci` (skipping lockfiles and vendored directories).
3. Each `(repo, author_year)` cohort is normalized to 1.0 at its peak line count (`age_months = 0`) and tracked forward month by month. From that we compute the pooled mean curve, per-cohort half-life (months until survival hits 50%), and a two-sided Mann-Whitney U test comparing Pre-LLM vs. AI-Era cohorts.
4. Months where a single commit touches an unusually large share of files are flagged (`is_bulk_event_suspected = TRUE`). Dropping those flagged months shifts the overall source half-life by -14.97 months. Because `git blame` tracks line-level commits, reformatting or moving code across files can look like a rewrite even when logic stays similar, and timed-out monorepos (`partial`) only contribute months captured before their cutoff.

The underlying Parquet tables, Zenodo archive, Hugging Face dataset, and observatory index (`observatory_export/index.json`) are generated from the same DuckDB run.
