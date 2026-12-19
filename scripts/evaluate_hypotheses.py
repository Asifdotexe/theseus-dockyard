"""Evaluate confirmatory codebase hypotheses (H1-H6) on the Theseus Parquet warehouse."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import analyze_entropy, freeze_base_sample

JsonDict = dict[str, object]

MIN_GROUP_N = 5
ALPHA = 0.05

STATIC_LANGUAGES: frozenset[str] = frozenset(
    {"rust", "go", "c", "cpp", "java", "csharp", "typescript", "kotlin", "swift", "scala"}
)
DYNAMIC_LANGUAGES: frozenset[str] = frozenset(
    {"python", "javascript", "ruby", "php", "perl", "lua", "r", "shell", "powershell"}
)


def _average_ranks(values: list[float]) -> list[float]:
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda item: item[1])
    ranks = [0.0] * n
    idx = 0
    while idx < n:
        end = idx + 1
        while end < n and indexed[end][1] == indexed[idx][1]:
            end += 1
        avg_rank = (idx + 1 + end) / 2.0
        for pos in range(idx, end):
            ranks[indexed[pos][0]] = avg_rank
        idx = end
    return ranks


def cliffs_delta(group_a: list[float], group_b: list[float]) -> float | None:
    """Compute Cliff's delta effect size in [-1.0, 1.0] for group_a vs. group_b."""
    if not group_a or not group_b:
        return None
    gt = 0
    lt = 0
    for a in group_a:
        for b in group_b:
            if a > b:
                gt += 1
            elif a < b:
                lt += 1
    return (gt - lt) / (len(group_a) * len(group_b))


def spearman_correlation(xs: list[float], ys: list[float]) -> tuple[float | None, float | None]:
    """Compute Spearman rank correlation rho and two-sided Fisher-z p-value."""
    if len(xs) != len(ys) or len(xs) < MIN_GROUP_N:
        return None, None
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    mx = statistics.mean(rx)
    my = statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    den_x = math.sqrt(sum((a - mx) ** 2 for a in rx))
    den_y = math.sqrt(sum((b - my) ** 2 for b in ry))
    if den_x == 0.0 or den_y == 0.0:
        return 0.0, 1.0
    rho = max(min(num / (den_x * den_y), 1.0), -1.0)
    if abs(rho) >= 0.999999:
        return rho, 0.0
    n = len(xs)
    z = math.atanh(rho) * math.sqrt(max(n - 3, 1))
    p_val = math.erfc(abs(z) / math.sqrt(2.0))
    return rho, min(max(p_val, 0.0), 1.0)


def wilcoxon_signed_rank(diffs: list[float]) -> tuple[float | None, float | None, float | None]:
    """Compute matched-pairs rank-biserial r, median diff, and two-sided Wilcoxon p-value."""
    med_diff = statistics.median(diffs) if diffs else None
    nonzero = [d for d in diffs if d != 0.0]
    if len(nonzero) < MIN_GROUP_N:
        return None, med_diff, None
    ranks = _average_ranks([abs(d) for d in nonzero])
    w_plus = sum(rank for d, rank in zip(nonzero, ranks, strict=True) if d > 0.0)
    n = len(nonzero)
    total_rank_sum = n * (n + 1) / 2.0
    rank_biserial_r = (2.0 * w_plus / total_rank_sum) - 1.0 if total_rank_sum > 0.0 else 0.0
    mean_w = n * (n + 1) / 4.0
    std_w = math.sqrt(n * (n + 1) * (2 * n + 1) / 24.0)
    if std_w == 0.0:
        return rank_biserial_r, med_diff, 1.0
    z = (w_plus - mean_w) / std_w
    p_val = math.erfc(abs(z) / math.sqrt(2.0))
    return rank_biserial_r, med_diff, min(max(p_val, 0.0), 1.0)


def holm_bonferroni(p_values: list[float | None]) -> list[float | None]:
    """Apply step-down Holm-Bonferroni correction across testable hypotheses."""
    indexed = [(idx, p) for idx, p in enumerate(p_values) if p is not None]
    adjusted: list[float | None] = [None] * len(p_values)
    if not indexed:
        return adjusted
    indexed.sort(key=lambda item: item[1])
    m = len(indexed)
    running_max = 0.0
    for rank_idx, (orig_idx, raw_p) in enumerate(indexed):
        scaled = min(1.0, max(0.0, raw_p * (m - rank_idx)))
        running_max = max(running_max, scaled)
        adjusted[orig_idx] = running_max
    return adjusted


def _series_12m_survival(series: list[tuple[int, int]]) -> float | None:
    if len(series) < 2:
        return None
    sorted_series = sorted(series, key=lambda item: item[0])
    base_month, base_lines = sorted_series[0]
    if base_lines <= 0:
        return None
    by_age = {month_idx - base_month: min(max(lines / base_lines, 0.0), 1.0) for month_idx, lines in sorted_series}
    for candidate_age in (12, 11, 13):
        if candidate_age in by_age:
            return by_age[candidate_age]
    return None


def _verdict(p_adj: float | None, effect: float | None) -> str:
    if p_adj is None or effect is None:
        return "Insufficient Data"
    if p_adj < ALPHA:
        return "Supported"
    return "Null Retained"


def _two_group_hypothesis(
    *,
    hyp_id: str,
    question: str,
    null_hypothesis: str,
    test_name: str,
    group_a_label: str,
    group_b_label: str,
    group_a: list[float],
    group_b: list[float],
) -> JsonDict:
    if len(group_a) < MIN_GROUP_N or len(group_b) < MIN_GROUP_N:
        return {
            "id": hyp_id,
            "question": question,
            "null_hypothesis": null_hypothesis,
            "test": test_name,
            "group_a": group_a_label,
            "group_b": group_b_label,
            "n_a": len(group_a),
            "n_b": len(group_b),
            "median_a": round(statistics.median(group_a), 4) if group_a else None,
            "median_b": round(statistics.median(group_b), 4) if group_b else None,
            "effect_label": "Cliff's delta",
            "effect_size": None,
            "p_raw": None,
            "p_adj": None,
            "verdict": "Insufficient Data",
        }
    p_raw = analyze_entropy.mann_whitney_u_pvalue(group_a, group_b)
    delta = cliffs_delta(group_a, group_b)
    return {
        "id": hyp_id,
        "question": question,
        "null_hypothesis": null_hypothesis,
        "test": test_name,
        "group_a": group_a_label,
        "group_b": group_b_label,
        "n_a": len(group_a),
        "n_b": len(group_b),
        "median_a": round(statistics.median(group_a), 4),
        "median_b": round(statistics.median(group_b), 4),
        "effect_label": "Cliff's delta",
        "effect_size": round(delta, 4) if delta is not None else None,
        "p_raw": round(p_raw, 6) if p_raw is not None else None,
        "p_adj": None,
        "verdict": "Pending",
    }


def evaluate_hypotheses(
    warehouse_dir: Path,
    base_sample_path: Path | None = None,
    output_path: Path | None = None,
) -> JsonDict:
    """Run confirmatory hypotheses H1-H6 on the Parquet warehouse and optionally save JSON."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        active_dir = warehouse_dir
        base_sample_meta: JsonDict | None = None
        if base_sample_path is not None:
            filtered_dir = Path(tmp_dir) / "filtered_warehouse"
            base_sample_meta = freeze_base_sample.prepare_filtered_warehouse(
                warehouse_dir, base_sample_path, filtered_dir
            )
            active_dir = filtered_dir

        snapshots_path = active_dir / "snapshots.parquet"
        activity_path = active_dir / "snapshot_activity.parquet"
        if not snapshots_path.exists():
            raise FileNotFoundError(f"Missing snapshots.parquet at {snapshots_path}")

        with duckdb.connect() as conn:
            cohort_rows = analyze_entropy._fetch_cohort_rows(  # pyright: ignore[reportPrivateUsage]
                conn,
                snapshots_path,
                activity_path if activity_path.exists() else None,
                exclude_bulk=True,
                has_base_sample=False,
            )

            # Repo start-of-observation source line totals for size tiers (H4)
            size_rows = conn.execute(
                f"""
                WITH per_repo_month AS (
                    SELECT repo_id, snapshot_date, SUM(line_count)::BIGINT AS source_lines
                    FROM '{snapshots_path.as_posix()}'
                    WHERE file_category = 'source'
                    GROUP BY repo_id, snapshot_date
                ),
                first_month AS (
                    SELECT repo_id, MIN(snapshot_date) AS first_date
                    FROM per_repo_month
                    GROUP BY repo_id
                )
                SELECT p.repo_id, p.source_lines
                FROM per_repo_month p
                JOIN first_month f ON p.repo_id = f.repo_id AND p.snapshot_date = f.first_date
                """
            ).fetchall()
            repo_initial_lines: dict[str, int] = {cast(str, r[0]): int(cast(int, r[1])) for r in size_rows}

            # Activity summaries for H3 (unique authors) and H6 (bot ratio)
            repo_median_authors: dict[str, float] = {}
            repo_bot_share: dict[str, float] = {}
            if activity_path.exists():
                act_rows = conn.execute(
                    f"""
                    SELECT
                        repo_id,
                        MEDIAN(unique_authors_in_month)::DOUBLE AS med_authors,
                        SUM(bot_commits_in_month)::DOUBLE / NULLIF(SUM(commits_in_month), 0) AS bot_share
                    FROM '{activity_path.as_posix()}'
                    WHERE COALESCE(is_bulk_event_suspected, FALSE) = FALSE
                    GROUP BY repo_id
                    """
                ).fetchall()
                for row in act_rows:
                    rid = cast(str, row[0])
                    if row[1] is not None:
                        repo_median_authors[rid] = float(cast(float, row[1]))
                    if row[2] is not None:
                        repo_bot_share[rid] = float(cast(float, row[2]))

    # Group by (repo_id, category, language, author_year)
    grouped: dict[tuple[str, str, str, int], list[tuple[int, int]]] = defaultdict(list)
    for repo_id, cat, lang, author_year, month_idx, line_count in cohort_rows:
        grouped[(repo_id, cat, lang, author_year)].append((month_idx, line_count))

    pre_llm_12m: list[float] = []
    ai_era_12m: list[float] = []
    repo_source_12m: dict[str, list[float]] = defaultdict(list)
    repo_scaffold_12m: dict[str, list[float]] = defaultdict(list)
    static_12m: list[float] = []
    dynamic_12m: list[float] = []

    for (repo_id, cat, lang, author_year), series in grouped.items():
        surv_12m = _series_12m_survival(series)
        if surv_12m is None:
            continue
        if cat == "source":
            repo_source_12m[repo_id].append(surv_12m)
            if 2019 <= author_year <= 2022:
                pre_llm_12m.append(surv_12m)
            elif 2023 <= author_year <= 2026:
                ai_era_12m.append(surv_12m)
            lang_norm = lang.lower()
            if lang_norm in STATIC_LANGUAGES:
                static_12m.append(surv_12m)
            elif lang_norm in DYNAMIC_LANGUAGES:
                dynamic_12m.append(surv_12m)
        elif cat in ("test", "config_ci"):
            repo_scaffold_12m[repo_id].append(surv_12m)

    repo_mean_source = {rid: statistics.mean(vals) for rid, vals in repo_source_12m.items()}
    repo_mean_scaffold = {rid: statistics.mean(vals) for rid, vals in repo_scaffold_12m.items()}

    # H1: Pre-LLM vs AI-Era matched 12m survival
    h1 = _two_group_hypothesis(
        hyp_id="H1",
        question="Does AI-era code (2023-2026) turn over faster than pre-LLM code (2019-2022)?",
        null_hypothesis="Matched 12m source survival does not differ between 2019-2022 and 2023-2026 cohorts.",
        test_name="Mann-Whitney U",
        group_a_label="Pre-LLM (2019-2022)",
        group_b_label="AI-Era (2023-2026)",
        group_a=pre_llm_12m,
        group_b=ai_era_12m,
    )

    # H2: Paired within-repo test+config_ci vs source 12m survival
    paired_repos = sorted(set(repo_mean_source) & set(repo_mean_scaffold))
    paired_diffs = [repo_mean_scaffold[rid] - repo_mean_source[rid] for rid in paired_repos]
    r_h2, med_diff, p_h2 = wilcoxon_signed_rank(paired_diffs)
    h2: JsonDict = {
        "id": "H2",
        "question": "Do test suites and CI configs outlast application source code?",
        "null_hypothesis": "Within repositories, test/config_ci 12m survival equals source 12m survival.",
        "test": "Wilcoxon signed-rank",
        "group_a": "test + config_ci",
        "group_b": "source",
        "n_a": len(paired_diffs),
        "n_b": len(paired_diffs),
        "median_a": round(statistics.median([repo_mean_scaffold[r] for r in paired_repos]), 4)
        if paired_repos
        else None,
        "median_b": round(statistics.median([repo_mean_source[r] for r in paired_repos]), 4) if paired_repos else None,
        "median_delta": round(med_diff, 4) if med_diff is not None else None,
        "effect_label": "Rank-biserial r",
        "effect_size": round(r_h2, 4) if r_h2 is not None and p_h2 is not None else None,
        "p_raw": round(p_h2, 6) if p_h2 is not None else None,
        "p_adj": None,
        "verdict": "Pending" if p_h2 is not None else "Insufficient Data",
    }

    # H3: Spearman correlation between median monthly authors and 12m source survival
    h3_repos = sorted(set(repo_mean_source) & set(repo_median_authors))
    rho_h3, p_h3 = spearman_correlation(
        [repo_median_authors[r] for r in h3_repos],
        [repo_mean_source[r] for r in h3_repos],
    )
    h3: JsonDict = {
        "id": "H3",
        "question": "Do repositories with larger contributor teams churn code faster?",
        "null_hypothesis": "Spearman rho = 0 between median monthly authors and 12m source survival.",
        "test": "Spearman rho",
        "group_a": "Authors/mo",
        "group_b": "12m survival",
        "n_a": len(h3_repos),
        "n_b": len(h3_repos),
        "median_a": round(statistics.median([repo_median_authors[r] for r in h3_repos]), 2) if h3_repos else None,
        "median_b": round(statistics.median([repo_mean_source[r] for r in h3_repos]), 4) if h3_repos else None,
        "effect_label": "Spearman rho",
        "effect_size": round(rho_h3, 4) if rho_h3 is not None and p_h3 is not None else None,
        "p_raw": round(p_h3, 6) if p_h3 is not None else None,
        "p_adj": None,
        "verdict": "Pending" if p_h3 is not None else "Insufficient Data",
    }

    # H4: Small (<10k) vs Large/Monorepo (>=100k) 12m source survival
    small_12m = [
        repo_mean_source[r] for r in repo_mean_source if r in repo_initial_lines and repo_initial_lines[r] < 10_000
    ]
    large_12m = [
        repo_mean_source[r] for r in repo_mean_source if r in repo_initial_lines and repo_initial_lines[r] >= 100_000
    ]
    h4 = _two_group_hypothesis(
        hyp_id="H4",
        question="Does code in large codebases (>=100k lines) survive longer than in small repos (<10k)?",
        null_hypothesis="12m source survival does not differ between Small (<10k) and Large/Monorepo (>=100k) repos.",
        test_name="Mann-Whitney U",
        group_a_label="Small (<10k)",
        group_b_label="Large (>=100k)",
        group_a=small_12m,
        group_b=large_12m,
    )

    # H5: Static vs Dynamic typing 12m source survival
    h5 = _two_group_hypothesis(
        hyp_id="H5",
        question="Do statically typed languages outlast dynamically typed languages?",
        null_hypothesis="12m source survival is identical for statically typed and dynamically typed cohorts.",
        test_name="Mann-Whitney U",
        group_a_label="Static",
        group_b_label="Dynamic",
        group_a=static_12m,
        group_b=dynamic_12m,
    )

    # H6: Bot commit share vs 12m source survival
    h6_repos = sorted(set(repo_mean_source) & set(repo_bot_share))
    rho_h6, p_h6 = spearman_correlation(
        [repo_bot_share[r] for r in h6_repos],
        [repo_mean_source[r] for r in h6_repos],
    )
    h6: JsonDict = {
        "id": "H6",
        "question": "Does higher automated bot commit share correlate with lower source survival?",
        "null_hypothesis": "Spearman rho = 0 between repo bot commit share and 12m source survival.",
        "test": "Spearman rho",
        "group_a": "Bot share",
        "group_b": "12m survival",
        "n_a": len(h6_repos),
        "n_b": len(h6_repos),
        "median_a": round(statistics.median([repo_bot_share[r] for r in h6_repos]), 4) if h6_repos else None,
        "median_b": round(statistics.median([repo_mean_source[r] for r in h6_repos]), 4) if h6_repos else None,
        "effect_label": "Spearman rho",
        "effect_size": round(rho_h6, 4) if rho_h6 is not None and p_h6 is not None else None,
        "p_raw": round(p_h6, 6) if p_h6 is not None else None,
        "p_adj": None,
        "verdict": "Pending" if p_h6 is not None else "Insufficient Data",
    }

    hypotheses = [h1, h2, h3, h4, h5, h6]
    raw_p_list = [cast(float | None, item["p_raw"]) for item in hypotheses]
    adj_p_list = holm_bonferroni(raw_p_list)
    for item, p_adj in zip(hypotheses, adj_p_list, strict=True):
        item["p_adj"] = round(p_adj, 6) if p_adj is not None else None
        item["verdict"] = _verdict(p_adj, cast(float | None, item["effect_size"]))

    result: JsonDict = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "alpha": ALPHA,
        "correction": "Holm-Bonferroni",
        "min_group_n": MIN_GROUP_N,
        "base_sample": base_sample_meta,
        "hypotheses": hypotheses,
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        _ = output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for hypothesis evaluation."""
    parser = argparse.ArgumentParser(description="Evaluate confirmatory hypotheses H1-H6 on Theseus warehouse.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument(
        "--base-sample",
        type=str,
        default=None,
        help="Optional base_sample.json path (defaults to samples/base_sample.json if present; 'none' for full).",
    )
    _ = parser.add_argument("--output-path", type=Path, default=None)
    return parser.parse_args(argv)


def main() -> int:
    """Run confirmatory hypothesis evaluation CLI."""
    args = parse_args()
    warehouse_dir = cast(Path, args.warehouse_dir)
    out_path = cast(Path | None, args.output_path) or (warehouse_dir / "hypothesis_results.json")
    base_sample = freeze_base_sample.resolve_base_sample_path(
        cast(str | None, args.base_sample),
        default_if_exists=True,
    )
    try:
        res = evaluate_hypotheses(warehouse_dir=warehouse_dir, base_sample_path=base_sample, output_path=out_path)
    except (FileNotFoundError, ValueError, duckdb.Error) as error:
        print(f"[FAIL] Hypothesis evaluation failed: {error}", file=sys.stderr)
        return 1

    print(f"[OK]   Wrote {out_path}")
    for hyp in cast(list[JsonDict], res["hypotheses"]):
        print(
            f"  {hyp['id']}: {hyp['verdict']} "
            + f"(effect={hyp['effect_size']}, p_adj={hyp['p_adj']}, n={hyp['n_a']}/{hyp['n_b']})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
