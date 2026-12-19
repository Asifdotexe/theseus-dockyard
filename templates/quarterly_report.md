---
layout: post
title: "The Theseus Index: Empirical Code Longevity & Churn ({{quarter_label}})"
author: Asif Sayyed
date: {{today_iso}}
excerpt: "{{excerpt_text}}"
tags:
  - yearly
  - theseus
---
<style>
.post-header h1 {
    font-size: 35px;
}
.post pre,
.post code {
    background-color: #EEEEFF;
    font-size: 13px; /* make code smaller for this post... */
}
</style>

<!-- TODO: Add the quarterly report banner image here (e.g., ![The Theseus Index: {{quarter_label}}]({{img_prefix}}/banner.png)) -->

## Abstract
Software codebases are constantly changing—teams ship features, swap libraries, and rewrite old modules—yet most engineering metrics only count commits rather than measuring how long individual lines of code actually survive. Knowing your codebase's **code half-life**, **code churn**, and **open-source dependency bloat** helps teams make smarter decisions about architecture, test investment, and AI tooling.

This {{quarter_label}} edition of **The Theseus Index** tracks **{{total_repos}} open-source repositories** ({{completed_repos}} completed, {{partial_repos}} partial) covering **{{source_millions}}M application source lines** ({{all_millions}}M total lines) from `{{min_date}}` to `{{max_date}}`. Across the corpus, the overall pooled code half-life is **{{overall_hl}} months** (median cohort half-life: **{{overall_med}} months**), while 2023-2026 AI-era cohorts reach 50% replacement in **{{ai_med}} months** compared to **{{pre_med}} months** for 2019-2022 pre-LLM cohorts {% sidenote "abstract-mw" %}Tested with a two-sided Mann-Whitney U rank-sum test (p = `{{p_val}}`).{% endsidenote %}.{{qoq_summary_line}}

## 1. Introduction
Active software changes continuously through bug fixes, refactors, dependency updates, and new features. Like the Ship of Theseus paradox, long-lived repositories keep their identity even as their original lines are replaced over time {% sidenote "ship-of-theseus" %}Project Theseus models each monthly repository snapshot as a set of line-age cohorts, measuring how quickly original lines are replaced over time.{% endsidenote %}. Measuring how long authored code lasts before it is edited or deleted gives teams concrete data on maintenance cost and **software survival curves**.

Project Theseus ([`Asifdotexe/theseus-dockyard`](https://github.com/Asifdotexe/theseus-dockyard), [`Asifdotexe/Theseus`](https://github.com/Asifdotexe/Theseus), and [`AsifSayyed/theseus-warehouse`](https://huggingface.co/datasets/AsifSayyed/theseus-warehouse)) analyzes {{total_repos}} active, non-fork, non-archived GitHub repositories across five language ecosystems (Python, TypeScript/JavaScript, Rust, Go, and C/C++/Java) and three repository creation eras (`pre_2018`, `2019_2022`, `2023_2026`) {{base_sample_note}}. For example, if a repository introduces 1,000 lines of Python in 2021 and 500 of those exact lines remain untouched in 2024 while 500 have been edited or deleted, that cohort has a 50% survival rate and a 36-month **code half-life**.

## 2. Methodology: Fair Longitudinal Tracking
### 2.1 Stratified Corpus & File Layers
To keep comparisons representative, repositories are sampled across five primary language groups and three creation eras (`pre_2018`, `2019_2022`, `2023_2026`), excluding forks, mirrors, and archived repositories. For each repository, `theseus-engine` steps month-by-month through Git history, tracks non-binary files, and groups paths into `source`, `test`, `docs`, and `config_ci` while excluding vendored code and lockfiles {% sidenote "manifest-def" %}Manifest declarations are direct dependency files such as `package.json`, `pyproject.toml`, `requirements.txt`, `Cargo.toml`, and `go.mod`.{% endsidenote %}.

### 2.2 Survival Curves & Bulk-Event Filtering
Each `(repository, author_year)` cohort is tracked forward by cohort age $t$ (in months) relative to its peak line count $L_c^{\max} = \max_{\tau} L_c(\tau)$:

$$S_c(t) = \frac{L_c(t)}{L_c^{\max}}, \quad t \ge 0$$

We report both Pooled Half-Life {% sidenote "pooled-halflife" %}Pooled half-life is the month at which the unweighted mean survival curve across all cohorts drops below 0.50; groups that stay above 0.50 are reported as `N/A`.{% endsidenote %} and Median Cohort Half-Life {% sidenote "cohort-halflife" %}Median cohort half-life is computed over cohorts that have crossed $S_c(t) \le 0.50$, capturing fast-churning codebases even when the pooled mean stays above 50%.{% endsidenote %}. Automated formatting sweeps where a single commit touches more than 30% of tracked source files are flagged (`is_bulk_event_suspected = TRUE`) {% sidenote "bulk-filter" %}Excluding flagged bulk-event months shifts the overall pooled code half-life by {{delta_hl}} months, keeping formatting sweeps from masquerading as manual code churn.{% endsidenote %}.

### 2.3 Metric and Layer Definitions
Table 0 defines every term, layer, and cohort label used in this report:

| Term / Layer | Definition | What It Tells You |
| :--- | :--- | :--- |
| `Series` | Count of `(repository, author_year)` cohorts | Larger counts give more reliable survival curves. |
| `Pooled Half-Life (mo)` | Months until the mean survival curve drops to 50% | `N/A` means the group average stayed above 50% over the window. |
| `Median Cohort Half-Life (mo)` | Median time to 50% among cohorts that reached 50% | Captures fast-churning repos even when `Pooled Half-Life` is `N/A`. |
| `12m / 24m Survival` | Share of peak lines still untouched 12 and 24 months later | Higher percentages mean slower short-term code churn. |
| `Effective Age (yr)` | Line-weighted mean age of surviving source code | Rising values show aging codebases; flat values show rapid replacement. |
| `source` / `test` / `docs` / `config_ci` | Application code, tests, docs, and CI/build configs | Vendored libraries and lockfiles are excluded from survival curves. |
| `pre_2018` / `2019_2022` / `2023_2026` | Repository creation era strata (Pre-LLM vs. AI-Era) | Balances mature infrastructure against newer AI-era repos. |

## 3. Empirical Results
Across {{total_repos}} repositories ({{source_millions}}M source lines), the overall pooled **code half-life** is **{{overall_hl}} months**, and the median cohort half-life is **{{overall_med}} months**.

### 3.1 Era Comparison and Development Velocity
![Line chart comparing software survival curves by cohort age for Pre-LLM 2019-2022 versus AI-Era 2023-2026 code]({{img_prefix}}/era_survival.png)

*Figure 1: Software survival curves (%) by cohort age for Pre-LLM (2019-2022) versus AI-Era (2023-2026) cohorts.*

- **How to read this chart:** The X-axis shows cohort age in months (`0` = peak authored size), and the Y-axis shows the percentage of lines still intact. Steeper downward slopes mean faster **code churn**; the AI-Era curve stops earlier because newer code has had fewer calendar months to age {% sidenote "right-censor" %}Shorter observation windows mean newer cohorts have not yet crossed 50% pooled survival (right-censoring), even though fast-churning AI-era cohorts reach 50% sooner (`{{ai_med}}` vs. `{{pre_med}}` months; Mann-Whitney U p = `{{p_val}}`).{% endsidenote %}.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 1. -->

Table 1 summarizes cohort survival for Pre-LLM (2019-2022) and AI-Era (2023-2026) cohorts:

{{era_table}}

{{era_velocity_section}}

### 3.2 Effective Age of Surviving Source Code
![Line chart tracking the line-weighted mean age in years of surviving source code across snapshot years]({{img_prefix}}/effective_age_trend.png)

*Figure 2: Line-weighted mean age (years) of surviving source code by snapshot year.*

- **How to read this chart:** The X-axis tracks calendar snapshot years, and the Y-axis tracks the average age (in years) of surviving source lines. {{age_note}}

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 2. -->

### 3.3 Language Half-Life and Test Density
![Horizontal bar chart ranking median code half-life in months across major programming languages]({{img_prefix}}/language_halflife.png)

*Figure 3: Median code half-life in months across major programming languages.*

- **How to read this chart:** The Y-axis lists programming languages and the X-axis shows median code half-life in months. Longer bars indicate languages where authored code stays untouched longer before being rewritten.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 3. -->

![Horizontal bar chart showing the ratio of automated test lines to application source lines by programming language]({{img_prefix}}/language_test_ratio.png)

*Figure 4: Ratio of test lines to application source lines in the latest repository snapshot.*

- **How to read this chart:** The Y-axis lists programming languages and the X-axis shows test lines per source line (`1.0x` = equal test and source lines). Ratios above `1.0x` show test-heavy ecosystems.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 4. -->

| Language | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
{{language_rows}}

### 3.4 Core Versus Periphery Survival and Composition Ratios
![Line chart comparing software survival curves across source, test, docs, and config_ci file categories]({{img_prefix}}/category_survival.png)

*Figure 5: Surviving code (%) by file category and cohort age (months).*

- **How to read this chart:** The X-axis shows cohort age in months and the Y-axis shows surviving line percentage. Comparing the curves shows whether test suites (`test`) and CI/build configs (`config_ci`) outlast application `source` code.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 5. -->

![Multi-year line chart showing annual ratios of test, documentation, and configuration lines relative to source lines]({{img_prefix}}/category_ratios_trend.png)

*Figure 6: Annual ratios of test, documentation, and configuration lines relative to source lines.*

- **How to read this chart:** The X-axis tracks snapshot years and the Y-axis shows each non-source category's size relative to application source code. Rising curves indicate growing investment in tests, docs, or CI configuration.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 6. -->

| Category | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |
| :--- | ---: | ---: | ---: | ---: |
{{category_rows}}

{{stack_shifts_section}}

### 3.6 Largest Non-Bulk Rewrites
Table 6 lists the five largest single-month line swings {{rewrite_scope}} outside flagged bulk events.

| Repo | Month | Commits | Authors | Lines Added | Lines Deleted | Scrape Status |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
{{notable_events_rows}}

## 4. Quarterly Shift Checks
Quarterly editions isolate quarter-over-quarter changes up to `{{curr_end}}` relative to the prior quarter (`{{prev_end}}`), leaving multi-decade structural hypotheses to the annual Wrapped report.

| Quarterly Shift Check | Prior vs. Current Delta |
| :--- | ---: |
| Overall pooled code half-life shift | {{ov_qoq_s}} |
| Pre-LLM (2019-2022) median cohort half-life shift | {{pre_qoq_s}} |
| AI-Era (2023-2026) median cohort half-life shift | {{ai_qoq_s}} |

## 5. Discussion and Threats to Validity
Because `git blame` attributes reformatting and cross-file moves to the modifying commit, bulk-event filtering is used to reduce noise from automated formatter sweeps. Newer AI-era cohorts (2023-2026) also have shorter observation windows than 2019-2022 cohorts, and corpus discovery targets active, starred public GitHub repositories rather than closed-source enterprise monorepos.

## 6. Conclusion and Open Data
Across **{{total_repos}} open-source repositories** and **{{source_millions}}M source lines**, this {{quarter_label}} index measures **code half-life**, **code churn**, and **open-source dependency bloat** on the frozen `samples/base_sample.json` cohort.

**Author Takeaways:**
<!-- TODO: Add author closing takeaways for {{quarter_label}}. -->

> Explore the {{quarter_label}} dataset on [Zenodo](https://doi.org/10.5281/zenodo.25393776), inspect the methodology on [GitHub](https://github.com/Asifdotexe/theseus-dockyard), or follow next quarter's index at [sayyedasif.com](https://sayyedasif.com).

### 6.1 Open Data & Methodology
All underlying Parquet tables, schema documentation, and methodology notes are publicly archived so readers can inspect the data and run their own independent analyses:
- **Zenodo Archive:** [https://doi.org/10.5281/zenodo.25393776](https://doi.org/10.5281/zenodo.25393776)
- **Hugging Face Warehouse:** [AsifSayyed/theseus-warehouse](https://huggingface.co/datasets/AsifSayyed/theseus-warehouse)
- **Methodology & Pipeline Docs:** [`Asifdotexe/theseus-dockyard`](https://github.com/Asifdotexe/theseus-dockyard)

## References
[1] A. Sayyed, "The Theseus Index Dataset (v2026.Q4.1)," Zenodo, 2026. Available at: https://doi.org/10.5281/zenodo.25393776.
