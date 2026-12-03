//! The Rust port of `utf8.py`.
//!
//! Behavior is copied from the Python original, including its treatment of
//! offsets outside `0..len(data)`: Python's negative indexing in
//! `start_at_or_after` reads from the end of the buffer, and an index below
//! `-len(data)` raises `IndexError`.

#![forbid(unsafe_code)]

/// True when `byte` continues a multi-byte UTF-8 character.
///
/// `(byte & 0xC0) == 0x80` in Python is a two's-complement bit test, and Rust's
/// `i64 & 0xC0` keeps the same low eight bits for negative values, so the
/// expression is the same for every integer.
pub fn is_continuation(byte: i64) -> Result<bool, String> {
    Ok((byte & 0xC0) == 0x80)
}

/// True when `offset` is a valid place to split UTF-8 `data`.
///
/// Python only indexes `data` when `0 < offset < len(data)`, so negative
/// offsets never reach the bounds check and answer `True`.
pub fn is_boundary(data: Vec<u8>, offset: i64) -> Result<bool, String> {
    let len = data.len() as i64;
    if offset <= 0 || offset >= len {
        return Ok(true);
    }
    Ok(!(data[offset as usize] & 0xC0 == 0x80))
}

/// Move a cut back out of a multi-byte character.
///
/// An offset at or past the end is the end; a negative offset is clamped to
/// zero by `max(0, offset)` because the `offset > 0` loop never runs.
pub fn end_at_or_before(data: Vec<u8>, offset: i64) -> Result<i64, String> {
    let len = data.len() as i64;
    if offset >= len {
        return Ok(len);
    }
    let mut offset = offset;
    while offset > 0 && data[offset as usize] & 0xC0 == 0x80 {
        offset -= 1;
    }
    Ok(offset.max(0))
}

/// Move a cut forward out of a multi-byte character.
///
/// Python's `data[offset]` uses negative indexing for `-len(data) <= offset < 0`
/// and raises `IndexError` below that; both are preserved here.
pub fn start_at_or_after(data: Vec<u8>, offset: i64) -> Result<i64, String> {
    let len = data.len() as i64;
    let mut offset = offset;
    while offset < len {
        // Python reads `data[offset]`: an offset in `-len..-1` addresses from
        // the end, and anything smaller raises `IndexError`. The lower bound is
        // checked before `len + offset` so a huge negative offset cannot wrap.
        if offset < -len {
            return Err("IndexError: index out of range".to_string());
        }
        let index = if offset < 0 { len + offset } else { offset };
        if data[index as usize] & 0xC0 != 0x80 {
            break;
        }
        offset += 1;
    }
    Ok(offset)
}
