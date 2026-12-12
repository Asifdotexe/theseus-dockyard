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

fn commit_file(
    repo: &Repository,
    path: &str,
    content: &str,
    epoch_secs: i64,
    msg: &str,
) -> git2::Oid {
    let workdir = repo.workdir().unwrap();
    let full_path = workdir.join(path);
    if let Some(parent) = full_path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(&full_path, content).unwrap();

    let mut index = repo.index().unwrap();
    index.add_path(Path::new(path)).unwrap();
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

#[test]
fn end_to_end_snapshots_incremental_and_reprocess() {
    let tmp = TempDir::new("e2e");
    let repo_dir = tmp.0.join("repo");
    let repo = Repository::init(&repo_dir).unwrap();

    // 2024-03-15, 2025-01-15, 2025-02-15
    commit_file(
        &repo,
        "a.rs",
        "fn a1() {}\nfn a2() {}\n",
        1710460800,
        "init 2024-03",
    );
    commit_file(&repo, "b.rs", "fn b1() {}\n", 1736899200, "add b 2025-01");
    commit_file(
        &repo,
        "a.rs",
        "fn a1() {}\nfn a2_mod() {}\nfn a3() {}\n",
        1739577600,
        "mod a 2025-02",
    );

    let out = tmp.0.join("out/history.jsonl");
    let state = tmp.0.join("out/state.json");
    let fossils = tmp.0.join("out/fossils.json");

    run_engine(&repo_dir, &out, &state, &fossils, None);
    let snaps = read_jsonl(&out);
    assert_eq!(snaps.len(), 3);
    assert_eq!(snaps[0]["snapshot_date"], "2024-03");
    assert_eq!(snaps[0]["composition"]["2024"], 2);
    assert_eq!(snaps[1]["snapshot_date"], "2025-01");
    assert_eq!(snaps[1]["composition"]["2024"], 2);
    assert_eq!(snaps[1]["composition"]["2025"], 1);
    assert_eq!(snaps[2]["snapshot_date"], "2025-02");
    assert_eq!(snaps[2]["composition"]["2024"], 1);
    assert_eq!(snaps[2]["composition"]["2025"], 3);

    let fossils_json: Value = serde_json::from_str(&fs::read_to_string(&fossils).unwrap()).unwrap();
    assert_eq!(fossils_json["genesis"]["file"], "a.rs");
    assert_eq!(fossils_json["genesis"]["content"], "fn a1() {}");
    assert_eq!(fossils_json["survivor"]["file"], "a.rs");
    assert_eq!(fossils_json["survivor"]["content"], "fn a1() {}");

    // Incremental run with a 2025-03 commit
    commit_file(&repo, "c.rs", "fn c1() {}\n", 1742083200, "add c 2025-03");
    run_engine(&repo_dir, &out, &state, &fossils, None);
    let snaps_inc = read_jsonl(&out);
    assert_eq!(snaps_inc.len(), 4);
    assert_eq!(snaps_inc[3]["snapshot_date"], "2025-03");
    assert_eq!(snaps_inc[3]["composition"]["2024"], 1);
    assert_eq!(snaps_inc[3]["composition"]["2025"], 4);

    // --reprocess last preserves identical output
    run_engine(&repo_dir, &out, &state, &fossils, Some("last"));
    assert_eq!(read_jsonl(&out), snaps_inc);

    // --reprocess 2025-01 preserves 2024-03 and recomputes 2025-01..2025-03 identically
    run_engine(&repo_dir, &out, &state, &fossils, Some("2025-01"));
    assert_eq!(read_jsonl(&out), snaps_inc);
}
