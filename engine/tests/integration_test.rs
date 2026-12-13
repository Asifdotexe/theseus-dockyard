use git2::{Repository, Signature, Time};
use serde_json::Value;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

struct TempDir(PathBuf);

impl TempDir {
    fn new(name: &str) -> Self {
        let dir =
            std::env::temp_dir().join(format!("theseus_engine_test_{name}_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        Self(dir)
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn commit_as(
    repo: &Repository,
    files: &[(&str, &str)],
    epoch_secs: i64,
    author_name: &str,
    author_email: &str,
    msg: &str,
) -> git2::Oid {
    let workdir = repo.workdir().unwrap();
    let mut index = repo.index().unwrap();
    for (path, content) in files {
        let full_path = workdir.join(path);
        if let Some(parent) = full_path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(&full_path, content).unwrap();
        index.add_path(Path::new(path)).unwrap();
    }
    index.write().unwrap();
    let tree_id = index.write_tree().unwrap();
    let tree = repo.find_tree(tree_id).unwrap();

    let sig = Signature::new(author_name, author_email, &Time::new(epoch_secs, 0)).unwrap();
    let parents: Vec<git2::Commit> = repo
        .head()
        .ok()
        .and_then(|h| h.peel_to_commit().ok())
        .into_iter()
        .collect();
    let parent_refs: Vec<&git2::Commit> = parents.iter().collect();
    repo.commit(Some("HEAD"), &sig, &sig, msg, &tree, &parent_refs)
        .unwrap()
}

fn run_engine_args(
    repo_dir: &Path,
    out: &Path,
    state: &Path,
    fossils: &Path,
    activity: &Path,
    extra: &[&str],
) {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_theseus-engine"));
    cmd.arg("--repo-path")
        .arg(repo_dir)
        .arg("--output")
        .arg(out)
        .arg("--state")
        .arg(state)
        .arg("--fossils")
        .arg(fossils)
        .arg("--activity-output")
        .arg(activity);
    for arg in extra {
        cmd.arg(arg);
    }
    let output = cmd.output().unwrap();
    assert!(
        output.status.success(),
        "theseus-engine failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
}

fn read_jsonl(path: &Path) -> Vec<Value> {
    fs::read_to_string(path)
        .unwrap()
        .lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| serde_json::from_str(l).unwrap())
        .collect()
}

fn bucket_lines(snap: &Value, category: &str, language: &str, year: i64) -> u64 {
    snap["buckets"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|b| {
            b["file_category"] == category && b["language"] == language && b["author_year"] == year
        })
        .map(|b| b["line_count"].as_u64().unwrap())
        .sum()
}

#[test]
fn end_to_end_monthly_telemetry_reprocess_and_license() {
    let tmp = TempDir::new("e2e_monthly");
    let repo_dir = tmp.0.join("repo");
    let repo = Repository::init(&repo_dir).unwrap();
    let huge_blob = "a\n".repeat(600_000); // > 1 MB, must be skipped

    // 2024-02-15 (non-quarterly month: proves uniform monthly sampling pre-2025)
    commit_as(
        &repo,
        &[
            (
                "license.md",
                "MIT License\nPermission is hereby granted, free of charge",
            ),
            (
                "pyproject.toml",
                "[project]\ndependencies = [\"pandas>=2.0\"]\n",
            ),
            ("Cargo.lock", "[[package]]\nname = \"demo\"\n"),
            ("CHANGELOG.md", "# Changelog\n- init\n"),
            ("src/main.rs", "fn a1() {}\nfn a2() {}\n"),
            ("src/huge.rs", &huge_blob),
        ],
        1707955200,
        "Alice",
        "alice@example.com",
        "init 2024-02",
    );
    // 2024-03-15
    commit_as(
        &repo,
        &[("src/mod1.rs", "pub fn m1() {}\n")],
        1710460800,
        "Alice",
        "alice@example.com",
        "add mod1 2024-03",
    );
    // 2025-01-15: bot commit + human commit in same month -> bulk touch (>30% of source files)
    commit_as(
        &repo,
        &[
            ("tests/test_a.py", "def test_ok():\n    assert True\n"),
            (
                "pyproject.toml",
                "[project]\ndependencies = [\"polars>=1.0\"]\n",
            ),
        ],
        1736899200,
        "dependabot[bot]",
        "dependabot[bot]@users.noreply.github.com",
        "bump deps",
    );
    commit_as(
        &repo,
        &[
            ("src/main.rs", "fn a1() {}\nfn a2_fmt() {}\n"),
            ("src/mod1.rs", "pub fn m1_fmt() {}\n"),
        ],
        1736985600,
        "Bob",
        "bob@example.com",
        "style: format all",
    );

    let out = tmp.0.join("out/history.jsonl");
    let state = tmp.0.join("out/state.json");
    let fossils = tmp.0.join("out/fossils.json");
    let activity = tmp.0.join("out/activity.jsonl");
    let deps_out = tmp.0.join("out/history.jsonl.deps.jsonl");

    // 1. Default monthly run on MIT repo
    run_engine_args(&repo_dir, &out, &state, &fossils, &activity, &[]);
    let snaps = read_jsonl(&out);
    let acts = read_jsonl(&activity);
    assert_eq!(snaps.len(), 3);
    assert_eq!(acts.len(), 3);

    let snap_dates: Vec<&str> = snaps
        .iter()
        .map(|s| s["snapshot_date"].as_str().unwrap())
        .collect();
    let act_dates: Vec<&str> = acts
        .iter()
        .map(|a| a["snapshot_date"].as_str().unwrap())
        .collect();
    assert_eq!(snap_dates, vec!["2024-02", "2024-03", "2025-01"]);
    assert_eq!(snap_dates, act_dates);

    // 2024-02: source/rust has 2 lines, lockfile & docs isolated, huge.rs excluded
    assert_eq!(bucket_lines(&snaps[0], "source", "rust", 2024), 2);
    assert_eq!(
        bucket_lines(&snaps[0], "generated_lockfile", "lockfile", 2024),
        2
    );
    assert_eq!(bucket_lines(&snaps[0], "docs", "markdown", 2024), 4);

    // 2025-01 activity: 2 commits, 2 unique authors, 1 bot commit, bulk event suspected
    assert_eq!(acts[2]["commits_in_month"], 2);
    assert_eq!(acts[2]["unique_authors_in_month"], 2);
    assert_eq!(acts[2]["bot_commits_in_month"], 1);
    assert_eq!(acts[2]["is_bulk_event_suspected"], true);

    // MIT repo keeps fossil content without notice and includes file_category per spec §3C
    let fossils_mit: Value = serde_json::from_str(&fs::read_to_string(&fossils).unwrap()).unwrap();
    assert_eq!(fossils_mit["genesis"]["file"], "src/main.rs");
    assert_eq!(fossils_mit["genesis"]["file_category"], "source");
    assert_eq!(fossils_mit["genesis"]["content"], "fn a1() {}");
    assert!(fossils_mit["genesis"].get("content_notice").is_none());
    assert_eq!(fossils_mit["survivor"]["file"], "src/main.rs");
    assert_eq!(fossils_mit["survivor"]["file_category"], "source");
    assert_eq!(fossils_mit["survivor"]["content"], "fn a1() {}");

    // Schema-contract check against 01-DATA_MODEL_AND_BLAME_CAPTURE.md §3A-3D
    for key in [
        "snapshot_date",
        "commit_hash",
        "commit_timestamp",
        "buckets",
    ] {
        assert!(snaps[0].get(key).is_some(), "missing snapshot key {key}");
    }
    for key in [
        "file_category",
        "language",
        "author_year",
        "line_count",
        "file_count",
    ] {
        assert!(
            snaps[0]["buckets"][0].get(key).is_some(),
            "missing bucket key {key}"
        );
    }
    for key in [
        "snapshot_date",
        "commits_in_month",
        "unique_authors_in_month",
        "lines_added_in_month",
        "lines_deleted_in_month",
        "files_changed_from_prev",
        "max_single_commit_files",
        "is_bulk_event_suspected",
        "bot_commits_in_month",
    ] {
        assert!(acts[0].get(key).is_some(), "missing activity key {key}");
    }

    // 2. --reprocess last, --reprocess 2024-03, and --reprocess all preserve 1:1 lockstep
    let deps_rows = read_jsonl(&deps_out);
    for key in [
        "snapshot_date",
        "commit_hash",
        "ecosystem",
        "manifest_path",
        "package",
        "version_spec",
        "dep_kind",
    ] {
        assert!(deps_rows[0].get(key).is_some(), "missing deps key {key}");
    }
    assert!(
        deps_rows
            .iter()
            .any(|d| d["snapshot_date"] == "2024-02" && d["package"] == "pandas")
    );
    assert!(
        !deps_rows
            .iter()
            .any(|d| d["snapshot_date"] == "2025-01" && d["package"] == "pandas")
    );
    assert!(
        deps_rows
            .iter()
            .any(|d| d["snapshot_date"] == "2025-01" && d["package"] == "polars")
    );

    for mode in ["last", "2024-03", "all"] {
        run_engine_args(
            &repo_dir,
            &out,
            &state,
            &fossils,
            &activity,
            &["--reprocess", mode],
        );
        assert_eq!(read_jsonl(&out), snaps);
        assert_eq!(read_jsonl(&activity), acts);
        assert_eq!(read_jsonl(&deps_out), deps_rows);
    }

    // 2b. Merge commit in 2025-02 must NOT double-count branch insertions
    let base_oid = repo.head().unwrap().target().unwrap();
    let base_commit = repo.find_commit(base_oid).unwrap();
    let sig_branch =
        Signature::new("Carol", "carol@example.com", &Time::new(1739577600, 0)).unwrap();
    let workdir = repo.workdir().unwrap();
    fs::write(
        workdir.join("src/feat.rs"),
        "pub fn f1() {}\npub fn f2() {}\n",
    )
    .unwrap();
    let mut idx = repo.index().unwrap();
    idx.add_path(Path::new("src/feat.rs")).unwrap();
    idx.write().unwrap();
    let branch_tree = repo.find_tree(idx.write_tree().unwrap()).unwrap();
    let branch_oid = repo
        .commit(
            None,
            &sig_branch,
            &sig_branch,
            "feat branch",
            &branch_tree,
            &[&base_commit],
        )
        .unwrap();
    let branch_commit = repo.find_commit(branch_oid).unwrap();
    let sig_merge =
        Signature::new("Alice", "alice@example.com", &Time::new(1739577700, 0)).unwrap();
    repo.commit(
        Some("HEAD"),
        &sig_merge,
        &sig_merge,
        "Merge feat branch",
        &branch_tree,
        &[&base_commit, &branch_commit],
    )
    .unwrap();

    run_engine_args(&repo_dir, &out, &state, &fossils, &activity, &[]);
    let acts_with_merge = read_jsonl(&activity);
    assert_eq!(acts_with_merge.len(), 4);
    assert_eq!(acts_with_merge[3]["snapshot_date"], "2025-02");
    assert_eq!(acts_with_merge[3]["commits_in_month"], 2);
    assert_eq!(acts_with_merge[3]["lines_added_in_month"], 2);

    // 3. --license GPL-3.0 redacts content and populates content_notice
    run_engine_args(
        &repo_dir,
        &out,
        &state,
        &fossils,
        &activity,
        &["--license", "GPL-3.0"],
    );
    let fossils_gpl: Value = serde_json::from_str(&fs::read_to_string(&fossils).unwrap()).unwrap();
    assert_eq!(fossils_gpl["genesis"]["content"], "");
    assert_eq!(
        fossils_gpl["genesis"]["content_notice"],
        "Content omitted: repository license is GPL-3.0 (non-permissive)"
    );
    assert_eq!(fossils_gpl["survivor"]["content"], "");

    // 4. --license GPL-3.0 --include-fossil-content overrides redaction
    run_engine_args(
        &repo_dir,
        &out,
        &state,
        &fossils,
        &activity,
        &["--license", "GPL-3.0", "--include-fossil-content"],
    );
    let fossils_forced: Value =
        serde_json::from_str(&fs::read_to_string(&fossils).unwrap()).unwrap();
    assert_eq!(fossils_forced["survivor"]["content"], "fn a1() {}");
    assert!(fossils_forced["survivor"].get("content_notice").is_none());

    // 5. --granularity quarterly skips 2024-02 and 2025-01, keeping only 2024-03
    let q_out = tmp.0.join("out/q_history.jsonl");
    let q_act = tmp.0.join("out/q_activity.jsonl");
    run_engine_args(
        &repo_dir,
        &q_out,
        &state,
        &fossils,
        &q_act,
        &["--granularity", "quarterly", "--reprocess", "all"],
    );
    let q_snaps = read_jsonl(&q_out);
    assert_eq!(q_snaps.len(), 1);
    assert_eq!(q_snaps[0]["snapshot_date"], "2024-03");
}
