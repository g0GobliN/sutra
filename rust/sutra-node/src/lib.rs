//! Node bindings for the parts of the SUTRA core that are pure text.

mod host;
use sutra_core::{patch, pipeline, scan, wording as port};

use napi_derive::napi;

/// Parsers whose markers the text carries, in registry order.
#[napi]
pub fn find(text: String) -> napi::Result<Vec<Vec<String>>> {
    let pairs = scan::try_find(&text)
        .ok_or_else(|| napi::Error::from_reason("the Rust scanner panicked"))?;
    Ok(pairs
        .into_iter()
        .map(|(name, kind)| vec![name, kind])
        .collect())
}

/// The parser registry order the scanner walks, for differential tests.
#[napi]
pub fn parser_order() -> Vec<String> {
    scan::ORDER.iter().map(|name| (*name).to_string()).collect()
}

/// Whether ``word`` occurs in ``text`` on Python's word boundaries.
#[napi]
pub fn word_in(text: String, word: String) -> bool {
    scan::word_in(&text, &word)
}

/// Whether the text is a patch/diff a reader should see verbatim.
/// The formatting passes a search runs, exposed so the differential test can
/// pin them against `optimize.default_strategies()`.
#[napi]
pub fn format_passes(text: String) -> String {
    pipeline::format_passes(&text)
}

#[napi]
pub fn looks_like_patch(text: String) -> bool {
    patch::looks_like_patch(&text)
}

/// Rewrite prose lines outside fenced blocks and marker lines.
#[napi]
pub fn compress_text(text: String) -> napi::Result<String> {
    port::compress_text(text).map_err(|reason| napi::Error::from_reason(reason))
}

/// The number of `processResult` parameters the binding implements.
/// Host plugins check this before calling with the full settings block: an
/// older 8-argument build silently drops the extra arguments and would run the
/// old, non-declining path, so a mismatch must make the plugin fall back to
/// the Python seam.
#[napi]
pub fn processResultArity() -> u32 {
    21
}

/// Compress one tool result the way `sutra process-result` does, in process.
///
/// `store` is the directory `sutra restore` reads (the same one Python uses);
/// when it is left empty the rewrite is refused rather than emitted with a
/// marker that points nowhere. Returns the text to hand back, whether it
/// changed, and the recovery id.
///
/// The binding answers only for the configuration it can reproduce exactly:
/// a single deterministic elision + formatting + wording pass. It declines
/// (`None`) for any mode the Python seam resolves differently
/// (aggressive/beast run combination/triple search the native path does not
/// model), when a token budget would alter the byte budget (native does not
/// model `max_tokens`), and for balanced test/log-shaped payloads that take
/// the mode's adaptive result cap in Python (the binding has no adaptive-cap
/// argument). `policy_mode` is prompt guidance assembled in Python, so it does
/// not affect the compressed bytes and is accepted in active modes. Declining
/// is always correct: the caller falls back to the Python seam and the host
/// still gets the right answer.
#[napi]
pub fn process_result(
    text: String,
    max_bytes: u32,
    head_bytes: u32,
    tail_bytes: u32,
    store: Option<String>,
    ttl_hours: u32,
    tool_name: Option<String>,
    session_id: Option<String>,
    mode: Option<String>,
    policy_mode: Option<String>,
    search_mode: Option<String>,
    search_passes: Option<u32>,
    search_budget_ms: Option<u32>,
    search_overhead: Option<String>,
    json_items: Option<u32>,
    reuse: Option<bool>,
    max_tokens: Option<u32>,
    store_max_entry_bytes: Option<f64>,
    store_max_bytes: Option<f64>,
    store_max_entries: Option<f64>,
    store_key_file: Option<String>,
) -> Option<HostResult> {
    fn safe_limit(value: f64) -> Option<u64> {
        (value.fract() == 0.0 && (0.0..=9_007_199_254_740_991.0).contains(&value))
            .then_some(value as u64)
    }

    let quota = match (store_max_entry_bytes, store_max_bytes, store_max_entries) {
        (None, None, None) => None, // Legacy callers predate quota support.
        (Some(entry), Some(total), Some(count)) => Some(sutra_store::Quota {
            entry_bytes: safe_limit(entry)?,
            total_bytes: safe_limit(total)?,
            entries: safe_limit(count)?,
        }),
        _ => return None,
    };
    // Compatibility check: the native path models one deterministic elision +
    // formatting + wording pass. It cannot reproduce Python's mode-dependent
    // search (aggressive/beast run combination/triple search) nor a token
    // budget that shrinks the byte budget. Decline anything it cannot match
    // exactly; the caller then uses the Python seam and the host still gets the
    // right answer.
    let mode_value = mode.as_deref();
    if !pipeline::configuration_is_reproducible(
        mode_value,
        policy_mode.as_deref(),
        search_mode.as_deref(),
        search_passes,
        search_budget_ms,
        search_overhead.as_deref(),
        json_items,
        reuse,
        max_tokens,
    ) {
        return None;
    }
    // Balanced mode applies a lower adaptive cap to test/log-shaped payloads
    // in Python. Resolve that effective budget here (the reproducible config
    // fixes the balanced cap) and let the pipeline model the capped run;
    // shapes it cannot classify stay on the Python seam.
    let mut effective_max = max_bytes;
    if mode_value == Some("balanced") {
        match pipeline::balanced_limit(&text, max_bytes as usize) {
            pipeline::BalancedLimit::Use(limit) => effective_max = limit as u32,
            pipeline::BalancedLimit::Unchanged | pipeline::BalancedLimit::Decline => {
                return None;
            }
        }
    }
    let store_path = store
        .as_deref()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(std::path::PathBuf::from);
    let key_path = store_key_file
        .as_deref()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(std::path::PathBuf::from);
    host::process_and_retain(
        &text,
        pipeline::Limits {
            max_bytes: effective_max as usize,
            head_bytes: head_bytes as usize,
            tail_bytes: tail_bytes as usize,
            ttl_hours,
        },
        store_path.as_deref(),
        key_path.as_deref(),
        tool_name.as_deref().unwrap_or(""),
        session_id.as_deref().unwrap_or(""),
        quota,
    )
    .map(|processed| HostResult {
        text: processed.text,
        changed: processed.changed,
        id: processed.id,
    })
}

/// What a host should hand back for one text block.
#[napi(object)]
pub struct HostResult {
    pub text: String,
    pub changed: bool,
    pub id: Option<String>,
}

/// Compact one tool description while keeping it parseable text.
#[napi]
pub fn compress_tool_description(text: String) -> napi::Result<String> {
    port::compress_tool_description(text).map_err(|reason| napi::Error::from_reason(reason))
}

/// One line of prose, the same pass ``compress_text`` applies per line.
#[napi]
pub fn compress_line(line: String) -> napi::Result<String> {
    port::compress_line(line).map_err(|reason| napi::Error::from_reason(reason))
}
