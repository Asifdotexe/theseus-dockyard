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

-- 14. The actual vs expect sample --
WITH target(stratum_language, language_group, lang_order, era_cohort, target_n) AS (
    VALUES
        ('python',        'Python',                   1, 'pre_2018',  25),
        ('python',        'Python',                   1, '2019_2022', 25),
        ('python',        'Python',                   1, '2023_2026', 25),
        ('typescript_js', 'TypeScript / JavaScript',  2, 'pre_2018',  25),
        ('typescript_js', 'TypeScript / JavaScript',  2, '2019_2022', 25),
        ('typescript_js', 'TypeScript / JavaScript',  2, '2023_2026', 25),
        ('rust',          'Rust',                     3, 'pre_2018',  15),
        ('rust',          'Rust',                     3, '2019_2022', 20),
        ('rust',          'Rust',                     3, '2023_2026', 25),
        ('go',            'Go',                       4, 'pre_2018',  20),
        ('go',            'Go',                       4, '2019_2022', 20),
        ('go',            'Go',                       4, '2023_2026', 20),
        ('systems',       'C / C++ / Java (Systems)', 5, 'pre_2018',  15),
        ('systems',       'C / C++ / Java (Systems)', 5, '2019_2022', 10),
        ('systems',       'C / C++ / Java (Systems)', 5, '2023_2026',  5)
),
actual AS (
    SELECT stratum_language, era_cohort, COUNT(DISTINCT repo_id)::INTEGER AS actual_n
    FROM 'warehouse/repos_metadata.parquet'
    GROUP BY 1, 2
),
compare AS (
    SELECT t.language_group, t.lang_order, t.era_cohort, t.target_n,
           COALESCE(a.actual_n, 0) AS actual_n
    FROM target t
    LEFT JOIN actual a
      ON a.stratum_language = t.stratum_language
     AND a.era_cohort = t.era_cohort
),
wide AS (
    SELECT
        language_group AS "Primary Language",
        lang_order,
        SUM(CASE WHEN era_cohort = 'pre_2018'  THEN actual_n END) AS "Pre-2018 Actual",
        SUM(CASE WHEN era_cohort = 'pre_2018'  THEN target_n END) AS "Pre-2018 Target",
        SUM(CASE WHEN era_cohort = '2019_2022' THEN actual_n END) AS "2019-2022 Actual",
        SUM(CASE WHEN era_cohort = '2019_2022' THEN target_n END) AS "2019-2022 Target",
        SUM(CASE WHEN era_cohort = '2023_2026' THEN actual_n END) AS "2023-2026 Actual",
        SUM(CASE WHEN era_cohort = '2023_2026' THEN target_n END) AS "2023-2026 Target",
        SUM(actual_n) AS "Total Actual",
        SUM(target_n) AS "Total Target"
    FROM compare
    GROUP BY language_group, lang_order
    UNION ALL
    SELECT
        'Total', 999,
        SUM(CASE WHEN era_cohort = 'pre_2018'  THEN actual_n END),
        SUM(CASE WHEN era_cohort = 'pre_2018'  THEN target_n END),
        SUM(CASE WHEN era_cohort = '2019_2022' THEN actual_n END),
        SUM(CASE WHEN era_cohort = '2019_2022' THEN target_n END),
        SUM(CASE WHEN era_cohort = '2023_2026' THEN actual_n END),
        SUM(CASE WHEN era_cohort = '2023_2026' THEN target_n END),
        SUM(actual_n),
        SUM(target_n)
    FROM compare
)
SELECT * EXCLUDE (lang_order)
FROM wide
ORDER BY lang_order;

-- =============================================================================
-- AI-COMMIT & COMMIT-HEADER TELEMETRY EXPLORATION (warehouse/ai_commits.parquet)
-- =============================================================================

-- A1. Monthly AI adoption curve (2023-01 to 2026-12): co-authored vs. autonomous AI bots
SELECT
    snapshot_date,
    COUNT(DISTINCT repo_id) AS repos_active,
    COUNT(DISTINCT CASE WHEN ai_commits_in_month > 0 THEN repo_id END) AS repos_with_ai,
    SUM(total_commits)::BIGINT AS total_commits,
    SUM(ai_commits_in_month)::BIGINT AS ai_commits,
    SUM(ai_coauthored_commits)::BIGINT AS ai_coauthored,
    SUM(ai_bot_commits)::BIGINT AS ai_bot,
    ROUND(100.0 * SUM(ai_commits_in_month) / NULLIF(SUM(total_commits), 0), 3) AS ai_commit_pct
FROM 'warehouse/ai_commits.parquet'
WHERE snapshot_date >= '2023-01'
GROUP BY snapshot_date
ORDER BY snapshot_date;

-- A2. AI agent family market share unpacked from ai_agent_json
WITH unpacked AS (
    SELECT
        repo_id,
        snapshot_date,
        j.key AS agent_family,
        CAST(j.value AS BIGINT) AS commits
    FROM 'warehouse/ai_commits.parquet',
         LATERAL json_each(ai_agent_json) AS j
    WHERE ai_commits_in_month > 0
)
SELECT
    agent_family,
    COUNT(DISTINCT repo_id) AS distinct_repos,
    SUM(commits)::BIGINT AS total_ai_commits,
    ROUND(100.0 * SUM(commits) / NULLIF(SUM(SUM(commits)) OVER (), 0), 2) AS share_of_ai_pct
FROM unpacked
GROUP BY agent_family
ORDER BY total_ai_commits DESC;

-- A3. AI adoption by primary_language and era_cohort (2023-2026 commits)
SELECT
    m.stratum_language,
    m.era_cohort,
    COUNT(DISTINCT a.repo_id) AS repos,
    SUM(a.total_commits)::BIGINT AS total_commits,
    SUM(a.ai_commits_in_month)::BIGINT AS ai_commits,
    ROUND(100.0 * SUM(a.ai_commits_in_month) / NULLIF(SUM(a.total_commits), 0), 3) AS ai_pct,
    ROUND(100.0 * SUM(a.ai_coauthored_commits) / NULLIF(SUM(a.total_commits), 0), 3) AS coauthored_pct,
    ROUND(100.0 * SUM(a.ai_bot_commits) / NULLIF(SUM(a.total_commits), 0), 3) AS ai_bot_pct
FROM 'warehouse/ai_commits.parquet' a
JOIN 'warehouse/repos_metadata.parquet' m ON a.repo_id = m.repo_id
WHERE a.snapshot_date >= '2023-01'
GROUP BY m.stratum_language, m.era_cohort
ORDER BY ai_pct DESC;

-- A4. Commit hygiene, reverts, signing & burstiness: Zero-AI vs. Low-AI vs. High-AI (>=10%) repo-months (2023+)
WITH bucketed AS (
    SELECT
        *,
        CASE
            WHEN ai_commits_in_month = 0 THEN '01_zero_ai (0%)'
            WHEN 100.0 * ai_commits_in_month / NULLIF(total_commits, 0) < 10.0 THEN '02_low_ai (<10%)'
            ELSE '03_high_ai (>=10%)'
        END AS ai_tier
    FROM 'warehouse/ai_commits.parquet'
    WHERE snapshot_date >= '2023-01' AND total_commits > 0
)
SELECT
    ai_tier,
    COUNT(*) AS repo_months,
    SUM(total_commits)::BIGINT AS total_commits,
    ROUND(100.0 * SUM(revert_commits_in_month) / NULLIF(SUM(total_commits), 0), 3) AS revert_pct,
    ROUND(100.0 * SUM(conventional_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS conventional_pct,
    ROUND(100.0 * SUM(feat_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS feat_pct,
    ROUND(100.0 * SUM(fix_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS fix_pct,
    ROUND(100.0 * SUM(pr_linked_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS pr_linked_pct,
    ROUND(100.0 * SUM(signed_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS signed_pct,
    ROUND(100.0 * SUM(burst_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS burst_pct,
    ROUND(100.0 * SUM(weekend_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS weekend_pct,
    ROUND(100.0 * SUM(late_night_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS late_night_pct,
    ROUND(SUM(avg_commit_msg_chars * total_commits) / NULLIF(SUM(total_commits), 0), 1) AS weighted_msg_chars
FROM bucketed
GROUP BY ai_tier
ORDER BY ai_tier;

-- A5. 12-month source code survival across repo-level AI-adoption tiers (2023+ cohorts)
WITH repo_ai AS (
    SELECT
        repo_id,
        100.0 * SUM(ai_commits_in_month) / NULLIF(SUM(total_commits), 0) AS repo_ai_pct
    FROM 'warehouse/ai_commits.parquet'
    WHERE snapshot_date >= '2023-01'
    GROUP BY repo_id
),
cohort_base AS (
    SELECT
        repo_id,
        author_year,
        snapshot_date,
        (CAST(substr(snapshot_date, 1, 4) AS INTEGER) * 12 + CAST(substr(snapshot_date, 6, 2) AS INTEGER)) AS ym_idx,
        SUM(line_count)::DOUBLE AS lines
    FROM 'warehouse/snapshots.parquet'
    WHERE file_category = 'source' AND author_year >= 2023
    GROUP BY repo_id, author_year, snapshot_date
),
cohort_bounds AS (
    SELECT
        repo_id,
        author_year,
        MIN(ym_idx) AS start_idx
    FROM cohort_base
    GROUP BY repo_id, author_year
),
survival_12m AS (
    SELECT
        s.repo_id,
        s.author_year,
        LEAST(1.0, GREATEST(0.0, e.lines / NULLIF(s.lines, 0))) AS surv_12m
    FROM cohort_bounds b
    JOIN cohort_base s ON b.repo_id = s.repo_id AND b.author_year = s.author_year AND s.ym_idx = b.start_idx
    JOIN cohort_base e ON b.repo_id = e.repo_id AND b.author_year = e.author_year AND e.ym_idx = b.start_idx + 12
    WHERE s.lines > 0
),
tiered AS (
    SELECT
        sv.repo_id,
        sv.surv_12m,
        CASE
            WHEN COALESCE(ra.repo_ai_pct, 0) = 0 THEN '01_zero_ai (0%)'
            WHEN ra.repo_ai_pct < 5.0 THEN '02_low_ai (>0-5%)'
            WHEN ra.repo_ai_pct < 25.0 THEN '03_med_ai (5-25%)'
            ELSE '04_high_ai (>=25%)'
        END AS ai_tier
    FROM survival_12m sv
    LEFT JOIN repo_ai ra ON sv.repo_id = ra.repo_id
)
SELECT
    ai_tier,
    COUNT(*) AS cohort_series,
    COUNT(DISTINCT repo_id) AS repos,
    ROUND(100.0 * MEDIAN(surv_12m), 2) AS median_12m_survival_pct,
    ROUND(100.0 * AVG(surv_12m), 2) AS mean_12m_survival_pct
FROM tiered
GROUP BY ai_tier
ORDER BY ai_tier;

-- A6. Top 15 AI-intensive repositories (minimum 50 commits in 2023-2026)
SELECT
    a.repo_id,
    m.primary_language,
    m.era_cohort,
    SUM(a.total_commits)::BIGINT AS total_commits,
    SUM(a.ai_commits_in_month)::BIGINT AS ai_commits,
    SUM(a.ai_coauthored_commits)::BIGINT AS ai_coauthored,
    SUM(a.ai_bot_commits)::BIGINT AS ai_bot,
    ROUND(100.0 * SUM(a.ai_commits_in_month) / NULLIF(SUM(a.total_commits), 0), 2) AS ai_pct,
    ROUND(100.0 * SUM(a.revert_commits_in_month) / NULLIF(SUM(a.total_commits), 0), 2) AS revert_pct
FROM 'warehouse/ai_commits.parquet' a
LEFT JOIN 'warehouse/repos_metadata.parquet' m ON a.repo_id = m.repo_id
WHERE a.snapshot_date >= '2023-01'
GROUP BY a.repo_id, m.primary_language, m.era_cohort
HAVING SUM(a.total_commits) >= 50
ORDER BY ai_pct DESC, ai_commits DESC
LIMIT 15;
