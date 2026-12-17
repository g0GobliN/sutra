//! Byte-exact port of the generic middle-elision plan in `engine._elide_middle`.
//!
//! The Python function also quotes salient failure lines out of the middle and
//! collapses repeated lines in the kept head and tail. Both change what a
//! reader sees, so this port refuses any payload where either could fire:
//! `elide_middle` returns `None` and the engine keeps the Python path. What it
//! does handle is the common case — plain log text, newline breaks only, no
//! repeated neighbour lines, no failure line in the middle — and it must
//! reproduce that case byte for byte, marker included.

use pyo3::prelude::*;
use regex::Regex;
use std::sync::OnceLock;

const MARKER_PREFIX: &str = "[sutra: partial · ";

fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\[[0-9;?]*[ -/]*[@-~]").unwrap())
}

fn failure_re(widen_failures: bool) -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    static LEGACY: OnceLock<Regex> = OnceLock::new();
    if widen_failures {
        RE.get_or_init(|| {
            Regex::new(
                r"(?m)^\s*(?:(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b|\[(?:ERROR|FATAL|CRITICAL|PANIC)\](?:\s|:|$)|BUILD FAILURE\b|(?:E\s{1,4})?AssertionError\b|Traceback \(most recent call last\)|\S+::\S+\s+FAILED\b)",
            )
            .unwrap()
        })
    } else {
        LEGACY.get_or_init(|| {
            Regex::new(
                r"(?m)^\s*(?:(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b|(?:E\s{1,4})?AssertionError\b|Traceback \(most recent call last\)|\S+::\S+\s+FAILED\b)",
            )
            .unwrap()
        })
    }
}

/// True when the text uses only LF line breaks and characters the Python
/// `splitlines()` and the byte slicing agree on.
fn simple_breaks(text: &str) -> bool {
    !text.chars().any(|c| {
        matches!(
            c,
            '\r' | '\u{0b}'
                | '\u{0c}'
                | '\u{1c}'
                | '\u{1d}'
                | '\u{1e}'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        )
    })
}

fn end_at_or_before(raw: &[u8], at: usize) -> usize {
    let mut i = at.min(raw.len());
    // `at == len` would index past the slice; the loop only needs to walk back
    // when there is a byte to inspect in the first place.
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

fn thousands(n: usize) -> String {
    let digits = n.to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3);
    for (index, ch) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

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
        "{MARKER_PREFIX}{} bytes elided ({reason})",
        thousands(omitted)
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
    let (scope, call_scope) = match ref_field {
        Some(field) if !field.is_empty() => (
            format!(" · field=\"{field}\""),
            format!(", field=\"{field}\""),
        ),
        _ => (String::new(), String::new()),
    };
    format!(
        "{head}{scope} · id={id} · {kept} · retrieve: sutra_restore(id=\"{id}\"{call_scope}, mode=\"bytes\", start={start}, end={end})]"
    )
}

/// The same run the Python `collapse_repeats` would collapse: three or more
/// identical lines in a row. Two in a row are kept verbatim, so they do not
/// change the kept text and do not need a refusal.
fn has_collapsible_run(lines_text: &str) -> bool {
    let mut previous: Option<&str> = None;
    let mut run = 0usize;
    for line in lines_text.split_inclusive('\n') {
        let body = line.strip_suffix('\n').unwrap_or(line);
        if previous == Some(body) {
            run += 1;
        } else {
            run = 1;
        }
        // Advance every iteration so a run end resets the comparison cleanly.
        previous = Some(body);
        if run >= 3 {
            return true;
        }
    }
    false
}

#[pyfunction]
#[pyo3(signature = (text, head_bytes, tail_bytes, reason, ref_id=None, ref_field=None, ttl_hours=0, widen_failures=true))]
pub fn elide_middle(
    text: &str,
    head_bytes: usize,
    tail_bytes: usize,
    reason: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    widen_failures: bool,
) -> PyResult<Option<(String, usize, bool)>> {
    if !simple_breaks(text) {
        return Ok(None);
    }
    let raw = text.as_bytes();
    if head_bytes + tail_bytes == 0 || raw.len() <= head_bytes + tail_bytes {
        return Ok(None);
    }
    let head_end = end_at_or_before(raw, head_bytes.min(raw.len()));
    let tail_start = if tail_bytes > 0 {
        start_at_or_after(raw, raw.len().saturating_sub(tail_bytes))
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
    let middle = std::str::from_utf8(&raw[head_raw.len()..middle_end])
        .map_err(|_| pyo3::exceptions::PyValueError::new_err("elided middle is not UTF-8"))?;
    // The conservative binding cannot quote a diagnostic from the middle.
    if middle.contains("error: ") || failure_re(widen_failures).is_match(middle) {
        return Ok(None);
    }
    let head = std::str::from_utf8(head_raw)
        .map_err(|_| pyo3::exceptions::PyValueError::new_err("kept head is not UTF-8"))?;
    let tail = std::str::from_utf8(tail_raw)
        .map_err(|_| pyo3::exceptions::PyValueError::new_err("kept tail is not UTF-8"))?;
    let clean_head = ansi_re().replace_all(head, "");
    let clean_tail = ansi_re().replace_all(tail, "");
    if has_collapsible_run(&clean_head) || has_collapsible_run(&clean_tail) {
        return Ok(None);
    }
    // A run that straddles the cut never forms: Python collapses the kept head
    // and the kept tail as two separate strings, so only a run inside one side
    // can change the text.
    let omitted = raw.len() - head_raw.len() - tail_raw.len();
    if omitted == 0 {
        return Ok(None);
    }
    let start = head_raw.len();
    let end = raw.len() - tail_raw.len();
    let marker = marker_line(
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
        "\n"
    } else {
        ""
    };
    let sep_after = if !clean_tail.is_empty() && !clean_tail.starts_with('\n') {
        "\n"
    } else {
        ""
    };
    let deduped = clean_head != head || clean_tail != tail;
    Ok(Some((
        format!("{clean_head}{sep_before}{marker}{sep_after}{clean_tail}"),
        omitted,
        deduped,
    )))
}

#[cfg(test)]
mod tests {
    use super::{failure_re, has_collapsible_run};

    #[test]
    fn failure_pattern_widens_only_when_enabled() {
        assert!(failure_re(true).is_match("[ERROR] job failed"));
        assert!(failure_re(true).is_match("BUILD FAILURE"));
        assert!(!failure_re(false).is_match("[ERROR] job failed"));
        assert!(!failure_re(false).is_match("BUILD FAILURE"));
        assert!(failure_re(false).is_match("ERROR: job failed"));
    }

    #[test]
    fn two_identical_lines_do_not_change_the_kept_text() {
        assert!(!has_collapsible_run("a\na\nb\n"));
    }

    #[test]
    fn three_identical_lines_are_a_collapsible_run() {
        assert!(has_collapsible_run("a\na\na\n"));
    }

    #[test]
    fn a_second_run_after_a_different_line_counts_from_one() {
        assert!(has_collapsible_run("a\na\nb\nc\nc\nc\n"));
        assert!(!has_collapsible_run("a\na\nb\nc\nc\n"));
    }
}
