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

fn commit_files(
    repo: &Repository,
    files: &[(&str, &str)],
    epoch_secs: i64,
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

    let sig = Signature::new("Test Author", "test@example.com", &Time::new(epoch_secs, 0)).unwrap();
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

fn run_engine(repo_dir: &Path, out: &Path, state: &Path, fossils: &Path, reprocess: Option<&str>) {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_theseus-engine"));
    cmd.arg("--repo-path")
        .arg(repo_dir)
        .arg("--output")
        .arg(out)
        .arg("--state")
        .arg(state)
        .arg("--fossils")
        .arg(fossils);
    if let Some(mode) = reprocess {
        cmd.arg("--reprocess").arg(mode);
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
fn end_to_end_classification_buckets_and_fossils() {
    let tmp = TempDir::new("e2e_classify");
    let repo_dir = tmp.0.join("repo");
    let repo = Repository::init(&repo_dir).unwrap();
    let huge_blob = "a\n".repeat(600_000); // > 1 MB, must be skipped

    // 2024-03-15: lockfile + changelog + >1MB file alongside actual Rust source
    commit_files(
        &repo,
        &[
            ("Cargo.lock", "[[package]]\nname = \"demo\"\n"),
            ("CHANGELOG.md", "# Changelog\n- init\n"),
            ("src/main.rs", "fn a1() {}\nfn a2() {}\n"),
            ("src/huge.rs", &huge_blob),
        ],
        1710460800,
        "init 2024-03",
    );
    // 2025-01-15: test + ci + vendor
    commit_files(
        &repo,
        &[
            ("tests/test_a.py", "def test_ok():\n    assert True\n"),
            (".github/workflows/ci.yml", "name: CI\n"),
            ("vendor/lib.js", "function v() {}\n"),
        ],
        1736899200,
        "add test/ci/vendor 2025-01",
    );
    // 2025-02-15: modify source
    commit_files(
        &repo,
        &[("src/main.rs", "fn a1() {}\nfn a2_mod() {}\nfn a3() {}\n")],
        1739577600,
        "mod src 2025-02",
    );

    let out = tmp.0.join("out/history.jsonl");
    let state = tmp.0.join("out/state.json");
    let fossils = tmp.0.join("out/fossils.json");

    run_engine(&repo_dir, &out, &state, &fossils, None);
    let snaps = read_jsonl(&out);
    assert_eq!(snaps.len(), 3);

    // 2024-03: source/rust has 2 lines (huge.rs >1MB excluded); lockfile & docs isolated
    assert_eq!(bucket_lines(&snaps[0], "source", "rust", 2024), 2);
    assert_eq!(
        bucket_lines(&snaps[0], "generated_lockfile", "lockfile", 2024),
        2
    );
    assert_eq!(bucket_lines(&snaps[0], "docs", "markdown", 2024), 2);

    // 2025-02: source/rust has 1 line from 2024 + 2 lines from 2025; test/ci/vendor isolated
    assert_eq!(bucket_lines(&snaps[2], "source", "rust", 2024), 1);
    assert_eq!(bucket_lines(&snaps[2], "source", "rust", 2025), 2);
    assert_eq!(bucket_lines(&snaps[2], "test", "python", 2025), 2);
    assert_eq!(bucket_lines(&snaps[2], "config_ci", "yaml", 2025), 1);
    assert_eq!(bucket_lines(&snaps[2], "vendor", "javascript", 2025), 1);

    // Fossils must come from source (src/main.rs), not Cargo.lock or CHANGELOG.md
    let fossils_json: Value = serde_json::from_str(&fs::read_to_string(&fossils).unwrap()).unwrap();
    assert_eq!(fossils_json["genesis"]["file"], "src/main.rs");
    assert_eq!(fossils_json["genesis"]["content"], "fn a1() {}");
    assert_eq!(fossils_json["survivor"]["file"], "src/main.rs");
    assert_eq!(fossils_json["survivor"]["content"], "fn a1() {}");

    // Incremental run + --reprocess last + --reprocess 2025-01
    commit_files(
        &repo,
        &[("src/lib.rs", "pub fn lib() {}\n")],
        1742083200,
        "add lib 2025-03",
    );
    run_engine(&repo_dir, &out, &state, &fossils, None);
    let snaps_inc = read_jsonl(&out);
    assert_eq!(snaps_inc.len(), 4);
    assert_eq!(bucket_lines(&snaps_inc[3], "source", "rust", 2025), 3);

    run_engine(&repo_dir, &out, &state, &fossils, Some("last"));
    assert_eq!(read_jsonl(&out), snaps_inc);

    run_engine(&repo_dir, &out, &state, &fossils, Some("2025-01"));
    assert_eq!(read_jsonl(&out), snaps_inc);
}
