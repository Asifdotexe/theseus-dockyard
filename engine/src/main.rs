mod classify;
mod deps;
mod license;
mod telemetry;

use clap::{Parser, ValueEnum};
use classify::{FileCategory, classify_file};
use log::{error, info};
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::process::exit;
use std::time::Instant;

use chrono::{TimeZone, Utc};
use git2::{BlameOptions, DiffFindOptions, DiffOptions, ObjectType, Oid, Repository, Tree};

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
    #[arg(short, long)]
    output: PathBuf,
    /// Path to the JSON state file storing per-file line counts for incremental runs
    #[arg(short, long)]
    state: PathBuf,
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

fn get_tracked_files(repo: &Repository, tree: &Tree) -> Result<HashSet<String>, git2::Error> {
    let mut files = HashSet::new();
    tree.walk(git2::TreeWalkMode::PreOrder, |root, entry| {
        if entry.kind() == Some(ObjectType::Commit)
            || entry.filemode() == i32::from(git2::FileMode::Link)
        {
            return git2::TreeWalkResult::Ok;
        }
        if entry.kind() == Some(ObjectType::Blob)
            && let Ok(blob) = repo.find_blob(entry.id())
            && !blob.is_binary()
            && blob.size() > 0
            && blob.size() <= MAX_FILE_SIZE_BYTES
        {
            files.insert(format!("{}{}", root, entry.name().unwrap_or("")));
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
    let mut diff = repo.diff_tree_to_tree(Some(old_tree), Some(new_tree), Some(&mut diffopts))?;
    let mut find_opts = DiffFindOptions::new();
    find_opts.renames(true).copies(true);
    let _ = diff.find_similar(Some(&mut find_opts));

    let mut changed = HashSet::new();
    diff.print(git2::DiffFormat::NameOnly, |delta, _, _| {
        if let Some(path_str) = delta.new_file().path().and_then(|p| p.to_str()) {
            changed.insert(path_str.to_string());
        }
        true
    })?;
    Ok(changed)
}

fn oldest_line_candidate(
    repo: &Repository,
    commit_oid: Oid,
    path: &str,
    hunks: &[(i64, u32, u32, Oid)],
) -> Option<FossilCandidate> {
    let tree = repo.find_commit(commit_oid).ok()?.tree().ok()?;
    let entry = tree.get_path(Path::new(path)).ok()?;
    let blob = repo.find_blob(entry.id()).ok()?;
    if blob.is_binary() || blob.size() == 0 {
        return None;
    }
    let lines: Vec<&str> = std::str::from_utf8(blob.content()).ok()?.lines().collect();

    for &(ts, start_line, num_lines, orig_oid) in hunks {
        let start = start_line.saturating_sub(1) as usize;
        let end = (start + num_lines as usize).min(lines.len());
        for (offset, line) in lines[start..end].iter().enumerate() {
            let trimmed = line.trim();
            if !trimmed.is_empty() {
                return Some(FossilCandidate {
                    timestamp: ts,
                    file: path.to_string(),
                    content: trimmed.to_string(),
                    year: format_year(ts),
                    commit: short_hash(orig_oid),
                    line: (start + offset + 1) as u32,
                });
            }
        }
    }
    None
}

fn blame_single_file(
    repo: &Repository,
    commit_oid: Oid,
    path: String,
) -> Option<(String, HashMap<String, u32>, Option<FossilCandidate>)> {
    let mut opts = BlameOptions::new();
    opts.newest_commit(commit_oid)
        .track_copies_same_file(true)
        .track_copies_same_commit_moves(true)
        .track_copies_same_commit_copies(true)
        .track_copies_any_commit_copies(true);

    let blame = repo.blame_file(Path::new(&path), Some(&mut opts)).ok()?;
    let mut year_counts = HashMap::new();
    let mut hunks = Vec::new();

    for hunk in blame.iter() {
        let Some(sig) = hunk.orig_signature().or_else(|| hunk.final_signature()) else {
            continue;
        };
        let secs = sig.when().seconds();
        let lines = hunk.lines_in_hunk() as u32;
        *year_counts.entry(format_year(secs)).or_insert(0) += lines;
        let oid = if hunk.orig_commit_id().is_zero() {
            hunk.final_commit_id()
        } else {
            hunk.orig_commit_id()
        };
        hunks.push((secs, hunk.final_start_line() as u32, lines, oid));
    }

    hunks.sort_by_key(|h| h.0);
    let candidate = oldest_line_candidate(repo, commit_oid, &path, &hunks);
    Some((path, year_counts, candidate))
}

/// Blames files concurrently using Rayon, giving each worker thread its own `Repository`.
fn process_blame(
    repo_path: &Path,
    commit_oid: Oid,
    files_to_blame: Vec<String>,
) -> (FileCompositions, HashMap<String, FossilCandidate>) {
    let results: Vec<_> = files_to_blame
        .into_par_iter()
        .map_init(
            || Repository::open(repo_path).ok(),
            |repo_opt, path| blame_single_file(repo_opt.as_ref()?, commit_oid, path),
        )
        .flatten()
        .collect();

    let mut compositions = HashMap::with_capacity(results.len());
    let mut candidates = HashMap::new();
    for (path, counts, candidate) in results {
        compositions.insert(path.clone(), counts);
        if let Some(cand) = candidate {
            candidates.insert(path, cand);
        }
    }
    (compositions, candidates)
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

    let mut prev_tree_oid: Option<Oid> = None;
    let mut prev_commit_oid: Option<Oid> = None;
    let mut deps_cache = deps::DepsCache::new();

    for (idx, (period, commit_oid, commit_ts)) in periods.iter().enumerate() {
        let repo = Repository::open(&args.repo_path).unwrap();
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

        let tracked = get_tracked_files(&repo, &curr_tree).unwrap();
        let tracked_source_files = tracked
            .iter()
            .filter(|p| classify_file(p).0 == FileCategory::Source)
            .count();
        let changed_from_prev = prev_tree_oid.map(|old_oid| {
            let old_tree = repo.find_tree(old_oid).unwrap();
            get_changed_files(&repo, &old_tree, &curr_tree).unwrap()
        });
        let files_changed_count = changed_from_prev.as_ref().map_or(tracked.len(), |c| {
            c.iter().filter(|f| tracked.contains(*f)).count()
        }) as u32;
        let files_to_blame: Vec<String> = match changed_from_prev {
            Some(changed) if !file_compositions.is_empty() => {
                file_compositions.retain(|f, _| tracked.contains(f) && !changed.contains(f));
                file_candidates.retain(|f, _| tracked.contains(f) && !changed.contains(f));
                changed
                    .into_iter()
                    .filter(|f| tracked.contains(f))
                    .collect()
            }
            _ => tracked.iter().cloned().collect(),
        };

        info!(
            "[{}/{}] Period {}: blaming {} files...",
            idx + 1,
            periods.len(),
            period,
            files_to_blame.len()
        );
        let start = Instant::now();
        let (new_comps, new_cands) = process_blame(&args.repo_path, *commit_oid, files_to_blame);
        file_compositions.extend(new_comps);
        file_candidates.extend(new_cands);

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

        let activity = telemetry::compute_snapshot_activity(
            &repo,
            prev_commit_oid,
            *commit_oid,
            period,
            files_changed_count,
            tracked_source_files,
        )
        .unwrap();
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
        && let Ok(files) = get_tracked_files(repo, &tree)
    {
        let file_list: Vec<String> = files.into_iter().collect();
        if !file_list.is_empty() {
            let (comps, cands) = process_blame(repo_path, last_oid, file_list);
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
            let (_, cands) = process_blame(repo_path, last_oid, missing);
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

    info!("Starting Theseus Engine for {:?}", args.repo_path);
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
