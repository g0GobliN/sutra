//! Port of `prose.py`: deterministic, preserve-gated prose compaction.
//!
//! Only ASCII payloads are answered here. Every function returns `None` when
//! the Python reference must decide instead (non-ASCII text, a wording error,
//! or an uncertain preservation check), so the caller can fall back without a
//! byte of divergence.

#![forbid(unsafe_code)]

use std::collections::HashSet;

use crate::preserve;
use crate::wording::{self, ci_eq, py_is_space, py_is_word, py_trim, split_sentences};

const FENCE_MARKERS: [&str; 2] = ["```", "~~~"];
const MARKER_PREFIX: &str = "[sutra:";
const CODE_HINTS: [&str; 13] = [
    "\"", "'", "`", "${", "{{", "}}", "{", "}", ";", "=", "\t", "->", "::",
];
const MIN_DUPLICATE_SENTENCE: usize = 32;
const BEAST_MIN_DUPLICATE_SENTENCE: usize = 24;

/// `(literal, trailing whitespace, needs at least one whitespace char)`.
const FILLERS: [(&str, bool); 7] = [
    ("as a reminder,", false),
    ("in other words,", false),
    ("simply put,", false),
    ("it is worth noting that", true),
    ("needless to say,", false),
    ("for what it'?s worth,", false),
    ("at the end of the day,", false),
];

fn ascii_answerable(text: &str) -> bool {
    // `preserve::canonical` declines \x1c-\x1f; leave those to Python too.
    text.is_ascii() && !text.bytes().any(|b| (0x1c..=0x1f).contains(&b))
}

fn strip_all(line: &str) -> &str {
    py_trim(line)
}

fn strip_spaces(line: &str) -> &str {
    line.trim_matches(' ')
}

fn first_chars<const N: usize>(text: &str) -> String {
    text.chars().take(N).collect()
}

fn line_is_protected(line: &str) -> bool {
    let stripped = strip_all(line);
    if stripped.is_empty() {
        return true;
    }
    if stripped.starts_with(MARKER_PREFIX) {
        return true;
    }
    if FENCE_MARKERS.contains(&first_chars::<3>(stripped).as_str()) {
        return true;
    }
    if stripped.starts_with('>') {
        return true;
    }
    CODE_HINTS.iter().any(|hint| line.contains(hint))
}

fn apply_filler(text: &str, pattern: &str, needs_one: bool) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if let Some(end) = match_filler(&chars, i, pattern, needs_one) {
            i = end;
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

fn match_filler(chars: &[char], at: usize, pattern: &str, needs_one: bool) -> Option<usize> {
    if at > 0 {
        let previous = chars[at - 1];
        if py_is_word(previous) || previous == '-' {
            return None;
        }
    }
    let pat: Vec<char> = pattern.chars().collect();
    let mut pi = 0;
    let mut ti = at;
    while pi < pat.len() {
        if pi + 1 < pat.len() && pat[pi] == '\'' && pat[pi + 1] == '?' {
            if ti < chars.len() && chars[ti] == '\'' {
                ti += 1;
            }
            pi += 2;
            continue;
        }
        if ti >= chars.len() || !ci_eq(pat[pi], chars[ti]) {
            return None;
        }
        pi += 1;
        ti += 1;
    }
    let start = ti;
    while ti < chars.len() && py_is_space(chars[ti]) {
        ti += 1;
    }
    if needs_one && ti == start {
        return None;
    }
    Some(ti)
}

fn squeeze(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c == ' ' || c == '\t' {
            let start = i;
            while i < chars.len() && (chars[i] == ' ' || chars[i] == '\t') {
                i += 1;
            }
            if i - start >= 2 {
                out.push(' ');
            } else {
                out.push(c);
            }
        } else {
            out.push(c);
            i += 1;
        }
    }
    out
}

fn dedupe_sentences(text: &str, min_len: usize) -> String {
    let chars: Vec<char> = text.chars().collect();
    let parts = split_sentences(&chars);
    if parts.len() < 2 {
        return text.to_string();
    }
    let mut seen: HashSet<String> = HashSet::new();
    let mut kept: Vec<String> = Vec::with_capacity(parts.len());
    for sentence in parts {
        let key = strip_all(&sentence);
        let long_enough = key.chars().count() >= min_len;
        if long_enough && seen.contains(key) {
            continue;
        }
        if long_enough {
            seen.insert(key.to_string());
        }
        kept.push(sentence);
    }
    kept.join(" ")
}

fn phrase_clean(line: &str) -> String {
    let mut out = line.to_string();
    for (pattern, needs_one) in FILLERS {
        out = apply_filler(&out, pattern, needs_one);
    }
    out = dedupe_sentences(&out, MIN_DUPLICATE_SENTENCE);
    squeeze(&out)
}

fn terse_line(line: &str, level: &str) -> Option<String> {
    if strip_all(line).is_empty() {
        return Some(line.to_string());
    }
    if line_is_protected(line) {
        return Some(line.to_string());
    }
    let min_len = if level == "beast" {
        BEAST_MIN_DUPLICATE_SENTENCE
    } else {
        MIN_DUPLICATE_SENTENCE
    };
    let stripped = strip_spaces(line);
    let trimmed_start = line.trim_start_matches(' ');
    let indent = &line[..line.len() - trimmed_start.len()];
    let out = wording::compress_text(stripped.to_string()).ok()?;
    if out.is_empty() {
        return Some(line.to_string());
    }
    let out = phrase_clean(&out);
    let out = dedupe_sentences(&out, min_len);
    if strip_all(&out).is_empty() {
        return Some(line.to_string());
    }
    let starts_upper = stripped
        .chars()
        .next()
        .is_some_and(|c| c.is_ascii_uppercase());
    let out = if starts_upper {
        let mut chars = out.chars();
        match chars.next() {
            Some(first) if first.is_ascii_lowercase() => {
                format!("{}{}", first.to_ascii_uppercase(), chars.as_str())
            }
            Some(first) => format!("{first}{}", chars.as_str()),
            None => String::new(),
        }
    } else {
        out
    };
    Some(format!("{indent}{out}"))
}

fn dedupe_prose_lines(lines: &[String], protected: &[bool]) -> Vec<String> {
    let mut out: Vec<String> = Vec::with_capacity(lines.len());
    let mut previous: Option<String> = None;
    let mut previous_prose = false;
    for (line, &is_protected) in lines.iter().zip(protected) {
        let key = strip_all(line);
        if is_protected || key.is_empty() {
            out.push(line.clone());
            previous = None;
            previous_prose = false;
            continue;
        }
        if previous_prose && previous.as_deref() == Some(key) {
            continue;
        }
        out.push(line.clone());
        previous = Some(key.to_string());
        previous_prose = true;
    }
    out
}

/// Return the rewrite only when `preserve::preserved` can decide it. `None`
/// means the Python reference must answer.
fn accept_if_preserved(original: &str, candidate: String) -> Option<String> {
    if candidate.is_empty() || candidate == original || candidate.len() >= original.len() {
        return Some(original.to_string());
    }
    match preserve::preserved(original, &candidate) {
        Some(true) => Some(candidate),
        Some(false) => Some(original.to_string()),
        None => None,
    }
}

/// Port of `prose.compact_text`, or `None` when Python must answer.
pub fn compact_text(text: &str, level: &str) -> Option<String> {
    if strip_all(text).is_empty() {
        return Some(text.to_string());
    }
    if !ascii_answerable(text) {
        return None;
    }
    let mut lines: Vec<String> = Vec::new();
    let mut protected: Vec<bool> = Vec::new();
    let mut fence: Option<String> = None;
    for line in text.split('\n') {
        let stripped = strip_all(line);
        let marker = first_chars::<3>(stripped);
        if fence.is_none() && FENCE_MARKERS.contains(&marker.as_str()) {
            fence = Some(marker);
            lines.push(line.to_string());
            protected.push(true);
            continue;
        }
        if let Some(open) = fence.as_deref() {
            lines.push(line.to_string());
            protected.push(true);
            if stripped.starts_with(open) {
                fence = None;
            }
            continue;
        }
        if line_is_protected(line) {
            lines.push(line.to_string());
            protected.push(true);
            continue;
        }
        lines.push(terse_line(line, level)?);
        protected.push(false);
    }
    let candidate = dedupe_prose_lines(&lines, &protected).join("\n");
    accept_if_preserved(text, candidate)
}

/// Port of `prose.compact_tool_description`, or `None` when Python must answer.
pub fn compact_tool_description(text: &str, level: &str) -> Option<String> {
    if strip_all(text).is_empty() {
        return Some(text.to_string());
    }
    if !ascii_answerable(text) {
        return None;
    }
    let mut lines: Vec<String> = Vec::new();
    let mut protected: Vec<bool> = Vec::new();
    let mut fence: Option<String> = None;
    for line in text.split('\n') {
        let stripped = strip_all(line);
        let marker = first_chars::<3>(stripped);
        if fence.is_none() && FENCE_MARKERS.contains(&marker.as_str()) {
            fence = Some(marker);
            lines.push(line.to_string());
            protected.push(true);
            continue;
        }
        if let Some(open) = fence.as_deref() {
            lines.push(line.to_string());
            protected.push(true);
            if stripped.starts_with(open) {
                fence = None;
            }
            continue;
        }
        if line_is_protected(line) {
            lines.push(line.to_string());
            protected.push(true);
            continue;
        }
        let written = wording::compress_tool_description(line.to_string()).ok()?;
        let out = if written.is_empty() {
            line.to_string()
        } else {
            written
        };
        let rewritten = if line_is_protected(&out) {
            out
        } else {
            terse_line(&out, level)?
        };
        lines.push(rewritten);
        protected.push(false);
    }
    let candidate = dedupe_prose_lines(&lines, &protected).join("\n");
    accept_if_preserved(text, candidate)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compacts_verbose_ascii_prose() {
        let input = "Note that this is due to the fact that it is cold.";
        assert_eq!(compact_text(input, "balanced").as_deref(), Some("This is because it is cold."));
    }

    #[test]
    fn declines_non_ascii_and_keeps_unchanged_short_text() {
        assert_eq!(compact_text("café in order to test", "balanced"), None);
        let short = "Run the build twice.";
        assert_eq!(compact_text(short, "balanced").as_deref(), Some(short));
    }

    #[test]
    fn preservation_rejection_returns_the_original() {
        let text = "Never drop this line. Never drop this line.";
        assert_eq!(compact_text(text, "balanced").as_deref(), Some(text));
    }
}
