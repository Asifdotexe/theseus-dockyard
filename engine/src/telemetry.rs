use git2::{Oid, Repository};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};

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
}
