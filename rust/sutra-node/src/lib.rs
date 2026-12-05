//! Node bindings for the parts of the SUTRA core that are pure text.


#[path = "../../parsers-rs/src/chars.rs"]
mod chars;
#[path = "../../parsers-rs/src/scan.rs"]
mod scan;
#[path = "../../engine-rs/src/patch.rs"]
mod patch;

use napi_derive::napi;

/// Parsers whose markers the text carries, in registry order.
#[napi]
pub fn find(text: String) -> Vec<Vec<String>> {
    scan::try_find(&text)
        .unwrap_or_default()
        .into_iter()
        .map(|(name, kind)| vec![name, kind])
        .collect()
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
