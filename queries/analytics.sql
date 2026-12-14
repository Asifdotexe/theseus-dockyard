-- Reusable DuckDB analytics queries for warehouse/*.parquet

-- 1. Effective Age of Source Code Over Time
SELECT
  substr(snapshot_date, 1, 4) AS snap_year,
  ROUND(
    SUM((CAST(substr(snapshot_date, 1, 4) AS DOUBLE) - author_year) * line_count)
    / NULLIF(SUM(line_count), 0),
    2
  ) AS mean_age_years,
  SUM(line_count) AS total_source_lines
FROM 'warehouse/snapshots.parquet'
WHERE file_category = 'source'
GROUP BY 1
ORDER BY 1;

-- 2. Share of Today's Source Code by Cohort Era (Latest Snapshot per Repo)
WITH latest AS (
  SELECT repo_id, MAX(snapshot_date) AS max_date
  FROM 'warehouse/snapshots.parquet'
  GROUP BY repo_id
)
SELECT
  CASE
    WHEN s.author_year <= 2018 THEN 'pre_2018'
    WHEN s.author_year <= 2022 THEN 'pre_llm_2019_2022'
    ELSE 'ai_era_2023_2026'
  END AS code_era,
  SUM(s.line_count) AS lines,
  ROUND(100.0 * SUM(s.line_count) / SUM(SUM(s.line_count)) OVER (), 2) AS pct
FROM 'warehouse/snapshots.parquet' s
JOIN latest l ON s.repo_id = l.repo_id AND s.snapshot_date = l.max_date
WHERE s.file_category = 'source'
GROUP BY 1
ORDER BY 1;

-- 3. Top "Ship of Theseus" Churn Events (Excluding Suspected Bulk/Formatter Spikes)
SELECT
  a.repo_id,
  a.snapshot_date,
  a.commits_in_month,
  a.unique_authors_in_month,
  a.lines_added_in_month,
  a.lines_deleted_in_month
FROM 'warehouse/snapshot_activity.parquet' a
WHERE a.is_bulk_event_suspected = FALSE
ORDER BY (a.lines_added_in_month + a.lines_deleted_in_month) DESC
LIMIT 20;

-- 4. Language & Test-to-Source Ratio (Latest Snapshot per Repo)
WITH latest AS (
  SELECT repo_id, MAX(snapshot_date) AS max_date
  FROM 'warehouse/snapshots.parquet'
  GROUP BY repo_id
)
SELECT
  s.language,
  SUM(CASE WHEN s.file_category = 'source' THEN s.line_count ELSE 0 END) AS source_lines,
  SUM(CASE WHEN s.file_category = 'test' THEN s.line_count ELSE 0 END) AS test_lines,
  ROUND(
    1.0 * SUM(CASE WHEN s.file_category = 'test' THEN s.line_count ELSE 0 END)
    / NULLIF(SUM(CASE WHEN s.file_category = 'source' THEN s.line_count ELSE 0 END), 0),
    2
  ) AS test_to_source_ratio
FROM 'warehouse/snapshots.parquet' s
JOIN latest l ON s.repo_id = l.repo_id AND s.snapshot_date = l.max_date
GROUP BY 1
ORDER BY source_lines DESC
LIMIT 15;

-- 5. Dependency Ecosystem Adoption Over Time
SELECT
  substr(snapshot_date, 1, 4) AS snap_year,
  ecosystem,
  package,
  COUNT(DISTINCT repo_id) AS repo_count
FROM 'warehouse/dependencies.parquet'
WHERE package IN ('pandas', 'polars', 'ruff', 'black', 'pydantic', 'zod', 'axios', 'tokio', 'serde')
GROUP BY 1, 2, 3
ORDER BY 1 DESC, repo_count DESC;

-- 6. Oldest Living Code Fossils (Survivor Lines in HEAD)
SELECT
  f.repo_id,
  f.year,
  f.file_path,
  f.file_category,
  f.line_number,
  f.commit_sha
FROM 'warehouse/fossils_metadata.parquet' f
WHERE f.fossil_type = 'survivor'
ORDER BY f.timestamp ASC
LIMIT 20;

-- 7. Bot vs. Human Commit Share Over Time
SELECT
  substr(snapshot_date, 1, 4) AS snap_year,
  SUM(commits_in_month) AS total_commits,
  SUM(bot_commits_in_month) AS bot_commits,
  ROUND(100.0 * SUM(bot_commits_in_month) / NULLIF(SUM(commits_in_month), 0), 2) AS bot_pct
FROM 'warehouse/snapshot_activity.parquet'
GROUP BY 1
ORDER BY 1;

-- 8. Repo Velocity & Churn by Era Cohort (Joined with repos_metadata)
SELECT
  m.era_cohort,
  COUNT(DISTINCT a.repo_id) AS repos,
  ROUND(AVG(a.commits_in_month), 2) AS avg_commits_per_month,
  ROUND(AVG(a.unique_authors_in_month), 2) AS avg_authors_per_month,
  ROUND(AVG(a.lines_added_in_month), 0) AS avg_lines_added_per_month
FROM 'warehouse/snapshot_activity.parquet' a
JOIN 'warehouse/repos_metadata.parquet' m ON a.repo_id = m.repo_id
WHERE a.is_bulk_event_suspected = FALSE
GROUP BY 1
ORDER BY 1;

-- 9. Test, Docs & Config/CI Ratios Over Time
SELECT
  substr(snapshot_date, 1, 4) AS snap_year,
  ROUND(
    1.0 * SUM(CASE WHEN file_category = 'test' THEN line_count ELSE 0 END)
    / NULLIF(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
    2
  ) AS test_per_source,
  ROUND(
    1.0 * SUM(CASE WHEN file_category = 'docs' THEN line_count ELSE 0 END)
    / NULLIF(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
    2
  ) AS docs_per_source,
  ROUND(
    1.0 * SUM(CASE WHEN file_category = 'config_ci' THEN line_count ELSE 0 END)
    / NULLIF(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
    2
  ) AS config_per_source
FROM 'warehouse/snapshots.parquet'
GROUP BY 1
ORDER BY 1;

-- 10. Average Dependencies per Repo Over Time
WITH per_repo_year AS (
  SELECT
    substr(snapshot_date, 1, 4) AS snap_year,
    repo_id,
    COUNT(DISTINCT package) AS unique_packages
  FROM 'warehouse/dependencies.parquet'
  GROUP BY 1, 2
)
SELECT
  snap_year,
  COUNT(*) AS repos_with_manifests,
  ROUND(AVG(unique_packages), 1) AS avg_packages_per_repo,
  MEDIAN(unique_packages) AS median_packages_per_repo
FROM per_repo_year
GROUP BY 1
ORDER BY 1;

-- 11. Head-to-Head Stack Migrations (Python & JS Tooling)
SELECT
  substr(snapshot_date, 1, 4) AS snap_year,
  COUNT(DISTINCT CASE WHEN package = 'pandas' THEN repo_id END) AS pandas_repos,
  COUNT(DISTINCT CASE WHEN package = 'polars' THEN repo_id END) AS polars_repos,
  COUNT(DISTINCT CASE WHEN package = 'black' THEN repo_id END) AS black_repos,
  COUNT(DISTINCT CASE WHEN package = 'ruff' THEN repo_id END) AS ruff_repos,
  COUNT(DISTINCT CASE WHEN package = 'requests' THEN repo_id END) AS requests_repos,
  COUNT(DISTINCT CASE WHEN package = 'httpx' THEN repo_id END) AS httpx_repos,
  COUNT(DISTINCT CASE WHEN package = 'moment' THEN repo_id END) AS moment_repos,
  COUNT(DISTINCT CASE WHEN package = 'dayjs' THEN repo_id END) AS dayjs_repos
FROM 'warehouse/dependencies.parquet'
GROUP BY 1
ORDER BY 1;

-- 12. Clean Churn & Author Density by License (SPDX)
SELECT
  m.spdx_id,
  COUNT(DISTINCT a.repo_id) AS repos,
  ROUND(AVG(a.lines_added_in_month + a.lines_deleted_in_month), 0) AS avg_monthly_line_churn,
  ROUND(AVG(a.unique_authors_in_month), 2) AS avg_authors_per_month
FROM 'warehouse/snapshot_activity.parquet' a
JOIN 'warehouse/repos_metadata.parquet' m ON a.repo_id = m.repo_id
WHERE a.is_bulk_event_suspected = FALSE
GROUP BY 1
HAVING COUNT(DISTINCT a.repo_id) >= 3
ORDER BY repos DESC;

-- 13. Author Concentration (Bus Factor Proxy) by Era Cohort
SELECT
  m.era_cohort,
  MEDIAN(a.unique_authors_in_month) AS median_authors_per_month,
  PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY a.unique_authors_in_month) AS p90_authors_per_month,
  MAX(a.unique_authors_in_month) AS max_authors_in_month
FROM 'warehouse/snapshot_activity.parquet' a
JOIN 'warehouse/repos_metadata.parquet' m ON a.repo_id = m.repo_id
GROUP BY 1
ORDER BY 1;

