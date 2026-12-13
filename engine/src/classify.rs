use serde::{Deserialize, Serialize};

#[derive(
    Serialize, Deserialize, Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Default,
)]
#[serde(rename_all = "snake_case")]
pub enum FileCategory {
    Source,
    Test,
    Docs,
    ConfigCi,
    GeneratedLockfile,
    Vendor,
    #[default]
    Other,
}

const LOCKFILE_NAMES: &[&str] = &[
    "cargo.lock",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pipfile.lock",
    "uv.lock",
    "go.sum",
    "composer.lock",
    "gemfile.lock",
    "flake.lock",
];

const GENERATED_SUFFIXES: &[&str] = &[".min.js", ".min.css", ".bundle.js", ".pb.go", "_pb2.py"];
const VENDOR_SEGMENTS: &[&str] = &["vendor", "third_party", "node_modules", ".yarn"];
const TEST_SEGMENTS: &[&str] = &[
    "test",
    "tests",
    "__tests__",
    "spec",
    "fixtures",
    "testdata",
    "e2e",
];
const DOC_SEGMENTS: &[&str] = &["docs", "doc"];
const CI_SEGMENTS: &[&str] = &[
    ".github",
    ".gitlab",
    ".circleci",
    ".devcontainer",
    ".vscode",
];

const CONFIG_FILENAMES: &[&str] = &[
    "dockerfile",
    "makefile",
    "taskfile.yml",
    "justfile",
    ".editorconfig",
    ".gitignore",
];

pub fn detect_language(path: &str) -> &'static str {
    let file_name = path.rsplit('/').next().unwrap_or(path).to_ascii_lowercase();
    if file_name == "dockerfile" || file_name.starts_with("dockerfile.") {
        return "dockerfile";
    }
    if file_name == "makefile" {
        return "makefile";
    }
    if file_name == "justfile" {
        return "just";
    }
    let ext = match file_name.rsplit_once('.') {
        Some((_, e)) => e,
        None => return "other",
    };
    match ext {
        "py" | "pyi" => "python",
        "rs" => "rust",
        "ts" | "tsx" | "mts" | "cts" => "typescript",
        "js" | "jsx" | "mjs" | "cjs" => "javascript",
        "go" => "go",
        "java" => "java",
        "kt" | "kts" => "kotlin",
        "c" | "h" => "c",
        "cpp" | "cc" | "cxx" | "hpp" | "hh" => "cpp",
        "cs" => "csharp",
        "rb" => "ruby",
        "php" => "php",
        "swift" => "swift",
        "scala" => "scala",
        "sh" | "bash" | "zsh" => "shell",
        "ps1" => "powershell",
        "sql" => "sql",
        "r" => "r",
        "lua" => "lua",
        "dart" => "dart",
        "ex" | "exs" => "elixir",
        "zig" => "zig",
        "hs" => "haskell",
        "ml" | "mli" => "ocaml",
        "vue" => "vue",
        "svelte" => "svelte",
        "css" | "scss" => "css",
        "html" | "htm" => "html",
        "md" | "mdx" => "markdown",
        "rst" => "rst",
        "txt" => "text",
        "adoc" => "asciidoc",
        "toml" => "toml",
        "yaml" | "yml" => "yaml",
        "json" => "json",
        "ini" | "cfg" => "ini",
        "lock" | "sum" => "lockfile",
        _ => "other",
    }
}

fn is_test_filename(file_lower: &str) -> bool {
    file_lower.ends_with("_test.go")
        || file_lower.ends_with("_test.py")
        || (file_lower.starts_with("test_") && file_lower.ends_with(".py"))
        || [
            ".test.ts",
            ".test.tsx",
            ".test.js",
            ".test.jsx",
            ".spec.ts",
            ".spec.tsx",
            ".spec.js",
            ".spec.jsx",
        ]
        .iter()
        .any(|s| file_lower.ends_with(s))
}

fn is_generated_filename(file_lower: &str) -> bool {
    LOCKFILE_NAMES.contains(&file_lower)
        || GENERATED_SUFFIXES.iter().any(|s| file_lower.ends_with(s))
        || file_lower.contains(".generated.")
}

pub fn classify_file(path: &str) -> (FileCategory, &'static str) {
    let normalized = path.replace('\\', "/");
    let trimmed = normalized.trim_start_matches('/');
    let lower = trimmed.to_ascii_lowercase();
    let segments: Vec<&str> = lower.split('/').filter(|s| !s.is_empty()).collect();
    let file_lower = segments.last().copied().unwrap_or("");
    let dir_segments = if segments.len() > 1 {
        &segments[..segments.len() - 1]
    } else {
        &[]
    };
    let lang = detect_language(trimmed);

    if dir_segments.iter().any(|s| VENDOR_SEGMENTS.contains(s)) {
        return (FileCategory::Vendor, lang);
    }
    if is_generated_filename(file_lower) {
        return (FileCategory::GeneratedLockfile, lang);
    }
    if dir_segments.iter().any(|s| TEST_SEGMENTS.contains(s)) || is_test_filename(file_lower) {
        return (FileCategory::Test, lang);
    }
    if dir_segments.iter().any(|s| DOC_SEGMENTS.contains(s))
        || ["md", "mdx", "rst", "txt", "adoc"]
            .iter()
            .any(|ext| file_lower.ends_with(&format!(".{ext}")))
    {
        return (FileCategory::Docs, lang);
    }
    let is_json_outside_src = file_lower.ends_with(".json") && !dir_segments.contains(&"src");
    if dir_segments.iter().any(|s| CI_SEGMENTS.contains(s))
        || CONFIG_FILENAMES.contains(&file_lower)
        || file_lower.starts_with("dockerfile.")
        || [".toml", ".yaml", ".yml", ".ini", ".cfg"]
            .iter()
            .any(|ext| file_lower.ends_with(ext))
        || is_json_outside_src
    {
        return (FileCategory::ConfigCi, lang);
    }
    if lang != "other" {
        return (FileCategory::Source, lang);
    }
    (FileCategory::Other, "other")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_backlog_required_paths() {
        assert_eq!(
            classify_file("Cargo.lock"),
            (FileCategory::GeneratedLockfile, "lockfile")
        );
        assert_eq!(
            classify_file("poetry.lock"),
            (FileCategory::GeneratedLockfile, "lockfile")
        );
        assert_eq!(classify_file("src/main.rs"), (FileCategory::Source, "rust"));
        assert_eq!(
            classify_file("tests/test_app.py"),
            (FileCategory::Test, "python")
        );
        assert_eq!(classify_file("README.md"), (FileCategory::Docs, "markdown"));
        assert_eq!(
            classify_file(".github/workflows/ci.yml"),
            (FileCategory::ConfigCi, "yaml")
        );
    }

    #[test]
    fn classifies_lockfiles_and_generated_artifacts() {
        for path in [
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "Pipfile.lock",
            "uv.lock",
            "go.sum",
            "composer.lock",
            "Gemfile.lock",
            "flake.lock",
            "dist/app.min.js",
            "assets/site.min.css",
            "web/main.bundle.js",
            "proto/api.pb.go",
            "proto/api_pb2.py",
            "src/schema.generated.ts",
        ] {
            assert_eq!(
                classify_file(path).0,
                FileCategory::GeneratedLockfile,
                "failed for {path}"
            );
        }
    }

    #[test]
    fn classifies_vendor_precedence_over_source_and_tests() {
        assert_eq!(
            classify_file("vendor/pkg/main.go"),
            (FileCategory::Vendor, "go")
        );
        assert_eq!(
            classify_file("third_party/zlib/adler32.c"),
            (FileCategory::Vendor, "c")
        );
        assert_eq!(
            classify_file("node_modules/lodash/index.js"),
            (FileCategory::Vendor, "javascript")
        );
        assert_eq!(
            classify_file(".yarn/releases/yarn.cjs"),
            (FileCategory::Vendor, "javascript")
        );
    }

    #[test]
    fn classifies_test_directories_and_patterns() {
        for (path, expected_lang) in [
            ("test/unit.rs", "rust"),
            ("__tests__/App.tsx", "typescript"),
            ("spec/auth.rb", "ruby"),
            ("fixtures/data.json", "json"),
            ("testdata/input.txt", "text"),
            ("e2e/login.ts", "typescript"),
            ("pkg/handler_test.go", "go"),
            ("app/auth_test.py", "python"),
            ("app/test_auth.py", "python"),
            ("src/Button.test.tsx", "typescript"),
            ("src/Button.spec.js", "javascript"),
        ] {
            assert_eq!(
                classify_file(path),
                (FileCategory::Test, expected_lang),
                "failed for {path}"
            );
        }
    }

    #[test]
    fn classifies_docs_and_config_and_src_json() {
        assert_eq!(
            classify_file("CHANGELOG.md"),
            (FileCategory::Docs, "markdown")
        );
        assert_eq!(
            classify_file("docs/guide.html"),
            (FileCategory::Docs, "html")
        );
        assert_eq!(classify_file("doc/notes.rst"), (FileCategory::Docs, "rst"));
        assert_eq!(
            classify_file("Dockerfile"),
            (FileCategory::ConfigCi, "dockerfile")
        );
        assert_eq!(classify_file("justfile"), (FileCategory::ConfigCi, "just"));
        assert_eq!(
            classify_file("pyproject.toml"),
            (FileCategory::ConfigCi, "toml")
        );
        assert_eq!(
            classify_file("package.json"),
            (FileCategory::ConfigCi, "json")
        );
        assert_eq!(
            classify_file("src/schema.json"),
            (FileCategory::Source, "json")
        );
    }

    #[test]
    fn handles_windows_paths_leading_slashes_and_unknown_text() {
        assert_eq!(
            classify_file(r"\src\engine\lib.rs"),
            (FileCategory::Source, "rust")
        );
        assert_eq!(classify_file("feed.xml"), (FileCategory::Other, "other"));
        assert_eq!(classify_file(""), (FileCategory::Other, "other"));
        assert_eq!(classify_file("LICENSE"), (FileCategory::Other, "other"));
        assert_eq!(
            classify_file("data/archivo.unknown"),
            (FileCategory::Other, "other")
        );
    }
}
