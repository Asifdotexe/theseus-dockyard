---
layout: post
title: "The Theseus Index: {{year}} Wrapped (Annual Year-over-Year Analysis)"
author: Asif Sayyed
date: {{today_iso}}
description: {{excerpt_text}}
excerpt: "{{excerpt_text}}"
image: /assets/images/reports/report-annual.webp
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

![The Theseus Index: 2026 Wrapped](assets/images/reports/report-annual.webp)

## Abstract
Codebases rarely sit still. Dependencies get swapped out, files get rewritten, dependency bots open automated pull requests, and AI coding assistants are changing how fast new code lands. Knowing what actually sticks versus what gets rewritten helps engineering teams make better calls on tech stack longevity, test investment, dependency hygiene, and AI workflow adoption.

This {{year}} Wrapped edition of The Theseus Index tracks {{matched_n}} matched open-source repositories across two equal 12-month windows: {{prev_year}} (`{{a_start}}` to `{{a_end}}`) and {{year}} (`{{b_start}}` to `{{b_end}}`). Across those paired cohorts, we measure programming language share shifts, top packages and dependency bloat, automated bot commit share ({{bot_avg_a}}% in {{prev_year}} vs. {{bot_avg_b}}% in {{year}}), 12-month code retention by codebase size, six statistical hypotheses (`H1`-`H6`) on what drives code survival, and AI-attributed commit telemetry.

## 1. Introduction
The Ship of Theseus asks a simple question: if you replace every plank of a ship over time, is it still the same ship? Software works the same way—unlike a building, a codebase is repaired at sea, with lines, dependencies, and entire architectures constantly swapped out beneath the surface. Project Theseus measures how quickly open-source repositories rewrite or delete previously written code, turning that paradox into concrete data on what actually lasts.

While quarterly editions examine multi-year survival curves, this annual Wrapped report isolates year-over-year changes between two equal 12-month spans (2025 vs. 2026) on the exact same set of repositories {% sidenote "base-sample" %}Evaluated on the fixed longitudinal base sample (base_sample, N = 1858, SHA-256 prefix 4c131deef3c2) to prevent year-over-year sample drift.{% endsidenote %}. For example, if a repository held 100,000 source lines at the start of December 2025 and 85,000 of those lines remained untouched by November 2026, its 12-month retention is 85.0%. Tracking retention alongside language shifts, manifest declarations {% sidenote "manifest-def" %}Manifest declarations are the dependency lists checked into a repo, such as package.json (npm), pyproject.toml or requirements.txt (PyPI), Cargo.toml (Cargo), and go.mod (Go).{% endsidenote %}, bot activity, and AI-assisted commits shows how real-world engineering workflows evolve from one year to the next.

The pipeline, analysis code, and underlying Parquet data are openly available via Asifdotexe/theseus-dockyard, Asifdotexe/Theseus, and AsifSayyed/theseus-warehouse.

### 1.1 Metric and Size-Tier Definitions
Table 0 defines every term, size tier, and telemetry metric used in this report:

| Term / Tier | Definition | What It Tells You |
| :--- | :--- | :--- |
| Matched Repositories | Repositories observed in both `Dec-Nov` windows | Prevents sample changes from distorting year-over-year trends. |
| Share Shift (`pp`) | Percentage-point change in total source lines | Positive values mean a language grew as a share of the corpus. |
| `Small` / `Medium` / `Large` / `Monorepo` | `<10k`, `10k-100k`, `100k-1M`, `>1M` source lines | Assigned from each repository's source line count at window start. |
| 12-Month Retention (%) | Pre-window lines still untouched 12 months later | Higher percentages mean slower annual rewrite/churn rates. |
| Manifest Dependencies | Direct packages listed in ecosystem manifest files | Measures direct library footprint (excludes lockfile trees). |
| Bot Commits | Commits authored by `[bot]`, `dependabot`, or `renovate` | Tracks automated dependency/CI maintenance (distinct from AI coding agents). |
| AI-Attributed Commits | Commits with AI co-author trailers or AI-agent authors | Tracks observable LLM-assisted and agentic coding activity. |
| Burstiness / Conventional / Reverts | Monthly commit variance, `feat:`/`fix:` share, and revert share | Measures workflow discipline and rollback rate across AI adoption tiers. |

## 2. Methodology: Fair Year-over-Year Comparison
Publishing an annual report in December creates a partial-month gap for December {{year}}. To keep both comparison windows strictly equal, each period spans 12 full months: `{{a_start}}` through `{{a_end}}` ({{prev_year}}) and `{{b_start}}` through `{{b_end}}` ({{year}}) {% sidenote "equal-horizon" %}Dropping partial December data keeps incomplete commit logs from artificially lowering year-end churn and dependency counts.{% endsidenote %}.

Only repositories with snapshots in both windows (`N = {{matched_n}}`) enter the comparative language and retention tables. The underlying corpus is stratified across 15 buckets (5 language strata by 3 repository creation eras, excluding forks, mirrors, and archives) so newer ecosystems and mature systems projects are both represented; percentage shares in Section 3.1 reflect total source lines within this stratified sample rather than raw GitHub market share. Retention in each 12-month window tracks lines written before the window starts that survive untouched to its final month {% sidenote "retention-def" %}If a file is slightly reorganized and Git attributes a few extra lines back to an earlier year, capping retention at 100% keeps that single-file quirk from skewing the average.{% endsidenote %}.

## 3. Empirical Findings
### 3.1 Language Share Shifts
![Diverging bar chart showing top 3 language share gainers and decliners in source lines across {{matched_n}} matched repositories from {{prev_year}} to {{year}}]({{img_prefix}}/wrapped_languages_yoy.png)

*Figure 1: Percentage-point change in source line share across matched repositories ({{prev_year}} vs. {{year}}).*

- **How to read this chart:** The X-axis shows the percentage-point (`pp`) shift in total source lines from {{prev_year}} to {{year}}; the Y-axis lists the top gainers and decliners. Bars extending right of `0` grew their share of the corpus, while bars extending left shrank.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 1. -->

| Language | {{prev_year}} Share | {{year}} Share | Share Shift |
| :--- | ---: | ---: | ---: |
{{language_share_rows}}

### 3.2 Top Packages and Fastest-Rising Dependencies
![Grouped horizontal bar chart showing the top three declared packages per ecosystem across matched repositories in {{year}}]({{img_prefix}}/wrapped_packages.png)

*Figure 2: Top three declared packages per ecosystem sorted by adoption in {{year}}.*

- **How to read this chart:** Each panel groups one package ecosystem (`npm`, `pypi`, `cargo`, `go`). The Y-axis lists the top three declared packages, and the X-axis / bar labels show how many matched repositories declare each package in {{year}}.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 2. -->

| Ecosystem | Package | Repos ({{year}}) |
| :--- | :--- | ---: |
{{top_packages_rows}}

{{package_movers_section}}

### 3.3 Automated Bot Commit Share
Across the matched 12-month windows, average monthly bot commit share {{bot_dir}} from {{bot_avg_a}}% in {{prev_year}} to {{bot_avg_b}}% in {{year}} {% sidenote "bot-detection" %}Bot commits are identified from commit author names and emails matching `[bot]`, `dependabot`, or `renovate`. Note: this measures traditional dependency and CI automation bots, not code authored by AI coding agents (covered separately in Section 3.7).{% endsidenote %}.

![Monthly line chart comparing automated dependency and CI bot commit share from {{prev_year}} ({{bot_avg_a}}% avg) to {{year}} ({{bot_avg_b}}% avg)]({{img_prefix}}/wrapped_bot_ratio.png)

*Figure 3: Monthly share of commits authored by automated dependency and CI bots ({{prev_year}} vs. {{year}}).*

- **How to read this chart:** The X-axis runs month-by-month from `Dec` to `Nov`, and the Y-axis shows the percentage of all commits authored by automated bots. Comparing the {{prev_year}} and {{year}} lines highlights seasonal spikes and year-over-year automation growth.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 3. -->

### 3.4 Twelve-Month Code Retention by Codebase Size
![Slopegraph comparing 12-month source code retention between {{prev_year}} and {{year}} across Small, Medium, Large, and Monorepo codebase tiers]({{img_prefix}}/wrapped_retention_by_size.png)

*Figure 4: Twelve-month source code retention (%) across Small, Medium, Large, and Monorepo tiers.*

- **How to read this chart:** The X-axis compares {{prev_year}} against {{year}}, and the Y-axis shows the percentage of pre-window source lines still untouched 12 months later. Each slope connects one codebase size tier (`Small` through `Monorepo`).

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 4. -->

| Size Tier | {{prev_year}} Repos | {{prev_year}} Retention | {{year}} Repos | {{year}} Retention |
| :--- | ---: | ---: | ---: | ---: |
{{retention_rows}}

### 3.5 Ecosystem Tooling Migrations and Dependency Footprint
![Seven-panel small-multiples line chart tracking Python tooling migrations across formatting, type checking, web frameworks, ASGI servers, validation, HTTP clients, and DataFrames]({{img_prefix}}/wrapped_migrations_python.png)

*Figure 5: Python ecosystem tooling migrations (2010-{{year}}), showing declared manifest dependencies.*

- **How to read this chart:** Each panel pairs Python incumbents (slate grey) against challengers (red/blue) across matched repositories {% sidenote "calendar-vs-window" %}Figures 5-8 group snapshots by calendar year (`{{year}}-01` to `{{year}}-11`), whereas Tables 2-3 use the 12-month Wrapped window (`{{prev_year}}-12` to `{{year}}-11`). Any matched repositories whose latest snapshot fell in `{{prev_year}}-12` account for the small repo-count offset between Tables 2-3 and Figures 5-8.{% endsidenote %}.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 5. -->

![Eight-panel small-multiples line chart tracking JavaScript and TypeScript tooling migrations across bundlers, unit testing, E2E testing, linting, validation, dates, state management, and ORMs]({{img_prefix}}/wrapped_migrations_js.png)

*Figure 6: JavaScript and TypeScript ecosystem tooling migrations (2010-{{year}}).*

- **How to read this chart:** Each panel compares npm incumbents (slate grey) against modern challengers (red/blue) across snapshot years.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 6. -->

![Six-panel small-multiples line chart tracking Rust Cargo tooling migrations across logging, error handling, CLI parsing, web frameworks, async runtimes, and HTTP clients]({{img_prefix}}/wrapped_migrations_rust.png)

*Figure 7: Rust ecosystem tooling migrations (2010-{{year}}).*

- **How to read this chart:** Each panel compares Rust crate incumbents (slate grey) against modern challengers (red/blue) by declared `Cargo.toml` count.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 7. -->

![Four-panel small-multiples line chart tracking Go module migrations across web routers, logging, ORM/database, and UUID libraries]({{img_prefix}}/wrapped_migrations_go.png)

*Figure 8: Go ecosystem tooling migrations (2010-{{year}}).*

- **How to read this chart:** Each panel compares Go module incumbents (slate grey) against challengers (red/blue) by declared `go.mod` count.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 8. -->

![Multi-year line chart showing median and mean unique direct packages declared per repository by snapshot year]({{img_prefix}}/wrapped_dependency_bloat.png)

*Figure 9: Median and mean unique declared packages per repository by snapshot year.*

- **How to read this chart:** The X-axis tracks snapshot years and the Y-axis tracks unique direct packages per repository. Comparing the median line against the mean line shows whether dependency growth is broad across all projects or driven by a heavy tail of dependency-dense repos.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 9. -->

### 3.6 Confirmatory Hypotheses: Questions & Answers (H1-H6)
To separate real engineering patterns from random noise, we tested six common questions about codebase longevity. Each question below gives a plain Yes or No answer based on whether the data cleared our statistical threshold after correcting for testing six hypotheses at once ($p_{\text{adj}} < 0.05$), and pairs it with the effect-size magnitude (where $| \delta | < 0.147$ or $|r|, |\rho| < 0.10$ is a negligible practical effect even when large sample sizes make $p_{\text{adj}}$ small). Note that H4 tests all-years cohort survival at age $t = 12$ months ($n = 59$ Large+Monorepo cohorts), which is a different population from the 12-month calendar-window retention in Table 4. Full null/alternative hypotheses and test statistics are in the sidenotes.

{{hypotheses_qa}}

![Horizontal diverging bar chart summarizing signed effect sizes and statistical support for hypotheses H1 through H6 at 12-month cohort age]({{img_prefix}}/wrapped_hypotheses_summary.png)

*Figure 10: Standardized effect sizes and verdicts for H1-H6 at matched 12-month cohort age.*

- **How to read this chart:** Each row is one hypothesis tagged with its bounded `[-1, +1]` effect-size metric (`[δ]`, `[r]`, `[ρ]`). Bars left of `0.00` indicate lower survival / faster churn; bars right of `0.00` indicate higher survival / longer-lived code. Blue bars are statistically supported ($p_{\text{adj}} < 0.05$); grey bars are not proven beyond chance.

**Interpretation:**
<!-- TODO: Add author interpretation / developer takeaway for Figure 10. -->

{{ai_commits_section}}

## 4. Discussion and Threats to Validity
Both comparison windows end in November to avoid partial December data, so late-December release bursts roll over to the next annual edition. Dependency counts are read from explicit manifest files (`pyproject.toml`, `requirements*.txt`, `package.json`, `Cargo.toml`, `go.mod`) and exclude transitive lockfile trees. Automated commits authored under ordinary human service accounts are not matched by the bot-identifier heuristics, and AI-commit telemetry only captures commits with explicit public AI trailers or agent author metadata.

## 5. Conclusion and Open Data
Across {{matched_n}} matched repositories, this {{year}} Wrapped report tracks how open-source engineering changed between {{prev_year}} and {{year}} across language share, package adoption, bot automation ({{bot_avg_a}}% to {{bot_avg_b}}%), size-tier code retention, and AI-attributed commit workflows.

**Author Takeaways:**
<!-- TODO: Add author closing takeaways and outlook for {{next_year}}. -->

> Explore the {{year}} dataset on [Zenodo](https://doi.org/10.5281/zenodo.25393776), inspect the methodology on [GitHub](https://github.com/Asifdotexe/theseus-dockyard), or follow next year's index at [sayyedasif.com](https://sayyedasif.com).

### 5.1 Open Data & Methodology
All underlying Parquet tables, schema documentation, and methodology notes are publicly archived so readers can inspect the data and run their own independent analyses:
- **Zenodo Archive:** [https://doi.org/10.5281/zenodo.25393776](https://doi.org/10.5281/zenodo.25393776)
- **Hugging Face Warehouse:** [AsifSayyed/theseus-warehouse](https://huggingface.co/datasets/AsifSayyed/theseus-warehouse)
- **Methodology & Pipeline Docs:** [`Asifdotexe/theseus-dockyard`](https://github.com/Asifdotexe/theseus-dockyard)

## References
[1] A. Sayyed, "The Theseus Index Dataset (v2026.Q4)," Zenodo, 2026. Available at: https://doi.org/10.5281/zenodo.25393776.
