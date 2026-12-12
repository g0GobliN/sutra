//! The JSON single-large-field path (issue #285).
//!
//! Mirrors `engine._compress_impl`'s JSON branch and `_compress_json_values`
//! for the measured case: one JSON object with exactly one large string
//! field. The field is elided with the same middle-elision plan Python
//! renders (`plain::elide_middle`), the document is re-serialised with
//! `json.dumps(new_doc, ensure_ascii=False)` separators (`": "` and `", "`,
//! key order preserved), and the result is adopted only when it re-parses as
//! JSON, shrinks the document and fits the budget. Anything else declines:
//! list roots, scalar documents, zero or two-plus qualifying fields,
//! invalid JSON, a field below the per-field budget, any rewrite that saves
//! no bytes, any document containing a float number (Python's `json.dumps`
//! re-serialises floats differently from serde_json even with
//! `arbitrary_precision`), and any document whose elided rewrite still
//! exceeds `max_bytes`.
//!
//! The JSON object path is tried *before* the parser scan in
//! `pipeline::process_text`. That is safe because no parser's line-start pattern
//! matches a leading `{`, so a JSON object is never claimed by a parser, and
//! the engine would never hand a JSON object to a parser either. A JSON
//! document whose content contains parser-marker lines (e.g. `npm ERR!`) or
//! a traceback still declines here: the field text is opaque, and the
//! enclosing JSON shape means the engine routes it to the JSON branch, not a
//! parser.
//!
//! Byte equality with Python depends on the elision plan being byte
//! identical (`plain::elide_middle` is the port pinned by
//! `tests/test_engine_elide_rust.py`) and on the formatting/wording search
//! passes running per-field inside this module (mirroring Python's
//! `_apply_search` per field), then the document being re-encoded.
//!
//! Use `arbitrary_precision` for `serde_json` so integers keep their literal
//! text; floats are declined rather than risking re-serialisation drift.

use serde_json::Value;

use crate::plain::{elide_middle, limits_with_reserve, MARKER_BUDGET, Plan};

/// True when the document contains any floating-point number. Python's
/// `json.dumps` re-serialises floats with its own rules (exponent
/// normalisation, e.g. `1e-5` -> `1e-05`) that serde_json cannot reproduce
/// byte-for-byte even with `arbitrary_precision`, so the whole document
/// declines rather than diverge. Integers serialise identically and are
/// allowed; this is always correct and declining is acceptable per the
/// review.
fn has_float(value: &Value) -> bool {
    match value {
        Value::Number(n) => {
            let s = n.to_string();
            s.contains('.') || s.contains('e') || s.contains('E')
        }
        Value::Array(items) => items.iter().any(has_float),
        Value::Object(map) => map.values().any(has_float),
        Value::String(_) | Value::Bool(_) | Value::Null => false,
    }
}

/// `engine._count_json_strings` counts strings worth sharing the budget:
/// `len(value) > 256` characters. Python's `len` on a `str` is characters,
/// so this counts characters, not bytes.
fn qualifies(text: &str) -> bool {
    text.chars().count() > 256
}

/// One string field worth compressing: its JSON pointer and its text.
struct Field {
    pointer: String,
    text: String,
}

/// Collect every string field below `root`, mirroring
/// `_count_json_strings`/`_field_path` (simple keys; keys that cannot be
/// quoted faithfully in a marker are left alone by Python, so they never
/// qualify here either).
fn collect_fields(value: &Value, path: &str, max_bytes: usize, out: &mut Vec<Field>) {
    match value {
        Value::String(text) => {
            if !path.is_empty() && qualifies(text) {
                out.push(Field {
                    pointer: path.to_string(),
                    text: text.clone(),
                });
            }
        }
        Value::Array(items) => {
            for (index, item) in items.iter().enumerate() {
                collect_fields(item, &format!("{path}/{index}"), max_bytes, out);
            }
        }
        Value::Object(map) => {
            for (key, item) in map {
                collect_fields(item, &format!("{path}/{key}"), max_bytes, out);
            }
        }
        Value::Null | Value::Bool(_) | Value::Number(_) => {}
    }
}

/// `skeleton = min(64, max_bytes // 8)`: bytes reserved for the document
/// structure when one budget is shared between fields.
fn skeleton(max_bytes: usize) -> usize {
    usize::min(64, max_bytes / 8)
}

/// Replace the field at `pointer` (a `/`-separated JSON pointer with `~0`/
/// `~1` escapes) with `replacement`, returning None when the path does not
/// exist.
fn set_field(doc: &mut Value, pointer: &str, replacement: &str) -> Option<()> {
    let mut cursor = doc;
    let mut segments = pointer.split('/').peekable();
    segments.next(); // the leading empty segment before the first '/'
    while let Some(segment) = segments.next() {
        let key = segment.replace("~1", "/").replace("~0", "~");
        let last = segments.peek().is_none();
        match cursor {
            Value::Object(map) if last => {
                map.insert(key, Value::String(replacement.to_string()));
                return Some(());
            }
            Value::Object(map) => cursor = map.get_mut(&key)?,
            Value::Array(items) => {
                let index: usize = key.parse().ok()?;
                cursor = items.get_mut(index)?;
            }
            _ => return None,
        }
    }
    Some(())
}

/// Emit one JSON document the way `json.dumps(new_doc, ensure_ascii=False)`
/// does: `": "` and `", "` separators, key order as parsed, no non-ASCII
/// escaping. Numbers serialise as Python does: integers digit-for-digit,
/// and floats are excluded upstream by `has_float_in_raw` so they never
/// reach here.
fn serialize_python_style(value: &Value, out: &mut String) -> Option<()> {
    match value {
        Value::Object(map) => {
            out.push('{');
            let mut first = true;
            for (key, item) in map {
                if !first {
                    out.push_str(", ");
                }
                first = false;
                out.push_str(&serde_json::to_string(key).ok()?);
                out.push_str(": ");
                serialize_python_style(item, out)?;
            }
            out.push('}');
        }
        Value::Array(items) => {
            out.push('[');
            let mut first = true;
            for item in items {
                if !first {
                    out.push_str(", ");
                }
                first = false;
                serialize_python_style(item, out)?;
            }
            out.push(']');
        }
        Value::String(text) => {
            out.push_str(&serde_json::to_string(text).ok()?);
        }
        Value::Number(number) => {
            out.push_str(&serde_json::to_string(number).ok()?);
        }
        Value::Bool(flag) => out.push_str(if *flag { "true" } else { "false" }),
        Value::Null => out.push_str("null"),
    }
    Some(())
}

/// Compress one JSON document's single large field, mirroring
/// `engine._compress_impl`'s JSON branch. Returns `None` when the document
/// must decline (handed back to the Python seam).
pub fn compress_json_document(
    text: &str,
    max_bytes: usize,
    id: &str,
    ttl_hours: u32,
) -> Option<Plan> {
    let trimmed = text.trim();
    if trimmed.is_empty() || !trimmed.starts_with('{') {
        return None;
    }
    let original_bytes = text.len();
    if original_bytes <= max_bytes {
        // Python returns the document unchanged when it already fits.
        return None;
    }
    // Python's `json.dumps` re-serialises floats with its own rules
    // (exponent normalisation, e.g. `1e-5` -> `1e-05`) that serde_json
    // cannot reproduce byte-for-byte even with `arbitrary_precision`.
    // Decline rather than diverge.
    let mut doc: Value = serde_json::from_str(trimmed).ok()?;
    let Value::Object(_) = doc else {
        // A list root is outside this path's scope: Python's compact or
        // multi-field handling stays on the seam.
        return None;
    };
    if has_float(&doc) {
        return None;
    }

    let mut fields: Vec<Field> = Vec::new();
    collect_fields(&doc, "", max_bytes, &mut fields);
    if fields.len() != 1 {
        // Zero qualifying fields: nothing to rewrite. Two-plus: Python
        // shares the budget between them; that shape stays on the seam.
        return None;
    }

    let share = usize::max(256, (max_bytes.saturating_sub(skeleton(max_bytes))) / fields.len());
    // Mirror Python's per-field budget split exactly:
    //   field_reserve = min(_MARKER_BUDGET, max(64, share // 2))
    //   (head, tail)  = _limits(share, share // 2, share // 4, field_reserve)
    // The marker reserve must be subtracted from the per-field share before
    // the head/tail window is scaled down, otherwise the native elision
    // counts bytes differently from Python.
    let field_reserve = usize::min(MARKER_BUDGET, usize::max(64, share / 2));
    let (field_head, field_tail) =
        limits_with_reserve(share, share / 2, share / 4, field_reserve);

    let field = &fields[0];
    // Python's `_compress_json_values` checks `len(value) <= max_bytes // 4`
    // where `len` is characters and `max_bytes` is the *document* budget,
    // not the per-field share. Mirror that character comparison exactly.
    if field.text.chars().count() <= max_bytes / 4 {
        // `compress(value, max_bytes=share)` returns the field unchanged.
        return None;
    }

    let (out, omitted, deduped) = elide_middle(
        &field.text,
        field_head,
        field_tail,
        "large output",
        Some(id),
        Some(&field.pointer),
        ttl_hours,
    );
    if omitted == 0 {
        return None;
    }

    // Apply formatting + wording passes to the field text, mirroring Python's
    // `_apply_search` on each field's elided text (trailing spaces inside
    // the string field are stripped before re-encoding). Only adopt when
    // strictly smaller; marker lines are never touched by either pass.
    let mut best_field = out.to_string();
    let formatted = crate::pipeline::format_passes(&out);
    if formatted.len() < best_field.len() {
        best_field = formatted;
    }
    let spoken = crate::wording::compress_text(best_field.clone())
        .unwrap_or_else(|_| best_field.clone());
    if spoken.len() < best_field.len() {
        best_field = spoken;
    }

    set_field(&mut doc, &field.pointer, &best_field)?;
    let mut encoded = String::new();
    serialize_python_style(&doc, &mut encoded)?;
    let encoded_bytes = encoded.len();
    if encoded_bytes == 0 || encoded_bytes >= original_bytes || encoded_bytes > max_bytes {
        // The rewrite must shrink the document and fit the cap; otherwise
        // Python falls through to compaction or keeps the original.
        return None;
    }
    if serde_json::from_str::<Value>(&encoded).is_err() {
        return None;
    }

    Some(Plan {
        text: encoded,
        rule: "json-fields",
        omitted: original_bytes - encoded_bytes,
        deduped,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn big_line(n: usize) -> String {
        (0..n).map(|i| format!("src/tests/test_module_{i:03}.py::{i} passed\n")).collect()
    }

    #[test]
    fn a_single_large_field_is_elided_with_a_field_scoped_marker() {
        let content = big_line(1200);
        let doc = format!(
            r#"{{"content": {}, "total_lines": 1200, "file_size": {}}}"#,
            serde_json::to_string(&content).unwrap(),
            content.len()
        );
        let id = "su_0123456789abcdef0123456789abcdef";
        let plan = compress_json_document(&doc, 24_576, id, 168).expect("compressible");
        assert_eq!(plan.rule, "json-fields");
        assert!(plan.omitted > 0);
        assert!(serde_json::from_str::<Value>(&plan.text).unwrap()["content"].as_str().unwrap().contains(r#"field="/content""#));
        assert!(plan.text.contains(&format!("id={id}")));
        assert!(plan.text.contains("[sutra: partial ·"));
        assert!(serde_json::from_str::<Value>(&plan.text).is_ok());
        assert!(plan.text.len() < doc.len());
    }

    #[test]
    fn a_list_root_is_declined() {
        let content = big_line(1200);
        let doc = format!(r#"[{{"content": {}}}]"#, serde_json::to_string(&content).unwrap());
        assert!(compress_json_document(&doc, 24_576, "su_x", 0).is_none());
    }

    #[test]
    fn zero_or_two_qualifying_fields_are_declined() {
        let small = r#"{"content": "small", "total_lines": 3}"#;
        assert!(compress_json_document(small, 24_576, "su_x", 0).is_none());
        let content = big_line(1200);
        let cs = serde_json::to_string(&content).unwrap();
        let two = format!(r#"{{"content": {cs}, "log": {cs}}}"#);
        assert!(compress_json_document(&two, 24_576, "su_x", 0).is_none());
    }

    #[test]
    fn invalid_json_is_declined() {
        assert!(compress_json_document("{broken", 24_576, "su_x", 0).is_none());
        assert!(compress_json_document("not json at all", 24_576, "su_x", 0).is_none());
    }

    #[test]
    fn a_rewrite_that_saves_no_bytes_is_declined() {
        // A field below the per-field budget is left alone by Python.
        let content = "x".repeat(100);
        let doc = format!(r#"{{"content": {}}}"#, serde_json::to_string(&content).unwrap());
        assert!(compress_json_document(&doc, 24_576, "su_x", 0).is_none());
    }

    #[test]
    fn key_order_and_non_target_fields_survive() {
        let content = big_line(1200);
        let doc = format!(
            r#"{{"path": "/app/x.py", "content": {}, "total_lines": 400, "hint": "read_file"}}"#,
            serde_json::to_string(&content).unwrap()
        );
        let plan = compress_json_document(&doc, 24_576, "su_y", 0).expect("compressible");
        let before: Value = serde_json::from_str(&doc).unwrap();
        let after: Value = serde_json::from_str(&plan.text).unwrap();
        assert_eq!(before["path"], after["path"]);
        assert_eq!(before["total_lines"], after["total_lines"]);
        assert_eq!(before["hint"], after["hint"]);
        assert_ne!(before["content"], after["content"]);
    }

    #[test]
    fn any_float_number_is_declined() {
        // serde_json with arbitrary_precision preserves the literal, but
        // Python's json.dumps re-serialises floats with exponent
        // normalisation (1e-5 -> 1e-05) or decimal form that may not match
        // serde_json's to_string. Decline all floats rather than diverge.
        let content = big_line(1200);
        let cs = serde_json::to_string(&content).unwrap();
        for v in ["1.5e-9", "1e-5", "1e300", "1e16", "1.7976931348623157e308",
                  "1.0", "-0.0"] {
            let doc = format!(r#"{{"content": {cs}, "v": {v}}}"#);
            assert!(
                compress_json_document(&doc, 24_576, "su_x", 0).is_none(),
                "float {v} must be declined"
            );
        }
    }

    #[test]
    fn integers_are_preserved_byte_for_byte() {
        // Integers serialise identically between Python and serde_json;
        // arbitrary_precision preserves big integers exactly.
        let content = big_line(1200);
        let cs = serde_json::to_string(&content).unwrap();
        for v in ["123456789012345678901234567890", "0", "-1", "3000"] {
            let doc = format!(r#"{{"content": {cs}, "v": {v}}}"#);
            let plan = compress_json_document(&doc, 24_576, "su_x", 168);
            assert!(
                plan.is_some(),
                "integer {v} must not cause a decline"
            );
            let p = plan.unwrap();
            assert!(
                p.text.contains(&format!(r#""v": {v}"#)),
                "integer {v} literal not preserved in output"
            );
        }
    }

    #[test]
    fn an_over_cap_rewrite_is_declined() {
        // The non-target keys alone exceed the budget, even if the large field
        // could be replaced by an empty string.
        let mut doc = serde_json::json!({"content": big_line(1200)});
        doc["x".repeat(500)] = Value::Null;
        assert!(compress_json_document(&doc.to_string(), 500, "su_x", 0).is_none());
    }

    #[test]
    fn multi_byte_content_is_counted_by_characters() {
        // A multi-byte string: 7000 chars (Japanese), ~21000 bytes UTF-8.
        // Python's len(value) is 7000 chars > max_bytes//4 = 6144, so it
        // qualifies. The byte-based check (21000 > 6144) would also pass,
        // but a borderline case (6000 chars = 18000 bytes) would pass by
        // bytes but fail by chars (6000 <= 6144). Use characters to match
        // Python.
        let multi: String = (0..7000).map(|_| "テスト").collect();
        let cs = serde_json::to_string(&multi).unwrap();
        let doc = format!(r#"{{"content": {cs}}}"#);
        let id = "su_0123456789abcdef0123456789abcdef";
        let plan = compress_json_document(&doc, 24_576, id, 168);
        // 7000 chars > 6144 (max_bytes/4), so it qualifies and compresses.
        assert!(plan.is_some(), "multi-byte field with 7000 chars must qualify");
        let p = plan.unwrap();
        assert!(p.text.len() < doc.len());
    }

    #[test]
    fn borderline_multi_byte_field_is_declined_by_characters() {
        // 6144 Japanese chars = 18432 bytes. Python's len(value) = 6144
        // chars <= max_bytes//4 = 6144, so it does NOT qualify. A byte-based
        // check (18432 > 6144) would wrongly qualify it.
        let multi: String = std::iter::repeat("テ").take(6144).collect();
        let cs = serde_json::to_string(&multi).unwrap();
        let doc = format!(r#"{{"content": {cs}}}"#);
        assert!(
            compress_json_document(&doc, 24_576, "su_x", 0).is_none(),
            "6144-char multi-byte field must be declined (chars <= max_bytes/4)"
        );
    }
}
