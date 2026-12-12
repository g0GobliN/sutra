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

/// Formatting passes a search runs before it decides what to keep.
///
/// They are exactly `optimize.default_strategies()`: CRLF and stray CR to LF,
/// the unicode spaces to their ASCII forms, trailing spaces, runs of blank
/// lines, and indentation deeper than eight spaces. Each is applied outside
/// fenced blocks and outside existing markers, which is what `_outside_fence_lines`
/// decides; a line that sits inside a fence is kept byte for byte.
const FENCES: [&str; 2] = ["```", "~~~"];
const MARKER_PREFIX: &str = "[sutra:";

fn outside_fence_lines(text: &str) -> Vec<(String, bool)> {
    let mut marked = Vec::new();
    let mut fence: Option<String> = None;
    for line in text.split('\n') {
        let stripped = line.trim();
        let head: String = stripped.chars().take(3).collect();
        match &fence {
            None => {
                if FENCES.contains(&head.as_str()) {
                    fence = Some(head);
                    marked.push((line.to_string(), false));
                } else if stripped.starts_with(MARKER_PREFIX) {
                    marked.push((line.to_string(), false));
                } else {
                    marked.push((line.to_string(), true));
                }
            }
            Some(open) => {
                marked.push((line.to_string(), false));
                if stripped.starts_with(open.as_str()) {
                    fence = None;
                }
            }
        }
    }
    marked
}

fn rewrite_outside(text: &str, transform: fn(&str) -> String) -> String {
    outside_fence_lines(text)
        .iter()
        .map(|(line, outside)| {
            if *outside {
                transform(line)
            } else {
                line.clone()
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn normalise_crlf(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

fn normalise_unicode_space(text: &str) -> String {
    [
        ('\u{00a0}', ' '),
        ('\u{2007}', ' '),
        ('\u{202f}', ' '),
        ('\u{2009}', ' '),
        ('\u{200b}', '\0'),
    ]
    .iter()
    .fold(text.to_string(), |acc, (old, new)| {
        if *new == '\0' {
            acc.replace(*old, "")
        } else {
            acc.replace(*old, &new.to_string())
        }
    })
}

fn strip_trailing_space(text: &str) -> String {
    rewrite_outside(text, |line| line.trim_end_matches([' ', '\t']).to_string())
}

fn collapse_blank_runs(text: &str) -> String {
    let mut out: Vec<String> = Vec::new();
    let mut run = 0usize;
    for (line, outside) in outside_fence_lines(text) {
        if !outside || !line.trim().is_empty() {
            out.push(line);
            run = 0;
            continue;
        }
        run += 1;
        if run <= 2 {
            out.push(line);
        }
    }
    out.join("\n")
}

fn trim_indent(line: &str) -> String {
    let stripped = line.trim_start_matches(' ');
    let lead = line.chars().count() - stripped.chars().count();
    if lead <= 8 {
        return line.to_string();
    }
    format!("{}{}", " ".repeat(8), stripped)
}

fn normalise_indent(text: &str) -> String {
    rewrite_outside(text, trim_indent)
}

/// Apply the formatting passes in their fixed evaluation order.
pub fn format_passes(text: &str) -> String {
    let text = normalise_crlf(text);
    let text = normalise_unicode_space(&text);
    let text = strip_trailing_space(&text);
    let text = collapse_blank_runs(&text);
    normalise_indent(&text)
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

/// Run the formatting and wording passes over an already-elided text.
///
/// The result is adopted only when it is smaller and still quotes the id the
/// marker was rendered with; anything else keeps the plan untouched, which is
/// the same guard `engine._apply_search` and `preserve.preservation_ok` apply.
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
    let formatted = format_passes(planned);
    let mut best = if formatted.as_bytes().len() < planned.len() {
        formatted
    } else {
        planned.to_string()
    };
    let spoken = crate::wording::compress_text(best.clone()).unwrap_or_else(|_| best.clone());
    if spoken.as_bytes().len() < best.len() {
        best = spoken;
    }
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
