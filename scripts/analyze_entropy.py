"""Statistical and survival analysis for code half-life and entropy."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import cast

import duckdb

try:
    from scripts.freeze_base_sample import load_base_sample_ids
except ModuleNotFoundError:
    from freeze_base_sample import load_base_sample_ids

JsonDict = dict[str, object]

CATEGORIES_OF_INTEREST = ("source", "test", "docs", "config_ci")


def _month_index(snapshot_date: str) -> int:
    year_str, month_str = snapshot_date.split("-", 1)
    return int(year_str) * 12 + int(month_str)


def estimate_half_life_months(curve: list[dict[str, float | int]]) -> float | None:
    """Estimate code half-life (months) via linear interpolation where ``S(t) = 0.50``.

    Returns ``None`` if the curve is right-censored (never drops below ``0.50``).

    :param curve: Chronologically ordered survival points with ``age_months`` and ``survival``.
    """
    if not curve:
        return None
    prev_age = float(curve[0]["age_months"])
    prev_surv = float(curve[0]["survival"])
    if prev_surv <= 0.5:
        return prev_age

    for point in curve[1:]:
        curr_age = float(point["age_months"])
        curr_surv = float(point["survival"])
        if curr_surv <= 0.5:
            if math.isclose(prev_surv, curr_surv):
                return curr_age
            frac = (prev_surv - 0.5) / (prev_surv - curr_surv)
            return round(prev_age + frac * (curr_age - prev_age), 4)
        prev_age = curr_age
        prev_surv = curr_surv
    return None


def mann_whitney_u_pvalue(group_a: list[float], group_b: list[float]) -> float | None:
    """Compute a two-sided Mann-Whitney U p-value using normal approximation with tie correction.

    :param group_a: Numeric observations in the first sample.
    :param group_b: Numeric observations in the second sample.
    """
    n1 = len(group_a)
    n2 = len(group_b)
    if n1 == 0 or n2 == 0:
        return None

    combined = sorted([(val, 0) for val in group_a] + [(val, 1) for val in group_b], key=lambda item: item[0])
    rank_sum_a = 0.0
    tie_correction_sum = 0.0
    idx = 0
    total = len(combined)

    while idx < total:
        end = idx + 1
        while end < total and math.isclose(combined[end][0], combined[idx][0]):
            end += 1
        avg_rank = (idx + 1 + end) / 2.0
        tie_count = end - idx
        if tie_count > 1:
            tie_correction_sum += tie_count**3 - tie_count
        for pos in range(idx, end):
            if combined[pos][1] == 0:
                rank_sum_a += avg_rank
        idx = end

    u_a = rank_sum_a - (n1 * (n1 + 1)) / 2.0
    u_b = (n1 * n2) - u_a
    u_stat = min(u_a, u_b)
    mean_u = (n1 * n2) / 2.0
    n_total = n1 + n2
    tie_factor = 1.0 - (tie_correction_sum / (n_total**3 - n_total)) if n_total > 1 else 1.0
    variance_u = (n1 * n2 * (n_total + 1) / 12.0) * max(tie_factor, 0.0)
    if variance_u <= 0.0:
        return 1.0

    z_score = abs(u_stat - mean_u) / math.sqrt(variance_u)
    p_value = math.erfc(z_score / math.sqrt(2.0))
    return round(min(max(p_value, 0.0), 1.0), 6)


def _build_survival_curve(
    cohort_series: list[list[tuple[int, int]]],
) -> tuple[list[dict[str, float | int]], list[float]]:
    by_age: dict[int, list[float]] = defaultdict(list)
    per_series_half_lives: list[float] = []

    for series in cohort_series:
        if len(series) < 2:
            continue
        sorted_series = sorted(series, key=lambda item: item[0])
        base_month, base_lines = sorted_series[0]
        if base_lines <= 0:
            continue
        single_curve: list[dict[str, float | int]] = []
        for month_idx, lines in sorted_series:
            age = month_idx - base_month
            if age < 0:
                continue
            surv = min(max(lines / base_lines, 0.0), 1.0)
            by_age[age].append(surv)
            single_curve.append({"age_months": age, "survival": round(surv, 6), "n_cohorts": 1})
        hl = estimate_half_life_months(single_curve)
        if hl is not None:
            per_series_half_lives.append(hl)

    curve: list[dict[str, float | int]] = []
    for age in sorted(by_age):
        vals = by_age[age]
        curve.append(
            {
                "age_months": age,
                "survival": round(statistics.mean(vals), 6),
                "median_survival": round(statistics.median(vals), 6),
                "n_cohorts": len(vals),
            }
        )
    return curve, per_series_half_lives


def _summarize_cohort_group(cohort_series: list[list[tuple[int, int]]]) -> JsonDict:
    curve, per_series_hl = _build_survival_curve(cohort_series)
    curve_hl = estimate_half_life_months(curve)
    s12 = next((float(pt["survival"]) for pt in curve if pt["age_months"] == 12), None)
    s24 = next((float(pt["survival"]) for pt in curve if pt["age_months"] == 24), None)
    return {
        "n_series": len(cohort_series),
        "half_life_months": curve_hl,
        "median_repo_half_life_months": round(statistics.median(per_series_hl), 4) if per_series_hl else None,
        "survival_12m": s12,
        "survival_24m": s24,
        "curve": curve,
    }


def _register_base_sample_table(
    connection: duckdb.DuckDBPyConnection,
    repo_ids: set[str] | None,
) -> bool:
    if repo_ids is None:
        return False
    _ = connection.execute("CREATE OR REPLACE TEMP TABLE base_sample_ids (repo_id VARCHAR)")
    _ = connection.executemany(
        "INSERT INTO base_sample_ids VALUES (?)",
        [(repo_id,) for repo_id in sorted(repo_ids)],
    )
    return True


def _fetch_cohort_rows(
    connection: duckdb.DuckDBPyConnection,
    snapshots_path: Path,
    activity_path: Path | None,
    exclude_bulk: bool,
    has_base_sample: bool = False,
    max_snapshot_date: str | None = None,
) -> list[tuple[str, str, str, int, int, int]]:
    bulk_join = ""
    bulk_where = ""
    if exclude_bulk and activity_path is not None and activity_path.exists():
        bulk_join = (
            f"LEFT JOIN '{activity_path.as_posix()}' a ON s.repo_id = a.repo_id AND s.snapshot_date = a.snapshot_date"
        )
        bulk_where = "AND COALESCE(a.is_bulk_event_suspected, FALSE) = FALSE"
    sample_where = "AND s.repo_id IN (SELECT repo_id FROM base_sample_ids)" if has_base_sample else ""
    max_where = f"AND s.snapshot_date <= '{max_snapshot_date}'" if max_snapshot_date else ""

    query = f"""
        SELECT
            s.repo_id,
            s.file_category,
            s.language,
            s.author_year,
            s.snapshot_date,
            SUM(s.line_count)::BIGINT AS lines
        FROM '{snapshots_path.as_posix()}' s
        {bulk_join}
        WHERE s.file_category IN ('source', 'test', 'docs', 'config_ci')
          AND CAST(substr(s.snapshot_date, 1, 4) AS INTEGER) >= s.author_year
          {bulk_where}
          {sample_where}
          {max_where}
        GROUP BY s.repo_id, s.file_category, s.language, s.author_year, s.snapshot_date
        ORDER BY s.repo_id, s.file_category, s.author_year, s.snapshot_date
    """
    raw_rows = connection.execute(query).fetchall()
    return [
        (
            cast(str, row[0]),
            cast(str, row[1]),
            cast(str, row[2]),
            cast(int, row[3]),
            _month_index(cast(str, row[4])),
            cast(int, row[5]),
        )
        for row in raw_rows
    ]


def _group_series(
    rows: list[tuple[str, str, str, int, int, int]],
) -> tuple[
    dict[str, dict[tuple[str, int], dict[int, int]]],
    dict[str, dict[tuple[str, int], dict[int, int]]],
]:
    by_category: dict[str, dict[tuple[str, int], dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
    by_language: dict[str, dict[tuple[str, int], dict[int, int]]] = defaultdict(lambda: defaultdict(dict))

    for repo_id, category, language, author_year, month_idx, lines in rows:
        cat_map = by_category[category][(repo_id, author_year)]
        cat_map[month_idx] = cat_map.get(month_idx, 0) + lines
        if category == "source":
            lang_map = by_language[language][(repo_id, author_year)]
            lang_map[month_idx] = lang_map.get(month_idx, 0) + lines

    return by_category, by_language


def _compute_effective_age_timeseries(
    connection: duckdb.DuckDBPyConnection,
    snapshots_path: Path,
    has_base_sample: bool = False,
    max_snapshot_date: str | None = None,
) -> list[JsonDict]:
    sample_where = "AND repo_id IN (SELECT repo_id FROM base_sample_ids)" if has_base_sample else ""
    max_where = f"AND snapshot_date <= '{max_snapshot_date}'" if max_snapshot_date else ""
    rows = connection.execute(
        f"""
        SELECT
            snapshot_date,
            SUM((CAST(substr(snapshot_date, 1, 4) AS DOUBLE) - author_year) * line_count)
                / NULLIF(SUM(line_count), 0) AS mean_age_years,
            SUM(line_count)::BIGINT AS total_source_lines
        FROM '{snapshots_path.as_posix()}'
        WHERE file_category = 'source'
          {sample_where}
          {max_where}
        GROUP BY snapshot_date
        ORDER BY snapshot_date
        """
    ).fetchall()
    return [
        {
            "snapshot_date": cast(str, row[0]),
            "mean_age_years": round(cast(float, row[1]), 4) if row[1] is not None else 0.0,
            "total_source_lines": cast(int, row[2]),
        }
        for row in rows
    ]


def analyze_entropy(
    warehouse_dir: Path | None = None,
    output_path: Path | None = None,
    base_sample_path: Path | None = None,
    max_snapshot_date: str | None = None,
) -> JsonDict:
    """Run cohort survival, half-life, era comparison, and sensitivity analysis.

    :param warehouse_dir: Directory containing ``snapshots.parquet`` and ``snapshot_activity.parquet``.
    :param output_path: Optional path to write ``entropy_analysis.json``.
    :param base_sample_path: Optional path to ``samples/base_sample.json`` to filter longitudinal cohorts.
    :param max_snapshot_date: Optional inclusive ``YYYY-MM`` upper bound for historical quarter reconstruction.
    """
    resolved_dir = warehouse_dir or Path("warehouse")
    snapshots_path = resolved_dir / "snapshots.parquet"
    activity_path = resolved_dir / "snapshot_activity.parquet"
    if not snapshots_path.exists():
        raise FileNotFoundError(f"Missing required Parquet table: {snapshots_path}")

    sample_ids: set[str] | None = None
    sample_meta: JsonDict | None = None
    if base_sample_path is not None:
        sample_ids, sample_meta = load_base_sample_ids(base_sample_path)

    with duckdb.connect() as conn:
        has_base_sample = _register_base_sample_table(conn, sample_ids)
        all_rows = _fetch_cohort_rows(
            conn,
            snapshots_path,
            activity_path,
            exclude_bulk=False,
            has_base_sample=has_base_sample,
            max_snapshot_date=max_snapshot_date,
        )
        clean_rows = _fetch_cohort_rows(
            conn,
            snapshots_path,
            activity_path,
            exclude_bulk=True,
            has_base_sample=has_base_sample,
            max_snapshot_date=max_snapshot_date,
        )
        age_series = _compute_effective_age_timeseries(
            conn,
            snapshots_path,
            has_base_sample=has_base_sample,
            max_snapshot_date=max_snapshot_date,
        )
        where_clauses = []
        if has_base_sample:
            where_clauses.append("repo_id IN (SELECT repo_id FROM base_sample_ids)")
        if max_snapshot_date:
            where_clauses.append(f"snapshot_date <= '{max_snapshot_date}'")
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        present_repos_row = conn.execute(
            f"""
            SELECT COUNT(DISTINCT repo_id)::BIGINT
            FROM '{snapshots_path.as_posix()}'
            {where_sql}
            """
        ).fetchone()
        present_repos = int(present_repos_row[0]) if present_repos_row else 0

    all_by_cat, all_by_lang = _group_series(all_rows)
    clean_by_cat, _ = _group_series(clean_rows)

    source_all_series = [sorted(m.items()) for m in all_by_cat["source"].values()]
    source_clean_series = [sorted(m.items()) for m in clean_by_cat["source"].values()]

    overall_source = _summarize_cohort_group(source_all_series)
    overall_source_clean = _summarize_cohort_group(source_clean_series)

    pre_llm_series = [sorted(m.items()) for (_, yr), m in all_by_cat["source"].items() if 2019 <= yr <= 2022]
    ai_era_series = [sorted(m.items()) for (_, yr), m in all_by_cat["source"].items() if 2023 <= yr <= 2026]
    pre_llm_summary = _summarize_cohort_group(pre_llm_series)
    ai_era_summary = _summarize_cohort_group(ai_era_series)
    _, pre_hl_list = _build_survival_curve(pre_llm_series)
    _, ai_hl_list = _build_survival_curve(ai_era_series)
    era_p_value = mann_whitney_u_pvalue(pre_hl_list, ai_hl_list)

    by_category_summary: dict[str, JsonDict] = {
        cat: _summarize_cohort_group([sorted(m.items()) for m in all_by_cat[cat].values()])
        for cat in CATEGORIES_OF_INTEREST
    }
    by_language_summary: dict[str, JsonDict] = {
        lang: _summarize_cohort_group([sorted(m.items()) for m in series_map.values()])
        for lang, series_map in sorted(all_by_lang.items())
    }

    hl_all = cast(float | None, overall_source["half_life_months"])
    hl_clean = cast(float | None, overall_source_clean["half_life_months"])
    hl_delta = round(hl_clean - hl_all, 4) if hl_all is not None and hl_clean is not None else None

    result: JsonDict = {
        "overall_source": overall_source,
        "pre_llm_vs_ai_era": {
            "pre_llm_2019_2022": pre_llm_summary,
            "ai_era_2023_2026": ai_era_summary,
            "half_life_pvalue": era_p_value,
        },
        "by_category": by_category_summary,
        "by_language": by_language_summary,
        "effective_age_timeseries": age_series,
        "bulk_sensitivity": {
            "all_months": overall_source,
            "excluding_bulk_months": overall_source_clean,
            "delta_half_life_months": hl_delta,
        },
    }
    if sample_meta is not None and sample_ids is not None:
        result["base_sample"] = {
            "base_sample_id": sample_meta.get("base_sample_id", "base_sample"),
            "base_sample_sha256": sample_meta.get("base_sample_sha256", ""),
            "expected_repos": len(sample_ids),
            "present_snapshot_repos": present_repos,
        }

    target_out = output_path or (resolved_dir / "entropy_analysis.json")
    target_out.parent.mkdir(parents=True, exist_ok=True)
    _ = target_out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for entropy and survival analysis.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Compute code survival curves, half-life, and era comparisons.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--output", type=Path, default=None)
    _ = parser.add_argument(
        "--base-sample",
        type=Path,
        default=None,
        help="Optional path to samples/base_sample.json to restrict cohorts to the fixed longitudinal sample.",
    )
    _ = parser.add_argument(
        "--max-snapshot",
        type=str,
        default=None,
        help="Optional inclusive YYYY-MM upper bound for historical quarter reconstruction (e.g. 2025-12).",
    )
    return parser.parse_args(argv)


def main() -> int:
    """Run the statistical and survival analysis CLI."""
    args = parse_args()
    try:
        result = analyze_entropy(
            warehouse_dir=cast(Path, args.warehouse_dir),
            output_path=cast(Path | None, args.output),
            base_sample_path=cast(Path | None, args.base_sample),
            max_snapshot_date=cast(str | None, args.max_snapshot),
        )
    except (FileNotFoundError, duckdb.Error) as error:
        print(f"[FAIL] Entropy analysis failed: {error}", file=sys.stderr)
        return 1

    overall = cast(JsonDict, result["overall_source"])
    print(f"[OK]   Source half-life: {overall['half_life_months']} months (series={overall['n_series']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
