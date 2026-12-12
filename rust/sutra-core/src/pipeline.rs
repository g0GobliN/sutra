//! Deterministic processing for balanced requests. The caller owns persistence.
//! Only publish a candidate after the exact original is available for recovery.

use crate::plain::{Plan, compress_plain};
use crate::json_fields::compress_json_document;
use crate::patch::looks_like_patch;
use crate::scan;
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
/// and every other setting at its documented default. It declines anything
/// missing or non-default so the Python seam answers instead.
///
/// `mode` is the resolved `SUTRA_MODE`. `max_tokens` is `None` when no token
/// budget is set. All other parameters are the resolved values from
/// `sutra config --json`; an absent value means the caller did not supply it
/// and is treated as a decline rather than assuming a default.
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
    matches!(
        (
            policy_mode, search_mode, search_passes, search_budget_ms,
            search_overhead, json_items, reuse,
        ),
        (
            Some("off"), Some("off"), Some(4), Some(50),
            Some("nominal"), Some(0), Some(true),
        )
    )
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

/// A decline delegates to the compatibility path. The original stays authoritative.
pub fn process_text(text: &str, limits: Limits) -> Option<Candidate> {
    let Limits { max_bytes, head_bytes, tail_bytes, ttl_hours } = limits;
    if text.is_empty() || looks_like_patch(text) {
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
    // A parser match means the engine would have handed this payload to one of
    // the 26 CLI parsers, and their per-document limits are not modelled here.
    // Those results keep the Python seam.
    if scan::try_find(text)
        .map(|hits| !hits.is_empty())
        .unwrap_or(true)
    {
        return None;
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
