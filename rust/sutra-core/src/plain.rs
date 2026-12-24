//! The native plan for the plain-text share of `engine.compress`.
//!
//! `engine._compress_impl` decides in order: empty, patch, JSON, traceback,
//! structured parser, then head/tail elision. This module reproduces the last
//! step byte for byte — including the salient-middle lines, the dedupe markers
//! and the elision marker — and declines (`None`) everything it cannot prove
//! identical. A declined payload is handed to the Python engine by the caller,
//! so the native path can never change what a host emits, only how fast the
//! routine case is produced.
//!
//! What it declines, and why:
//!
//! * payloads with line breaks Python's `splitlines()` and byte slicing
//!   disagree on (`\r`, `\v`, `\f`, `\x1c-\x1e`, `\x85`, U+2028/U+2029), and
//!   any payload carrying `\x1f`, which Python's `\s` matches and `regex`'s
//!   does not;
//! * JSON-shaped payloads (the document budget and re-encoding are Python's);
//! * tracebacks (handled separately by compress_traceback);
//! * payloads a structured parser claims (handled by the shared pipeline
//!   or delegated to the Python adapter);
//! * patches and whitespace-only payloads.
//!
//! Everything else is a pure function of the text and the limits, which is
//! what makes the differential test meaningful.

use std::sync::OnceLock;

use regex::Regex;

/// Mirror of `engine._MARKER_BUDGET`.
pub const MARKER_BUDGET: usize = 1_024;
/// Mirror of `engine._SALIENT_MAX_BYTES` and `_SALIENT_LINE_BYTES`.
const SALIENT_MAX_BYTES: usize = 1_024;
const SALIENT_LINE_BYTES: usize = 400;
/// Mirror of `engine._SALIENT_LABEL`.
const SALIENT_LABEL: &str =
    "[sutra: lines from the elided middle that differ from their neighbours]";
/// Mirror of `engine.CUT_MARK`: a quote bounded by [`SALIENT_LINE_BYTES`] ends
/// with this, so a short quote never reads as a whole line. It carries no
/// `id=`: it is not a recovery pointer.
const SALIENT_CUT_MARK: &str = " [sutra: line cut]";
/// Mirror of `engine._MAX_INPUT_BYTES`.
pub(crate) const MAX_INPUT_BYTES: usize = 64 * 1024 * 1024;

/// One plan the caller can render: the whole output string and its rule.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Plan {
    pub text: String,
    pub rule: &'static str,
    pub omitted: usize,
    pub deduped: bool,
}

fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\[[0-9;?]*[ -/]*[@-~]").unwrap())
}

/// `engine._FAILURE_LINE_RE`, with Python's `\s` spelled out for the two code
/// points `regex`'s Unicode `\s` does not cover. `widen_failures` is false for
/// `off` mode, which uses the historical pattern so its bytes stay identical.
fn failure_re(widen_failures: bool) -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    static LEGACY: OnceLock<Regex> = OnceLock::new();
    if widen_failures {
        RE.get_or_init(|| {
            Regex::new(
                r"(?m)^[\s\x{1c}-\x{1f}]*(?:(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b|\[(?:ERROR|FATAL|CRITICAL|PANIC)\](?:[\s\x{1c}-\x{1f}]|:|$)|BUILD FAILURE\b|(?:E[\s\x{1c}-\x{1f}]{1,4})?AssertionError\b|Traceback \(most recent call last\)|\S+::\S+[\s\x{1c}-\x{1f}]+FAILED\b|--- FAIL:|(?:[A-Za-z]:)?[^\s:\x{1c}-\x{1f}]{1,256}:[0-9]{1,8}(?::[0-9]{1,6})?: (?:fatal )?error: [^\s\x{1c}-\x{1f}]|\[?(?:[0-9]{4}[-/][0-9]{2}[-/][0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.,][0-9]+)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?|[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.,][0-9]+)?|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ \t]+[0-9]{1,2}[ \t]+[0-9]{2}:[0-9]{2}:[0-9]{2})\]?[ \t]+(?:(?:\[[^\]\n]{1,64}\]|[^ \t\r\n:]{1,64}:?)[ \t]+){0,3}(?:\[(?:ERROR|FATAL|CRITICAL|PANIC)\](?:[\s\x{1c}-\x{1f}]|:|$)|(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b))",
            )
            .unwrap()
        })
    } else {
        LEGACY.get_or_init(|| {
            Regex::new(
                r"(?m)^[\s\x{1c}-\x{1f}]*(?:(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b|(?:E[\s\x{1c}-\x{1f}]{1,4})?AssertionError\b|Traceback \(most recent call last\)|\S+::\S+[\s\x{1c}-\x{1f}]+FAILED\b|--- FAIL:|(?:[A-Za-z]:)?[^\s:\x{1c}-\x{1f}]{1,256}:[0-9]{1,8}(?::[0-9]{1,6})?: (?:fatal )?error: [^\s\x{1c}-\x{1f}]|\[?(?:[0-9]{4}[-/][0-9]{2}[-/][0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.,][0-9]+)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?|[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.,][0-9]+)?|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ \t]+[0-9]{1,2}[ \t]+[0-9]{2}:[0-9]{2}:[0-9]{2})\]?[ \t]+(?:(?:\[[^\]\n]{1,64}\]|[^ \t\r\n:]{1,64}:?)[ \t]+){0,3}(?:\[(?:ERROR|FATAL|CRITICAL|PANIC)\](?:[\s\x{1c}-\x{1f}]|:|$)|(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b))",
            )
            .unwrap()
        })
    }
}

fn traceback_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^Traceback \(most recent call last\):").unwrap())
}

fn shape_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d+").unwrap())
}

/// Python's line-break characters for `str.splitlines()`.
fn is_py_line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r' | '\u{0b}' | '\u{0c}' | '\u{1c}' | '\u{1d}'
            | '\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

fn py_is_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

fn py_trim(text: &str) -> &str {
    text.trim_matches(py_is_space)
}

/// Python's `str.splitlines()` without terminators.
fn py_splitlines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    if text.is_empty() {
        return out;
    }
    let bytes = text.as_bytes();
    let mut start = 0usize;
    let mut index = 0usize;
    while index < bytes.len() {
        let ch = text[index..].chars().next().expect("valid boundary");
        let width = ch.len_utf8();
        if is_py_line_break(ch) {
            out.push(&text[start..index]);
            index += width;
            if ch == '\r' && index < bytes.len() && bytes[index] == b'\n' {
                index += 1;
            }
            start = index;
        } else {
            index += width;
        }
    }
    if start < bytes.len() {
        out.push(&text[start..]);
    }
    out
}

/// Python's `_line_numbers_addressable`: no exotic line breaks and no lone CR.
fn line_numbers_addressable(text: &str) -> bool {
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if matches!(
            c,
            '\u{0b}' | '\u{0c}' | '\u{1c}' | '\u{1d}' | '\u{1e}'
                | '\u{85}' | '\u{2028}' | '\u{2029}'
        ) {
            return false;
        }
        if c == '\r' && chars.peek() != Some(&'\n') {
            return false;
        }
    }
    true
}

/// Python's `_line_base(raw, offset)` in `engine.py`.
fn line_base(raw: &[u8], offset: usize) -> usize {
    if offset <= 0 {
        return 0;
    }
    let prefix_bytes = &raw[..offset.min(raw.len())];
    let mut exotic = false;
    let mut i = 0usize;
    while i < prefix_bytes.len() {
        let b = prefix_bytes[i];
        if matches!(b, 0x0b | 0x0c | 0x1c..=0x1e) {
            exotic = true;
            break;
        }
        if b == b'\r' && prefix_bytes.get(i + 1) != Some(&b'\n') {
            exotic = true;
            break;
        }
        if b == 0xc2 && prefix_bytes.get(i + 1) == Some(&0x85) {
            exotic = true;
            break;
        }
        if b == 0xe2
            && prefix_bytes.get(i + 1) == Some(&0x80)
            && matches!(prefix_bytes.get(i + 2), Some(0xa8) | Some(0xa9))
        {
            exotic = true;
            break;
        }
        i += 1;
    }
    if !exotic {
        return prefix_bytes.iter().filter(|&&b| b == b'\n').count();
    }
    let prefix = String::from_utf8_lossy(prefix_bytes);
    let lines = py_splitlines(&prefix);
    let count = lines.len();
    match prefix.chars().last() {
        Some(last) if is_py_line_break(last) => count,
        _ => count.saturating_sub(1),
    }
}

fn end_at_or_before(raw: &[u8], at: usize) -> usize {
    let mut i = at.min(raw.len());
    while i > 0 && i < raw.len() && raw[i] & 0xC0 == 0x80 {
        i -= 1;
    }
    i
}

fn start_at_or_after(raw: &[u8], at: usize) -> usize {
    let mut i = at.min(raw.len());
    while i < raw.len() && raw[i] & 0xC0 == 0x80 {
        i += 1;
    }
    i
}

pub(crate) fn thousands(n: usize) -> String {
    let digits = n.to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3);
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

/// `engine._limits`: clamp head/tail so the rewrite, marker included, fits.
fn limits(max_bytes: usize, head_bytes: usize, tail_bytes: usize) -> (usize, usize) {
    limits_with_reserve(max_bytes, head_bytes, tail_bytes, MARKER_BUDGET)
}

/// `engine._limits(max_bytes, head_bytes, tail_bytes, reserve)` with an explicit
/// marker reserve: one field's share of the document budget minus the room that
/// field's own marker needs. Mirrors the per-field call in
/// `engine._compress_json_values`, so the native head/tail window matches Python.
pub fn limits_with_reserve(
    max_bytes: usize,
    head_bytes: usize,
    tail_bytes: usize,
    reserve: usize,
) -> (usize, usize) {
    let budget = max_bytes.saturating_sub(reserve);
    if budget < 64 {
        return (0, 0);
    }
    // Public Python callers may specify a window as large as usize::MAX.
    // Scale in a wider type so neither the sum nor the product wraps.
    let configured = head_bytes as u128 + tail_bytes as u128;
    if configured <= budget as u128 {
        return (head_bytes, tail_bytes);
    }
    let scaled_head = (budget as u128 * head_bytes as u128 / configured) as usize;
    (scaled_head, budget - scaled_head)
}

/// `engine._marker_line`.
fn marker_line(
    omitted: usize,
    reason: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    total: usize,
    start: usize,
    end: usize,
) -> String {
    let head = format!(
        "[sutra: partial · {} bytes elided ({})",
        thousands(omitted),
        reason
    );
    let Some(id) = ref_id else {
        return format!(
            "{head} · original not retained · re-run the tool with a narrower query (grep/head/offset) to see the middle]"
        );
    };
    let mut kept = format!("original {} B retained", thousands(total));
    if ttl_hours > 0 {
        kept.push_str(&format!(" {ttl_hours}h"));
    }
    let scope = match ref_field {
        Some(field) => format!(r#" · field="{field}""#),
        None => String::new(),
    };
    let call_scope = match ref_field {
        Some(field) => format!(r#", field="{field}""#),
        None => String::new(),
    };
    format!(
        r#"{head}{scope} · id={id} · {kept} · retrieve: sutra_restore(id="{id}"{call_scope}, mode="bytes", start={start}, end={end})]"#
    )
}

/// `engine._dedupe_marker`.
fn dedupe_marker(
    count: usize,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    line_no: Option<usize>,
) -> String {
    let Some(id) = ref_id else {
        return format!(
            "[sutra: {} more identical line(s) omitted]",
            thousands(count)
        );
    };
    let field = match ref_field {
        Some(f) => format!(r#" · field="{f}""#),
        None => String::new(),
    };
    match line_no {
        Some(first) => {
            let call_scope = match ref_field {
                Some(f) => format!(r#", field="{f}""#),
                None => String::new(),
            };
            format!(
                r#"[sutra: {} identical line(s) omitted{field} · id={id} · retrieve: sutra_restore(id="{id}"{call_scope}, mode="lines", start={first}, end={})]"#,
                thousands(count),
                first + count - 1
            )
        }
        None => format!(
            "[sutra: {} identical line(s) omitted{field} · id={id} · the omitted lines cannot be addressed by line number in this result]",
            thousands(count)
        ),
    }
}

/// `engine.collapse_repeats`.
pub fn collapse_repeats(
    text: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    line_base_offset: usize,
    line_numbers: bool,
    keep: usize,
) -> String {
    if text.is_empty() {
        return String::new();
    }
    let keep = keep.max(1);
    let addressable =
        ref_id.is_some() && line_numbers && line_numbers_addressable(text);
    let nl = if text.contains("\r\n") { "\r\n" } else { "\n" };
    let mut out = String::with_capacity(text.len());
    let mut run_line: Option<&str> = None;
    let mut run_len = 0usize;
    let mut run_term = nl;
    let mut run_start = 0usize;
    let mut line_no = 0usize;
    for line in text.split_inclusive('\n') {
        line_no += 1;
        let body = line.trim_end_matches(['\r', '\n']);
        let term = &line[body.len()..];
        if Some(body) == run_line {
            run_len += 1;
            if !term.is_empty() {
                run_term = term;
            }
            if run_len <= keep {
                out.push_str(line);
            }
            continue;
        }
        if let Some(_) = run_line {
            if run_len > keep {
                let first = addressable.then(|| line_base_offset + run_start + keep);
                out.push_str(&dedupe_marker(run_len - keep, ref_id, ref_field, first));
                out.push_str(run_term);
            }
        }
        run_line = Some(body);
        run_len = 1;
        run_start = line_no;
        run_term = if term.is_empty() { nl } else { term };
        out.push_str(line);
    }
    if run_line.is_some() && run_len > keep {
        let first = addressable.then(|| line_base_offset + run_start + keep);
        out.push_str(&dedupe_marker(run_len - keep, ref_id, ref_field, first));
        out.push_str(run_term);
    }
    out
}

/// Prompt preview salient lines: marker/file-line filters, rarity ordering and
/// the same byte budget as the request stage. Mirrors `prompt._salient`.
pub fn preview_salient_text(body: &str, limit: usize) -> String {
    if limit == 0 || body.is_empty() {
        return String::new();
    }
    static FILE_LINE: OnceLock<Regex> = OnceLock::new();
    let file_line = FILE_LINE
        .get_or_init(|| Regex::new(r#"File "[^"\n]{1,256}", line \d{1,7}"#).unwrap());
    let markers = [
        "Traceback (most recent call last)",
        "FAILED",
        "ERROR",
        "CRITICAL",
        "FATAL",
        "PANIC",
        "--- FAIL:",
        "Error:",
        "assert ",
    ];
    let mut matched: Vec<String> = Vec::new();
    for line in py_splitlines(body) {
        if line.is_empty() {
            continue;
        }
        if !markers.iter().any(|marker| line.contains(marker))
            && !file_line.is_match(line)
        {
            continue;
        }
        let count = line.chars().count();
        let fragment: String = line.chars().take(SALIENT_LINE_BYTES).collect();
        if count > SALIENT_LINE_BYTES {
            matched.push(format!("{fragment}{SALIENT_CUT_MARK}"));
        } else {
            matched.push(fragment);
        }
    }
    if matched.is_empty() {
        return String::new();
    }
    let keys: Vec<String> = matched.iter().map(|line| shape(line)).collect();
    let mut counts: std::collections::HashMap<&str, usize> =
        std::collections::HashMap::new();
    for key in &keys {
        *counts.entry(key.as_str()).or_insert(0) += 1;
    }
    let mut ordered: Vec<usize> = (0..matched.len())
        .filter(|&index| counts[keys[index].as_str()] == 1)
        .collect();
    ordered.extend(
        (0..matched.len()).filter(|&index| counts[keys[index].as_str()] > 1),
    );
    let mut kept: Vec<&str> = Vec::new();
    let mut total = 0usize;
    for index in ordered {
        let line = matched[index].as_str();
        let cost = line.len() + 1;
        if total + cost > limit {
            break;
        }
        kept.push(line);
        total += cost;
    }
    kept.join("\n")
}

/// Public `engine._shape` wrapper.
pub fn shape_line(line: &str) -> String {
    shape(line)
}

/// Public `engine._cut_line` wrapper.
pub fn cut_line_text(line: &str) -> String {
    let count = line.chars().count();
    let head: String = line.chars().take(SALIENT_LINE_BYTES).collect();
    cut_line(&head, count > SALIENT_LINE_BYTES)
}

/// Public `engine._salient_middle` wrapper for the default and traceback
/// patterns only; callers with other regexes are not part of this surface.
pub fn salient_middle_text(
    body: &str,
    limit: usize,
    traceback: bool,
    widen_failures: bool,
    suppressed: bool,
) -> String {
    salient_middle(body, limit, suppressed, traceback, widen_failures)
}

/// `engine._shape`.
fn shape(line: &str) -> String {
    let stripped = py_trim(line);
    let replaced = shape_re().replace_all(stripped, "#");
    replaced.chars().take(160).collect()
}

/// `engine._cut_line`: the bounded fragment, marked only when it was cut and
/// does not already end with the mark. Rarity is decided on the fragment, so
/// appending the mark cannot change a shape key.
fn cut_line(fragment: &str, was_cut: bool) -> String {
    if !was_cut || fragment.ends_with(SALIENT_CUT_MARK) {
        fragment.to_string()
    } else {
        format!("{fragment}{SALIENT_CUT_MARK}")
    }
}

fn frame_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"File "[^"\n]{1,256}", line \d{1,7}|^\s*at .*\(.*:\d+\)$"#).unwrap()
    })
}

fn salient_middle(
    body: &str,
    limit: usize,
    suppressed: bool,
    traceback: bool,
    widen_failures: bool,
) -> String {
    if limit == 0 || body.is_empty() || suppressed {
        return String::new();
    }
    // Scan the contiguous region for the literals required by failure_re
    // before dispatching a regex per line. False positives are harmless.
    static ANCHOR: OnceLock<Regex> = OnceLock::new();
    let anchor = ANCHOR.get_or_init(|| {
        Regex::new(
            "FAILED|ERROR|FATAL|CRITICAL|PANIC|AssertionError|Traceback|error: |BUILD FAILURE|--- FAIL:",
        )
        .unwrap()
    });
    if !traceback && !anchor.is_match(body) {
        return String::new();
    }
    let pattern = if traceback {
        frame_re()
    } else {
        failure_re(widen_failures)
    };
    let mut matched: Vec<(String, bool)> = Vec::new();
    // Stream the omitted region. A newline-dense input can have millions
    // of lines even when there are no failures to quote.
    for line in py_splitlines(body) {
        if py_trim(line).is_empty() || !pattern.is_match(line) {
            continue;
        }
        let mut rest = line.chars();
        let fragment: String = rest.by_ref().take(SALIENT_LINE_BYTES).collect();
        matched.push((fragment, rest.next().is_some()));
    }
    if matched.is_empty() {
        return String::new();
    }
    let mut counts: std::collections::HashMap<String, usize> = std::collections::HashMap::new();
    for (fragment, _) in &matched {
        *counts.entry(shape(fragment)).or_insert(0) += 1;
    }
    let rare: Vec<&(String, bool)> = matched
        .iter()
        .filter(|(fragment, _)| counts[&shape(fragment)] == 1)
        .collect();
    if rare.is_empty() {
        return String::new();
    }
    let mut kept: Vec<String> = Vec::new();
    let mut total = 0usize;
    for (fragment, was_cut) in rare {
        let shown = cut_line(fragment, *was_cut);
        let cost = shown.len() + 1;
        if total + cost > limit {
            break;
        }
        kept.push(shown);
        total += cost;
    }
    kept.join("\n")
}

/// `engine._elide_middle_python` with `pattern=None`, on LF-only text.
pub fn elide_middle(
    text: &str,
    head_bytes: usize,
    tail_bytes: usize,
    reason: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    widen_failures: bool,
) -> (String, usize, bool) {
    elide(
        text,
        head_bytes,
        tail_bytes,
        reason,
        ref_id,
        ref_field,
        ttl_hours,
        false,
        widen_failures,
    )
}

/// Generic elision with traceback frame quoting, matching `_elide_middle`
/// called with `_TRACEBACK_LINE_RE`.
pub fn elide_middle_traceback(
    text: &str,
    head_bytes: usize,
    tail_bytes: usize,
    reason: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    widen_failures: bool,
) -> (String, usize, bool) {
    elide(
        text,
        head_bytes,
        tail_bytes,
        reason,
        ref_id,
        ref_field,
        ttl_hours,
        true,
        widen_failures,
    )
}

/// A traceback may quote unique frames, never arbitrary error prose from
/// the middle of a chained exception.
pub fn compress_traceback(
    text: &str,
    max_bytes: usize,
    head_bytes: usize,
    tail_bytes: usize,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
) -> Option<Plan> {
    let budget = max_bytes.saturating_sub(MARKER_BUDGET);
    if budget < 64
        || text.len() <= max_bytes
        || text.len() > MAX_INPUT_BYTES
        || !text.contains("Traceback (most recent call last):")
        || !traceback_re().is_match(text)
        || text.trim_start().starts_with(['{', '['])
    {
        return None;
    }
    let reserve_head = (budget / 4).min(512);
    let tail = tail_bytes.max(8192).min(budget - reserve_head);
    let head = head_bytes.min(2048).min(budget - tail);
    let (out, omitted, deduped) = elide(
        text,
        head,
        tail,
        "traceback: error end kept",
        ref_id,
        ref_field,
        ttl_hours,
        true,
        true,
    );
    if omitted == 0 || out.len() >= text.len() {
        return None;
    }
    Some(Plan { text: out, rule: "traceback", omitted, deduped })
}

fn elide(
    text: &str,
    head_bytes: usize,
    tail_bytes: usize,
    reason: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    traceback: bool,
    widen_failures: bool,
) -> (String, usize, bool) {
    let raw = text.as_bytes();
    if head_bytes + tail_bytes == 0 || raw.len() <= head_bytes + tail_bytes {
        return (text.to_string(), 0, false);
    }
    let head_end = end_at_or_before(raw, head_bytes);
    let tail_start = if tail_bytes > 0 {
        start_at_or_after(raw, raw.len() - tail_bytes)
    } else {
        raw.len()
    };
    let mut head_raw = &raw[..head_end];
    let mut tail_raw = &raw[tail_start..];
    if let Some(cut) = head_raw.iter().rposition(|&b| b == b'\n') {
        if cut >= head_raw.len() / 2 {
            head_raw = &raw[..cut + 1];
        }
    }
    if !tail_raw.is_empty() {
        if let Some(first) = tail_raw.iter().position(|&b| b == b'\n') {
            if first > 0 && first <= tail_raw.len() / 2 {
                tail_raw = &tail_raw[first + 1..];
            }
        }
    }
    let middle_end = raw.len() - tail_raw.len();
    let middle = &raw[head_raw.len()..middle_end];
    // Both sides are character-aligned by construction.
    let middle_text = std::str::from_utf8(middle).expect("kept slices are UTF-8");

    let mut suppressed = false;
    if !traceback && !tail_raw.is_empty() {
        let tail_text = std::str::from_utf8(tail_raw).expect("kept slices are UTF-8");
        let clean = ansi_re().replace_all(tail_text, "");
        let mut tail_lines = py_splitlines(&clean)
            .into_iter()
            .map(py_trim)
            .filter(|s| !s.is_empty())
            .rev();
        let last = tail_lines.next().unwrap_or_default();
        suppressed = tail_lines.next().is_some()
            && failure_re(widen_failures).is_match(last)
            && !last.starts_with("Traceback (most recent call last)");
    }

    let mut head_owned: Vec<u8> = head_raw.to_vec();
    let salient = salient_middle(
        middle_text,
        std::cmp::min(SALIENT_MAX_BYTES, head_owned.len() / 2),
        suppressed,
        traceback,
        widen_failures,
    );
    let salient_part = if salient.is_empty() {
        String::new()
    } else {
        let paid = salient.len() + SALIENT_LABEL.len() + 1;
        let keep_to = end_at_or_before(&head_owned, head_owned.len().saturating_sub(paid));
        let mut shrunk = head_owned[..keep_to].to_vec();
        if let Some(cut) = shrunk.iter().rposition(|&b| b == b'\n') {
            if cut > 0 {
                shrunk.truncate(cut + 1);
            }
        }
        if shrunk.is_empty() {
            String::new()
        } else {
            head_owned = shrunk;
            format!("{SALIENT_LABEL}\n{salient}\n")
        }
    };

    let omitted = raw.len() - head_owned.len() - tail_raw.len();
    if omitted == 0 {
        return (text.to_string(), 0, false);
    }
    let start = head_owned.len();
    let end = raw.len() - tail_raw.len();

    let head = std::str::from_utf8(&head_owned).expect("kept head is UTF-8");
    let tail = std::str::from_utf8(tail_raw).expect("kept tail is UTF-8");
    let clean_head_text = ansi_re().replace_all(head, "").into_owned();
    let clean_head = collapse_repeats(&clean_head_text, ref_id, ref_field, 0, true, 2);
    let clean_tail_text = ansi_re().replace_all(tail, "").into_owned();
    let tail_ok = !clean_tail_text.is_empty()
        && !clean_tail_text
            .chars()
            .next()
            .is_some_and(is_py_line_break);
    let base_lines = line_base(raw, end);
    let clean_tail = collapse_repeats(&clean_tail_text, ref_id, ref_field, base_lines, tail_ok, 2);
    let deduped = clean_head != head || clean_tail != tail;

    let nl = if head_owned.ends_with(b"\r\n") { "\r\n" } else { "\n" };
    let line = marker_line(
        omitted,
        reason,
        ref_id,
        ref_field,
        ttl_hours,
        raw.len(),
        start,
        end,
    );
    let sep_before = if !clean_head.is_empty() && !clean_head.ends_with('\n') {
        nl
    } else {
        ""
    };
    let sep_after = if !clean_tail.is_empty()
        && !clean_tail.chars().next().is_some_and(is_py_line_break)
    {
        nl
    } else {
        ""
    };
    (
        format!("{clean_head}{sep_before}{line}{sep_after}{salient_part}{clean_tail}"),
        omitted,
        deduped,
    )
}

/// Reproduce `engine._compress_impl`'s plain-text path, or decline.
///
/// `patch` and `parser_claims` are computed by the caller, because patch
/// detection and the parser registry already live in their own modules.
pub fn compress_plain(
    text: &str,
    max_bytes: usize,
    head_bytes: usize,
    tail_bytes: usize,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    patch: bool,
    parser_claims: bool,
    widen_failures: bool,
) -> Option<Plan> {
    let max_bytes = max_bytes.max(1);
    let original = text.len();
    let unchanged = |rule: &'static str| Plan {
        text: text.to_string(),
        rule,
        omitted: 0,
        deduped: false,
    };
    // Anything whose line semantics, whitespace classes or document handling
    // the Python engine models differently is its decision, not ours. This is
    // checked before the size tests: a small payload is still a payload the
    // Python engine may rewrite with a formatting pass, so its bytes cannot be
    // answered from here whatever the budget says.
    if original <= max_bytes {
        return Some(unchanged("none"));
    }
    if original > MAX_INPUT_BYTES {
        return Some(unchanged("too-large-kept"));
    }
    if text.trim().is_empty() {
        return None;
    }
    if patch {
        return Some(unchanged("diff-kept"));
    }
    let trimmed = text.trim_start();
    // A progress prefix such as [003/400] cannot start a JSON array.
    // Keep every other bracketed input on the document-aware path.
    if trimmed.starts_with('{') {
        return None;
    }
    if trimmed.starts_with('[') {
        static PROGRESS: OnceLock<Regex> = OnceLock::new();
        let progress = PROGRESS.get_or_init(|| Regex::new(r"^\[[0-9]{1,12}/[0-9]{1,12}\] ").unwrap());
        if !progress.is_match(trimmed) {
            return None;
        }
    }
    if traceback_re().is_match(text) || parser_claims {
        return None;
    }
    let (head, tail) = limits(max_bytes, head_bytes, tail_bytes);
    if head + tail == 0 {
        return Some(unchanged("budget-too-small"));
    }
    let (out, omitted, deduped) = elide_middle(
        text,
        head,
        tail,
        "large output",
        ref_id,
        ref_field,
        ttl_hours,
        widen_failures,
    );
    if out == text {
        return Some(unchanged("none"));
    }
    let rule = match (omitted > 0, deduped) {
        (true, true) => "head-tail+dedupe",
        (true, false) => "head-tail",
        (false, true) => "dedupe",
        (false, false) => "ansi",
    };
    Some(Plan {
        text: out,
        rule,
        omitted,
        deduped,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn oversized_windows_scale_without_wrapping() {
        assert_eq!(limits(2048, usize::MAX, usize::MAX), (512, 512));
        assert_eq!(limits(2048, usize::MAX, 0), (1024, 0));
    }

    #[test]
    fn salient_filter_keeps_each_failure_family() {
        for line in [
            "FAILED a",
            " ERROR b",
            "FATAL c",
            "CRITICAL d",
            "PANIC e",
            "E   AssertionError",
            "Traceback (most recent call last)",
            "module::case FAILED",
            "[ERROR] /work/pom.xml:12: element broken",
            "BUILD FAILURE",
            "--- FAIL: TestParseDurationWindow (0.00s)",
            "2026-12-18T09:41:07Z ERROR deploy incident=inc-1 timeout",
            "2026-12-18T09:41:08Z CRITICAL deploy listener port=907",
            "Dec 18 09:41:07 host kernel: ERROR nope",
        ] {
            assert_eq!(salient_middle(line, 512, false, false, true), line);
        }
    }

    #[test]
    fn timestamped_failures_survive_the_legacy_filter_too() {
        for line in [
            "2026-12-18T09:41:07Z ERROR deploy incident=inc-1 timeout",
            "--- FAIL: TestX (0.00s)",
        ] {
            assert_eq!(salient_middle(line, 512, false, false, false), line);
        }
    }

    #[test]
    fn legacy_failure_filter_ignores_widened_lines() {
        for line in [
            "[ERROR] /work/pom.xml:12: element broken",
            "[FATAL] worker stopped",
            "BUILD FAILURE",
        ] {
            assert_eq!(salient_middle(line, 512, false, false, true), line);
            assert!(salient_middle(line, 512, false, false, false).is_empty());
        }
        assert_eq!(salient_middle("ERROR: old form", 512, false, false, false), "ERROR: old form");
    }

    #[test]
    fn traceback_only_quotes_frames_and_keeps_terminal_error() {
        let frames = "  File \"repeated.py\", line 1, in loop\n".repeat(500);
        let raw = format!(
            "earlier\nTraceback (most recent call last):\n{frames}ERROR hidden\n  File \"rare.py\", line 42, in entry\n{frames}ValueError: final\n"
        );
        let plan = compress_traceback(&raw, 12000, 3000, 2000, None, None, 0).unwrap();
        assert!(plan.text.contains("rare.py"));
        assert!(!plan.text.contains("ERROR hidden"));
        assert!(plan.text.ends_with("ValueError: final\n"));
        let crlf = compress_traceback(
            &raw.replace('\n', "\r\n"), 12000, 3000, 2000, None, None, 0,
        )
        .expect("CRLF traceback is compressed from the same plan");
        assert!(crlf.text.contains("rare.py"));
        assert!(crlf.text.ends_with("ValueError: final\r\n"));
    }

    #[test]
    fn compiler_error_locations_are_required_and_repeated_shapes_are_skipped() {
        let error = "src/main.c:123:4: error: undeclared";
        assert_eq!(salient_middle(error, 512, false, false, true), error);
        let repeated = format!("{error}\nsrc/main.c:125:6: error: undeclared");
        assert!(salient_middle(&repeated, 512, false, false, true).is_empty());
        for line in ["note: error: sample", "foo.c:3: warning: warning", "http://host:22: error: x"] {
            assert!(salient_middle(line, 512, false, false, true).is_empty());
        }
    }

    #[test]
    fn a_quote_over_the_bound_ends_with_the_cut_mark() {
        let body = format!("ERROR {}", "x".repeat(450));
        let out = salient_middle(&body, 1_024, false, false, true);
        assert!(out.ends_with(SALIENT_CUT_MARK), "{out}");
        assert_eq!(
            out.chars().count(),
            SALIENT_LINE_BYTES + SALIENT_CUT_MARK.chars().count()
        );
    }

    #[test]
    fn a_quote_under_the_bound_is_unchanged() {
        let body = format!("ERROR {}", "x".repeat(100));
        assert_eq!(salient_middle(&body, 1_024, false, false, true), body);
    }

    #[test]
    fn a_fragment_that_already_ends_with_the_mark_is_not_marked_twice() {
        let prefix = "ERROR ";
        let pad = SALIENT_LINE_BYTES - prefix.len() - SALIENT_CUT_MARK.len();
        let fragment = format!("{prefix}{}{SALIENT_CUT_MARK}", "x".repeat(pad));
        let body = format!("{fragment}{}", "y".repeat(100));
        let out = salient_middle(&body, 1_024, false, false, true);
        assert_eq!(out, fragment);
        assert_eq!(out.matches(SALIENT_CUT_MARK).count(), 1);
    }

    #[test]
    fn the_mark_is_charged_to_the_salient_budget() {
        let body = format!("ERROR {}", "x".repeat(450));
        let cost = SALIENT_LINE_BYTES + SALIENT_CUT_MARK.len() + 1;
        assert!(salient_middle(&body, cost, false, false, true).ends_with(SALIENT_CUT_MARK));
        assert!(salient_middle(&body, cost - 1, false, false, true).is_empty());
    }

    #[test]
    fn the_shape_key_is_the_bounded_fragment_not_the_marked_quote() {
        let line = format!("ERROR {}", "x".repeat(450));
        let fragment: String = line.chars().take(SALIENT_LINE_BYTES).collect();
        let shown = cut_line(&fragment, true);
        assert_eq!(shape(&shown), shape(&fragment));
    }

    #[test]
    fn lines_that_differ_only_past_the_bound_stay_unquoted() {
        let one = format!("{}ERROR one", " ".repeat(SALIENT_LINE_BYTES));
        let two = format!("{}ERROR two", " ".repeat(SALIENT_LINE_BYTES));
        assert!(salient_middle(&format!("{one}\n{two}"), 2_048, false, false, true).is_empty());
    }

    fn log(lines: usize) -> String {
        (0..lines)
            .map(|i| format!("2026-01-01T00:00:00Z worker {} line {}\n", i % 7, i))
            .collect()
    }

    #[test]
    fn a_large_plain_log_is_elided_with_a_marker() {
        let text = log(700);
        let plan = compress_plain(
            &text,
            24_576,
            12_288,
            6_144,
            Some("su_x"),
            None,
            0,
            false,
            false,
            true,
        )
        .expect("plain text");
        assert_eq!(plan.rule, "head-tail");
        assert!(plan.omitted > 0);
        assert!(plan.text.contains("[sutra: partial · "));
        assert!(plan.text.contains("id=su_x"));
    }

    #[test]
    fn a_json_document_is_declined() {
        assert!(compress_plain(r#"{"sample": "structured payload"}"#, 10, 6, 3, None, None, 0, false, false, true).is_none());
    }

    #[test]
    fn a_traceback_is_declined() {
        let text = format!("Traceback (most recent call last):\n{}", "x\n".repeat(13_000));
        assert!(
            compress_plain(&text, 24_576, 12_288, 6_144, None, None, 0, false, false, true).is_none()
        );
    }

    #[test]
    fn repeated_lines_are_collapsed_with_a_range_hint() {
        let mut text = String::new();
        for _ in 0..40 {
            text.push_str("same line\n");
        }
        for i in 0..3_000 {
            text.push_str(&format!("filler {i}\n"));
        }
        let plan = compress_plain(
            &text,
            24_576,
            12_288,
            6_144,
            Some("su_y"),
            None,
            0,
            false,
            false,
            true,
        )
        .expect("plain text");
        assert!(plan.text.contains("identical line(s) omitted"));
        assert!(plan.deduped);
    }
}
