# Data dictionary: corpus metadata

Fields produced by `scripts/build_corpus.py` in `warehouse/repos_metadata.parquet` and `warehouse/corpus_manifest.json`.

---

## Stratification scaling formula (`--total-repos N`)

Any target corpus size `N` (default `300`) is split across 15 `Language x Era` buckets using largest-remainder rounding so the buckets always sum to `N`:

| Language group (`stratum_language`) | Total share | `pre_2018` (`<= 2018`) | `2019_2022` | `2023_2026` (`>= 2023`) |
| :--- | :---: | :---: | :---: | :---: |
| `python` | 25.0% | 8.33% (`25/300`) | 8.33% (`25/300`) | 8.33% (`25/300`) |
| `typescript_js` | 25.0% | 8.33% (`25/300`) | 8.33% (`25/300`) | 8.33% (`25/300`) |
| `rust` | 20.0% | 5.00% (`15/300`) | 6.67% (`20/300`) | 8.33% (`25/300`) |
| `go` | 20.0% | 6.67% (`20/300`) | 6.67% (`20/300`) | 6.67% (`20/300`) |
| `systems` (`C`, `C++`, `Java`) | 10.0% | 5.00% (`15/300`) | 3.33% (`10/300`) | 1.67% (`5/300`) |

---

## Columns (`repos_metadata.parquet`)

| Column | Type | Meaning |
| :--- | :--- | :--- |
| `repo_id` | `VARCHAR` | Canonical GitHub identifier (`owner/name`, e.g., `fastapi/fastapi`). |
| `url` | `VARCHAR` | HTTPS repository URL on GitHub. |
| `default_branch` | `VARCHAR` | Default branch name (e.g., `main` or `master`). |
| `spdx_id` | `VARCHAR` | SPDX license identifier (`MIT`, `Apache-2.0`, `GPL-3.0`, or `NOASSERTION`). |
| `license_name` | `VARCHAR` | Human-readable license name reported by GitHub. |
| `primary_language` | `VARCHAR` | GitHub-detected primary programming language. |
| `era_cohort` | `VARCHAR` | Creation cohort: `pre_2018`, `2019_2022`, or `2023_2026`. |
| `stratum_language` | `VARCHAR` | Sampling bucket: `python`, `typescript_js`, `rust`, `go`, or `systems`. |
| `created_at` | `VARCHAR` | Repository creation timestamp (ISO-8601 UTC). |
| `pushed_at` | `VARCHAR` | Most recent commit push timestamp (ISO-8601 UTC; always within 90 days of sampling). |
| `stargazer_count` | `BIGINT` | GitHub star count at discovery time. |
| `fork_count` | `BIGINT` | GitHub fork count at discovery time. |
| `watchers_count` | `BIGINT` | Number of repository watchers at discovery time. |
| `is_fork` | `BOOLEAN` | Always `false` (forks are excluded). |
| `is_archived` | `BOOLEAN` | Always `false` (archived repos are excluded). |
| `is_mirror` | `BOOLEAN` | Always `false` (mirrors are excluded). |
| `disk_usage_kb` | `BIGINT` | Repository size on GitHub in KB (capped at `<= 500000` KB / ~500 MB). |
| `topics` | `VARCHAR[]` | Sorted list of GitHub repository topics (excludes `awesome-list`, `roadmap`, `interview`). |
| `latest_release_tag` | `VARCHAR` | Tag name of the latest GitHub Release (nullable). |
| `latest_release_at` | `VARCHAR` | Publication timestamp of the latest GitHub Release (nullable). |
| `description` | `VARCHAR` | Repository description (truncated to 300 characters). |
| `collected_at` | `VARCHAR` | UTC timestamp when this metadata was collected. |
