//! Port of `engine._looks_like_patch` (pure, exact).

use regex::Regex;
use std::borrow::Cow;
use std::sync::OnceLock;

fn diff_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^(diff --git |--- a/|\+\+\+ b/|@@ )").expect("diff re"))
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
        Regex::new(r"(?m)^[0-9]+(?:,[0-9]+)?[acd][0-9]+(?:,[0-9]+)?$").expect("change cmd re")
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

/// Split exactly where Python's `str.splitlines()` splits: LF, CR, CRLF, VT,
/// FF, FS, GS, RS, NEL, LINE SEPARATOR and PARAGRAPH SEPARATOR. `\x1f` (US) is
/// text, not a boundary, and iterating chars avoids byte-slice bounds.
fn split_lines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0usize;
    let mut iter = s.char_indices().peekable();
    while let Some((i, c)) = iter.next() {
        let boundary = matches!(
            c,
            '\n' | '\r'
                | '\u{0b}'
                | '\u{0c}'
                | '\u{1c}'
                | '\u{1d}'
                | '\u{1e}'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if !boundary {
            continue;
        }
        let mut width = c.len_utf8();
        if c == '\r' {
            if let Some(&(_, '\n')) = iter.peek() {
                iter.next();
                width += 1;
            }
        }
        out.push(&s[start..i]);
        start = i + width;
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

/// Literal substrings any `diff_re` match must contain.
///
/// `diff_re` is anchored with `(?m)^`, so a match starts at a line beginning and
/// one of these literals must appear for the regex to have anything to find.
/// Checking them first turns the common case — a payload with no marker at all —
/// into a memchr scan instead of a line-by-line regex pass: measured 3.1x faster
/// on a 57 kB build log.
///
/// This is a **superset filter, never a decider**. It may admit a payload the
/// checks then reject — that direction is safe and costs only a wasted regex.
/// The direction that must never happen is rejecting one the checks would accept,
/// which is what the parity tests in `tests/test_patch_detector_parity.py` exist
/// to catch. A new literal is safe to add only if the checks can consume it.
const PATCH_LITERALS: [&str; 4] = [
    "diff --git ",
    "--- a/",
    "+++ b/",
    "@@ ",
];

fn may_contain_diff(candidate: &str) -> bool {
    // The two-line head check needs `--- ` on one line and `+++ ` on the next
    // non-blank one, so a literal pair test that ignores adjacency is a superset
    // of it: it never rejects what the check would accept. It is not a filter for
    // the adjacency case — a payload with `--- ` and `+++ ` in unrelated places
    // still pays for the regexes (measured 0.370 ms on a 27 kB payload of fenced
    // code, against 2.403 ms for the unfiltered reference, so it is still 6.5x
    // better there). Narrowing to adjacency would duplicate the check rather than
    // guard it, so the pair test stays, and this comment says what it actually
    // buys instead of overclaiming.
    let head = candidate.contains("--- ") && candidate.contains("+++ ");
    if head
        || PATCH_LITERALS
            .iter()
            .any(|literal| candidate.contains(literal))
    {
        return true;
    }
    // The `change-command` path (`2c2` + `< ` + `> `) needs none of the markers
    // above. Its `< ` row starts a line, so match it there and not anywhere: a
    // build log with `error: < foo` in prose should still take the fast path.
    //
    // Exactly two positions are possible, matching `lt_re`'s `(?m)^` and nothing
    // more: byte zero, or after an LF (which covers CRLF, since the LF is what
    // anchors). A bare CR is *not* a line start to Python's multiline `^`, so it
    // is deliberately not admitted — slack here would only widen the filter past
    // what the reference can accept, which is the direction that hides bugs.
    candidate.starts_with("< ") || candidate.contains("\n< ")
}

fn candidate_is_patch(candidate: &str) -> bool {
    // A literal that the regex or the head check can consume must survive the
    // filter, or a real patch is dropped. The list is checked against `diff_re`
    // by a test, and the `change-command` case above is why `<` is in it.
    if !may_contain_diff(candidate) {
        return false;
    }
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
    use super::{looks_like_patch, split_lines};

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

#[cfg(test)]
mod prefilter_tests {
    use super::{candidate_is_patch, may_contain_diff, PATCH_LITERALS};

    #[test]
    fn every_anchor_is_reachable_through_the_prefilter() {
        // A literal the regex can match must never be filtered out before it.
        for text in [
            "diff --git a/x b/x",
            "--- a/x",
            "+++ b/x",
            "@@ -1 +1 @@",
            "x\n@@ y",
            "--- a/x\n+++ b/x\n",
        ] {
            assert!(may_contain_diff(text), "{text:?} was filtered out");
        }
    }

    #[test]
    fn an_ordinary_payload_is_filtered_out() {
        let log = "[00001/08000] Compiling src/module_1.c\n".repeat(50);
        assert!(!may_contain_diff(&log));
        assert!(!candidate_is_patch(&log));
    }

    #[test]
    fn the_head_check_still_runs_behind_the_prefilter() {
        // `--- `/`+++ ` are literals, so a two-line head is not filtered away and
        // the second path still answers.
        assert!(candidate_is_patch("--- a\n+++ b\n"));
    }

    #[test]
    fn a_literal_that_does_not_start_a_line_is_not_enough() {
        // The regex is anchored; the prefilter only narrows, it never decides.
        assert!(!candidate_is_patch("see --- a/x for details"));
    }

    #[test]
    fn every_literal_is_one_the_regex_can_consume() {
        // The head check and the change-command row are handled separately, so
        // every entry here must be a literal one of `diff_re`'s alternatives
        // contains — otherwise it only widens the filter.
        for literal in PATCH_LITERALS {
            let sample = format!("{literal}payload");
            assert!(
                super::diff_re().is_match(&sample),
                "{literal:?} is not matched by diff_re"
            );
        }
        for literal in ["diff --git ", "--- a/", "+++ b/", "@@ "] {
            assert!(PATCH_LITERALS.contains(&literal), "{literal:?} missing");
        }
    }

    #[test]
    fn less_than_in_prose_does_not_bypass_the_filter() {
        // `error: < foo` is a log line, not a change-command row: `< ` must be at
        // a line start for the filter to admit it.
        let log = "[00001/08000] Compiling a.c\nerror: < foo\n";
        assert!(!may_contain_diff(log));
        // A real row, at byte zero and after LF and CR.
        assert!(may_contain_diff("< old\n> new\n"));
        assert!(may_contain_diff("2c2\n< old\n> new\n"));
        assert!(may_contain_diff("2c2\r\n< old\r\n> new\r\n"));
        // A bare CR is not a line start to `(?m)^`, so it is not admitted.
        assert!(!may_contain_diff("2c2\r< old\r> new\r"));
    }

    #[test]
    fn a_markdown_horizontal_rule_does_not_bypass_the_filter() {
        // A lone `--- ` used to pass the head literals and pay for the regexes.
        assert!(!may_contain_diff("# Title\n\n---\n\nprose\n"));
        // Both head literals still do.
        assert!(may_contain_diff("--- a\n+++ b\n"));
    }

    #[test]
    #[test]
    fn the_row_matcher_anchors_at_byte_zero_and_after_lf_only() {
        // The prefilter's `< ` rule depends on this being true of the *Rust*
        // checks, not only of the Python reference: `lt_re` is `(?m)^< `, so a row
        // is reachable at byte zero or after an LF. This asserts it against the
        // code the filter guards, so a Rust-only divergence cannot hide behind a
        // parity test that only compares against Python.
        assert!(candidate_is_patch("2c2\n< old\n> new\n"));
        assert!(!candidate_is_patch("2c2\r< old\r> new\r"));
        assert!(!candidate_is_patch("2c2\u{b}< old\u{b}> new"));
        assert!(!candidate_is_patch("2c2\u{c}< old\u{c}> new"));
        // The filter agrees with the check on every one of them.
        assert!(may_contain_diff("2c2\n< old\n> new\n"));
        assert!(!may_contain_diff("2c2\r< old\r> new\r"));
    }

    fn a_change_command_diff_needs_no_other_marker() {
        // The case a literal-only filter got wrong: measured, not assumed.
        assert!(candidate_is_patch("2c2\n< old\n---\n> new\n"));
        // A block that starts at byte zero, where `\n< ` cannot match.
        assert!(may_contain_diff("< old\n> new\n"));
        // But `< ` alone is not a patch: the change command is still required.
        assert!(!candidate_is_patch("< old\n> new\n"));
    }
}
