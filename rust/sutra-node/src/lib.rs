//! Node bindings for the parts of the SUTRA core that are pure text.


#[allow(dead_code)] // the scanner compile-time constants are used by scan.rs
#[path = "../../parsers-rs/src/chars.rs"]
mod chars;
#[allow(dead_code)] // ORDER is the parser registry the differential test pins
#[path = "../../parsers-rs/src/scan.rs"]
mod scan;
#[path = "../../engine-rs/src/patch.rs"]
mod patch;
#[allow(dead_code)] // the port keeps helpers Python uses but Node does not expose yet
#[path = "../../language-rs/src/port.rs"]
mod port;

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
#[napi]
pub fn looks_like_patch(text: String) -> bool {
    patch::looks_like_patch(&text)
}

/// Rewrite prose lines outside fenced blocks and marker lines.
#[napi]
pub fn compress_text(text: String) -> napi::Result<String> {
    port::compress_text(text).map_err(|reason| napi::Error::from_reason(reason))
}

/// Compact one tool description while keeping it parseable text.
#[napi]
pub fn compress_tool_description(text: String) -> napi::Result<String> {
    port::compress_tool_description(text)
        .map_err(|reason| napi::Error::from_reason(reason))
}

/// One line of prose, the same pass ``compress_text`` applies per line.
#[napi]
pub fn compress_line(line: String) -> napi::Result<String> {
    port::compress_line(line).map_err(|reason| napi::Error::from_reason(reason))
}
