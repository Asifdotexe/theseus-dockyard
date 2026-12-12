use git2::Repository;

const PERMISSIVE_SPDX_ALLOWLIST: &[&str] = &[
    "MIT",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "CC0-1.0",
    "Unlicense",
];

const MAX_FOSSIL_CONTENT_CHARS: usize = 200;

pub fn is_permissive_spdx(spdx: &str) -> bool {
    let trimmed = spdx.trim();
    PERMISSIVE_SPDX_ALLOWLIST
        .iter()
        .any(|allowed| allowed.eq_ignore_ascii_case(trimmed))
}

pub fn classify_license_text(text: &str) -> Option<&'static str> {
    let lower = text.to_ascii_lowercase();
    if lower.contains("permission is hereby granted, free of charge")
        || lower.contains("mit license")
    {
        return Some("MIT");
    }
    if lower.contains("apache license") && lower.contains("version 2.0") {
        return Some("Apache-2.0");
    }
    if lower.contains("gnu affero general public license") {
        return Some("AGPL-3.0");
    }
    if lower.contains("gnu general public license") {
        return Some(if lower.contains("version 3") {
            "GPL-3.0"
        } else {
            "GPL-2.0"
        });
    }
    if lower.contains("gnu lesser general public license") {
        return Some("LGPL-3.0");
    }
    if lower.contains("redistribution and use in source and binary forms") {
        return Some(if lower.contains("neither the name") {
            "BSD-3-Clause"
        } else {
            "BSD-2-Clause"
        });
    }
    if lower.contains(
        "permission to use, copy, modify, and/or distribute this software for any purpose",
    ) || lower.contains("isc license")
    {
        return Some("ISC");
    }
    if lower.contains("cc0 1.0") || lower.contains("creative commons zero") {
        return Some("CC0-1.0");
    }
    if lower.contains("this is free and unencumbered software released into the public domain") {
        return Some("Unlicense");
    }
    None
}

pub fn detect_spdx_license(repo: &Repository) -> Option<&'static str> {
    let tree = repo.head().ok()?.peel_to_tree().ok()?;
    for entry in tree.iter() {
        let Ok(name) = entry.name() else {
            continue;
        };
        let lower_name = name.to_ascii_lowercase();
        let is_license_file = lower_name == "license"
            || lower_name.starts_with("license.")
            || lower_name.starts_with("license-")
            || lower_name == "copying"
            || lower_name.starts_with("copying.");
        if !is_license_file {
            continue;
        }
        if let Ok(blob) = repo.find_blob(entry.id())
            && !blob.is_binary()
            && let Ok(text) = std::str::from_utf8(blob.content())
            && let Some(spdx) = classify_license_text(text)
        {
            return Some(spdx);
        }
    }
    None
}

pub fn apply_license_policy(
    content: &mut String,
    content_notice: &mut Option<String>,
    spdx: Option<&str>,
    force_include: bool,
) {
    if force_include || spdx.is_some_and(is_permissive_spdx) {
        if content.chars().count() > MAX_FOSSIL_CONTENT_CHARS {
            *content = content.chars().take(MAX_FOSSIL_CONTENT_CHARS).collect();
        }
        *content_notice = None;
    } else {
        let label = spdx
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("UNKNOWN");
        content.clear();
        *content_notice = Some(format!(
            "Content omitted: repository license is {label} (non-permissive)"
        ));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_permissive_allowlist() {
        for spdx in PERMISSIVE_SPDX_ALLOWLIST {
            assert!(is_permissive_spdx(spdx), "{spdx} should be permissive");
        }
        assert!(is_permissive_spdx("mit"));
        for non_perm in ["GPL-3.0", "AGPL-3.0", "LGPL-3.0", "NOASSERTION", ""] {
            assert!(
                !is_permissive_spdx(non_perm),
                "{non_perm} should not be permissive"
            );
        }
    }

    #[test]
    fn detects_standard_license_headers() {
        assert_eq!(
            classify_license_text("The MIT License\nPermission is hereby granted, free of charge"),
            Some("MIT")
        );
        assert_eq!(
            classify_license_text("Apache License\nVersion 2.0, January 2004"),
            Some("Apache-2.0")
        );
        assert_eq!(
            classify_license_text("GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007"),
            Some("GPL-3.0")
        );
        assert_eq!(
            classify_license_text("GNU AFFERO GENERAL PUBLIC LICENSE\nVersion 3"),
            Some("AGPL-3.0")
        );
        assert_eq!(
            classify_license_text(
                "Redistribution and use in source and binary forms... Neither the name of"
            ),
            Some("BSD-3-Clause")
        );
        assert_eq!(
            classify_license_text("Redistribution and use in source and binary forms..."),
            Some("BSD-2-Clause")
        );
        assert_eq!(classify_license_text("ISC License\nCopyright"), Some("ISC"));
        assert_eq!(classify_license_text("CC0 1.0 Universal"), Some("CC0-1.0"));
        assert_eq!(
            classify_license_text(
                "This is free and unencumbered software released into the public domain."
            ),
            Some("Unlicense")
        );
        assert_eq!(
            classify_license_text("All rights reserved. Proprietary."),
            None
        );
    }

    #[test]
    fn applies_redaction_and_truncation_policy() {
        let long_code = "x".repeat(250);
        let mut content = long_code.clone();
        let mut notice = None;
        apply_license_policy(&mut content, &mut notice, Some("MIT"), false);
        assert_eq!(content.chars().count(), 200);
        assert_eq!(notice, None);

        let mut gpl_content = "fn secret() {}".to_string();
        let mut gpl_notice = None;
        apply_license_policy(&mut gpl_content, &mut gpl_notice, Some("GPL-3.0"), false);
        assert_eq!(gpl_content, "");
        assert_eq!(
            gpl_notice.as_deref(),
            Some("Content omitted: repository license is GPL-3.0 (non-permissive)")
        );

        let mut unk_content = "fn secret() {}".to_string();
        let mut unk_notice = None;
        apply_license_policy(&mut unk_content, &mut unk_notice, None, false);
        assert_eq!(unk_content, "");
        assert_eq!(
            unk_notice.as_deref(),
            Some("Content omitted: repository license is UNKNOWN (non-permissive)")
        );

        let mut forced = "fn secret() {}".to_string();
        let mut forced_notice = None;
        apply_license_policy(&mut forced, &mut forced_notice, Some("GPL-3.0"), true);
        assert_eq!(forced, "fn secret() {}");
        assert_eq!(forced_notice, None);
    }
}
