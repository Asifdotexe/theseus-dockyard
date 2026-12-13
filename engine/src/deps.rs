use crate::classify::{FileCategory, classify_file};
use git2::{ObjectType, Oid, Repository, Tree};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

#[derive(Serialize, Deserialize, Debug, Clone, PartialEq, Eq)]
pub struct DependencyRecord {
    pub snapshot_date: String,
    pub commit_hash: String,
    pub ecosystem: &'static str,
    pub manifest_path: String,
    pub package: String,
    pub version_spec: String,
    pub dep_kind: &'static str,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedDep {
    pub ecosystem: &'static str,
    pub package: String,
    pub version_spec: String,
    pub dep_kind: &'static str,
}

pub type DepsCache = HashMap<Oid, Vec<ParsedDep>>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ManifestKind {
    PyprojectToml,
    RequirementsTxt,
    PackageJson,
    CargoToml,
    GoMod,
}

fn detect_manifest_kind(path: &str) -> Option<ManifestKind> {
    let (category, _) = classify_file(path);
    if matches!(
        category,
        FileCategory::Vendor | FileCategory::Test | FileCategory::GeneratedLockfile
    ) {
        return None;
    }
    let file_lower = path.rsplit('/').next().unwrap_or(path).to_ascii_lowercase();
    if file_lower == "pyproject.toml" {
        Some(ManifestKind::PyprojectToml)
    } else if file_lower.starts_with("requirements") && file_lower.ends_with(".txt") {
        Some(ManifestKind::RequirementsTxt)
    } else if file_lower == "package.json" {
        Some(ManifestKind::PackageJson)
    } else if file_lower == "cargo.toml" {
        Some(ManifestKind::CargoToml)
    } else if file_lower == "go.mod" {
        Some(ManifestKind::GoMod)
    } else {
        None
    }
}

fn normalize_pep508_name(raw: &str) -> String {
    raw.trim().to_ascii_lowercase().replace(['_', '.'], "-")
}

fn parse_pep508_line(raw: &str) -> Option<(String, String)> {
    let before_marker = raw.split(';').next().unwrap_or("").trim();
    if before_marker.is_empty() || before_marker.starts_with('#') {
        return None;
    }
    let idx = before_marker
        .find(['[', '=', '!', '<', '>', '~', '@', ' '])
        .unwrap_or(before_marker.len());
    let name = normalize_pep508_name(&before_marker[..idx]);
    if name.is_empty() {
        return None;
    }
    let after_name = before_marker[idx..].trim();
    let version_spec = if let Some(rest) = after_name.strip_prefix('[') {
        rest.split_once(']')
            .map(|(_, after_bracket)| after_bracket.trim())
            .unwrap_or("")
    } else {
        after_name
    };
    Some((name, version_spec.to_string()))
}

fn parse_requirements_txt(text: &str) -> Vec<ParsedDep> {
    let mut deps = Vec::new();
    for raw_line in text.lines() {
        let no_comment = raw_line.split('#').next().unwrap_or("").trim();
        if no_comment.is_empty() || no_comment.starts_with('-') {
            continue;
        }
        if let Some((package, version_spec)) = parse_pep508_line(no_comment) {
            deps.push(ParsedDep {
                ecosystem: "pypi",
                package,
                version_spec,
                dep_kind: "runtime",
            });
        }
    }
    deps
}

fn extract_toml_dep_table(
    table: &toml::map::Map<String, toml::Value>,
    ecosystem: &'static str,
    dep_kind: &'static str,
    skip_python: bool,
    out: &mut Vec<ParsedDep>,
) {
    for (name, val) in table {
        let normalized = if ecosystem == "pypi" {
            normalize_pep508_name(name)
        } else {
            name.to_ascii_lowercase()
        };
        if skip_python && normalized == "python" {
            continue;
        }
        let version_spec = match val {
            toml::Value::String(s) => s.clone(),
            toml::Value::Table(t) => t
                .get("version")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
            _ => String::new(),
        };
        out.push(ParsedDep {
            ecosystem,
            package: normalized,
            version_spec,
            dep_kind,
        });
    }
}

fn parse_pyproject_toml(text: &str) -> Vec<ParsedDep> {
    let Ok(doc) = toml::from_str::<toml::Value>(text) else {
        return Vec::new();
    };
    let mut deps = Vec::new();

    if let Some(arr) = doc
        .get("project")
        .and_then(|p| p.get("dependencies"))
        .and_then(|d| d.as_array())
    {
        for item in arr.iter().filter_map(|v| v.as_str()) {
            if let Some((package, version_spec)) = parse_pep508_line(item) {
                deps.push(ParsedDep {
                    ecosystem: "pypi",
                    package,
                    version_spec,
                    dep_kind: "runtime",
                });
            }
        }
    }

    for tbl in [
        doc.get("project")
            .and_then(|p| p.get("optional-dependencies"))
            .and_then(|d| d.as_table()),
        doc.get("dependency-groups").and_then(|d| d.as_table()),
    ]
    .into_iter()
    .flatten()
    {
        for group_val in tbl.values() {
            if let Some(arr) = group_val.as_array() {
                for item in arr.iter().filter_map(|v| v.as_str()) {
                    if let Some((package, version_spec)) = parse_pep508_line(item) {
                        deps.push(ParsedDep {
                            ecosystem: "pypi",
                            package,
                            version_spec,
                            dep_kind: "dev",
                        });
                    }
                }
            }
        }
    }

    if let Some(poetry) = doc.get("tool").and_then(|t| t.get("poetry")) {
        if let Some(tbl) = poetry.get("dependencies").and_then(|d| d.as_table()) {
            extract_toml_dep_table(tbl, "pypi", "runtime", true, &mut deps);
        }
        if let Some(tbl) = poetry.get("dev-dependencies").and_then(|d| d.as_table()) {
            extract_toml_dep_table(tbl, "pypi", "dev", true, &mut deps);
        }
        if let Some(groups) = poetry.get("group").and_then(|g| g.as_table()) {
            for g_val in groups.values() {
                if let Some(tbl) = g_val.get("dependencies").and_then(|d| d.as_table()) {
                    extract_toml_dep_table(tbl, "pypi", "dev", true, &mut deps);
                }
            }
        }
    }

    deps
}

fn parse_package_json(text: &str) -> Vec<ParsedDep> {
    let Ok(doc) = serde_json::from_str::<serde_json::Value>(text) else {
        return Vec::new();
    };
    let mut deps = Vec::new();
    for (field, dep_kind) in [
        ("dependencies", "runtime"),
        ("devDependencies", "dev"),
        ("peerDependencies", "peer"),
    ] {
        if let Some(obj) = doc.get(field).and_then(|v| v.as_object()) {
            for (pkg, ver) in obj {
                deps.push(ParsedDep {
                    ecosystem: "npm",
                    package: pkg.to_ascii_lowercase(),
                    version_spec: ver.as_str().unwrap_or("").to_string(),
                    dep_kind,
                });
            }
        }
    }
    deps
}

fn parse_cargo_toml(text: &str) -> Vec<ParsedDep> {
    let Ok(doc) = toml::from_str::<toml::Value>(text) else {
        return Vec::new();
    };
    let mut deps = Vec::new();
    for (section, dep_kind) in [
        ("dependencies", "runtime"),
        ("dev-dependencies", "dev"),
        ("build-dependencies", "build"),
    ] {
        if let Some(tbl) = doc.get(section).and_then(|v| v.as_table()) {
            extract_toml_dep_table(tbl, "cargo", dep_kind, false, &mut deps);
        }
    }
    deps
}

fn parse_go_mod(text: &str) -> Vec<ParsedDep> {
    let mut deps = Vec::new();
    let mut in_require_block = false;
    for raw_line in text.lines() {
        let trimmed = raw_line.trim();
        if trimmed.is_empty() || trimmed.starts_with("//") {
            continue;
        }
        if trimmed.starts_with("require (") || trimmed == "require(" {
            in_require_block = true;
            continue;
        }
        if in_require_block && trimmed == ")" {
            in_require_block = false;
            continue;
        }
        let line = if in_require_block {
            trimmed
        } else if let Some(rest) = trimmed.strip_prefix("require ") {
            rest.trim()
        } else {
            continue;
        };
        if line.contains("// indirect") {
            continue;
        }
        let code_part = line.split("//").next().unwrap_or("").trim();
        let mut parts = code_part.split_whitespace();
        if let (Some(pkg), Some(ver)) = (parts.next(), parts.next()) {
            deps.push(ParsedDep {
                ecosystem: "go",
                package: pkg.to_ascii_lowercase(),
                version_spec: ver.to_string(),
                dep_kind: "runtime",
            });
        }
    }
    deps
}

fn parse_manifest(kind: ManifestKind, text: &str) -> Vec<ParsedDep> {
    match kind {
        ManifestKind::PyprojectToml => parse_pyproject_toml(text),
        ManifestKind::RequirementsTxt => parse_requirements_txt(text),
        ManifestKind::PackageJson => parse_package_json(text),
        ManifestKind::CargoToml => parse_cargo_toml(text),
        ManifestKind::GoMod => parse_go_mod(text),
    }
}

pub fn collect_snapshot_dependencies(
    repo: &Repository,
    tree: &Tree,
    snapshot_date: &str,
    commit_hash: &str,
    cache: &mut DepsCache,
) -> Result<Vec<DependencyRecord>, git2::Error> {
    let mut manifest_entries: Vec<(String, ManifestKind, Oid)> = Vec::new();
    tree.walk(git2::TreeWalkMode::PreOrder, |root, entry| {
        if entry.kind() == Some(ObjectType::Blob)
            && entry.filemode() != i32::from(git2::FileMode::Link)
        {
            let path = format!("{}{}", root, entry.name().unwrap_or(""));
            if let Some(kind) = detect_manifest_kind(&path) {
                manifest_entries.push((path, kind, entry.id()));
            }
        }
        git2::TreeWalkResult::Ok
    })?;
    manifest_entries.sort_by(|a, b| a.0.cmp(&b.0));

    let mut records = Vec::new();
    for (manifest_path, kind, blob_oid) in manifest_entries {
        let parsed = if let Some(cached) = cache.get(&blob_oid) {
            cached.clone()
        } else {
            let Ok(blob) = repo.find_blob(blob_oid) else {
                continue;
            };
            if blob.is_binary() {
                continue;
            }
            let Ok(text) = std::str::from_utf8(blob.content()) else {
                continue;
            };
            let result = parse_manifest(kind, text);
            cache.insert(blob_oid, result.clone());
            result
        };

        for dep in parsed {
            records.push(DependencyRecord {
                snapshot_date: snapshot_date.to_string(),
                commit_hash: commit_hash.to_string(),
                ecosystem: dep.ecosystem,
                manifest_path: manifest_path.clone(),
                package: dep.package,
                version_spec: dep.version_spec,
                dep_kind: dep.dep_kind,
            });
        }
    }
    Ok(records)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_pyproject_pep621_and_poetry() {
        let text = r#"
[project]
dependencies = ["pandas>=2.0", "pydantic[email]>=2.5 ; python_version >= '3.10'"]

[dependency-groups]
dev = ["pytest>=8.0"]

[tool.poetry.dependencies]
python = "^3.12"
polars = "^1.0"
"#;
        let deps = parse_pyproject_toml(text);
        assert!(deps.contains(&ParsedDep {
            ecosystem: "pypi",
            package: "pandas".into(),
            version_spec: ">=2.0".into(),
            dep_kind: "runtime",
        }));
        assert!(deps.contains(&ParsedDep {
            ecosystem: "pypi",
            package: "pydantic".into(),
            version_spec: ">=2.5".into(),
            dep_kind: "runtime",
        }));
        assert!(deps.contains(&ParsedDep {
            ecosystem: "pypi",
            package: "pytest".into(),
            version_spec: ">=8.0".into(),
            dep_kind: "dev",
        }));
        assert!(deps.contains(&ParsedDep {
            ecosystem: "pypi",
            package: "polars".into(),
            version_spec: "^1.0".into(),
            dep_kind: "runtime",
        }));
        assert!(!deps.iter().any(|d| d.package == "python"));
    }

    #[test]
    fn parses_requirements_txt_with_comments_and_flags() {
        let text = "-r base.txt\n# comment\nPolars==1.2.0 # fast\nscikit_learn>=1.4 ; sys_platform == 'linux'\n";
        let deps = parse_requirements_txt(text);
        assert_eq!(deps.len(), 2);
        assert_eq!(deps[0].package, "polars");
        assert_eq!(deps[0].version_spec, "==1.2.0");
        assert_eq!(deps[1].package, "scikit-learn");
        assert_eq!(deps[1].version_spec, ">=1.4");
    }

    #[test]
    fn parses_package_json_and_cargo_toml_and_go_mod() {
        let pkg = r#"{"dependencies":{"react":"^19.0.0"},"devDependencies":{"vitest":"^3.0.0"},"peerDependencies":{"typescript":"^5.0"}}"#;
        let npm_deps = parse_package_json(pkg);
        assert_eq!(npm_deps.len(), 3);
        assert_eq!(npm_deps[0].package, "react");
        assert_eq!(npm_deps[1].dep_kind, "dev");
        assert_eq!(npm_deps[2].dep_kind, "peer");

        let cargo = "[dependencies]\nserde = { version = \"1.0\", features = [\"derive\"] }\n[dev-dependencies]\ntempfile = \"3.10\"\n";
        let cargo_deps = parse_cargo_toml(cargo);
        assert_eq!(cargo_deps.len(), 2);
        assert_eq!(cargo_deps[0].version_spec, "1.0");
        assert_eq!(cargo_deps[1].dep_kind, "dev");

        let gomod = "module example.com/app\nrequire (\n\tgithub.com/gin-gonic/gin v1.10.0\n\tgolang.org/x/sys v0.20.0 // indirect\n)\n";
        let go_deps = parse_go_mod(gomod);
        assert_eq!(go_deps.len(), 1);
        assert_eq!(go_deps[0].package, "github.com/gin-gonic/gin");
        assert_eq!(go_deps[0].version_spec, "v1.10.0");
    }

    #[test]
    fn skips_malformed_manifests_and_vendor_paths() {
        assert!(parse_pyproject_toml("not valid [[[").is_empty());
        assert!(parse_package_json("{bad json").is_empty());
        assert!(parse_cargo_toml("{{{").is_empty());
        assert_eq!(detect_manifest_kind("node_modules/foo/package.json"), None);
        assert_eq!(detect_manifest_kind("tests/fixtures/pyproject.toml"), None);
        assert_eq!(
            detect_manifest_kind("pyproject.toml"),
            Some(ManifestKind::PyprojectToml)
        );
    }
}
