//! The Rust port of `language.py`.
//!
//! Replace each `unimplemented!` with the port of the source function. Return `Err` where
//! the source throws or raises: the caller gets an error there too. After changing a
//! signature, run `rust-anything refresh` to regenerate the bindings. `rust-anything diff` checks
//! behavior against what the source recorded.

#![forbid(unsafe_code)]

/// Port of `compress_line` (`language.py:227`).
pub fn compress_line(line: String) -> Result<String, String> {
    let _ = &line;
    unimplemented!("port `compress_line` from language.py")
}

/// Port of `compress_text` (`language.py:241`).
pub fn compress_text(text: String) -> Result<String, String> {
    let _ = &text;
    unimplemented!("port `compress_text` from language.py")
}

/// Port of `compress_tool_description` (`language.py:262`).
pub fn compress_tool_description(text: String) -> Result<String, String> {
    let _ = &text;
    unimplemented!("port `compress_tool_description` from language.py")
}

/// Port of `phrases` (`language.py:295`).
pub fn phrases() -> Result<Vec<serde_json::Value>, String> {
    unimplemented!("port `phrases` from language.py")
}
