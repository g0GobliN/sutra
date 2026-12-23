//! One-pass scanner reproducing ``parsers.ParserRegistry.find`` exactly.
//!
//! Every detector is a literal or anchored check over a single ANSI-stripped
//! copy of the input; the whitespace, digit and word classes are spelled out
//! so that Unicode predicates match CPython rather than Rust's tables.

use std::borrow::Cow;
use std::cell::OnceCell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::OnceLock;

use regex::Regex;

use crate::chars::{is_space, is_word};

/// Detection order, mirroring the `parsers.py` registration order exactly
/// (`tests/test_parsers_rust.py::test_scanner_order_matches_the_registry`).
pub const ORDER: [&str; 30] = [
    "tsc",
    "jest",
    "vitest",
    "pytest",
    "cargo-test",
    "go-test",
    "mypy",
    "cargo-check",
    "go-compiler",
    "python-traceback",
    "eslint",
    "npm",
    "pnpm",
    "yarn",
    "docker",
    "node-stack-trace",
    "junit-xml",
    "pytest-json",
    "jest-json",
    "tabular",
    "ansible",
    "helm",
    "argocd",
    "flux",
    "talosctl",
    "cilium",
    "istioctl",
    "velero",
    "operator-sdk",
    "kubebuilder",
];

/// CPython `\s` class body (see `chars::is_space`).
const SP: &str =
    r"\t-\r \x1c-\x1f\u{85}\u{a0}\u{1680}\u{2000}-\u{200a}\u{2028}\u{2029}\u{202f}\u{205f}\u{3000}";
/// CPython `\d` (general category Nd).
const ND: &str = r"\p{Nd}";

struct P {
    ansi: Regex,
    tsc: Regex,
    tsc_diag: Regex,
    tsc_bare: Regex,
    tsc_summary: Regex,
    jest_head: Regex,
    vitest_head: Regex,
    cargo_test_line: Regex,
    go_ok: Regex,
    go_pass: Regex,
    go_fail: Regex,
    mypy_error: Regex,
    mypy_found: Regex,
    cargo_check_error: Regex,
    cargo_check_loc: Regex,
    go_compiler: Regex,
    traceback: Regex,
    eslint_path: Regex,
    yarn_head: Regex,
    yarn_index: Regex,
    docker_step: Regex,
    node_at: Regex,
    ansible_host: Regex,
    pnpm_error: Regex,
}

fn patterns() -> &'static P {
    static CELL: OnceLock<P> = OnceLock::new();
    CELL.get_or_init(|| {
        let s = format!("[{SP}]");
        let n = format!("[^{SP}]");
        let ns = format!("[^{SP}:]");
        let re = |pat: String| Regex::new(&pat).expect("static scanner pattern");
        P {
            ansi: Regex::new(r"\x1b\[[0-9;?]*[ -/]*[@-~]").expect("ansi pattern"),
            tsc: re(format!(r"error TS{ND}+")),
            tsc_diag: re(format!(
                r"(?m)^{s}*(?:{n}[^\n]*?\({ND}{{1,7}},{ND}{{1,7}}\):{s}*|(?:[A-Za-z]:)?{ns}+:{ND}{{1,7}}:{ND}{{1,7}}:?{s}*(?:-{s}*)?|{ns}+:{s}*)error TS{ND}+"
            )),
            tsc_bare: re(format!(r"(?m)^{s}*error TS{ND}+")),
            tsc_summary: re(format!(r"Found {ND}+ errors?\b")),
            jest_head: re(format!(r"(?m)^{s}*(?:PASS|FAIL){s}")),
            vitest_head: re(format!(r"(?m)^{s}*FAIL{s}")),
            cargo_test_line: re(format!(r"(?m)^test .*\.\.\. (?:ok|FAILED){s}*$")),
            go_ok: re(format!(r"(?m)^ok{s}+{n}+{s}+{ND}")),
            go_pass: re(format!(r"(?m)^PASS{s}*$")),
            go_fail: re(format!(r"(?m)^FAIL{s}")),
            mypy_error: re(format!(r":{s}*error:")),
            mypy_found: re(format!(r"Found {ND}+ errors?")),
            cargo_check_error: re(format!(r"error\[E{ND}+\]")),
            cargo_check_loc: re(format!(r"--> {ns}+:{ND}+:{ND}+")),
            go_compiler: re(format!(r"(?m)^\./{ns}+:{ND}+:{ND}+:")),
            traceback: Regex::new(r"(?m)^Traceback \(most recent call last\):[ \t]*$")
                .expect("traceback pattern"),
            eslint_path: re(format!(r"(?m)^\./{n}+{s}*$")),
            yarn_head: Regex::new(r"(?m)^yarn (?:add|install) v").expect("yarn pattern"),
            yarn_index: re(format!(r"\[{ND}/4\]")),
            docker_step: re(format!(r"(?m)^#{ND}+{s}+\[{ND}+/{ND}+\]")),
            node_at: re(format!(r"(?m)^{s}+at{s}")),
            ansible_host: re(format!(r"(?m)^({ns}+){s}*\|{s}*({ns}+){s}*=>{s}*(?:.*)$")),
            pnpm_error: Regex::new(r"(?m)^error ").expect("pnpm pattern"),
        }
    })
}

fn strip_ansi<'a>(p: &P, text: &'a str) -> Cow<'a, str> {
    p.ansi.replace_all(text, "")
}

/// Strip ANSI escapes with the same pattern the scanner uses for detection.
#[cfg(feature = "pipeline")]
pub(crate) fn strip_ansi_text(text: &str) -> Cow<'_, str> {
    strip_ansi(patterns(), text)
}

fn py_strip(s: &str) -> &str {
    let mut start = s.len();
    for (i, c) in s.char_indices() {
        if !is_space(c) {
            start = i;
            break;
        }
    }
    if start == s.len() {
        return "";
    }
    let mut end = start;
    for (i, c) in s[start..].char_indices() {
        if !is_space(c) {
            end = start + i + c.len_utf8();
        }
    }
    &s[start..end]
}

fn is_linebreak(c: char) -> bool {
    matches!(
        c,
        '\n' | '\u{0b}'
            | '\u{0c}'
            | '\r'
            | '\u{1c}'
            | '\u{1d}'
            | '\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

/// `str.splitlines()`: breaks after every Unicode line boundary, no empty tail.
fn py_splitlines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0usize;
    let mut it = text.char_indices();
    while let Some((i, c)) = it.next() {
        if !is_linebreak(c) {
            continue;
        }
        out.push(&text[start..i]);
        if c == '\r' {
            if let Some((j, '\n')) = it.clone().next() {
                it.next();
                start = j + 1;
            } else {
                start = i + 1;
            }
        } else {
            start = i + c.len_utf8();
        }
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

fn is_separator(s: &str) -> bool {
    !s.is_empty()
        && s.chars()
            .all(|c| is_space(c) || matches!(c, '-' | ':' | '|' | '+'))
}

fn is_kv_line(s: &str) -> bool {
    let b = s.as_bytes();
    match b.first() {
        Some(c) if c.is_ascii_alphabetic() || *c == b'_' => {}
        _ => return false,
    }
    let mut i = 1usize;
    while i < b.len() && (b[i].is_ascii_alphanumeric() || b[i] == b'_' || b[i] == b'-') {
        i += 1;
    }
    while i < b.len() {
        let c = s[i..].chars().next().unwrap();
        if !is_space(c) {
            break;
        }
        i += c.len_utf8();
    }
    match s[i..].chars().next() {
        Some(':') | Some('=') => true,
        _ => false,
    }
}

/// `parsers._has_structure`.
fn has_structure(text: &str) -> bool {
    let mut structural = 0usize;
    for line in py_splitlines(text) {
        let stripped = py_strip(line);
        if stripped.is_empty() {
            continue;
        }
        if is_kv_line(stripped) {
            return true;
        }
        if line.contains('|') || line.contains('\t') {
            return true;
        }
        if !is_separator(stripped) {
            structural += 1;
        }
    }
    structural >= 2
}

fn boundary_before(s: &str, at: usize, needle_starts_word: bool) -> bool {
    let left_word = s[..at].chars().next_back().map(is_word).unwrap_or(false);
    left_word != needle_starts_word
}

fn boundary_after(s: &str, end: usize, needle_ends_word: bool) -> bool {
    let right_word = s[end..].chars().next().map(is_word).unwrap_or(false);
    needle_ends_word != right_word
}

/// `\b<token>\b` for a token that starts and ends with a word character.
fn has_bounded_token(s: &str, token: &str) -> bool {
    for (i, _) in s.match_indices(token) {
        if boundary_before(s, i, true) && boundary_after(s, i + token.len(), true) {
            return true;
        }
    }
    false
}

/// `\b<mark>\s` for a non-word marker such as `●` or `×`.
fn has_marked_item(s: &str, mark: char) -> bool {
    let mut buf = [0u8; 4];
    let encoded: &str = &*mark.encode_utf8(&mut buf);
    for (i, _) in s.match_indices(encoded) {
        let left_word = s[..i].chars().next_back().map(is_word).unwrap_or(false);
        let right_space = s[i + encoded.len()..]
            .chars()
            .next()
            .map(is_space)
            .unwrap_or(false);
        if left_word && right_space {
            return true;
        }
    }
    false
}

/// `\bnote:\b` (the trailing boundary requires a word character after `:`).
fn has_note_token(s: &str) -> bool {
    for (i, _) in s.match_indices("note:") {
        if boundary_before(s, i, true) && boundary_after(s, i + 5, false) {
            return true;
        }
    }
    false
}

/// `\bno-[a-z]+\b`.
fn has_no_rule(s: &str) -> bool {
    for (i, _) in s.match_indices("no-") {
        if !boundary_before(s, i, true) {
            continue;
        }
        let run = s[i + 3..]
            .bytes()
            .take_while(u8::is_ascii_lowercase)
            .count();
        if run == 0 {
            continue;
        }
        if boundary_after(s, i + 3 + run, true) {
            return true;
        }
    }
    false
}

/// `\b(error|warning)\s+`.
fn has_eslint_severity(s: &str) -> bool {
    for token in ["error", "warning"] {
        for (i, _) in s.match_indices(token) {
            if !boundary_before(s, i, true) {
                continue;
            }
            if s[i + token.len()..]
                .chars()
                .next()
                .map(is_space)
                .unwrap_or(false)
            {
                return true;
            }
        }
    }
    false
}

/// `\b(Error|TypeError|ReferenceError|SyntaxError|RangeError):`.
fn has_node_error(s: &str) -> bool {
    for token in [
        "Error:",
        "TypeError:",
        "ReferenceError:",
        "SyntaxError:",
        "RangeError:",
    ] {
        for (i, _) in s.match_indices(token) {
            if boundary_before(s, i, true) {
                return true;
            }
        }
    }
    false
}

#[inline]
fn is_ascii_word(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

/// `parsers._word_in`: literal `word` with ASCII word boundaries.
pub fn word_in(text: &str, word: &str) -> bool {
    if word.is_empty() {
        let mut prev: Option<char> = None;
        for (_, c) in text.char_indices() {
            let left_ok = prev.map(|p| !is_ascii_word(p)).unwrap_or(true);
            if left_ok && !is_ascii_word(c) {
                return true;
            }
            prev = Some(c);
        }
        return prev.map(|p| !is_ascii_word(p)).unwrap_or(true);
    }
    let hay = text.as_bytes();
    let needle = word.as_bytes();
    let mut i = 0usize;
    while i + needle.len() <= hay.len() {
        if hay[i] == needle[0] && &hay[i..i + needle.len()] == needle {
            let left_ok = text[..i]
                .chars()
                .next_back()
                .map(|c| !is_ascii_word(c))
                .unwrap_or(true);
            if left_ok {
                let end = i + needle.len();
                let right_ok = text[end..]
                    .chars()
                    .next()
                    .map(|c| !is_ascii_word(c))
                    .unwrap_or(true);
                if right_ok {
                    return true;
                }
            }
        }
        i += 1;
    }
    false
}

fn detect(text: &str) -> Option<&'static str> {
    let p = patterns();
    let clean: Cow<'_, str> = strip_ansi(p, text);
    let clean: &str = clean.as_ref();
    let lower_cell: OnceCell<String> = OnceCell::new();
    let structure_cell: OnceCell<bool> = OnceCell::new();
    let lower = || lower_cell.get_or_init(|| clean.to_lowercase());
    let structure = || *structure_cell.get_or_init(|| has_structure(clean));

    {
        let score = 2 * p.tsc_diag.find_iter(clean).count()
            + p.tsc_bare.find_iter(clean).count();
        if score > 0
            && score + usize::from(p.tsc_summary.is_match(clean)) >= 2
        {
            return Some("tsc");
        }
    }
    {
        let mut score = 0;
        if p.jest_head.is_match(clean) {
            score += 1;
        }
        if clean.contains("Test Suites:") {
            score += 2;
        }
        if clean.contains("Tests:") {
            score += 1;
        }
        if has_marked_item(clean, '●') {
            score += 1;
        }
        if score >= 2 {
            return Some("jest");
        }
    }
    {
        let mut score = 0;
        if clean.contains("Test Files") {
            score += 3;
        }
        if p.vitest_head.is_match(clean) {
            score += 1;
        }
        if has_marked_item(clean, '×') {
            score += 1;
        }
        if clean.contains("Tests ") {
            score += 1;
        }
        if score >= 3 {
            return Some("vitest");
        }
    }
    {
        let mut score = 0;
        if clean.contains("test session starts") {
            score += 2;
        }
        if has_bounded_token(clean, "PASSED") {
            score += 1;
        }
        if has_bounded_token(clean, "FAILED") {
            score += 1;
        }
        if clean.contains("FAILURES") {
            score += 2;
        }
        if clean.contains("short test summary info") {
            score += 2;
        }
        if score >= 3 {
            return Some("pytest");
        }
    }
    {
        let mut score = 0;
        if clean.contains("test result:") {
            score += 3;
        }
        if p.cargo_test_line.is_match(clean) {
            score += 2;
        }
        if clean.contains("running ") {
            score += 1;
        }
        if clean.contains("failures:") {
            score += 2;
        }
        if score >= 3 {
            return Some("cargo-test");
        }
    }
    {
        let mut score = 0;
        if clean.contains("--- FAIL:") {
            score += 3;
        }
        if clean.contains("--- PASS:") {
            score += 1;
        }
        if p.go_ok.is_match(clean) {
            score += 1;
        }
        if p.go_pass.is_match(clean) {
            score += 1;
        }
        if p.go_fail.is_match(clean) {
            score += 2;
        }
        if score >= 3 {
            return Some("go-test");
        }
    }
    {
        let mut score = 0;
        if p.mypy_error.is_match(clean) {
            score += 2;
        }
        if has_note_token(clean) {
            score += 1;
        }
        if p.mypy_found.is_match(clean) {
            score += 2;
        }
        if score >= 3 {
            return Some("mypy");
        }
    }
    {
        let mut score = 0;
        if p.cargo_check_error.is_match(clean) {
            score += 4;
        }
        if p.cargo_check_loc.is_match(clean) {
            score += 1;
        }
        if clean.contains("error: could not compile") {
            score += 2;
        }
        if score >= 4 {
            return Some("cargo-check");
        }
    }
    if p.go_compiler.is_match(clean) {
        return Some("go-compiler");
    }
    if p.traceback.is_match(clean) {
        return Some("python-traceback");
    }
    {
        let mut score = 0;
        if has_bounded_token(clean, "problems") {
            score += 2;
        }
        if has_no_rule(clean) {
            score += 2;
        }
        if p.eslint_path.is_match(clean) {
            score += 1;
        }
        if has_eslint_severity(clean) {
            score += 1;
        }
        if score >= 4 {
            return Some("eslint");
        }
    }
    if clean.contains("npm ERR!") {
        return Some("npm");
    }
    {
        let mut score = 0;
        if clean.contains("::::::::::") {
            score += 3;
        }
        if p.pnpm_error.is_match(clean) {
            score += 1;
        }
        if clean.contains("ECONNREFUSED") || clean.contains("ETIMEDOUT") {
            score += 1;
        }
        if score >= 4 {
            return Some("pnpm");
        }
    }
    {
        let mut score = 0;
        if p.yarn_head.is_match(clean) {
            score += 2;
        }
        if clean.contains("error Error:") {
            score += 2;
        }
        if p.yarn_index.is_match(clean) {
            score += 1;
        }
        if score >= 4 {
            return Some("yarn");
        }
    }
    {
        let mut score = 0;
        if p.docker_step.is_match(clean) {
            score += 3;
        }
        if clean.contains("ERROR:") {
            score += 2;
        }
        if clean.contains("failed to solve") {
            score += 2;
        }
        if score >= 4 {
            return Some("docker");
        }
    }
    {
        let mut score = 0;
        if has_node_error(clean) {
            score += 2;
        }
        if p.node_at.is_match(clean) {
            score += 2;
        }
        if score >= 3 {
            return Some("node-stack-trace");
        }
    }
    if p.ansible_host.is_match(clean) {
        return Some("ansible");
    }
    {
        let stripped = py_strip(clean);
        if stripped.starts_with('{') && clean.contains('"') {
            return Some("ansible");
        }
    }
    if lower().contains("ansible") && structure() {
        return Some("ansible");
    }
    for (id, word) in [
        ("helm", "chart"),
        ("argocd", "syncpolicy"),
        ("flux", "age"),
        ("talosctl", "role"),
        ("cilium", "controller"),
        ("istioctl", "mesh"),
        ("velero", "expires"),
        ("operator-sdk", "commit"),
        ("kubebuilder", "version"),
    ] {
        if word_in(lower(), word) && structure() {
            return Some(id);
        }
    }
    None
}

/// Fail-open wrapper: `None` means the scan panicked, so callers must not read
/// an empty match as "no parser detected". Python's registry treats the
/// failure as no legacy match; structured Python-owned parsers still run.
pub fn try_find(text: &str) -> Option<Vec<(String, String)>> {
    catch_unwind(AssertUnwindSafe(|| detect(text)))
        .ok()
        .map(|detected| match detected {
            Some(name) => vec![(name.to_string(), "parser".to_string())],
            None => Vec::new(),
        })
}

/// Keep original compiler diagnostics, including ANSI escapes and LF endings.
/// Match against cleaned lines, using the same expressions as detection.
pub fn compiler_lines(name: &str, text: &str) -> Option<String> {
    let p = patterns();
    let pattern = match name {
        "tsc" => &p.tsc,
        "go-compiler" => &p.go_compiler,
        _ => return None,
    };
    let mut kept = String::new();
    for line in text.split_inclusive('\n') {
        if pattern.is_match(&strip_ansi(p, line)) {
            kept.push_str(line);
        }
    }
    Some(kept)
}

#[cfg(test)]
mod detection_tests {
    use super::detect;

    #[test]
    fn tsc_detection_requires_compiler_output_shape() {
        let source = "// error TS2345 mentioned in docs\nexport function step_0() {}\n";
        assert_eq!(detect(source), None);
        let bare_once = "error TS2345: duplicate identifier\n";
        assert_eq!(detect(bare_once), None);
        let qualified = "src/a.ts(3,5): error TS2322: Type 'string' is not assignable.\n";
        assert_eq!(detect(qualified), Some("tsc"));
        let bare_twice = "error TS2451: duplicate\nerror TS2452: duplicate\n";
        assert_eq!(detect(bare_twice), Some("tsc"));
    }

    #[test]
    fn eslint_detection_ignores_source_with_disable_comment() {
        let source = "// Configuration loader.\n/* eslint-disable no-unused-vars */\n\
                      export function load(name) { return name.trim(); } // error TS2345 path\n";
        assert_eq!(detect(source), None);
        let report = "./src/main.js\n  3:5  error  missing semicolon  semi\n\
                      7:10  warning  unused variable 'x'  no-unused-vars\n\
                      1 problem (1 error, 1 warning)\n";
        assert_eq!(detect(report), Some("eslint"));
    }

    #[test]
    fn go_test_detection_accepts_passing_run() {
        let report = "$ go test ./... -v\n=== RUN   TestA\n--- PASS: TestA (0.00s)\n\
                      PASS\nok  \texample.com/math\t0.12s\n";
        assert_eq!(detect(report), Some("go-test"));
    }
}

#[cfg(test)]
mod compiler_tests {
    use super::compiler_lines;

    #[test]
    fn keep_original_diagnostics_without_normalizing_lines() {
        let error = "\x1b[31merror TS2451\x1b[0m: duplicate 名\r\n";
        let text = format!("building\n{error}ok\n./main.go:7:16: unused");
        assert_eq!(compiler_lines("tsc", &text).as_deref(), Some(error));
        assert_eq!(
            compiler_lines("go-compiler", &text).as_deref(),
            Some("./main.go:7:16: unused")
        );
        assert!(compiler_lines("custom", &text).is_none());
    }
}
