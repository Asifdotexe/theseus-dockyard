"""Shared warehouse telemetry queries for annual reports and Observatory JSON export."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import cast

import duckdb

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import generate_quarterly_report

JsonDict = dict[str, object]

PanelEntry = tuple[str, str, str]  # (package_name, short_label, role)
PanelSpec = tuple[str, tuple[PanelEntry, ...]]

ECOSYSTEM_MIGRATION_SPECS: tuple[tuple[str, str, str, int, int, tuple[PanelSpec, ...]], ...] = (
    (
        "wrapped_migrations_python",
        "Python",
        "Formatting, typing, web, ASGI, validation, HTTP, and DataFrame shifts",
        4,
        2,
        (
            (
                "Formatting / Linting",
                (("black", "black", "incumbent"), ("flake8", "flake8", "incumbent2"), ("ruff", "ruff", "challenger")),
            ),
            (
                "Type Checking",
                (
                    ("mypy", "mypy", "incumbent"),
                    ("pyright", "pyright", "challenger"),
                    ("basedpyright", "basedpyright", "challenger2"),
                ),
            ),
            (
                "Web Frameworks",
                (
                    ("flask", "flask", "incumbent"),
                    ("django", "django", "incumbent2"),
                    ("fastapi", "fastapi", "challenger"),
                ),
            ),
            ("ASGI / WSGI Servers", (("gunicorn", "gunicorn", "incumbent"), ("uvicorn", "uvicorn", "challenger"))),
            ("Validation", (("marshmallow", "marshmallow", "incumbent"), ("pydantic", "pydantic", "challenger"))),
            ("HTTP Clients", (("requests", "requests", "incumbent"), ("httpx", "httpx", "challenger"))),
            ("DataFrames", (("pandas", "pandas", "incumbent"), ("polars", "polars", "challenger"))),
        ),
    ),
    (
        "wrapped_migrations_js",
        "JavaScript / TypeScript",
        "Bundlers, testing, linting, validation, dates, state, and ORM shifts",
        4,
        2,
        (
            (
                "Bundlers",
                (
                    ("webpack", "webpack", "incumbent"),
                    ("vite", "vite", "challenger"),
                    ("esbuild", "esbuild", "challenger2"),
                ),
            ),
            ("Unit Testing", (("jest", "jest", "incumbent"), ("vitest", "vitest", "challenger"))),
            ("E2E Testing", (("cypress", "cypress", "incumbent"), ("@playwright/test", "playwright", "challenger"))),
            (
                "Linting / Formatting",
                (
                    ("eslint", "eslint", "incumbent"),
                    ("prettier", "prettier", "incumbent2"),
                    ("@biomejs/biome", "biome", "challenger"),
                ),
            ),
            (
                "Validation",
                (("yup", "yup", "incumbent"), ("zod", "zod", "challenger"), ("valibot", "valibot", "challenger2")),
            ),
            (
                "Date Libraries",
                (
                    ("moment", "moment", "incumbent"),
                    ("dayjs", "dayjs", "challenger"),
                    ("date-fns", "date-fns", "challenger2"),
                ),
            ),
            (
                "State Management",
                (
                    ("redux", "redux", "incumbent"),
                    ("zustand", "zustand", "challenger"),
                    ("jotai", "jotai", "challenger2"),
                ),
            ),
            (
                "ORM / Database",
                (
                    ("typeorm", "typeorm", "incumbent"),
                    ("drizzle-orm", "drizzle", "challenger"),
                    ("prisma", "prisma", "challenger2"),
                ),
            ),
        ),
    ),
    (
        "wrapped_migrations_rust",
        "Rust",
        "Logging, error handling, CLI parsing, web, async, and HTTP shifts",
        3,
        2,
        (
            ("Logging", (("log", "log", "incumbent"), ("tracing", "tracing", "challenger"))),
            (
                "Error Handling",
                (
                    ("failure", "failure", "incumbent"),
                    ("anyhow", "anyhow", "challenger"),
                    ("thiserror", "thiserror", "challenger2"),
                ),
            ),
            ("CLI Parsing", (("structopt", "structopt", "incumbent"), ("clap", "clap", "challenger"))),
            ("Web Frameworks", (("actix-web", "actix-web", "incumbent"), ("axum", "axum", "challenger"))),
            ("Async Runtimes", (("async-std", "async-std", "incumbent"), ("tokio", "tokio", "challenger"))),
            ("HTTP Clients", (("hyper", "hyper", "incumbent"), ("reqwest", "reqwest", "challenger"))),
        ),
    ),
    (
        "wrapped_migrations_go",
        "Go",
        "Web routers, structured logging, ORM/DB, and UUID shifts",
        2,
        2,
        (
            (
                "Web Routers",
                (
                    ("github.com/gorilla/mux", "gorilla/mux", "incumbent"),
                    ("github.com/gin-gonic/gin", "gin", "challenger"),
                    ("github.com/go-chi/chi/v5", "chi/v5", "challenger2"),
                ),
            ),
            (
                "Logging",
                (
                    ("github.com/sirupsen/logrus", "logrus", "incumbent"),
                    ("go.uber.org/zap", "zap", "challenger"),
                    ("github.com/rs/zerolog", "zerolog", "challenger2"),
                ),
            ),
            (
                "ORM / Database",
                (
                    ("github.com/jinzhu/gorm", "jinzhu/gorm", "incumbent"),
                    ("gorm.io/gorm", "gorm.io/gorm", "challenger"),
                    ("github.com/jmoiron/sqlx", "sqlx", "challenger2"),
                ),
            ),
            (
                "UUID",
                (
                    ("github.com/satori/go.uuid", "satori/uuid", "incumbent"),
                    ("github.com/google/uuid", "google/uuid", "challenger"),
                ),
            ),
        ),
    ),
)

MIGRATION_PACKAGES: tuple[str, ...] = tuple(
    pkg for _, _, _, _, _, panels in ECOSYSTEM_MIGRATION_SPECS for _, entries in panels for pkg, _, _ in entries
)

_ECOSYSTEM_KEY_MAP: dict[str, str] = {
    "wrapped_migrations_python": "python",
    "wrapped_migrations_js": "js",
    "wrapped_migrations_rust": "rust",
    "wrapped_migrations_go": "go",
}

SIZE_TIER_ORDER: tuple[str, ...] = (
    "Small (<10k lines)",
    "Medium (10k-100k)",
    "Large (100k-1M)",
    "Monorepo (>1M)",
)

MONTH_NAMES: tuple[str, ...] = ("Dec", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov")

AGENT_LABELS: dict[str, str] = {
    "claude": "Claude",
    "copilot": "Copilot",
    "cursor": "Cursor",
    "devin": "Devin",
    "codex": "Codex",
    "gemini": "Gemini",
    "other_ai": "Other AI",
    "aider": "Aider",
    "review_bots": "Review Bots",
}


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text and (text.isdigit() or (text[0] in "+-" and text[1:].isdigit())):
            return int(text)
    return default


def _as_float(value: object, default: float = 0.0) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def compute_horizon_windows(year: int) -> tuple[tuple[str, str], tuple[str, str]]:
    """Return equal 12-month ``(Sample A, Sample B)`` inclusive ``YYYY-MM`` ranges."""
    sample_a = (f"{year - 2:04d}-12", f"{year - 1:04d}-11")
    sample_b = (f"{year - 1:04d}-12", f"{year:04d}-11")
    return sample_a, sample_b


def month_list(start_ym: str, end_ym: str) -> list[str]:
    """Return inclusive list of ``YYYY-MM`` strings between ``start_ym`` and ``end_ym``."""
    sy, sm = int(start_ym[:4]), int(start_ym[5:7])
    ey, em = int(end_ym[:4]), int(end_ym[5:7])
    months: list[str] = []
    cur = sy * 12 + (sm - 1)
    end = ey * 12 + (em - 1)
    while cur <= end:
        months.append(f"{cur // 12:04d}-{(cur % 12) + 1:02d}")
        cur += 1
    return months


def fetch_wrapped_metrics(warehouse_dir: Path, year: int) -> JsonDict:
    """Compute annual Wrapped/Telemetry metrics from warehouse Parquet tables."""
    snapshots_path = warehouse_dir / "snapshots.parquet"
    activity_path = warehouse_dir / "snapshot_activity.parquet"
    deps_path = warehouse_dir / "dependencies.parquet"
    if not snapshots_path.exists():
        raise FileNotFoundError(f"Missing required Parquet table: {snapshots_path}")

    (a_start, a_end), (b_start, b_end) = compute_horizon_windows(year)
    a_months = month_list(a_start, a_end)
    b_months = month_list(b_start, b_end)
    snap_posix = snapshots_path.as_posix()

    with duckdb.connect() as conn:
        matched_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                WITH in_a AS (
                    SELECT DISTINCT repo_id FROM '{snap_posix}'
                    WHERE snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                ),
                in_b AS (
                    SELECT DISTINCT repo_id FROM '{snap_posix}'
                    WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                )
                SELECT a.repo_id FROM in_a a JOIN in_b b ON a.repo_id = b.repo_id
                """
            ).fetchall(),
        )
        matched_repos = {_as_str(r[0]) for r in matched_rows}

        lang_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                WITH matched AS (
                    SELECT DISTINCT s1.repo_id
                    FROM '{snap_posix}' s1
                    JOIN '{snap_posix}' s2 ON s1.repo_id = s2.repo_id
                    WHERE s1.snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                      AND s2.snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                ),
                end_a AS (
                    SELECT s.repo_id, MAX(s.snapshot_date) AS dt
                    FROM '{snap_posix}' s JOIN matched m ON s.repo_id = m.repo_id
                    WHERE s.snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                    GROUP BY s.repo_id
                ),
                end_b AS (
                    SELECT s.repo_id, MAX(s.snapshot_date) AS dt
                    FROM '{snap_posix}' s JOIN matched m ON s.repo_id = m.repo_id
                    WHERE s.snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                    GROUP BY s.repo_id
                ),
                la AS (
                    SELECT s.language, SUM(s.line_count)::BIGINT AS lines_a
                    FROM '{snap_posix}' s JOIN end_a ea ON s.repo_id = ea.repo_id AND s.snapshot_date = ea.dt
                    WHERE s.file_category = 'source'
                    GROUP BY s.language
                ),
                lb AS (
                    SELECT s.language, SUM(s.line_count)::BIGINT AS lines_b
                    FROM '{snap_posix}' s JOIN end_b eb ON s.repo_id = eb.repo_id AND s.snapshot_date = eb.dt
                    WHERE s.file_category = 'source'
                    GROUP BY s.language
                )
                SELECT
                    COALESCE(la.language, lb.language) AS language,
                    COALESCE(la.lines_a, 0)::BIGINT AS lines_a,
                    COALESCE(lb.lines_b, 0)::BIGINT AS lines_b,
                    (COALESCE(lb.lines_b, 0) - COALESCE(la.lines_a, 0))::BIGINT AS net_delta
                FROM la FULL OUTER JOIN lb ON la.language = lb.language
                ORDER BY net_delta DESC
                """
            ).fetchall(),
        )
        total_a = sum(_as_int(r[1]) for r in lang_rows if _as_str(r[0]) not in {"", "other", "lockfile"})
        total_b = sum(_as_int(r[2]) for r in lang_rows if _as_str(r[0]) not in {"", "other", "lockfile"})
        languages_yoy: list[JsonDict] = []
        for r in lang_rows:
            raw_lang = _as_str(r[0])
            if raw_lang in {"", "other", "lockfile"}:
                continue
            la = _as_int(r[1])
            lb = _as_int(r[2])
            pct_a = (100.0 * la / total_a) if total_a > 0 else 0.0
            pct_b = (100.0 * lb / total_b) if total_b > 0 else 0.0
            languages_yoy.append(
                {
                    "language": generate_quarterly_report.format_lang_label(raw_lang),
                    "raw_language": raw_lang,
                    "lines_a": la,
                    "lines_b": lb,
                    "net_delta": _as_int(r[3]),
                    "share_a_pct": round(pct_a, 2),
                    "share_b_pct": round(pct_b, 2),
                    "share_delta_pp": round(pct_b - pct_a, 2),
                }
            )
        languages_yoy.sort(key=lambda item: _as_float(item["share_delta_pp"]), reverse=True)

        top_packages: list[JsonDict] = []
        package_movers: list[JsonDict] = []
        if deps_path.exists():
            dep_posix = deps_path.as_posix()
            pkg_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH counts AS (
                        SELECT ecosystem, package, COUNT(DISTINCT repo_id)::INTEGER AS repos_b
                        FROM '{dep_posix}'
                        WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                          AND ecosystem IN ('pypi', 'npm', 'cargo', 'go')
                          AND repo_id IN (SELECT UNNEST(?))
                        GROUP BY ecosystem, package
                    ),
                    ranked AS (
                        SELECT
                            ecosystem,
                            package,
                            repos_b,
                            ROW_NUMBER() OVER (PARTITION BY ecosystem ORDER BY repos_b DESC, package ASC) AS rn
                        FROM counts
                    )
                    SELECT ecosystem, package, repos_b FROM ranked WHERE rn <= 3
                    ORDER BY ecosystem, repos_b DESC
                    """,
                    [sorted(matched_repos)],
                ).fetchall(),
            )
            top_packages = [
                {"ecosystem": _as_str(r[0]), "package": _as_str(r[1]), "repos_b": _as_int(r[2])} for r in pkg_rows
            ]

            mover_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH a_pkgs AS (
                        SELECT ecosystem, package, COUNT(DISTINCT repo_id)::INTEGER AS repos_a
                        FROM '{dep_posix}'
                        WHERE snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                          AND repo_id IN (SELECT UNNEST(?))
                        GROUP BY ecosystem, package
                    ),
                    b_pkgs AS (
                        SELECT ecosystem, package, COUNT(DISTINCT repo_id)::INTEGER AS repos_b
                        FROM '{dep_posix}'
                        WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                          AND repo_id IN (SELECT UNNEST(?))
                        GROUP BY ecosystem, package
                    )
                    SELECT
                        b.ecosystem,
                        b.package,
                        COALESCE(a.repos_a, 0) AS repos_a,
                        b.repos_b,
                        (b.repos_b - COALESCE(a.repos_a, 0)) AS delta
                    FROM b_pkgs b
                    LEFT JOIN a_pkgs a ON b.ecosystem = a.ecosystem AND b.package = a.package
                    ORDER BY delta DESC, b.repos_b DESC
                    LIMIT 5
                    """,
                    [sorted(matched_repos), sorted(matched_repos)],
                ).fetchall(),
            )
            package_movers = [
                {
                    "ecosystem": _as_str(r[0]),
                    "package": _as_str(r[1]),
                    "repos_a": _as_int(r[2]),
                    "repos_b": _as_int(r[3]),
                    "delta": _as_int(r[4]),
                }
                for r in mover_rows
            ]

        bot_a: list[float] = []
        bot_b: list[float] = []
        theseus_abs: list[JsonDict] = []
        theseus_rel: list[JsonDict] = []
        if activity_path.exists():
            act_posix = activity_path.as_posix()
            act_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        snapshot_date,
                        ROUND(100.0 * SUM(bot_commits_in_month) / NULLIF(SUM(commits_in_month), 0), 3) AS bot_pct
                    FROM '{act_posix}'
                    WHERE snapshot_date BETWEEN '{a_start}' AND '{b_end}'
                    GROUP BY snapshot_date
                    ORDER BY snapshot_date
                    """
                ).fetchall(),
            )
            bot_by_ym = {_as_str(r[0]): _as_float(r[1]) for r in act_rows}
            bot_a = [bot_by_ym.get(ym, 0.0) for ym in a_months]
            bot_b = [bot_by_ym.get(ym, 0.0) for ym in b_months]

            abs_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        repo_id,
                        SUM(commits_in_month)::BIGINT AS commits,
                        SUM(lines_added_in_month + lines_deleted_in_month)::BIGINT AS total_churn
                    FROM '{act_posix}'
                    WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                      AND is_bulk_event_suspected = FALSE
                    GROUP BY repo_id
                    ORDER BY total_churn DESC
                    LIMIT 5
                    """
                ).fetchall(),
            )
            theseus_abs = [
                {"repo_id": _as_str(r[0]), "commits": _as_int(r[1]), "total_churn": _as_int(r[2])} for r in abs_rows
            ]

            rel_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH start_sizes AS (
                        SELECT repo_id, SUM(line_count)::BIGINT AS start_lines
                        FROM '{snap_posix}'
                        WHERE snapshot_date = (
                            SELECT MIN(snapshot_date) FROM '{snap_posix}'
                            WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                        )
                          AND file_category = 'source'
                        GROUP BY repo_id
                        HAVING SUM(line_count) >= 1000
                    ),
                    churn_b AS (
                        SELECT
                            repo_id,
                            SUM(lines_added_in_month + lines_deleted_in_month)::BIGINT AS total_churn
                        FROM '{act_posix}'
                        WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                          AND is_bulk_event_suspected = FALSE
                        GROUP BY repo_id
                    )
                    SELECT
                        c.repo_id,
                        s.start_lines,
                        c.total_churn,
                        ROUND(100.0 * c.total_churn / s.start_lines, 1) AS turnover_pct
                    FROM churn_b c
                    JOIN start_sizes s ON c.repo_id = s.repo_id
                    ORDER BY turnover_pct DESC
                    LIMIT 5
                    """
                ).fetchall(),
            )
            theseus_rel = [
                {
                    "repo_id": _as_str(r[0]),
                    "start_lines": _as_int(r[1]),
                    "total_churn": _as_int(r[2]),
                    "turnover_pct": _as_float(r[3]),
                }
                for r in rel_rows
            ]

        tier_case = (
            "CASE "
            "WHEN start_lines < 10000 THEN 'Small (<10k lines)' "
            "WHEN start_lines < 100000 THEN 'Medium (10k-100k)' "
            "WHEN start_lines < 1000000 THEN 'Large (100k-1M)' "
            "ELSE 'Monorepo (>1M)' END"
        )

        def _retention_for_window(
            w_start: str, w_end: str, cutoff_author_yr: int
        ) -> tuple[dict[str, float], dict[str, int]]:
            rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH repo_bounds AS (
                        SELECT
                            repo_id,
                            MIN(snapshot_date) AS first_dt,
                            MAX(snapshot_date) AS last_dt
                        FROM '{snap_posix}'
                        WHERE snapshot_date BETWEEN '{w_start}' AND '{w_end}'
                          AND file_category = 'source'
                          AND author_year <= {cutoff_author_yr}
                          AND repo_id IN (SELECT UNNEST(?))
                        GROUP BY repo_id
                        HAVING MIN(snapshot_date) < MAX(snapshot_date)
                    ),
                    start_totals AS (
                        SELECT
                            s.repo_id,
                            SUM(s.line_count)::DOUBLE AS start_lines
                        FROM '{snap_posix}' s
                        JOIN repo_bounds b ON s.repo_id = b.repo_id AND s.snapshot_date = b.first_dt
                        WHERE s.file_category = 'source'
                          AND s.author_year <= {cutoff_author_yr}
                        GROUP BY s.repo_id
                        HAVING SUM(s.line_count) > 0
                    ),
                    end_kept AS (
                        SELECT
                            s.repo_id,
                            SUM(s.line_count)::DOUBLE AS kept_lines
                        FROM '{snap_posix}' s
                        JOIN repo_bounds b ON s.repo_id = b.repo_id AND s.snapshot_date = b.last_dt
                        WHERE s.file_category = 'source'
                          AND s.author_year <= {cutoff_author_yr}
                        GROUP BY s.repo_id
                    )
                    SELECT
                        {tier_case} AS size_tier,
                        COUNT(*)::INTEGER AS n_repos,
                        ROUND(
                            100.0 * LEAST(1.0, SUM(COALESCE(e.kept_lines, 0.0)) / NULLIF(SUM(st.start_lines), 0)),
                            2
                        ) AS retention_pct
                    FROM start_totals st
                    LEFT JOIN end_kept e ON st.repo_id = e.repo_id
                    GROUP BY size_tier
                    """,
                    [sorted(matched_repos)],
                ).fetchall(),
            )
            pcts = {_as_str(r[0]): _as_float(r[2]) for r in rows}
            counts = {_as_str(r[0]): _as_int(r[1]) for r in rows}
            return pcts, counts

        ret_a, ret_counts_a = _retention_for_window(a_start, a_end, year - 2)
        ret_b, ret_counts_b = _retention_for_window(b_start, b_end, year - 1)

        stack_migrations: list[JsonDict] = []
        dependency_bloat: list[JsonDict] = []
        if deps_path.exists():
            mig_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        CAST(substr(snapshot_date, 1, 4) AS INTEGER) AS snap_year,
                        package,
                        COUNT(DISTINCT repo_id)::BIGINT AS repo_count
                    FROM '{deps_path.as_posix()}'
                    WHERE snapshot_date <= ?
                      AND repo_id IN (SELECT UNNEST(?))
                      AND package IN (SELECT UNNEST(?))
                    GROUP BY 1, 2
                    ORDER BY 1, 2
                    """,
                    [b_end, sorted(matched_repos), list(MIGRATION_PACKAGES)],
                ).fetchall(),
            )
            by_year: dict[int, JsonDict] = {}
            for r in mig_rows:
                yr = _as_int(r[0])
                entry = by_year.setdefault(yr, {"snap_year": yr})
                entry[_as_str(r[1])] = _as_int(r[2])
            for yr in sorted(by_year):
                row_dict = by_year[yr]
                for pkg in MIGRATION_PACKAGES:
                    row_dict.setdefault(pkg, 0)
                stack_migrations.append(row_dict)

            bloat_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH per_repo_year AS (
                        SELECT
                            CAST(substr(snapshot_date, 1, 4) AS INTEGER) AS snap_year,
                            repo_id,
                            COUNT(DISTINCT package)::DOUBLE AS unique_packages
                        FROM '{deps_path.as_posix()}'
                        WHERE snapshot_date <= ?
                          AND repo_id IN (SELECT UNNEST(?))
                        GROUP BY 1, 2
                    )
                    SELECT
                        snap_year,
                        COUNT(*)::BIGINT AS repos_with_manifests,
                        ROUND(AVG(unique_packages), 1) AS avg_packages_per_repo,
                        ROUND(MEDIAN(unique_packages), 1) AS median_packages_per_repo
                    FROM per_repo_year
                    GROUP BY 1
                    ORDER BY 1
                    """,
                    [b_end, sorted(matched_repos)],
                ).fetchall(),
            )
            for r in bloat_rows:
                dependency_bloat.append(
                    {
                        "snap_year": _as_int(r[0]),
                        "repos_with_manifests": _as_int(r[1]),
                        "avg_packages_per_repo": _as_float(r[2]),
                        "median_packages_per_repo": _as_float(r[3]),
                    }
                )

    return {
        "year": year,
        "a_range": (a_start, a_end),
        "b_range": (b_start, b_end),
        "matched_repo_count": len(matched_repos),
        "languages_yoy": languages_yoy,
        "top_packages": top_packages,
        "package_movers": package_movers,
        "bot_a": bot_a,
        "bot_b": bot_b,
        "ret_a": ret_a,
        "ret_b": ret_b,
        "ret_counts_a": ret_counts_a,
        "ret_counts_b": ret_counts_b,
        "theseus_abs": theseus_abs,
        "theseus_rel": theseus_rel,
        "stack_migrations": stack_migrations,
        "dependency_bloat": dependency_bloat,
    }


def fetch_ai_commit_metrics(warehouse_dir: Path, year: int) -> JsonDict | None:
    """Compute AI commit surge, agent shares, hygiene tiers, and language breakdowns."""
    ai_path = warehouse_dir / "ai_commits.parquet"
    if not ai_path.exists():
        return None
    meta_path = warehouse_dir / "repos_metadata.parquet"
    ai_posix = ai_path.as_posix()
    b_start = f"{year - 1}-12"
    b_end = f"{year}-11"
    surge_start = f"{year - 1}-01"

    with duckdb.connect() as conn:
        monthly_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                SELECT
                    snapshot_date,
                    SUM(total_commits)::BIGINT AS total_c,
                    SUM(ai_commits_in_month)::BIGINT AS ai_c,
                    SUM(ai_coauthored_commits)::BIGINT AS co_c,
                    SUM(ai_bot_commits)::BIGINT AS bot_c,
                    COUNT(DISTINCT CASE WHEN ai_commits_in_month > 0 THEN repo_id END)::INTEGER AS ai_repos,
                    COUNT(DISTINCT repo_id)::INTEGER AS active_repos
                FROM '{ai_posix}'
                WHERE snapshot_date >= '{surge_start}' AND snapshot_date <= '{b_end}'
                GROUP BY snapshot_date
                ORDER BY snapshot_date
                """
            ).fetchall(),
        )
        monthly = [
            {
                "ym": _as_str(r[0]),
                "total": _as_int(r[1]),
                "ai": _as_int(r[2]),
                "co_pct": round(100.0 * _as_int(r[3]) / max(_as_int(r[1]), 1), 2),
                "bot_pct": round(100.0 * _as_int(r[4]) / max(_as_int(r[1]), 1), 2),
                "ai_pct": round(100.0 * _as_int(r[2]) / max(_as_int(r[1]), 1), 2),
                "ai_repos": _as_int(r[5]),
                "active_repos": _as_int(r[6]),
            }
            for r in monthly_rows
        ]

        agent_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                WITH unpacked AS (
                    SELECT j.key AS family, CAST(j.value AS BIGINT) AS commits
                    FROM '{ai_posix}', LATERAL json_each(ai_agent_json) AS j
                    WHERE ai_commits_in_month > 0
                )
                SELECT family, SUM(commits)::BIGINT AS total_c
                FROM unpacked
                GROUP BY family
                ORDER BY total_c DESC
                """
            ).fetchall(),
        )
        total_agent_c = sum(_as_int(r[1]) for r in agent_rows) or 1
        agents = [
            {
                "family": AGENT_LABELS.get(_as_str(r[0]), _as_str(r[0])),
                "commits": _as_int(r[1]),
                "share_pct": round(100.0 * _as_int(r[1]) / total_agent_c, 2),
            }
            for r in agent_rows
            if _as_int(r[1]) > 0
        ]

        hygiene_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                WITH bucketed AS (
                    SELECT *,
                        CASE
                            WHEN ai_commits_in_month = 0 THEN 'Zero-AI (0%)'
                            WHEN 100.0 * ai_commits_in_month / NULLIF(total_commits, 0) < 10.0 THEN 'Low-AI (<10%)'
                            ELSE 'High-AI (>=10%)'
                        END AS tier
                    FROM '{ai_posix}'
                    WHERE snapshot_date >= '2023-01' AND total_commits > 0
                )
                SELECT
                    tier,
                    ROUND(100.0 * SUM(burst_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS burst_pct,
                    ROUND(100.0 * SUM(conventional_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS conv_pct,
                    ROUND(100.0 * SUM(weekend_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS wknd_pct,
                    ROUND(100.0 * SUM(revert_commits_in_month) / NULLIF(SUM(total_commits), 0), 2) AS rev_pct,
                    ROUND(SUM(avg_commit_msg_chars * total_commits) / NULLIF(SUM(total_commits), 0), 1) AS msg_chars
                FROM bucketed
                GROUP BY tier
                """
            ).fetchall(),
        )
        hygiene = {
            _as_str(r[0]): {
                "burst_pct": _as_float(r[1]),
                "conv_pct": _as_float(r[2]),
                "wknd_pct": _as_float(r[3]),
                "rev_pct": _as_float(r[4]),
                "msg_chars": _as_float(r[5]),
            }
            for r in hygiene_rows
        }

        lang_era: list[JsonDict] = []
        lang_year: list[JsonDict] = []
        if meta_path.exists():
            meta_posix = meta_path.as_posix()
            meta_cols = {
                str(col[0]) for col in (conn.execute(f"SELECT * FROM '{meta_posix}' LIMIT 0").description or ())
            }
            lang_col = "stratum_language" if "stratum_language" in meta_cols else "primary_language"
            le_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        m.{lang_col},
                        m.era_cohort,
                        ROUND(100.0 * SUM(a.ai_commits_in_month) / NULLIF(SUM(a.total_commits), 0), 2) AS ai_pct
                    FROM '{ai_posix}' a
                    JOIN '{meta_posix}' m ON a.repo_id = m.repo_id
                    WHERE a.snapshot_date >= '2023-01' AND m.era_cohort IN ('pre_2018', '2023_2026')
                    GROUP BY m.{lang_col}, m.era_cohort
                    """
                ).fetchall(),
            )
            by_stratum: dict[str, dict[str, float]] = {}
            for r in le_rows:
                by_stratum.setdefault(_as_str(r[0]), {})[_as_str(r[1])] = _as_float(r[2])
            for lang, vals in sorted(by_stratum.items(), key=lambda kv: kv[1].get("2023_2026", 0.0)):
                lang_era.append(
                    {
                        "language": generate_quarterly_report.format_lang_label(lang),
                        "pre_2018": vals.get("pre_2018", 0.0),
                        "era_2023": vals.get("2023_2026", 0.0),
                    }
                )

            ly_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        m.{lang_col},
                        SUM(a.ai_commits_in_month)::BIGINT AS ai_c,
                        SUM(a.total_commits)::BIGINT AS total_c,
                        ROUND(100.0 * SUM(a.ai_commits_in_month) / NULLIF(SUM(a.total_commits), 0), 2) AS ai_pct
                    FROM '{ai_posix}' a
                    JOIN '{meta_posix}' m ON a.repo_id = m.repo_id
                    WHERE a.snapshot_date >= '{b_start}' AND a.snapshot_date <= '{b_end}'
                    GROUP BY m.{lang_col}
                    ORDER BY ai_c DESC
                    """
                ).fetchall(),
            )
            for r in ly_rows:
                lang_year.append(
                    {
                        "language": generate_quarterly_report.format_lang_label(lang := _as_str(r[0])),
                        "ai_commits": _as_int(r[1]),
                        "total_commits": _as_int(r[2]),
                        "ai_pct": _as_float(r[3]),
                    }
                )

    return {
        "monthly": monthly,
        "agents": agents,
        "hygiene": hygiene,
        "lang_era": lang_era,
        "lang_year": lang_year,
    }


def load_hypotheses(warehouse_dir: Path) -> list[JsonDict]:
    """Load and normalize H1-H6 hypothesis test results from ``hypothesis_results.json``."""
    hyp_path = warehouse_dir / "hypothesis_results.json"
    if not hyp_path.exists():
        from scripts import evaluate_hypotheses

        _ = evaluate_hypotheses.evaluate_hypotheses(warehouse_dir=warehouse_dir, output_path=hyp_path)
    raw = cast(JsonDict, json.loads(hyp_path.read_text(encoding="utf-8")))
    items = raw.get("hypotheses", [])
    if not isinstance(items, list):
        return []
    normalized: list[JsonDict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        verdict = _as_str(item.get("verdict"))
        effect_label = _as_str(item.get("effect_label"))
        effect_size = round(_as_float(item.get("effect_size")), 4)
        group_a = _as_str(item.get("group_a"))
        group_b = _as_str(item.get("group_b"))
        normalized.append(
            {
                "id": _as_str(item.get("id")),
                "question": _as_str(item.get("question")),
                "answer": "Yes" if verdict == "Supported" else "No",
                "verdict": verdict,
                "magnitude": f"{effect_label} = {effect_size:+.4f}",
                "metric_name": effect_label,
                "effect_size": effect_size,
                "p_adj": _as_float(item.get("p_adj")),
                "n_left": _as_int(item.get("n_a")),
                "n_right": _as_int(item.get("n_b")),
                "h0": _as_str(item.get("null_hypothesis")),
                "h1": f"{group_a} vs {group_b} differs ({effect_label} != 0)",
                "method": _as_str(item.get("test")),
            }
        )
    return normalized


def build_telemetry_payload(warehouse_dir: Path, year: int) -> JsonDict:
    """Build the compact ``telemetry.json`` payload from warehouse metrics."""
    wrapped = fetch_wrapped_metrics(warehouse_dir, year)
    ai_raw = fetch_ai_commit_metrics(warehouse_dir, year)
    hypotheses = load_hypotheses(warehouse_dir)

    languages_raw = cast(list[JsonDict], wrapped.get("languages_yoy", []))
    language_shifts: list[JsonDict] = [
        {
            "language": _as_str(item.get("language")),
            "share_prev": _as_float(item.get("share_a_pct")),
            "share_curr": _as_float(item.get("share_b_pct")),
            "delta_pp": _as_float(item.get("share_delta_pp")),
            "outlier_note": "",
        }
        for item in languages_raw
    ]

    bot_a = cast(list[float], wrapped.get("bot_a", []))
    bot_b = cast(list[float], wrapped.get("bot_b", []))
    bot_share_monthly: list[JsonDict] = [
        {
            "month": MONTH_NAMES[idx] if idx < len(MONTH_NAMES) else f"M{idx + 1}",
            "prev_pct": bot_a[idx] if idx < len(bot_a) else 0.0,
            "curr_pct": bot_b[idx] if idx < len(bot_b) else 0.0,
        }
        for idx in range(max(len(bot_a), len(bot_b), len(MONTH_NAMES)))
    ]
    bot_share_avg: JsonDict = {
        "prev_avg": round(sum(bot_a) / len(bot_a), 3) if bot_a else 0.0,
        "curr_avg": round(sum(bot_b) / len(bot_b), 3) if bot_b else 0.0,
    }

    ret_a = cast(dict[str, float], wrapped.get("ret_a", {}))
    ret_b = cast(dict[str, float], wrapped.get("ret_b", {}))
    ret_counts_a = cast(dict[str, int], wrapped.get("ret_counts_a", {}))
    ret_counts_b = cast(dict[str, int], wrapped.get("ret_counts_b", {}))
    retention_by_size: list[JsonDict] = [
        {
            "tier": tier,
            "prev_repos": ret_counts_a.get(tier, 0),
            "prev_pct": ret_a.get(tier, 0.0),
            "curr_repos": ret_counts_b.get(tier, 0),
            "curr_pct": ret_b.get(tier, 0.0),
        }
        for tier in SIZE_TIER_ORDER
    ]

    top_packages_raw = cast(list[JsonDict], wrapped.get("top_packages", []))
    top_packages: list[JsonDict] = [
        {
            "ecosystem": _as_str(item.get("ecosystem")),
            "package": _as_str(item.get("package")),
            "repos_curr": _as_int(item.get("repos_b")),
        }
        for item in top_packages_raw
    ]

    movers_raw = cast(list[JsonDict], wrapped.get("package_movers", []))
    package_movers: list[JsonDict] = [
        {
            "ecosystem": _as_str(item.get("ecosystem")),
            "package": _as_str(item.get("package")),
            "repos_prev": _as_int(item.get("repos_a")),
            "repos_curr": _as_int(item.get("repos_b")),
            "delta": _as_int(item.get("delta")),
        }
        for item in movers_raw
    ]

    raw_mig = cast(list[JsonDict], wrapped.get("stack_migrations", []))
    stack_migrations: dict[str, list[JsonDict]] = {}
    for spec_id, _, _, _, _, panels in ECOSYSTEM_MIGRATION_SPECS:
        eco_key = _ECOSYSTEM_KEY_MAP[spec_id]
        eco_pkgs = [pkg for _, entries in panels for pkg, _, _ in entries]
        eco_series: list[JsonDict] = []
        for row in raw_mig:
            entry: JsonDict = {"snap_year": _as_int(row.get("snap_year"))}
            for pkg in eco_pkgs:
                entry[pkg] = _as_int(row.get(pkg))
            eco_series.append(entry)
        stack_migrations[eco_key] = eco_series

    bloat_raw = cast(list[JsonDict], wrapped.get("dependency_bloat", []))
    dependency_bloat: list[JsonDict] = [
        {
            "snap_year": _as_int(item.get("snap_year")),
            "median_pkgs": _as_float(item.get("median_packages_per_repo")),
            "mean_pkgs": _as_float(item.get("avg_packages_per_repo")),
        }
        for item in bloat_raw
    ]

    ai_telemetry: JsonDict = {
        "monthly_surge": [],
        "agents_share": [],
        "hygiene_by_tier": [],
        "by_language_era": [],
        "by_language_year": [],
    }
    if ai_raw is not None:
        monthly_raw = cast(list[JsonDict], ai_raw.get("monthly", []))
        agents_raw = cast(list[JsonDict], ai_raw.get("agents", []))
        hygiene_raw = cast(dict[str, JsonDict], ai_raw.get("hygiene", {}))
        lang_era_raw = cast(list[JsonDict], ai_raw.get("lang_era", []))
        lang_year_raw = cast(list[JsonDict], ai_raw.get("lang_year", []))

        ai_telemetry = {
            "monthly_surge": [
                {
                    "month": _as_str(m.get("ym")),
                    "coauthor_pct": _as_float(m.get("co_pct")),
                    "autonomous_bot_pct": _as_float(m.get("bot_pct")),
                }
                for m in monthly_raw
            ],
            "agents_share": [
                {
                    "agent": _as_str(a.get("family")),
                    "commits": _as_int(a.get("commits")),
                    "share_pct": _as_float(a.get("share_pct")),
                }
                for a in agents_raw
            ],
            "hygiene_by_tier": [
                {
                    "tier": tier,
                    "burst_5m_pct": _as_float(vals.get("burst_pct")),
                    "conventional_pct": _as_float(vals.get("conv_pct")),
                    "weekend_pct": _as_float(vals.get("wknd_pct")),
                    "explicit_revert_pct": _as_float(vals.get("rev_pct")),
                }
                for tier, vals in sorted(hygiene_raw.items())
            ],
            "by_language_era": [
                {
                    "language": _as_str(le.get("language")),
                    "pre_2018_pct": _as_float(le.get("pre_2018")),
                    "ai_era_pct": _as_float(le.get("era_2023")),
                }
                for le in lang_era_raw
            ],
            "by_language_year": [
                {
                    "language": _as_str(ly.get("language")),
                    "ai_commits": _as_int(ly.get("ai_commits")),
                    "ai_share_pct": _as_float(ly.get("ai_pct")),
                }
                for ly in lang_year_raw
            ],
        }

    return {
        "window": {
            "prev_label": str(year - 1),
            "curr_label": str(year),
            "matched_repos": _as_int(wrapped.get("matched_repo_count")),
        },
        "language_shifts": language_shifts,
        "bot_share_monthly": bot_share_monthly,
        "bot_share_avg": bot_share_avg,
        "retention_by_size": retention_by_size,
        "top_packages": top_packages,
        "package_movers": package_movers,
        "stack_migrations": stack_migrations,
        "dependency_bloat": dependency_bloat,
        "hypotheses": hypotheses,
        "ai_telemetry": ai_telemetry,
    }
