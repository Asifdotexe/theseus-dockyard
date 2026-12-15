# State of Software Entropy (2026 Q4)

By Asif Sayyed ([hello@sayyedasif.com](mailto:hello@sayyedasif.com) | [GitHub](https://github.com/Asifdotexe) | [LinkedIn](https://www.linkedin.com/in/sayyedasif/))

Software rarely stands still. Like the Ship of Theseus, active open-source projects replace their own planks every month through bug fixes, refactors, and new features. This report measures how long a line of code actually survives before someone rewrites or deletes it.

Tracking code lifespan helps teams tell healthy iteration apart from throwaway churn, see whether AI coding tools are speeding up rewrites, and spot which languages or project layers age fastest. This edition covers 298 repositories (243 completed, 57 partial) stratified across five language groups (Python, TypeScript/JS, Rust, Go, and C/C++/Java) and three repository creation eras (`pre_2018`, `2019_2022`, `2023_2026`) so no single ecosystem dominates the averages. Snapshots span `1972-07` to `2026-12` and cover 1808.24M source lines (3895.95M lines overall).

## 1. Summary
These are the top-level numbers across the dataset.

Across 298 open-source repositories (1808.24M source lines), the pooled source half-life is 179.55 months (median cohort half-life: 20.04 months). Code written in 2019-2022 has a median cohort half-life of 17.95 months, compared to 6.74 months for 2023-2026 code (Mann-Whitney p = `0.0037`).

### How to read the tables below
- `Series`: Number of `(repository, author_year)` code cohorts tracked in that group.
- `Pooled Half-Life (mo)`: Months until the average survival curve across all cohorts drops to 50%. If a group shows `N/A`, the overall average has stayed above 50% within our observation window.
- `Median Cohort Half-Life (mo)`: Looking only at cohorts that have already crossed 50%, the typical time it took them to lose half their lines. This catches fast-churning projects even when `Pooled Half-Life` is `N/A`.
- `12m / 24m Survival`: Share of original lines still standing 1 and 2 years after their peak.

## 2. Era comparison
This section compares code written before widespread LLM adoption (2019-2022) against recent AI-era code (2023-2026). Higher survival means fewer lines were rewritten; a shorter half-life means code turns over faster.

| Cohort | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival | 24m Survival |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Pre-LLM (2019–2022) | 580 | N/A | 17.95 | 96.8% | 94.3% |
| AI-Era (2023–2026) | 822 | N/A | 6.74 | 98.0% | 96.9% |

Among cohorts that already crossed the 50% mark, 2023-2026 code hit half-life in 6.74 months compared to 17.95 months for 2019-2022 code (p = `0.0037`). Pooled averages stay above 50% because many newer repositories are still growing.

![Macro Entropy Era Survival](charts/era_survival.svg)

When a curve slopes downward more steeply, code written in that era is replaced sooner after it is authored. The log scale makes the early months easier to compare even when overall survival stays high.

### Era Velocity (Clean Non-Bulk Months)
Monthly activity averages after excluding flagged bulk-formatter commits, grouped by when the repository was created.

| Era Cohort | Repos | Avg Commits/Mo | Avg Authors/Mo | Avg Lines Added/Mo |
| :--- | ---: | ---: | ---: | ---: |
| `2019_2022` | 98 | 74.75 | 12.51 | 11202 |
| `2023_2026` | 93 | 236.25 | 28.77 | 90263 |
| `pre_2018` | 98 | 78.48 | 12.98 | 9245 |

Newer repositories (`2023_2026`) ship far more commits, contributors, and lines per month than older ones, adding short-term volume alongside faster churn.

## 3. Language and dependency shifts
Different ecosystems move at different speeds. This section ranks languages by how many cohorts we observed and how long their source lines typically survive, alongside key package shifts between 2020 and 2026.

| Language | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
| `shell` | 1060 | 168.37 | 18.91 | 94.9% |
| `javascript` | 927 | N/A | 17.27 | 94.7% |
| `python` | 813 | 189.40 | 26.56 | 96.6% |
| `html` | 770 | 138.65 | 14.65 | 92.8% |
| `css` | 671 | 145.70 | 21.06 | 96.2% |
| `typescript` | 599 | 102.64 | 8.77 | 93.2% |
| `go` | 393 | 152.42 | 12.45 | 98.1% |
| `c` | 359 | 147.99 | 27.51 | 95.9% |
| `rust` | 338 | 121.77 | 20.47 | 97.0% |
| `cpp` | 265 | 199.57 | 14.08 | 95.3% |
| `json` | 263 | 143.42 | 15.68 | 94.8% |
| `powershell` | 167 | 109.00 | 17.50 | 92.8% |
| `sql` | 125 | 132.00 | 17.23 | 96.1% |
| `java` | 118 | N/A | 13.73 | 97.7% |
| `vue` | 113 | 70.70 | 15.79 | 95.5% |

Languages with shorter half-lives (like frontend and scripting stacks) replace code more frequently than systems or infrastructure languages.

![Language Half-Life](charts/language_halflife.svg)

### Selected Dependency Shifts (2020 vs. 2026)
Counts how many repositories declared each package in their manifests in 2020 versus 2026.

| Package | Repos (2020) | Repos (2026) |
| :--- | ---: | ---: |
| `requests` | 9 | 45 |
| `ruff` | 0 | 31 |
| `httpx` | 0 | 29 |
| `pandas` | 5 | 28 |
| `black` | 5 | 18 |
| `dayjs` | 1 | 13 |
| `moment` | 7 | 5 |
| `polars` | 1 | 3 |

Newer tools (`httpx`, `ruff`, `dayjs`) picked up fast between 2020 and 2026, while older packages (`moment`) shrank.

## 4. Core vs. periphery
Not all files in a repository age the same way. Here we separate application source code from tests, documentation, and CI/build configuration to see which layers stay stable and which get rewritten most often.

| Category | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
| `source` | 1889 | 179.55 | 20.04 | 96.6% |
| `test` | 1576 | 195.54 | 22.09 | 97.9% |
| `docs` | 1946 | 191.36 | 21.55 | 95.6% |
| `config_ci` | 1852 | 179.99 | 27.73 | 96.6% |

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
4. Months where a single commit touches an unusually large share of files are flagged (`is_bulk_event_suspected = TRUE`). Dropping those flagged months shifts the overall source half-life by -24.19 months. Because `git blame` tracks line-level commits, reformatting or moving code across files can look like a rewrite even when logic stays similar, and timed-out monorepos (`partial`) only contribute months captured before their cutoff.

The underlying Parquet tables, Zenodo archive, Hugging Face dataset, and observatory index (`observatory_export/index.json`) are generated from the same DuckDB run.
