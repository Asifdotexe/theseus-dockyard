use chrono::{Datelike, FixedOffset, TimeZone, Timelike, Utc, Weekday};
use git2::{Oid, Repository};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::io::{BufWriter, Write};
use std::path::Path;

#[derive(Clone, Copy, Debug)]
pub struct FileTouch {
    pub count: u32,
    pub commit_oid: Oid,
    pub author_ts: i64,
}

#[derive(Serialize, Deserialize, Debug, Clone, PartialEq, Eq)]
pub struct SnapshotActivity {
    pub snapshot_date: String,
    pub commits_in_month: u32,
    pub unique_authors_in_month: u32,
    pub lines_added_in_month: u64,
    pub lines_deleted_in_month: u64,
    pub files_changed_from_prev: u32,
    pub max_single_commit_files: u32,
    pub is_bulk_event_suspected: bool,
    pub bot_commits_in_month: u32,
}

fn is_bot_author(name: &str, email: &str) -> bool {
    let combined = format!(
        "{} {}",
        name.to_ascii_lowercase(),
        email.to_ascii_lowercase()
    );
    combined.contains("[bot]") || combined.contains("dependabot") || combined.contains("renovate")
}

// #[cfg(test)]
// pub fn compute_snapshot_activity(
//     repo: &Repository,
//     prev_oid: Option<Oid>,
//     curr_oid: Oid,
//     snapshot_date: &str,
//     files_changed_from_prev: u32,
//     tracked_source_files: usize,
// ) -> Result<SnapshotActivity, git2::Error> {
//     compute_snapshot_activity_with_touches(
//         repo,
//         prev_oid,
//         curr_oid,
//         snapshot_date,
//         files_changed_from_prev,
//         tracked_source_files,
//     )
//     .map(|(activity, _)| activity)
// }

pub fn compute_snapshot_activity_with_touches(
    repo: &Repository,
    prev_oid: Option<Oid>,
    curr_oid: Oid,
    snapshot_date: &str,
    files_changed_from_prev: u32,
    tracked_source_files: usize,
) -> Result<(SnapshotActivity, HashMap<String, FileTouch>), git2::Error> {
    let mut revwalk = repo.revwalk()?;
    revwalk.push(curr_oid)?;
    if let Some(prev) = prev_oid {
        revwalk.hide(prev)?;
    }

    let mut commits_in_month = 0u32;
    let mut bot_commits_in_month = 0u32;
    let mut unique_authors = HashSet::new();
    let mut lines_added_in_month = 0u64;
    let mut lines_deleted_in_month = 0u64;
    let mut max_single_commit_files = 0u32;
    let mut file_touches: HashMap<String, FileTouch> = HashMap::new();

    for oid_res in revwalk {
        let oid = oid_res?;
        let commit = repo.find_commit(oid)?;
        commits_in_month += 1;

        let author = commit.author();
        let name = author.name().unwrap_or("");
        let email = author.email().unwrap_or("");
        let author_ts = author.when().seconds();
        let author_key = if email.is_empty() { name } else { email };
        if !author_key.is_empty() {
            unique_authors.insert(author_key.to_ascii_lowercase());
        }
        if is_bot_author(name, email) {
            bot_commits_in_month += 1;
        }

        let parent_tree = commit.parent(0).ok().and_then(|p| p.tree().ok());
        let curr_tree = commit.tree()?;
        let diff = repo.diff_tree_to_tree(parent_tree.as_ref(), Some(&curr_tree), None)?;
        let is_merge = commit.parent_count() > 1;
        for delta in diff.deltas() {
            if let Some(path_str) = delta.new_file().path().and_then(|p| p.to_str()) {
                let entry = file_touches
                    .entry(path_str.to_string())
                    .or_insert(FileTouch {
                        count: 0,
                        commit_oid: oid,
                        author_ts,
                    });
                entry.count = entry.count.saturating_add(if is_merge { 2 } else { 1 });
                entry.commit_oid = oid;
                entry.author_ts = author_ts;
            }
        }
        if is_merge {
            continue;
        }
        let stats = diff.stats()?;
        lines_added_in_month += stats.insertions() as u64;
        lines_deleted_in_month += stats.deletions() as u64;
        max_single_commit_files = max_single_commit_files.max(stats.files_changed() as u32);
    }

    let is_bulk_event_suspected = tracked_source_files > 0
        && (max_single_commit_files as f64) > 0.30 * (tracked_source_files as f64);

    Ok((
        SnapshotActivity {
            snapshot_date: snapshot_date.to_string(),
            commits_in_month,
            unique_authors_in_month: unique_authors.len() as u32,
            lines_added_in_month,
            lines_deleted_in_month,
            files_changed_from_prev,
            max_single_commit_files,
            is_bulk_event_suspected,
            bot_commits_in_month,
        },
        file_touches,
    ))
}

#[derive(Serialize, Deserialize, Debug, Clone, PartialEq)]
pub struct CommitHeaderTelemetry {
    pub snapshot_date: String,
    pub total_commits: u32,
    pub ai_commits_in_month: u32,
    pub ai_coauthored_commits: u32,
    pub ai_bot_commits: u32,
    pub ai_agent_json: String,
    pub human_coauthored_commits: u32,
    pub revert_commits_in_month: u32,
    pub conventional_commits_in_month: u32,
    pub feat_commits_in_month: u32,
    pub fix_commits_in_month: u32,
    pub refactor_commits_in_month: u32,
    pub test_commits_in_month: u32,
    pub pr_linked_commits_in_month: u32,
    pub issue_closing_commits_in_month: u32,
    pub merge_commits_in_month: u32,
    pub squash_commits_in_month: u32,
    pub committer_differs_from_author: u32,
    pub signed_commits_in_month: u32,
    pub weekend_commits_in_month: u32,
    pub late_night_commits_in_month: u32,
    pub burst_commits_in_month: u32,
    pub active_coding_days_in_month: u32,
    pub avg_commit_msg_chars: f64,
}

const NON_AI_BOT_PATTERNS: &[&str] = &[
    "dependabot",
    "renovate",
    "github-actions[bot]",
    "pre-commit-ci[bot]",
    "mergify[bot]",
    "release-please[bot]",
    "semantic-release-bot",
    "greenkeeper[bot]",
    "snyk-bot",
];

fn is_non_ai_bot(text_lower: &str) -> bool {
    NON_AI_BOT_PATTERNS
        .iter()
        .any(|pat| text_lower.contains(pat))
}

fn match_ai_family(text_lower: &str) -> Option<&'static str> {
    if is_non_ai_bot(text_lower) {
        return None;
    }
    if text_lower.contains("claude[bot]")
        || text_lower.contains("claude-code")
        || text_lower.contains("noreply@anthropic.com")
        || text_lower.contains("co-authored-by: claude")
        || text_lower.contains("generated with claude")
        || text_lower.contains("generated by claude")
    {
        return Some("claude");
    }
    if text_lower.contains("copilot-swe-agent[bot]")
        || text_lower.contains("copilot[bot]")
        || text_lower.contains("github-copilot")
        || text_lower.contains("co-authored-by: copilot")
        || text_lower.contains("co-authored-by: github copilot")
    {
        return Some("copilot");
    }
    if text_lower.contains("cursoragent")
        || text_lower.contains("cursor[bot]")
        || text_lower.contains("co-authored-by: cursor")
        || text_lower.contains("made with cursor")
    {
        return Some("cursor");
    }
    if text_lower.contains("openai-codex")
        || text_lower.contains("codex[bot]")
        || text_lower.contains("chatgpt-codex-connector[bot]")
        || text_lower.contains("co-authored-by: codex")
    {
        return Some("codex");
    }
    if text_lower.contains("google-labs-jules[bot]")
        || text_lower.contains("jules[bot]")
        || text_lower.contains("gemini-code-assist[bot]")
        || text_lower.contains("antigravity")
        || text_lower.contains("co-authored-by: gemini")
    {
        return Some("gemini");
    }
    if text_lower.contains("devin-ai-integration[bot]")
        || text_lower.contains("devin[bot]")
        || text_lower.contains("co-authored-by: devin")
    {
        return Some("devin");
    }
    if text_lower.contains("(aider)")
        || text_lower.contains("aider@")
        || text_lower.contains("co-authored-by: aider")
    {
        return Some("aider");
    }
    if text_lower.contains("coderabbitai[bot]")
        || text_lower.contains("sweep-ai[bot]")
        || text_lower.contains("sourcery-ai[bot]")
        || text_lower.contains("ellipsis-dev[bot]")
        || text_lower.contains("qodo-merge-pro[bot]")
        || text_lower.contains("mentat[bot]")
        || text_lower.contains("gru-agent[bot]")
    {
        return Some("review_bots");
    }
    if text_lower.contains("amazon-q-developer[bot]")
        || text_lower.contains("windsurf")
        || text_lower.contains("codeium")
        || text_lower.contains("cline")
        || text_lower.contains("openhands")
        || text_lower.contains("all-hands-ai")
    {
        return Some("other_ai");
    }
    None
}

fn classify_ai_commit(
    author_name: &str,
    author_email: &str,
    committer_name: &str,
    committer_email: &str,
    message: &str,
) -> (Option<&'static str>, bool, bool, bool) {
    let author_str = format!(
        "{} {}",
        author_name.to_ascii_lowercase(),
        author_email.to_ascii_lowercase()
    );
    let committer_str = format!(
        "{} {}",
        committer_name.to_ascii_lowercase(),
        committer_email.to_ascii_lowercase()
    );

    let mut ai_family = match_ai_family(&author_str).or_else(|| match_ai_family(&committer_str));
    let mut is_ai_bot = ai_family.is_some();
    let mut is_ai_coauthored = false;
    let mut is_human_coauthored = false;

    for line in message.lines() {
        let lower = line.trim().to_ascii_lowercase();
        let is_trailer = lower.starts_with("co-authored-by:")
            || lower.starts_with("generated with")
            || lower.starts_with("generated by")
            || lower.starts_with("made with");
        if !is_trailer {
            continue;
        }
        if let Some(fam) = match_ai_family(&lower) {
            if ai_family.is_none() {
                ai_family = Some(fam);
            }
            if !is_ai_bot {
                is_ai_coauthored = true;
            }
        } else if lower.starts_with("co-authored-by:") && !is_non_ai_bot(&lower) {
            is_human_coauthored = true;
        }
    }

    if ai_family.is_some() && !is_ai_bot && !is_ai_coauthored {
        is_ai_bot = true;
    }

    (ai_family, is_ai_coauthored, is_ai_bot, is_human_coauthored)
}

fn parse_conventional_prefix(subject_lower: &str) -> Option<&'static str> {
    let colon_idx = subject_lower.find(':')?;
    let head = subject_lower[..colon_idx].trim();
    let kind = head.split('(').next().unwrap_or("").trim_end_matches('!');
    match kind {
        "feat" => Some("feat"),
        "fix" => Some("fix"),
        "refactor" => Some("refactor"),
        "test" => Some("test"),
        "docs" => Some("docs"),
        "chore" => Some("chore"),
        "ci" => Some("ci"),
        "build" => Some("build"),
        "perf" => Some("perf"),
        "style" => Some("style"),
        _ => None,
    }
}

fn has_pr_reference(text: &str) -> bool {
    let bytes = text.as_bytes();
    for (idx, window) in bytes.windows(2).enumerate() {
        if window == b"(#" {
            let rest = &bytes[idx + 2..];
            let digits = rest.iter().take_while(|b| b.is_ascii_digit()).count();
            if digits > 0 && rest.get(digits) == Some(&b')') {
                return true;
            }
        }
    }
    false
}

fn has_issue_closing_kw(msg_lower: &str) -> bool {
    for kw in [
        "fixes #",
        "fix #",
        "closes #",
        "close #",
        "resolves #",
        "resolve #",
    ] {
        if msg_lower.contains(kw) {
            return true;
        }
    }
    false
}

#[derive(Default)]
struct MonthHeaderAcc {
    total_commits: u32,
    ai_commits_in_month: u32,
    ai_coauthored_commits: u32,
    ai_bot_commits: u32,
    ai_agents: BTreeMap<&'static str, u32>,
    human_coauthored_commits: u32,
    revert_commits_in_month: u32,
    conventional_commits_in_month: u32,
    feat_commits_in_month: u32,
    fix_commits_in_month: u32,
    refactor_commits_in_month: u32,
    test_commits_in_month: u32,
    pr_linked_commits_in_month: u32,
    issue_closing_commits_in_month: u32,
    merge_commits_in_month: u32,
    squash_commits_in_month: u32,
    committer_differs_from_author: u32,
    signed_commits_in_month: u32,
    weekend_commits_in_month: u32,
    late_night_commits_in_month: u32,
    burst_commits_in_month: u32,
    active_days: HashSet<u32>,
    total_msg_chars: u64,
    author_timestamps: HashMap<String, Vec<i64>>,
}

/// Walk commit headers/messages only (0 trees, 0 blobs) and emit monthly JSONL telemetry.
pub fn scan_commit_headers(repo: &Repository, out_path: &Path) -> Result<usize, git2::Error> {
    let mut revwalk = repo.revwalk()?;
    revwalk.push_head()?;
    revwalk.set_sorting(git2::Sort::TIME)?;

    let mut months: BTreeMap<String, MonthHeaderAcc> = BTreeMap::new();

    for oid_res in revwalk {
        let oid = oid_res?;
        let commit = repo.find_commit(oid)?;
        let author = commit.author();
        let committer = commit.committer();

        let commit_ts = committer.when().seconds();
        let Some(utc_dt) = Utc.timestamp_opt(commit_ts, 0).single() else {
            continue;
        };
        let ym = utc_dt.format("%Y-%m").to_string();
        let acc = months.entry(ym).or_default();
        acc.total_commits += 1;
        acc.active_days.insert(utc_dt.day());

        let author_name = author.name().unwrap_or("");
        let author_email = author.email().unwrap_or("");
        let committer_name = committer.name().unwrap_or("");
        let committer_email = committer.email().unwrap_or("");
        let message = commit.message().unwrap_or("");
        acc.total_msg_chars += message.len() as u64;

        let (ai_family, is_ai_co, is_ai_bot, is_human_co) = classify_ai_commit(
            author_name,
            author_email,
            committer_name,
            committer_email,
            message,
        );
        if let Some(fam) = ai_family {
            acc.ai_commits_in_month += 1;
            *acc.ai_agents.entry(fam).or_insert(0) += 1;
            if is_ai_co {
                acc.ai_coauthored_commits += 1;
            }
            if is_ai_bot {
                acc.ai_bot_commits += 1;
            }
        }
        if is_human_co {
            acc.human_coauthored_commits += 1;
        }

        let subject = message.lines().next().unwrap_or("").trim();
        let subject_lower = subject.to_ascii_lowercase();
        let msg_lower = message.to_ascii_lowercase();

        if subject_lower.starts_with("revert \"") || subject_lower.starts_with("revert '") {
            acc.revert_commits_in_month += 1;
        }
        if let Some(kind) = parse_conventional_prefix(&subject_lower) {
            acc.conventional_commits_in_month += 1;
            match kind {
                "feat" => acc.feat_commits_in_month += 1,
                "fix" => acc.fix_commits_in_month += 1,
                "refactor" => acc.refactor_commits_in_month += 1,
                "test" => acc.test_commits_in_month += 1,
                _ => {}
            }
        }
        let has_pr = has_pr_reference(subject);
        if has_pr {
            acc.pr_linked_commits_in_month += 1;
            if message
                .lines()
                .skip(1)
                .any(|l| l.trim_start().starts_with("* "))
            {
                acc.squash_commits_in_month += 1;
            }
        }
        if has_issue_closing_kw(&msg_lower) {
            acc.issue_closing_commits_in_month += 1;
        }
        if commit.parent_count() > 1 {
            acc.merge_commits_in_month += 1;
        }
        if !committer_email.eq_ignore_ascii_case("noreply@github.com")
            && !author_email.is_empty()
            && !committer_email.is_empty()
            && !author_email.eq_ignore_ascii_case(committer_email)
        {
            acc.committer_differs_from_author += 1;
        }
        if commit.raw_header().unwrap_or("").contains("gpgsig ") {
            acc.signed_commits_in_month += 1;
        }

        let offset_secs = author.when().offset_minutes().saturating_mul(60);
        if let Some(tz) = FixedOffset::east_opt(offset_secs)
            && let Some(local_dt) = tz.timestamp_opt(author.when().seconds(), 0).single()
        {
            if matches!(local_dt.weekday(), Weekday::Sat | Weekday::Sun) {
                acc.weekend_commits_in_month += 1;
            }
            if local_dt.hour() < 5 {
                acc.late_night_commits_in_month += 1;
            }
        }

        let author_key = if author_email.is_empty() {
            author_name.to_ascii_lowercase()
        } else {
            author_email.to_ascii_lowercase()
        };
        if !author_key.is_empty() {
            acc.author_timestamps
                .entry(author_key)
                .or_default()
                .push(author.when().seconds());
        }
    }

    if let Some(parent) = out_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let file = File::create(out_path).map_err(|e| git2::Error::from_str(&e.to_string()))?;
    let mut writer = BufWriter::new(file);

    let mut written = 0usize;
    for (ym, mut acc) in months {
        let mut burst = 0u32;
        for ts_list in acc.author_timestamps.values_mut() {
            if ts_list.len() < 2 {
                continue;
            }
            ts_list.sort_unstable();
            for pair in ts_list.windows(2) {
                if pair[1] - pair[0] < 300 {
                    burst += 1;
                }
            }
        }
        acc.burst_commits_in_month = burst;
        let avg_chars = if acc.total_commits > 0 {
            ((acc.total_msg_chars as f64 / acc.total_commits as f64) * 100.0).round() / 100.0
        } else {
            0.0
        };
        let agent_json = serde_json::to_string(&acc.ai_agents).unwrap_or_else(|_| "{}".to_string());
        let row = CommitHeaderTelemetry {
            snapshot_date: ym,
            total_commits: acc.total_commits,
            ai_commits_in_month: acc.ai_commits_in_month,
            ai_coauthored_commits: acc.ai_coauthored_commits,
            ai_bot_commits: acc.ai_bot_commits,
            ai_agent_json: agent_json,
            human_coauthored_commits: acc.human_coauthored_commits,
            revert_commits_in_month: acc.revert_commits_in_month,
            conventional_commits_in_month: acc.conventional_commits_in_month,
            feat_commits_in_month: acc.feat_commits_in_month,
            fix_commits_in_month: acc.fix_commits_in_month,
            refactor_commits_in_month: acc.refactor_commits_in_month,
            test_commits_in_month: acc.test_commits_in_month,
            pr_linked_commits_in_month: acc.pr_linked_commits_in_month,
            issue_closing_commits_in_month: acc.issue_closing_commits_in_month,
            merge_commits_in_month: acc.merge_commits_in_month,
            squash_commits_in_month: acc.squash_commits_in_month,
            committer_differs_from_author: acc.committer_differs_from_author,
            signed_commits_in_month: acc.signed_commits_in_month,
            weekend_commits_in_month: acc.weekend_commits_in_month,
            late_night_commits_in_month: acc.late_night_commits_in_month,
            burst_commits_in_month: acc.burst_commits_in_month,
            active_coding_days_in_month: acc.active_days.len() as u32,
            avg_commit_msg_chars: avg_chars,
        };
        let line =
            serde_json::to_string(&row).map_err(|e| git2::Error::from_str(&e.to_string()))?;
        writeln!(writer, "{line}").map_err(|e| git2::Error::from_str(&e.to_string()))?;
        written += 1;
    }
    writer
        .flush()
        .map_err(|e| git2::Error::from_str(&e.to_string()))?;
    Ok(written)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_bot_authors() {
        assert!(is_bot_author(
            "dependabot[bot]",
            "49699333+dependabot[bot]@users.noreply.github.com"
        ));
        assert!(is_bot_author("Renovate Bot", "bot@renovateapp.com"));
        assert!(is_bot_author("github-actions[bot]", "actions@github.com"));
        assert!(!is_bot_author("Alice Dev", "alice@example.com"));
    }

    #[test]
    fn classifies_ai_agents_and_excludes_dependabot_renovate() {
        let (fam, co, bot, human_co) = classify_ai_commit(
            "Alice",
            "alice@example.com",
            "Alice",
            "alice@example.com",
            "feat: add endpoint\n\nCo-authored-by: Claude <noreply@anthropic.com>",
        );
        assert_eq!(fam, Some("claude"));
        assert!(co);
        assert!(!bot);
        assert!(!human_co);

        let (fam2, co2, bot2, _) = classify_ai_commit(
            "copilot-swe-agent[bot]",
            "198982749+copilot-swe-agent[bot]@users.noreply.github.com",
            "GitHub",
            "noreply@github.com",
            "fix: nil check",
        );
        assert_eq!(fam2, Some("copilot"));
        assert!(!co2);
        assert!(bot2);

        let (fam_dep, _, _, _) = classify_ai_commit(
            "dependabot[bot]",
            "49699333+dependabot[bot]@users.noreply.github.com",
            "GitHub",
            "noreply@github.com",
            "chore: bump claude sdk",
        );
        assert_eq!(fam_dep, None);

        let (fam_hum, _, _, human_pair) = classify_ai_commit(
            "Alice",
            "alice@example.com",
            "Alice",
            "alice@example.com",
            "refactor: extract helper\n\nCo-authored-by: Bob <bob@example.com>",
        );
        assert_eq!(fam_hum, None);
        assert!(human_pair);
    }

    #[test]
    fn parses_conventional_and_pr_refs() {
        assert_eq!(
            parse_conventional_prefix("feat(api)!: breaking"),
            Some("feat")
        );
        assert_eq!(parse_conventional_prefix("fix: bug"), Some("fix"));
        assert_eq!(parse_conventional_prefix("random commit"), None);
        assert!(has_pr_reference("Add feature (#142)"));
        assert!(!has_pr_reference("Add feature #142"));
        assert!(has_issue_closing_kw("closes #99"));
    }
}
