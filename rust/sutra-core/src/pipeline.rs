//! Deterministic processing for balanced requests. The caller owns persistence.
//! Only publish a candidate after the exact original is available for recovery.

use std::sync::OnceLock;

use crate::plain::{Plan, compress_plain};
use crate::json_fields::compress_json_document;
use crate::patch::looks_like_patch;
use crate::scan;
use regex::Regex;
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Copy)]
pub struct Limits {
    pub max_bytes: usize,
    pub head_bytes: usize,
    pub tail_bytes: usize,
    pub ttl_hours: u32,
}

#[derive(Debug)]
pub struct Candidate {
    pub plan: Plan,
    pub id: String,
}

const FENCES: [&str; 2] = ["~~~", "```"];
const MARKER_PREFIX: &str = "[sutra:";

/// Match the default formatting strategies. Newline and Unicode normalization
/// apply globally, before fence detection. The remaining passes only change
/// outside whitespace, so they can share one scan without changing boundaries.
pub fn format_passes(text: &str) -> String {
    let normalized = normalize(text, true, true);
    format_lines(&normalized, LinePass::All)
}

/// Search evaluates each transformation independently before choosing a plan.
/// Unknown strategies belong to the caller (including user-defined strategies).
pub fn format_strategy(name: &str, text: &str) -> Option<String> {
    Some(match name {
        "crlf" => normalize(text, true, false),
        "unicode-space" => normalize(text, false, true),
        "trailing-space" => format_lines(text, LinePass::Trailing),
        "blank-runs" => format_lines(text, LinePass::Blanks),
        "indent-trim" => format_lines(text, LinePass::Indent),
        _ => return None,
    })
}

fn normalize(text: &str, newlines: bool, spaces: bool) -> String {
    // Clean ASCII tool results are common. Avoid decoding and rebuilding
    // every character just to find there is nothing to normalize.
    if (!newlines || !text.contains('\r')) && (!spaces || text.is_ascii()) {
        return text.to_owned();
    }
    let mut normalized = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        normalized.push(match ch {
            '\r' if newlines => {
                chars.next_if_eq(&'\n');
                '\n'
            }
            '\u{00a0}' | '\u{2007}' | '\u{202f}' | '\u{2009}' if spaces => ' ',
            '\u{200b}' if spaces => continue,
            other => other,
        });
    }

    normalized
}

#[derive(Clone, Copy)]
enum LinePass {
    All,
    Trailing,
    Blanks,
    Indent,
}

fn format_lines(text: &str, pass: LinePass) -> String {
    let mut out = String::with_capacity(text.len());
    let mut fence: Option<&str> = None;
    let mut blanks = 0;
    for (index, mut line) in text.split('\n').enumerate() {
        let start = line.trim_start_matches(crate::chars::is_space);
        let protected = if let Some(open) = fence {
            if start.starts_with(open) {
                fence = None;
            }
            true
        } else {
            fence = FENCES.into_iter().find(|prefix| start.starts_with(prefix));
            fence.is_some() || start.starts_with(MARKER_PREFIX)
        };

        if matches!(pass, LinePass::All | LinePass::Blanks) && !protected && start.is_empty() {
            blanks += 1;
            if blanks > 2 {
                continue;
            }
        } else {
            blanks = 0;
        }
        if !protected && matches!(pass, LinePass::All | LinePass::Trailing) {
            line = line.trim_end_matches([' ', '\t']);
        }
        if !protected && matches!(pass, LinePass::All | LinePass::Indent) {
            let indent = line.len() - line.trim_start_matches(' ').len();
            // Only ASCII spaces are removed, so this is a UTF-8 boundary.
            line = &line[indent.saturating_sub(8)..];
        }
        // The first line is always emitted, even when empty.
        if index != 0 {
            out.push('\n');
        }
        out.push_str(line);
    }
    out
}

#[test]
fn single_strategies_preserve_unrelated_whitespace() {
    let input = "          x  \r\n\n\n\n\u{a0}";
    assert_eq!(format_strategy("custom", input), None);
    let mut result = input.to_string();
    for name in ["crlf", "unicode-space", "trailing-space", "blank-runs", "indent-trim"] {
        result = format_strategy(name, &result).unwrap();
    }
    assert_eq!(result, format_passes(input));
    assert_eq!(result, "        x\n\n");
    assert_eq!(format_passes("\u{1c}~~~\n x   "), "\u{1c}~~~\n x   ");
}

#[test]
fn formatting_respects_fences_markers_and_empty_edges() {
    let input = "\r\n\r\r            雪  \n  ~~~  \n```\n\t \n~~~\n[sutra: id]   \n\n\n\n";
    let expected = "\n\n        雪\n  ~~~  \n```\n\t \n~~~\n[sutra: id]   \n\n";
    assert_eq!(format_passes(input), expected);
    assert_eq!(format_passes(&"\n".repeat(100_000)), "\n");
}

/// The native path models exactly one configuration: `balanced` mode
/// (one deterministic elision + formatting + wording pass), no token budget,
/// and every other result-affecting setting at its documented default. It
/// declines anything missing or non-default so the Python seam answers instead.
///
/// `mode` is the resolved `SUTRA_MODE`. `max_tokens` is `None` when no token
/// budget is set. All other parameters are the resolved values from
/// `sutra config --json`; an absent value means the caller did not supply it
/// and is treated as a decline rather than assuming a default.
///
/// `policy_mode` is the agent prompt-guide level, handled in Python and not by
/// the compression pipeline, so it does not gate the native fast path. A
/// resolved active-mode policy value (`off`, `balanced` or `aggressive`) is
/// accepted while an absent or unknown value still declines.
///
/// Direct callers that still use the legacy 8-argument `process_result`
/// signature (all settings `None`) are treated as the historical default
/// (`balanced` + search off), which keeps existing unit tests green. The host
/// plugin always supplies every setting, so in production the strict path
/// applies.
pub fn configuration_is_reproducible(
    mode: Option<&str>,
    policy_mode: Option<&str>,
    search_mode: Option<&str>,
    search_passes: Option<u32>,
    search_budget_ms: Option<u32>,
    search_overhead: Option<&str>,
    json_items: Option<u32>,
    reuse: Option<bool>,
    max_tokens: Option<u32>,
) -> bool {
    // Legacy direct call with no settings at all: the historical 8-argument
    // `process_result` signature. Treat as `balanced` + search off for
    // backwards compatibility; the host plugin always supplies every setting.
    let all_none = mode.is_none()
        && policy_mode.is_none()
        && search_mode.is_none()
        && search_passes.is_none()
        && search_budget_ms.is_none()
        && search_overhead.is_none()
        && json_items.is_none()
        && reuse.is_none()
        && max_tokens.is_none();
    if all_none {
        return true;
    }
    // Any setting supplied: every setting must be present and at its default.
    let Some(mode) = mode else { return false };
    if mode != "balanced" {
        return false;
    }
    // A token budget converts to bytes and changes what fits; native does not
    // model it.
    if max_tokens.is_some() {
        return false;
    }
    // Agent policy guidance is prompt text assembled in Python and never
    // changes the bytes produced by compression, so the active-mode values
    // answer natively exactly like `off`.
    if !matches!(policy_mode, Some("off" | "balanced" | "aggressive")) {
        return false;
    }
    matches!(
        (
            search_mode, search_passes, search_budget_ms,
            search_overhead, json_items, reuse,
        ),
        (
            Some("off"), Some(4), Some(50),
            Some("nominal"), Some(0), Some(true),
        )
    )
}

#[test]
fn reproducible_guard_ignores_result_neutral_policy_mode() {
    let reproducible = |mode, policy, search, passes, budget, overhead, items, reuse, tokens| {
        configuration_is_reproducible(
            mode, policy, search, passes, budget, overhead, items, reuse, tokens,
        )
    };
    for policy in [Some("off"), Some("balanced"), Some("aggressive")] {
        assert!(reproducible(
            Some("balanced"), policy, Some("off"), Some(4), Some(50),
            Some("nominal"), Some(0), Some(true), None,
        ));
    }
    // Default resolved balanced configuration with policy guidance on.
    assert!(reproducible(
        Some("balanced"), Some("balanced"), Some("off"), Some(4), Some(50),
        Some("nominal"), Some(0), Some(true), None,
    ));
    // Legacy direct call with no settings remains accepted.
    assert!(reproducible(None, None, None, None, None, None, None, None, None));
    // Missing or unknown policy values still decline.
    assert!(!reproducible(
        Some("balanced"), None, Some("off"), Some(4), Some(50),
        Some("nominal"), Some(0), Some(true), None,
    ));
    assert!(!reproducible(
        Some("balanced"), Some("turbo"), Some("off"), Some(4), Some(50),
        Some("nominal"), Some(0), Some(true), None,
    ));
    // Result-affecting deviations still decline.
    assert!(!reproducible(
        Some("aggressive"), Some("aggressive"), Some("off"), Some(4), Some(50),
        Some("nominal"), Some(0), Some(true), None,
    ));
    assert!(!reproducible(
        Some("balanced"), Some("balanced"), Some("balanced"), Some(4), Some(50),
        Some("nominal"), Some(0), Some(true), None,
    ));
    assert!(!reproducible(
        Some("balanced"), Some("balanced"), Some("off"), Some(4), Some(50),
        Some("nominal"), Some(0), Some(false), None,
    ));
    assert!(!reproducible(
        Some("balanced"), Some("balanced"), Some("off"), Some(4), Some(50),
        Some("nominal"), Some(0), Some(true), Some(1000),
    ));
}

/// Content-addressed id for a payload, matching `core._recovery_id`.
pub fn recovery_id(text: &str) -> String {
    let digest = Sha256::digest(text.as_bytes());
    let mut id = String::with_capacity(35);
    id.push_str("su_");
    for byte in &digest[..16] {
        id.push_str(&format!("{:02x}", byte));
    }
    id
}

/// Validate each post-elision edit against the same visible input. An
/// uncertain or rejected edit leaves the last verified version intact.
pub(crate) fn refine(planned: &str) -> String {
    let formatted = format_passes(planned);
    let mut best = if formatted.len() < planned.len()
        && crate::preserve::preserved(planned, &formatted) == Some(true)
    {
        formatted
    } else {
        planned.to_string()
    };
    if let Ok(spoken) = crate::wording::compress_text(best.clone()) {
        if spoken.len() < best.len()
            && crate::preserve::preserved(planned, &spoken) == Some(true)
        {
            best = spoken;
        }
    }
    best
}

fn search_layer(
    planned: &str,
    original: &str,
    id: &str,
    omitted: usize,
    deduped: bool,
) -> Option<Plan> {
    if looks_like_patch(original) {
        return None;
    }
    let best = refine(planned);
    if best == planned || !best.contains(&format!("id={id}")) {
        return None;
    }
    // The marker the plan already rendered still stands: the search only
    // shrinks what sits around it, so the elision counts travel with it.
    Some(Plan {
        text: best,
        rule: "search",
        omitted,
        deduped,
    })
}

/// Only handle plain compiler summaries whose diagnostics fit in full.
/// Structured documents, secondary elision and further search use the seam.
fn compiler_plan(
    text: &str,
    name: &str,
    id: &str,
    max_bytes: usize,
    ttl_hours: u32,
) -> Option<Plan> {
    use crate::plain::{thousands, MAX_INPUT_BYTES};

    let rule = match name {
        "tsc" => "parser:tsc",
        "go-compiler" => "parser:go-compiler",
        _ => return None,
    };
    if text.len() <= max_bytes
        || text.len() > MAX_INPUT_BYTES
        || text.trim_start().starts_with(['{', '[', '"'])
        || text.contains("Traceback (most recent call last):")
        || text.contains('\x1b')
        || text.contains(MARKER_PREFIX)
    {
        return None;
    }
    let mut summary = scan::compiler_lines(name, text)?;
    if summary.is_empty() || summary.len() > max_bytes || summary.len() == text.len() {
        return None;
    }
    let removed = thousands(text.len() - summary.len());
    let total = thousands(text.len());
    let ttl = if ttl_hours == 0 {
        String::new()
    } else {
        format!(" {ttl_hours}h")
    };
    summary.truncate(summary.trim_end_matches(['\r', '\n']).len());
    summary.push_str(&format!(
        "\n[sutra: partial · {removed} bytes summarised (parser) · id={id} · original {total} B retained{ttl} · retrieve: sutra_restore(id=\"{id}\", mode=\"full\")]\n"
    ));
    if summary.len() >= text.len() || summary.len() > max_bytes {
        return None;
    }
    let omitted = text.len() - summary.len();
    if search_layer(&summary, text, id, omitted, false).is_some() {
        return None;
    }
    Some(Plan {
        text: summary,
        rule,
        omitted,
        deduped: false,
    })
}

/// Conservative check for structured test-report shapes the Python-only
/// report parsers may claim. The native path declines them so the host falls
/// back to the Python seam and every host gets the same answer.
fn claimed_by_report_parsers(text: &str) -> bool {
    let trimmed = text.trim_start_matches(|c: char| c.is_whitespace() || c == '\u{feff}');
    let Some(first) = trimmed.chars().next() else {
        return false;
    };
    if first == '{' {
        let jest = text.contains("\"testResults\"") && text.contains("\"assertionResults\"");
        let pytest = text.contains("\"tests\"")
            && text.contains("\"nodeid\"")
            && (text.contains("\"summary\"")
                || text.contains("\"collectors\"")
                || text.contains("\"exitcode\""));
        return jest || pytest;
    }
    if first == '<' {
        return text.contains("<testcase")
            && (text.contains("<testsuite") || text.contains("<testsuites"));
    }
    false
}

/// Conservative check for tabular shapes the Python-only tabular parser may
/// claim. Checked after tracebacks so a traceback's commas are not mistaken
/// for a table.
fn claimed_by_tabular_parser(text: &str) -> bool {
    let trimmed = text.trim_start_matches(|c: char| c.is_whitespace() || c == '\u{feff}');
    let Some(first) = trimmed.chars().next() else {
        return false;
    };
    if matches!(first, '{' | '[' | '<') {
        return false;
    }
    if text.matches('\n').count() < 8 {
        return false;
    }
    let first_line = trimmed.lines().find(|line| !line.trim().is_empty()).unwrap_or("");
    first_line.contains('\t') || first_line.contains(',') || first_line.contains('|')
}

/// Parser families whose test/log output takes the mode's adaptive cap in
/// Python (`engine._ADAPTIVE_PARSER_NAMES`). The native path passes the
/// configured `max_bytes` straight through, so it declines these shapes instead
/// of emitting a different size than the Python seam.
const ADAPTIVE_PARSERS: [&str; 18] = [
    "tsc", "jest", "vitest", "pytest", "cargo-test", "go-test", "mypy",
    "cargo-check", "go-compiler", "eslint", "npm", "pnpm", "yarn", "docker",
    "node-stack-trace", "junit-xml", "pytest-json", "jest-json",
];

/// Mirror of `engine._TEST_LOG_LINE_RE`, used only to decide whether the
/// native path must leave the payload to Python's mode-aware adaptive cap.
fn test_log_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?m)^(?:\s*\[?(?:TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|CRITICAL|FATAL)\]?(?:\s|:|$)|\s*\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}|\s*\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s|\s*\[?\d+/\d+\]?\s+\w|\s*(?:PASS|FAIL|FAILED|PASSED)\b|.*\b\d+\s+(?:passed|failed|skipped)\b.*|\s*(?:Test Files|Tests|Test Suites):|\s*(?:✓|✕|×|●)\s|\s*[.FEsx]{4,}\s*\[\s*\d+%\]|.*(?:level|severity)=(?:trace|debug|info|warn|warning|error|critical|fatal)\b)",
        )
        .unwrap()
    })
}

fn looks_like_test_or_log(text: &str) -> bool {
    let clean = crate::scan::strip_ansi_text(text);
    test_log_line_re().find_iter(&clean).take(2).count() >= 2
}

/// ASCII-only wrapper matching Python's regex classes exactly. Non-ASCII or
/// the four information separators return `None`.
pub fn looks_like_test_or_log_ascii(text: &str) -> Option<bool> {
    if !text.is_ascii() || text.bytes().any(|b| (0x1c..=0x1f).contains(&b)) {
        return None;
    }
    Some(looks_like_test_or_log(text))
}

/// Python `_looks_like_test_or_log(work)` on text already stripped of ANSI.
pub fn looks_like_test_or_log_exact(work: &str) -> bool {
    test_log_line_re().find_iter(work).take(2).count() >= 2
}

/// True when balanced-mode Python would apply its lower adaptive result cap
/// to this payload (a test/log-shaped plain payload or an adaptive parser).
pub fn adaptive_result_possible(text: &str) -> bool {
    if let Some(found) = scan::try_find(text) {
        if let Some((name, _)) = found.first() {
            if ADAPTIVE_PARSERS.contains(&name.as_str()) {
                return true;
            }
        }
    }
    looks_like_test_or_log(text)
}

/// Result of applying the balanced mode's adaptive test/log cap before the
/// pipeline runs. Mirrors `engine._compress_impl`'s decision order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BalancedLimit {
    /// Run the pipeline with this effective byte budget.
    Use(usize),
    /// Python leaves the payload unchanged (small payload).
    Unchanged,
    /// Shape needs the Python seam (JSON/XML/unknown Unicode or scan failure).
    Decline,
}

const BALANCED_ADAPTIVE_CAP: usize = 4_096;

/// The effective byte budget for a reproducible `balanced` configuration.
///
/// `max_bytes` is the configured cap. Returns `Unchanged` when Python would
/// return the original untouched, `Use(budget)` when the pipeline should run
/// with `budget` (possibly the lower adaptive cap), and `Decline` when this
/// helper cannot prove the shape matches Python (the caller falls back).
pub fn balanced_limit(text: &str, max_bytes: usize) -> BalancedLimit {
    let original = text.len();
    let cap = BALANCED_ADAPTIVE_CAP;
    if original <= max_bytes && original <= cap {
        return BalancedLimit::Unchanged;
    }
    // When the payload already exceeds `max_bytes`, the adaptive cap only
    // applies if it is lower than the configured budget.
    let check_shape = if original <= max_bytes {
        true
    } else {
        cap < max_bytes
    };
    if !check_shape {
        return BalancedLimit::Use(max_bytes);
    }
    let clean = crate::scan::strip_ansi_text(text);
    let work = clean.as_ref();
    let trimmed = crate::wording::py_trim(work);
    if trimmed.is_empty() || crate::patch::looks_like_patch(work) {
        return if original <= max_bytes {
            BalancedLimit::Unchanged
        } else {
            BalancedLimit::Use(max_bytes)
        };
    }
    if work
        .split('\n')
        .any(|line| line.starts_with("Traceback (most recent call last):"))
    {
        return if original <= max_bytes {
            BalancedLimit::Unchanged
        } else {
            BalancedLimit::Use(max_bytes)
        };
    }
    // XML reports and JSON objects are never plain TEXT in Python: their
    // parsers/JSON branch own them. The pipeline itself declines an object it
    // cannot model, so passing the configured budget is safe.
    if trimmed.starts_with('{') {
        return BalancedLimit::Use(max_bytes);
    }
    if trimmed.starts_with('<') {
        return BalancedLimit::Decline;
    }
    if trimmed.starts_with('[') {
        if serde_json::from_str::<serde_json::Value>(trimmed).is_ok() {
            return BalancedLimit::Use(max_bytes);
        }
        // Python's JSON reader accepts NaN/Infinity, which serde_json rejects;
        // if such a document also looks like a log, do not guess whether
        // Python classifies it as JSON or TEXT.
        if (trimmed.contains("NaN") || trimmed.contains("Infinity"))
            && matches!(looks_like_test_or_log_ascii(work), Some(true) | None)
        {
            return BalancedLimit::Decline;
        }
    }
    let parser_name = match scan::try_find(text) {
        Some(found) => found.first().map(|(name, _)| name.clone()),
        None => return BalancedLimit::Decline,
    };
    let parser_adaptive = parser_name
        .as_deref()
        .is_some_and(|name| ADAPTIVE_PARSERS.contains(&name));
    let log_adaptive = match looks_like_test_or_log_ascii(work) {
        Some(value) => value,
        None => return BalancedLimit::Decline,
    };
    if parser_adaptive || log_adaptive {
        let effective = max_bytes.min(cap);
        if original <= effective {
            BalancedLimit::Unchanged
        } else {
            BalancedLimit::Use(effective)
        }
    } else if original <= max_bytes {
        BalancedLimit::Unchanged
    } else {
        BalancedLimit::Use(max_bytes)
    }
}

/// A decline delegates to the compatibility path. The original stays authoritative.
pub fn process_text(text: &str, limits: Limits) -> Option<Candidate> {
    let Limits { max_bytes, head_bytes, tail_bytes, ttl_hours } = limits;
    if text.is_empty() || looks_like_patch(text) || claimed_by_report_parsers(text) {
        return None;
    }
    let id = recovery_id(text);
    // The JSON planner checks the root and budget before it parses the document.
    if let Some(plan) = compress_json_document(text, max_bytes, &id, ttl_hours) {
        return candidate(text, plan, id);
    }
    if let Some(plan) = crate::plain::compress_traceback(
        text, max_bytes, head_bytes, tail_bytes, Some(&id), None, ttl_hours,
    ) {
        // Defer further transformations until their preservation checks agree.
        if search_layer(&plan.text, text, &id, plan.omitted, plan.deduped).is_some() {
            return None;
        }
        return candidate(text, plan, id);
    }
    if claimed_by_tabular_parser(text) {
        return None;
    }
    if let Some((name, _)) = scan::try_find(text)?.first() {
        let plan = compiler_plan(text, name, &id, max_bytes, ttl_hours)?;
        return candidate(text, plan, id);
    }
    let plan = compress_plain(
        text,
        max_bytes,
        head_bytes,
        tail_bytes,
        Some(&id),
        None,
        ttl_hours,
        false,
        false,
        true,
    )?;
    if !plan.deduped && plan.omitted == 0 && plan.text == text {
        // Nothing changed: a lossless rewrite is not this helper's concern and
        // an unchanged payload has no reason to reach the store.
        return None;
    }
    // The search layer, after the plan and only when a marker already quotes
    // the id: `engine.compress` runs it on the elided text, so the wording pass
    // sees the same input here. A patch keeps its bytes and a payload without
    // saved bytes is left alone, exactly like `optimize_text`.
    let plan = if plan.omitted > 0 || plan.deduped {
        search_layer(&plan.text, text, &id, plan.omitted, plan.deduped).unwrap_or(plan)
    } else {
        plan
    };
    if !plan.deduped && plan.omitted == 0 {
        // A formatting-only rewrite removed no content, so there is no marker
        // and nothing to restore: a host that emitted it would drop bytes with
        // no way back. Whether such a rewrite is acceptable at all is the
        // seam's decision, so this path leaves it there.
        return None;
    }
    candidate(text, plan, id)
}

fn candidate(original: &str, plan: Plan, id: String) -> Option<Candidate> {
    if plan.text.len() > original.len()
        || !plan.text.contains(MARKER_PREFIX)
        || !plan.text.contains(&format!("id={id}"))
    {
        return None;
    }
    Some(Candidate { plan, id })
}

#[test]
fn balanced_limit_models_the_adaptive_cap() {
    let cap = BALANCED_ADAPTIVE_CAP;
    let log = "2026-01-01T00:00:00Z INFO worker line\n".repeat(400);
    assert!(log.len() > 4_096);
    assert_eq!(balanced_limit(&log, 24_576), BalancedLimit::Use(cap));
    let prose = "An ordinary prose sentence that is long enough to compress.\n".repeat(500);
    assert!(prose.len() > 4_096 && prose.len() > 24_576);
    assert_eq!(balanced_limit(&prose, 24_576), BalancedLimit::Use(24_576));
    let short = "tiny";
    assert_eq!(balanced_limit(short, 24_576), BalancedLimit::Unchanged);
    let between = "An ordinary prose sentence.\n".repeat(200);
    assert!(between.len() > cap && between.len() <= 24_576);
    assert_eq!(balanced_limit(&between, 24_576), BalancedLimit::Unchanged);
    let progress = "[00000/08000] Compiling src/module_0.c\n".repeat(200);
    assert_eq!(balanced_limit(&progress, 24_576), BalancedLimit::Use(cap));
    let json = format!("{{\"a\": \"{}\"}}", "x".repeat(30_000));
    assert_eq!(balanced_limit(&json, 24_576), BalancedLimit::Use(24_576));
    assert_eq!(balanced_limit(&format!("{}\n", json.trim()), 24_576), BalancedLimit::Use(24_576));
}

#[test]
fn adaptive_result_possible_matches_log_and_test_shapes() {
    let timestamp_log = "2026-01-01T00:00:00Z worker 0 line 0\n".repeat(4);
    assert!(adaptive_result_possible(&timestamp_log));
    let level_log = "INFO worker ready\nWARN worker slow\n";
    assert!(adaptive_result_possible(level_log));
    let pytest_lines = "FAIL tests/a.py::test_a\n1 failed, 2 passed\n";
    assert!(adaptive_result_possible(pytest_lines));
    let prose = "The deployment failed because the database was unreachable.\n".repeat(4);
    assert!(!adaptive_result_possible(&prose));
    let single_timestamp = "2026-01-01T00:00:00Z only one line\n";
    assert!(!adaptive_result_possible(single_timestamp));
}
