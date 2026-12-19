mod classify;
mod deps;
mod license;
mod telemetry;

use clap::{Parser, ValueEnum};
use classify::{FileCategory, classify_file};
use log::{debug, error, info};
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, exit};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;

use chrono::{TimeZone, Utc};
use git2::{DiffOptions, ObjectType, Oid, Patch, Repository, Tree};

#[derive(ValueEnum, Clone, Copy, Debug, PartialEq, Eq)]
enum Granularity {
    Monthly,
    Quarterly,
}

/// Command-line arguments passed from the orchestrator or CLI.
#[derive(Parser, Debug)]
#[command(author, version, about, long_about = None)]
struct Args {
    /// Path to the local git repository clone
    #[arg(short, long)]
    repo_path: PathBuf,
    /// Path to the raw JSONL output file where snapshot lines will be appended
    #[arg(short, long, default_value = "snapshots.jsonl")]
    output: PathBuf,
    /// Path to the JSON state file storing per-file line counts for incremental runs
    #[arg(short, long, default_value = "state.json")]
    state: PathBuf,
    /// Run commit-header & AI-agent telemetry only (0 blobs, 0 blame) and exit
    #[arg(long, default_value_t = false)]
    commit_telemetry_only: bool,
    /// Output JSONL path for --commit-telemetry-only mode
    #[arg(long)]
    commit_telemetry_output: Option<PathBuf>,
    /// Optional explicit path to save fossil discovery records (Genesis and Survivor)
    #[arg(long)]
    fossils: Option<PathBuf>,
    /// Optional explicit path to write per-snapshot commit/churn activity telemetry JSONL
    #[arg(long)]
    activity_output: Option<PathBuf>,
    /// Optional explicit path to write per-snapshot manifest dependency JSONL
    #[arg(long)]
    deps_output: Option<PathBuf>,
    /// Snapshot sampling granularity: "monthly" (default) or "quarterly"
    #[arg(long, value_enum, default_value_t = Granularity::Monthly)]
    granularity: Granularity,
    /// Optional SPDX license identifier (e.g. "MIT", "GPL-3.0") overriding auto-detection
    #[arg(long)]
    license: Option<String>,
    /// Include raw fossil code snippets even if the repository license is non-permissive or unknown
    #[arg(long, default_value_t = false)]
    include_fossil_content: bool,
    /// Reprocess flag: "all", "last", or "YYYY-MM"
    #[arg(long)]
    reprocess: Option<String>,
}

const MAX_FILE_SIZE_BYTES: usize = 1_048_576;

#[derive(Serialize, Deserialize, Debug, Clone, PartialEq, Eq)]
struct CompositionBucket {
    file_category: FileCategory,
    language: String,
    author_year: i32,
    line_count: u64,
    file_count: u32,
}

#[derive(Serialize, Deserialize, Debug, Clone)]
struct SnapshotData {
    snapshot_date: String,
    commit_hash: String,
    commit_timestamp: i64,
    buckets: Vec<CompositionBucket>,
}

type FileCompositions = HashMap<String, HashMap<String, u32>>;

#[derive(Serialize, Deserialize, Debug, Clone)]
struct StateData {
    commit_hash: String,
    file_compositions: FileCompositions,
}

#[derive(Serialize, Deserialize, Debug, Clone, Default)]
struct Fossil {
    timestamp: i64,
    file: String,
    #[serde(default)]
    file_category: FileCategory,
    content: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    content_notice: Option<String>,
    year: String,
    commit: String,
    view_commit: String,
    line: u32,
}

#[derive(Serialize, Deserialize, Debug, Clone)]
struct FossilsRecord {
    genesis: Fossil,
    survivor: Fossil,
}

#[derive(Serialize, Deserialize, Debug, Clone)]
struct FossilCandidate {
    timestamp: i64,
    file: String,
    content: String,
    year: String,
    commit: String,
    line: u32,
}

fn format_year(epoch_secs: i64) -> String {
    Utc.timestamp_opt(epoch_secs, 0)
        .single()
        .map(|dt| dt.format("%Y").to_string())
        .unwrap_or_default()
}

fn short_hash(oid: Oid) -> String {
    let full = oid.to_string();
    full[..full.len().min(7)].to_string()
}

fn get_snapshot_periods(
    repo_path: &Path,
    granularity: Granularity,
) -> Result<Vec<(String, Oid, i64)>, git2::Error> {
    let repo = Repository::open(repo_path)?;
    let mut revwalk = repo.revwalk()?;
    revwalk.push_head()?;
    revwalk.set_sorting(git2::Sort::TIME | git2::Sort::REVERSE)?;

    let mut periods: HashMap<String, (Oid, i64)> = HashMap::new();
    for oid in revwalk {
        let oid = oid?;
        let secs = repo.find_commit(oid)?.committer().when().seconds();
        if let Some(dt) = Utc.timestamp_opt(secs, 0).single() {
            periods.insert(dt.format("%Y-%m").to_string(), (oid, secs));
        }
    }

    let quarterly = ["03", "06", "09", "12"];
    let mut filtered: Vec<(String, Oid, i64)> = periods
        .into_iter()
        .filter(|(p, _)| granularity == Granularity::Monthly || quarterly.contains(&&p[5..7]))
        .map(|(p, (oid, secs))| (p, oid, secs))
        .collect();
    filtered.sort_by(|a, b| a.0.cmp(&b.0));
    Ok(filtered)
}

fn get_tracked_files(
    repo: &Repository,
    tree: &Tree,
    blob_valid_cache: &mut HashMap<Oid, bool>,
) -> Result<HashMap<String, Oid>, git2::Error> {
    let mut files = HashMap::new();
    tree.walk(git2::TreeWalkMode::PreOrder, |root, entry| {
        if entry.kind() == Some(ObjectType::Commit)
            || entry.filemode() == i32::from(git2::FileMode::Link)
        {
            return git2::TreeWalkResult::Ok;
        }
        if entry.kind() == Some(ObjectType::Blob) {
            let oid = entry.id();
            let valid = *blob_valid_cache.entry(oid).or_insert_with(|| {
                repo.find_blob(oid).is_ok_and(|blob| {
                    !blob.is_binary() && blob.size() > 0 && blob.size() <= MAX_FILE_SIZE_BYTES
                })
            });
            if valid {
                files.insert(format!("{}{}", root, entry.name().unwrap_or("")), oid);
            }
        }
        git2::TreeWalkResult::Ok
    })?;
    Ok(files)
}

fn get_changed_files(
    repo: &Repository,
    old_tree: &Tree,
    new_tree: &Tree,
) -> Result<HashSet<String>, git2::Error> {
    let mut diffopts = DiffOptions::new();
    let diff = repo.diff_tree_to_tree(Some(old_tree), Some(new_tree), Some(&mut diffopts))?;

    let mut changed = HashSet::new();
    diff.print(git2::DiffFormat::NameOnly, |delta, _, _| {
        if let Some(path_str) = delta.new_file().path().and_then(|p| p.to_str()) {
            changed.insert(path_str.to_string());
        }
        true
    })?;
    Ok(changed)
}

#[derive(Clone, Copy, Debug)]
struct LineOrigin {
    timestamp: i64,
    orig_oid: Oid,
}

type FileLineOrigins = HashMap<String, Vec<LineOrigin>>;
type BlameResult = (
    String,
    HashMap<String, u32>,
    Option<FossilCandidate>,
    Vec<LineOrigin>,
);

fn try_fast_single_commit(
    repo: &Repository,
    commit_oid: Oid,
    path: &str,
    curr_blob_oid: Oid,
    prev_blob_oid: Option<Oid>,
    prev_origins: Option<&Vec<LineOrigin>>,
    touch: telemetry::FileTouch,
) -> Option<BlameResult> {
    if touch.count != 1 {
        return None;
    }
    let new_blob = repo.find_blob(curr_blob_oid).ok()?;
    if new_blob.is_binary() || new_blob.size() == 0 {
        return None;
    }
    let new_text = std::str::from_utf8(new_blob.content()).ok()?;
    let new_line_count = new_text.lines().count();

    let origins = match (prev_blob_oid, prev_origins) {
        (None, _) => {
            vec![
                LineOrigin {
                    timestamp: touch.author_ts,
                    orig_oid: touch.commit_oid,
                };
                new_line_count
            ]
        }
        (Some(old_oid), Some(prev_vec)) => {
            let old_blob = repo.find_blob(old_oid).ok()?;
            let mut diffopts = DiffOptions::new();
            diffopts.context_lines(0);
            let patch =
                Patch::from_blobs(&old_blob, None, &new_blob, None, Some(&mut diffopts)).ok()?;
            let mut out = Vec::with_capacity(new_line_count);
            let mut old_cursor = 0usize;
            for hunk_idx in 0..patch.num_hunks() {
                let (hunk, _) = patch.hunk(hunk_idx).ok()?;
                let old_start = hunk.old_start() as usize;
                let unchanged = if hunk.old_lines() == 0 {
                    old_start.saturating_sub(old_cursor)
                } else {
                    old_start.saturating_sub(1).saturating_sub(old_cursor)
                };
                if old_cursor + unchanged > prev_vec.len() {
                    return None;
                }
                out.extend_from_slice(&prev_vec[old_cursor..old_cursor + unchanged]);
                old_cursor += unchanged;

                for line_idx in 0..patch.num_lines_in_hunk(hunk_idx).ok()? {
                    let line = patch.line_in_hunk(hunk_idx, line_idx).ok()?;
                    match line.origin() {
                        '-' => old_cursor += 1,
                        '+' => out.push(LineOrigin {
                            timestamp: touch.author_ts,
                            orig_oid: touch.commit_oid,
                        }),
                        ' ' => {
                            if old_cursor >= prev_vec.len() {
                                return None;
                            }
                            out.push(prev_vec[old_cursor]);
                            old_cursor += 1;
                        }
                        _ => {}
                    }
                }
            }
            if old_cursor > prev_vec.len() {
                return None;
            }
            out.extend_from_slice(&prev_vec[old_cursor..]);
            if out.len() != new_line_count {
                return None;
            }
            out
        }
        (Some(_), None) => return None,
    };

    origin_slice_to_result(repo, commit_oid, path.to_string(), origins)
}

fn origin_slice_to_result(
    repo: &Repository,
    commit_oid: Oid,
    path: String,
    origins: Vec<LineOrigin>,
) -> Option<BlameResult> {
    let mut year_counts: HashMap<String, u32> = HashMap::new();
    for origin in &origins {
        *year_counts
            .entry(format_year(origin.timestamp))
            .or_insert(0) += 1;
    }

    let candidate = (|| -> Option<FossilCandidate> {
        let tree = repo.find_commit(commit_oid).ok()?.tree().ok()?;
        let entry = tree.get_path(Path::new(&path)).ok()?;
        let blob = repo.find_blob(entry.id()).ok()?;
        if blob.is_binary() || blob.size() == 0 {
            return None;
        }
        let text = std::str::from_utf8(blob.content()).ok()?;
        let mut best: Option<(i64, usize, &str, Oid)> = None;
        for (idx, (line, origin)) in text.lines().zip(origins.iter()).enumerate() {
            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }
            if best.is_none_or(|(best_ts, best_idx, _, _)| {
                origin.timestamp < best_ts || (origin.timestamp == best_ts && idx < best_idx)
            }) {
                best = Some((origin.timestamp, idx, trimmed, origin.orig_oid));
            }
        }
        best.map(|(ts, idx, trimmed, orig_oid)| FossilCandidate {
            timestamp: ts,
            file: path.clone(),
            content: trimmed.to_string(),
            year: format_year(ts),
            commit: short_hash(orig_oid),
            line: (idx + 1) as u32,
        })
    })();

    Some((path, year_counts, candidate, origins))
}

fn parse_git_blame_porcelain(
    output: &[u8],
    path: &str,
    oldest_commit: Option<&str>,
    prev_origins: Option<&FileLineOrigins>,
) -> Option<(Vec<LineOrigin>, Option<FossilCandidate>)> {
    #[derive(Clone)]
    struct CommitMeta {
        author_ts: i64,
        is_boundary: bool,
        filename: String,
    }

    let text = std::str::from_utf8(output).ok()?;
    let mut metas: HashMap<String, CommitMeta> = HashMap::new();
    let mut origins: Vec<LineOrigin> = Vec::new();
    let mut best_cand: Option<(i64, usize, String, Oid)> = None;

    let mut lines_iter = text.lines().peekable();
    while let Some(header) = lines_iter.next() {
        let mut parts = header.split_whitespace();
        let Some(sha) = parts.next() else {
            continue;
        };
        if sha.len() < 40 || !sha.bytes().all(|b| b.is_ascii_hexdigit()) {
            continue;
        }
        let orig_lineno: usize = parts.next()?.parse().ok()?;
        let final_lineno: usize = parts.next()?.parse().ok()?;

        if !metas.contains_key(sha) {
            let mut author_ts = 0i64;
            let mut is_boundary = false;
            let mut filename = path.to_string();
            while let Some(&next_line) = lines_iter.peek() {
                if next_line.starts_with('\t') {
                    break;
                }
                let meta_line = lines_iter.next()?;
                if let Some(rest) = meta_line.strip_prefix("author-time ") {
                    author_ts = rest.trim().parse().unwrap_or(0);
                } else if meta_line == "boundary" {
                    is_boundary = true;
                } else if let Some(rest) = meta_line.strip_prefix("filename ") {
                    filename = rest.to_string();
                }
            }
            metas.insert(
                sha.to_string(),
                CommitMeta {
                    author_ts,
                    is_boundary,
                    filename,
                },
            );
        } else {
            while let Some(&next_line) = lines_iter.peek() {
                if next_line.starts_with('\t') {
                    break;
                }
                lines_iter.next();
            }
        }

        let content_line = lines_iter.next()?;
        let code_line = content_line.strip_prefix('\t').unwrap_or(content_line);
        let meta = &metas[sha];

        let origin = if let Some(oldest) = oldest_commit
            && meta.is_boundary
        {
            if sha == oldest
                && let Some(prev_vec) = prev_origins.and_then(|m| m.get(&meta.filename))
                && orig_lineno >= 1
                && orig_lineno <= prev_vec.len()
            {
                prev_vec[orig_lineno - 1]
            } else {
                return None;
            }
        } else {
            let orig_oid = Oid::from_str(sha).ok()?;
            LineOrigin {
                timestamp: meta.author_ts,
                orig_oid,
            }
        };

        origins.push(origin);
        let trimmed = code_line.trim();
        if !trimmed.is_empty() {
            let idx = final_lineno.saturating_sub(1);
            if best_cand.as_ref().is_none_or(|&(best_ts, best_idx, _, _)| {
                origin.timestamp < best_ts || (origin.timestamp == best_ts && idx < best_idx)
            }) {
                best_cand = Some((origin.timestamp, idx, trimmed.to_string(), origin.orig_oid));
            }
        }
    }

    let candidate = best_cand.map(|(ts, idx, content, orig_oid)| FossilCandidate {
        timestamp: ts,
        file: path.to_string(),
        content,
        year: format_year(ts),
        commit: short_hash(orig_oid),
        line: (idx + 1) as u32,
    });
    Some((origins, candidate))
}

fn run_git_blame(
    repo_path: &Path,
    commit_oid: Oid,
    path: &str,
    oldest_commit: Option<Oid>,
    prev_origins: Option<&FileLineOrigins>,
) -> Option<(Vec<LineOrigin>, Option<FossilCandidate>)> {
    let rev_spec = match oldest_commit {
        Some(prev) => format!("{prev}..{commit_oid}"),
        None => commit_oid.to_string(),
    };
    let output = Command::new("git")
        .arg("-C")
        .arg(repo_path)
        .args(["blame", "--porcelain", "-M", &rev_spec, "--", path])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let oldest_str = oldest_commit.map(|o| o.to_string());
    parse_git_blame_porcelain(&output.stdout, path, oldest_str.as_deref(), prev_origins)
}

fn blame_single_file(
    repo_path: &Path,
    commit_oid: Oid,
    path: String,
    prev_commit_oid: Option<Oid>,
    prev_origins: Option<&FileLineOrigins>,
    fallback_count: &AtomicUsize,
) -> Option<BlameResult> {
    let (origins, candidate) =
        if let (Some(prev_oid), Some(prev_map)) = (prev_commit_oid, prev_origins) {
            if let Some(inc) =
                run_git_blame(repo_path, commit_oid, &path, Some(prev_oid), Some(prev_map))
            {
                inc
            } else {
                fallback_count.fetch_add(1, Ordering::Relaxed);
                run_git_blame(repo_path, commit_oid, &path, None, None)?
            }
        } else {
            run_git_blame(repo_path, commit_oid, &path, None, None)?
        };
    let mut year_counts: HashMap<String, u32> = HashMap::new();
    for origin in &origins {
        *year_counts
            .entry(format_year(origin.timestamp))
            .or_insert(0) += 1;
    }
    Some((path, year_counts, candidate, origins))
}

/// Blames files concurrently using Rayon + native `git blame` (with commit-graph & changed-paths).
fn process_blame(
    repo_path: &Path,
    commit_oid: Oid,
    files_to_blame: Vec<String>,
    prev_commit_oid: Option<Oid>,
    prev_origins: Option<&FileLineOrigins>,
) -> (
    FileCompositions,
    HashMap<String, FossilCandidate>,
    FileLineOrigins,
) {
    let fallback_count = AtomicUsize::new(0);
    let results: Vec<_> = files_to_blame
        .into_par_iter()
        .filter_map(|path| {
            blame_single_file(
                repo_path,
                commit_oid,
                path,
                prev_commit_oid,
                prev_origins,
                &fallback_count,
            )
        })
        .collect();
    let fb = fallback_count.load(Ordering::Relaxed);
    if fb > 0 {
        debug!("Incremental blame fallbacks: {fb}");
    }

    let mut compositions = HashMap::with_capacity(results.len());
    let mut candidates = HashMap::new();
    let mut new_origins = HashMap::with_capacity(results.len());
    for (path, counts, candidate, origins) in results {
        compositions.insert(path.clone(), counts);
        new_origins.insert(path.clone(), origins);
        if let Some(cand) = candidate {
            candidates.insert(path, cand);
        }
    }
    (compositions, candidates, new_origins)
}

/// Identifies the Genesis fossil from the oldest root commit's first alphabetical non-empty line.
fn find_genesis_fossil(repo: &Repository) -> Result<Fossil, git2::Error> {
    let mut revwalk = repo.revwalk()?;
    revwalk.push_head()?;
    revwalk.set_sorting(git2::Sort::TIME | git2::Sort::REVERSE)?;

    let mut roots: Vec<(Oid, i64)> = Vec::new();
    for oid in revwalk {
        let oid = oid?;
        let commit = repo.find_commit(oid)?;
        if commit.parent_count() == 0 {
            roots.push((oid, commit.author().when().seconds()));
        }
    }
    roots.sort_by_key(|(_, ts)| *ts);

    for (root_oid, author_time) in roots {
        let tree = repo.find_commit(root_oid)?.tree()?;
        let mut entries = Vec::new();
        tree.walk(git2::TreeWalkMode::PreOrder, |root, entry| {
            if entry.kind() == Some(ObjectType::Blob)
                && entry.filemode() != i32::from(git2::FileMode::Link)
            {
                entries.push((
                    format!("{}{}", root, entry.name().unwrap_or("")),
                    entry.id(),
                ));
            }
            git2::TreeWalkResult::Ok
        })?;
        entries.sort_by(|a, b| {
            let a_non_source = classify_file(&a.0).0 != FileCategory::Source;
            let b_non_source = classify_file(&b.0).0 != FileCategory::Source;
            a_non_source.cmp(&b_non_source).then_with(|| a.0.cmp(&b.0))
        });

        for (file_path, blob_oid) in entries {
            let blob = repo.find_blob(blob_oid)?;
            if blob.is_binary() || blob.size() == 0 || blob.size() > MAX_FILE_SIZE_BYTES {
                continue;
            }
            if let Ok(text) = std::str::from_utf8(blob.content())
                && let Some((idx, line)) =
                    text.lines().enumerate().find(|(_, l)| !l.trim().is_empty())
            {
                let file_category = classify_file(&file_path).0;
                return Ok(Fossil {
                    timestamp: author_time,
                    file: file_path,
                    file_category,
                    content: line.trim().to_string(),
                    content_notice: None,
                    year: format_year(author_time),
                    commit: short_hash(root_oid),
                    view_commit: root_oid.to_string(),
                    line: (idx + 1) as u32,
                });
            }
        }
    }
    Err(git2::Error::from_str(
        "No non-empty lines found in root commits",
    ))
}

fn get_default_branch_name(repo: &Repository) -> String {
    let sym_refs = [
        repo.head()
            .ok()
            .and_then(|r| r.symbolic_target().ok().flatten().map(str::to_string)),
        repo.find_reference("refs/remotes/origin/HEAD")
            .ok()
            .and_then(|r| r.symbolic_target().ok().flatten().map(str::to_string)),
    ];
    if let Some(target) = sym_refs.into_iter().flatten().next() {
        return target.rsplit('/').next().unwrap_or("main").to_string();
    }
    for branch in ["main", "master"] {
        if repo.find_branch(branch, git2::BranchType::Local).is_ok()
            || repo
                .find_branch(&format!("origin/{branch}"), git2::BranchType::Remote)
                .is_ok()
        {
            return branch.to_string();
        }
    }
    "main".to_string()
}

fn resolve_sidecar_path(output_path: &Path, explicit: Option<&Path>, suffix: &str) -> PathBuf {
    if let Some(path) = explicit {
        return path.to_path_buf();
    }
    let name = output_path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("history.jsonl");
    let sidecar_name = if name.ends_with("_history.jsonl") {
        name.replace("_history.jsonl", suffix)
    } else {
        format!("{name}{}", suffix.replace('_', "."))
    };
    output_path.with_file_name(sidecar_name)
}

fn rewrite_jsonl_keeping(path: &Path, keep: &HashSet<String>) {
    let Ok(file) = File::open(path) else {
        return;
    };
    let kept: Vec<String> = BufReader::new(file)
        .lines()
        .map_while(Result::ok)
        .filter(|line| {
            serde_json::from_str::<serde_json::Value>(line)
                .ok()
                .and_then(|v| v.get("snapshot_date")?.as_str().map(|d| keep.contains(d)))
                .unwrap_or(false)
        })
        .collect();
    if let Ok(mut out) = File::create(path) {
        for line in kept {
            let _ = writeln!(out, "{line}");
        }
    }
}

fn prepare_reprocess(
    output_path: &Path,
    activity_path: &Path,
    deps_path: &Path,
    reprocess: &str,
) -> (bool, HashSet<String>) {
    if reprocess == "all" || !output_path.exists() {
        let _ = fs::remove_file(output_path);
        let _ = fs::remove_file(activity_path);
        let _ = fs::remove_file(deps_path);
        return (false, HashSet::new());
    }

    let mut processed: HashSet<String> = File::open(output_path)
        .ok()
        .map(|f| {
            BufReader::new(f)
                .lines()
                .map_while(Result::ok)
                .filter_map(|line| {
                    serde_json::from_str::<SnapshotData>(&line)
                        .ok()
                        .map(|s| s.snapshot_date)
                })
                .collect()
        })
        .unwrap_or_default();

    let original_len = processed.len();
    if reprocess == "last" {
        if let Some(max_period) = processed.iter().max().cloned() {
            processed.remove(&max_period);
        }
    } else if !reprocess.is_empty() {
        processed.retain(|p| p.as_str() < reprocess);
    }

    if processed.len() < original_len {
        rewrite_jsonl_keeping(output_path, &processed);
        rewrite_jsonl_keeping(activity_path, &processed);
        rewrite_jsonl_keeping(deps_path, &processed);
    }
    (true, processed)
}

fn load_matching_state(state_path: &Path, last_commit: Option<Oid>) -> FileCompositions {
    let Some(last_oid) = last_commit else {
        return HashMap::new();
    };
    let Ok(file) = File::open(state_path) else {
        return HashMap::new();
    };
    match serde_json::from_reader::<_, StateData>(BufReader::new(file)) {
        Ok(state) if state.commit_hash == last_oid.to_string() => {
            info!(
                "Restoring in-memory state from commit {}",
                state.commit_hash
            );
            state.file_compositions
        }
        Ok(state) => {
            info!(
                "State commit ({}) does not match last processed snapshot commit. Starting fresh.",
                state.commit_hash
            );
            HashMap::new()
        }
        Err(e) => {
            error!(
                "Could not parse state file {:?}: {e}. Starting clean.",
                state_path
            );
            HashMap::new()
        }
    }
}

fn aggregate_buckets(file_compositions: &FileCompositions) -> Vec<CompositionBucket> {
    let mut map: HashMap<(FileCategory, &str, i32), (u64, u32)> = HashMap::new();
    for (path, year_counts) in file_compositions {
        let (category, lang) = classify_file(path);
        for (year_str, &lines) in year_counts {
            let Ok(author_year) = year_str.parse::<i32>() else {
                continue;
            };
            let entry = map.entry((category, lang, author_year)).or_insert((0, 0));
            entry.0 += u64::from(lines);
            entry.1 += 1;
        }
    }
    let mut buckets: Vec<CompositionBucket> = map
        .into_iter()
        .map(
            |((file_category, language, author_year), (line_count, file_count))| {
                CompositionBucket {
                    file_category,
                    language: language.to_string(),
                    author_year,
                    line_count,
                    file_count,
                }
            },
        )
        .collect();
    buckets.sort_by(|a, b| {
        a.file_category
            .cmp(&b.file_category)
            .then_with(|| a.language.cmp(&b.language))
            .then_with(|| a.author_year.cmp(&b.author_year))
    });
    buckets
}

fn run_snapshots(
    args: &Args,
    activity_path: &Path,
    deps_path: &Path,
    periods: &[(String, Oid, i64)],
    processed: &HashSet<String>,
    file_compositions: &mut FileCompositions,
    file_candidates: &mut HashMap<String, FossilCandidate>,
) {
    let mut out_file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&args.output)
        .unwrap();
    if let Some(parent) = activity_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let mut activity_file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(activity_path)
        .unwrap();
    if let Some(parent) = deps_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let mut deps_file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(deps_path)
        .unwrap();

    let repo = Repository::open(&args.repo_path).unwrap();
    let mut prev_tree_oid: Option<Oid> = None;
    let mut prev_commit_oid: Option<Oid> = None;
    let mut prev_blobs: HashMap<String, Oid> = HashMap::new();
    let mut deps_cache = deps::DepsCache::new();
    let mut blob_valid_cache: HashMap<Oid, bool> = HashMap::new();
    let mut file_line_origins: FileLineOrigins = HashMap::new();

    for (idx, (period, commit_oid, commit_ts)) in periods.iter().enumerate() {
        let curr_tree = repo.find_commit(*commit_oid).unwrap().tree().unwrap();

        if processed.contains(period) {
            info!(
                "[{}/{}] Period {} already processed. Skipping.",
                idx + 1,
                periods.len(),
                period
            );
            prev_tree_oid = Some(curr_tree.id());
            prev_commit_oid = Some(*commit_oid);
            continue;
        }

        let tracked = get_tracked_files(&repo, &curr_tree, &mut blob_valid_cache).unwrap();
        let tracked_source_files = tracked
            .keys()
            .filter(|p| classify_file(p).0 == FileCategory::Source)
            .count();
        let changed_from_prev = prev_tree_oid.map(|old_oid| {
            let old_tree = repo.find_tree(old_oid).unwrap();
            get_changed_files(&repo, &old_tree, &curr_tree).unwrap()
        });
        let files_changed_count = changed_from_prev.as_ref().map_or(tracked.len(), |c| {
            c.iter().filter(|f| tracked.contains_key(*f)).count()
        }) as u32;
        let (files_to_blame, transferred_origins): (Vec<String>, FileLineOrigins) =
            match changed_from_prev {
                Some(changed) if !file_compositions.is_empty() => {
                    // Transfer exact-content renames/moves in O(1) without re-blaming
                    let mut moved_by_oid: HashMap<Oid, String> = HashMap::new();
                    for (old_path, old_oid) in &prev_blobs {
                        if (!tracked.contains_key(old_path)
                            || tracked.get(old_path) != Some(old_oid))
                            && file_compositions.contains_key(old_path)
                        {
                            moved_by_oid
                                .entry(*old_oid)
                                .or_insert_with(|| old_path.clone());
                        }
                    }
                    let mut transferred_comps: FileCompositions = HashMap::new();
                    let mut transferred_cands: HashMap<String, FossilCandidate> = HashMap::new();
                    let mut transferred_origins: FileLineOrigins = HashMap::new();
                    let mut to_blame = Vec::new();
                    for path in changed {
                        let Some(&curr_oid) = tracked.get(&path) else {
                            continue;
                        };
                        if let Some(old_path) = moved_by_oid.get(&curr_oid)
                            && let Some(comp) = file_compositions.get(old_path)
                        {
                            transferred_comps.insert(path.clone(), comp.clone());
                            if let Some(mut cand) = file_candidates.get(old_path).cloned() {
                                cand.file = path.clone();
                                transferred_cands.insert(path.clone(), cand);
                            }
                            if let Some(orig) = file_line_origins.get(old_path) {
                                transferred_origins.insert(path, orig.clone());
                            }
                            continue;
                        }
                        to_blame.push(path);
                    }

                    file_compositions.retain(|f, _| {
                        tracked.contains_key(f) && !transferred_comps.contains_key(f)
                    });
                    file_candidates.retain(|f, _| {
                        tracked.contains_key(f) && !transferred_comps.contains_key(f)
                    });
                    for f in &to_blame {
                        file_compositions.remove(f);
                        file_candidates.remove(f);
                    }
                    file_compositions.extend(transferred_comps);
                    file_candidates.extend(transferred_cands);
                    (to_blame, transferred_origins)
                }
                _ => (tracked.keys().cloned().collect(), HashMap::new()),
            };

        let activity_start = Instant::now();
        let (activity, file_touches) = telemetry::compute_snapshot_activity_with_touches(
            &repo,
            prev_commit_oid,
            *commit_oid,
            period,
            files_changed_count,
            tracked_source_files,
        )
        .unwrap();

        let mut slow_to_blame = Vec::new();
        if prev_commit_oid.is_some() && !file_line_origins.is_empty() {
            for path in files_to_blame {
                if let (Some(&curr_blob_oid), Some(&touch)) =
                    (tracked.get(&path), file_touches.get(&path))
                    && let Some((p, counts, cand, origs)) = try_fast_single_commit(
                        &repo,
                        *commit_oid,
                        &path,
                        curr_blob_oid,
                        prev_blobs.get(&path).copied(),
                        file_line_origins.get(&path),
                        touch,
                    )
                {
                    file_compositions.insert(p.clone(), counts);
                    if let Some(c) = cand {
                        file_candidates.insert(p.clone(), c);
                    }
                    file_line_origins.insert(p, origs);
                    continue;
                }
                slow_to_blame.push(path);
            }
        } else {
            slow_to_blame = files_to_blame;
        }

        info!(
            "[{}/{}] Period {}: blaming {} files (fast-pathed rest in {:.2?})...",
            idx + 1,
            periods.len(),
            period,
            slow_to_blame.len(),
            activity_start.elapsed()
        );
        let start = Instant::now();
        let prev_origins_ref = if file_line_origins.is_empty() {
            None
        } else {
            Some(&file_line_origins)
        };
        let (new_comps, new_cands, new_origins) = process_blame(
            &args.repo_path,
            *commit_oid,
            slow_to_blame,
            prev_commit_oid,
            prev_origins_ref,
        );
        file_compositions.extend(new_comps);
        file_candidates.extend(new_cands);
        file_line_origins.retain(|f, _| tracked.contains_key(f));
        file_line_origins.extend(transferred_origins);
        file_line_origins.extend(new_origins);
        prev_blobs = tracked;

        let buckets = aggregate_buckets(file_compositions);
        let total_lines: u64 = buckets.iter().map(|b| b.line_count).sum();
        info!(
            "Period {} done in {:.2?}. Total lines: {}",
            period,
            start.elapsed(),
            total_lines
        );

        let snap = SnapshotData {
            snapshot_date: period.clone(),
            commit_hash: commit_oid.to_string(),
            commit_timestamp: *commit_ts,
            buckets,
        };
        writeln!(out_file, "{}", serde_json::to_string(&snap).unwrap()).unwrap();
        writeln!(
            activity_file,
            "{}",
            serde_json::to_string(&activity).unwrap()
        )
        .unwrap();

        if let Ok(dep_records) = deps::collect_snapshot_dependencies(
            &repo,
            &curr_tree,
            period,
            &commit_oid.to_string(),
            &mut deps_cache,
        ) {
            for rec in dep_records {
                writeln!(deps_file, "{}", serde_json::to_string(&rec).unwrap()).unwrap();
            }
        }

        let _ = out_file.flush();
        let _ = activity_file.flush();
        let _ = deps_file.flush();
        save_state_atomic(&args.state, &commit_oid.to_string(), file_compositions);
        prev_tree_oid = Some(curr_tree.id());
        prev_commit_oid = Some(*commit_oid);
    }
}

fn save_state_atomic(state_path: &Path, commit_hash: &str, file_compositions: &FileCompositions) {
    if let Some(parent) = state_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp_path = state_path.with_extension("json.tmp");
    let Ok(state_file) = File::create(&tmp_path) else {
        return;
    };
    let state = StateData {
        commit_hash: commit_hash.to_string(),
        file_compositions: file_compositions.clone(),
    };
    let mut writer = BufWriter::new(state_file);
    if serde_json::to_writer(&mut writer, &state).is_ok() && writer.flush().is_ok() {
        let _ = fs::rename(&tmp_path, state_path);
    } else {
        let _ = fs::remove_file(&tmp_path);
    }
}

fn backfill_fossil_candidates(
    repo: &Repository,
    repo_path: &Path,
    last_oid: Oid,
    file_compositions: &mut FileCompositions,
    file_candidates: &mut HashMap<String, FossilCandidate>,
) {
    if file_compositions.is_empty()
        && let Ok(tree) = repo.find_commit(last_oid).and_then(|c| c.tree())
        && let Ok(files) = get_tracked_files(repo, &tree, &mut HashMap::new())
    {
        let file_list: Vec<String> = files.into_keys().collect();
        if !file_list.is_empty() {
            let (comps, cands, _) = process_blame(repo_path, last_oid, file_list, None, None);
            file_compositions.extend(comps);
            file_candidates.extend(cands);
        }
    }

    if let Some(oldest_year) = file_compositions
        .values()
        .flat_map(|c| c.keys())
        .filter_map(|y| y.parse::<u32>().ok())
        .min()
    {
        let oldest_str = oldest_year.to_string();
        let missing: Vec<String> = file_compositions
            .iter()
            .filter(|(f, comp)| comp.contains_key(&oldest_str) && !file_candidates.contains_key(*f))
            .map(|(f, _)| f.clone())
            .collect();
        if !missing.is_empty() {
            let (_, cands, _) = process_blame(repo_path, last_oid, missing, None, None);
            file_candidates.extend(cands);
        }
    }
}

fn extract_and_save_fossils(
    args: &Args,
    fossils_path: &Path,
    periods: &[(String, Oid, i64)],
    file_compositions: &mut FileCompositions,
    file_candidates: &mut HashMap<String, FossilCandidate>,
) {
    let repo = Repository::open(&args.repo_path).unwrap();
    let mut genesis = find_genesis_fossil(&repo).unwrap_or_else(|e| {
        error!("Failed to find genesis fossil: {e}");
        Fossil::default()
    });

    let view_commit = periods
        .last()
        .map(|(_, oid, _)| oid.to_string())
        .unwrap_or_else(|| get_default_branch_name(&repo));

    if let Some((_, last_oid, _)) = periods.last() {
        backfill_fossil_candidates(
            &repo,
            &args.repo_path,
            *last_oid,
            file_compositions,
            file_candidates,
        );
    }

    let source_only: Vec<&FossilCandidate> = file_candidates
        .values()
        .filter(|c| classify_file(&c.file).0 == FileCategory::Source)
        .collect();
    let pool: Vec<&FossilCandidate> = if source_only.is_empty() {
        file_candidates.values().collect()
    } else {
        source_only
    };

    let mut survivor = pool
        .into_iter()
        .min_by(|a, b| {
            a.timestamp
                .cmp(&b.timestamp)
                .then_with(|| a.file.cmp(&b.file))
                .then_with(|| a.line.cmp(&b.line))
        })
        .map(|oldest| Fossil {
            timestamp: oldest.timestamp,
            file: oldest.file.clone(),
            file_category: classify_file(&oldest.file).0,
            content: oldest.content.clone(),
            content_notice: None,
            year: oldest.year.clone(),
            commit: oldest.commit.clone(),
            view_commit: view_commit.clone(),
            line: oldest.line,
        })
        .unwrap_or(Fossil {
            view_commit,
            ..Fossil::default()
        });

    let detected_spdx = args
        .license
        .as_deref()
        .or_else(|| license::detect_spdx_license(&repo));
    license::apply_license_policy(
        &mut genesis.content,
        &mut genesis.content_notice,
        detected_spdx,
        args.include_fossil_content,
    );
    license::apply_license_policy(
        &mut survivor.content,
        &mut survivor.content_notice,
        detected_spdx,
        args.include_fossil_content,
    );

    let complete = !genesis.file.is_empty()
        && genesis.line > 0
        && !survivor.file.is_empty()
        && survivor.line > 0;

    if complete {
        if let Some(parent) = fossils_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        match File::create(fossils_path) {
            Ok(file) => match serde_json::to_writer(
                BufWriter::new(file),
                &FossilsRecord { genesis, survivor },
            ) {
                Ok(()) => info!("Saved fossil records to {:?}", fossils_path),
                Err(e) => error!("Failed to write fossil records to {:?}: {e}", fossils_path),
            },
            Err(e) => error!(
                "Failed to create fossil records file at {:?}: {e}",
                fossils_path
            ),
        }
    } else {
        let _ = fs::remove_file(fossils_path);
        error!(
            "Fossils incomplete (genesis: {:?}, survivor: {:?}). Omitting.",
            genesis.file, survivor.file
        );
    }
}

fn main() {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info")).init();
    let args = Args::parse();
    if !args.repo_path.exists() {
        error!("Repository path does not exist: {:?}", args.repo_path);
        exit(1);
    }
    if args.commit_telemetry_only {
        let out_path = args
            .commit_telemetry_output
            .clone()
            .unwrap_or_else(|| args.output.clone());
        let repo = Repository::open(&args.repo_path).unwrap_or_else(|e| {
            error!("Failed to open repository {:?}: {e}", args.repo_path);
            exit(1);
        });
        let months = telemetry::scan_commit_headers(&repo, &out_path).unwrap_or_else(|e| {
            error!("Commit-header telemetry scan failed: {e}");
            exit(1);
        });
        info!(
            "Wrote {months} monthly commit-telemetry records to {:?}",
            out_path
        );
        return;
    }

    info!("Starting Theseus Engine for {:?}", args.repo_path);
    let _ = Command::new("git")
        .arg("-C")
        .arg(&args.repo_path)
        .args(["commit-graph", "write", "--reachable", "--changed-paths"])
        .output();
    let fossils_path = resolve_sidecar_path(&args.output, args.fossils.as_deref(), "_fossils.json");
    let activity_path = resolve_sidecar_path(
        &args.output,
        args.activity_output.as_deref(),
        "_activity.jsonl",
    );
    let deps_path = resolve_sidecar_path(&args.output, args.deps_output.as_deref(), "_deps.jsonl");
    let periods = get_snapshot_periods(&args.repo_path, args.granularity).unwrap_or_else(|e| {
        error!("Failed to get snapshot periods: {e}");
        exit(1);
    });
    info!("Found {} snapshot periods to process.", periods.len());

    if let Some(parent) = args.output.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    let (is_append, processed) = prepare_reprocess(
        &args.output,
        &activity_path,
        &deps_path,
        args.reprocess.as_deref().unwrap_or(""),
    );
    let last_commit = periods
        .iter()
        .filter(|(p, _, _)| processed.contains(p))
        .map(|(_, oid, _)| *oid)
        .next_back();
    let mut file_compositions = if is_append {
        load_matching_state(&args.state, last_commit)
    } else {
        HashMap::new()
    };
    let mut file_candidates = HashMap::new();

    let start = Instant::now();
    run_snapshots(
        &args,
        &activity_path,
        &deps_path,
        &periods,
        &processed,
        &mut file_compositions,
        &mut file_candidates,
    );
    extract_and_save_fossils(
        &args,
        &fossils_path,
        &periods,
        &mut file_compositions,
        &mut file_candidates,
    );
    info!("Engine finished in {:.2?}", start.elapsed());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_state_data_serde_roundtrip() {
        let comps = HashMap::from([(
            "src/lib.rs".to_string(),
            HashMap::from([("2024".to_string(), 100), ("2025".to_string(), 250)]),
        )]);
        let state = StateData {
            commit_hash: "abcdef1234567890".to_string(),
            file_compositions: comps,
        };
        let json_str = serde_json::to_string(&state).unwrap();
        let deserialized: StateData = serde_json::from_str(&json_str).unwrap();
        assert_eq!(deserialized.commit_hash, "abcdef1234567890");
        assert_eq!(deserialized.file_compositions["src/lib.rs"]["2024"], 100);
        assert_eq!(deserialized.file_compositions["src/lib.rs"]["2025"], 250);
    }

    #[test]
    fn test_fossils_record_serde_roundtrip() {
        let fossils = FossilsRecord {
            genesis: Fossil {
                timestamp: 1600000000,
                file: "README.md".to_string(),
                file_category: FileCategory::Docs,
                content: "# Title".to_string(),
                content_notice: None,
                year: "2020".to_string(),
                commit: "abc1234".to_string(),
                view_commit: "abc1234567890".to_string(),
                line: 1,
            },
            survivor: Fossil {
                timestamp: 1650000000,
                file: "src/main.rs".to_string(),
                file_category: FileCategory::Source,
                content: "fn main() {}".to_string(),
                content_notice: None,
                year: "2022".to_string(),
                commit: "def5678".to_string(),
                view_commit: "main".to_string(),
                line: 1,
            },
        };
        let deserialized: FossilsRecord =
            serde_json::from_str(&serde_json::to_string(&fossils).unwrap()).unwrap();
        assert_eq!(deserialized.genesis.file, "README.md");
        assert_eq!(deserialized.survivor.view_commit, "main");
    }

    #[test]
    fn test_save_state_atomic_writes_cleanly_without_leaving_temp() {
        let dir = std::env::temp_dir().join("theseus_atomic_state_test");
        let _ = fs::remove_dir_all(&dir);
        let state_path = dir.join("repo_state.json");
        let comps = HashMap::from([(
            "src/main.rs".to_string(),
            HashMap::from([("2025".to_string(), 42)]),
        )]);
        save_state_atomic(&state_path, "deadbeef", &comps);
        assert!(state_path.exists());
        assert!(!state_path.with_extension("json.tmp").exists());
        let loaded: StateData =
            serde_json::from_reader(BufReader::new(File::open(&state_path).unwrap())).unwrap();
        assert_eq!(loaded.commit_hash, "deadbeef");
        assert_eq!(loaded.file_compositions["src/main.rs"]["2025"], 42);
        let _ = fs::remove_dir_all(&dir);
    }
}
