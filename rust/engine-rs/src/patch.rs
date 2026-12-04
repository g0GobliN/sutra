//! Port of `engine._looks_like_patch` (pure, exact).

use regex::Regex;
use std::borrow::Cow;
use std::sync::OnceLock;

fn diff_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?m)^(diff --git |--- a/|\+\+\+ b/|@@ )").expect("diff re")
    })
}

fn line_prefix_re() -> &'static Regex {
    // Python's `\d` on `str` is Unicode `Nd`, so `\p{Nd}` is the same set
    // (ASCII `[0-9]` would not strip "١|" after `textwrap.indent`).
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^\p{Nd}+\|").expect("prefix re"))
}

fn change_cmd_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?m)^[0-9]+(?:,[0-9]+)?[acd][0-9]+(?:,[0-9]+)?$")
            .expect("change cmd re")
    })
}

fn lt_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^< ").expect("lt re"))
}

fn gt_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^> ").expect("gt re"))
}

/// Python's `str.isspace`: Unicode whitespace plus the file separators.
fn py_is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

fn trim_py(s: &str) -> &str {
    s.trim_matches(py_is_space)
}

/// Python's `str.splitlines` boundaries, in the order it treats them.
fn split_lines(s: &str) -> Vec<&str> {
    let bytes = s.as_bytes();
    let mut out = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < bytes.len() {
        let b = bytes[i];
        let width = match b {
            b'\n' | b'\r' | 0x0b | 0x0c | 0x1c..=0x1e => {
                if b == b'\r' && bytes.get(i + 1) == Some(&b'\n') {
                    2
                } else {
                    1
                }
            }
            0xc2 if bytes.get(i + 1) == Some(&0x85) => 2, // U+0085 NEL
            0xe2 => {
                let rest = &bytes[i + 1..bytes.len().min(i + 3)];
                if rest == [0x80, 0xa8] || rest == [0x80, 0xa9] {
                    3
                } else {
                    i += 1;
                    continue;
                }
            }
            _ => {
                i += 1;
                continue;
            }
        };
        out.push(&s[start..i]);
        i += width;
        start = i;
    }
    if start < bytes.len() {
        out.push(&s[start..]);
    }
    out
}

fn candidate_is_patch(candidate: &str) -> bool {
    if diff_re().is_match(candidate) {
        return true;
    }
    let mut lines = split_lines(candidate)
        .into_iter()
        .filter(|line| !trim_py(line).is_empty());
    if let (Some(first), Some(second)) = (lines.next(), lines.next()) {
        if first.starts_with("--- ") && second.starts_with("+++ ") {
            return true;
        }
    }
    change_cmd_re().is_match(candidate)
        && lt_re().is_match(candidate)
        && gt_re().is_match(candidate)
}

/// True when `text` is (or contains) a patch and must not be rewritten.
pub fn looks_like_patch(text: &str) -> bool {
    let mut candidates: Vec<Cow<'_, str>> = Vec::with_capacity(2);
    candidates.push(Cow::Borrowed(text));
    let unprefixed = line_prefix_re().replace_all(text, "");
    if unprefixed.as_ref() != text {
        candidates.push(unprefixed);
    }
    candidates
        .iter()
        .any(|candidate| candidate_is_patch(candidate.as_ref()))
}

#[cfg(test)]
mod tests {
    use super::looks_like_patch;

    #[test]
    fn control_characters_are_not_line_boundaries_beyond_python() {
        // Python's str.splitlines() breaks on \x1c-\x1e but not \x1f, so a
        // "--- a\x1f+++ b" payload stays one line in both implementations.
        assert!(!looks_like_patch("--- a\x1f+++ b\n"));
        assert_eq!(split_lines("a\x1fb").len(), 1);
        assert_eq!(split_lines("a\x1cb").len(), 2);
    }

    #[test]
    fn recognises_diffs() {
        assert!(looks_like_patch("diff --git a/x b/x\n+1\n"));
        assert!(looks_like_patch("--- a/x\n+++ b/x\n@@ -1 +1 @@\n"));
        assert!(looks_like_patch("1|--- a/x\n2|+++ b/x\n"));
        assert!(looks_like_patch("2c2\n< old\n---\n> new\n"));
        assert!(!looks_like_patch("# a heading\n\nbody\n"));
        assert!(!looks_like_patch("< old\n> new\n"));
        assert!(!looks_like_patch(""));
    }
}
