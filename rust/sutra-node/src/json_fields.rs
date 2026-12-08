//! The JSON single-large-field path (issue #285).
//!
//! Mirrors `engine._compress_impl`'s JSON branch and `_compress_json_values`
//! for the measured case: one JSON object with exactly one large string
//! field. The field is elided with the same middle-elision plan Python
//! renders (`compress::elide_middle`), the document is re-serialised with
//! `json.dumps(new_doc, ensure_ascii=False)` separators (`": "` and `", "`,
//! key order preserved), and the result is adopted only when it re-parses as
//! JSON, shrinks the document and fits the budget. Anything else declines:
//! list roots, scalar documents, zero or two-plus qualifying fields,
//! invalid JSON, a field below the per-field budget, and any rewrite that
//! saves no bytes.
//!
//! Byte equality with Python depends on the elision plan being byte
//! identical (`compress::elide_middle` is the port pinned by
//! `tests/test_engine_elide_rust.py`) and on the formatting/wording search
//! passes being no-ops on the re-encoded document: an encoded document is a
//! single line whose string escapes and punctuation are not prose, so
//! `format_passes` and `compress_text` leave it alone. A corpus document
//! whose content makes the search layer rewrite prose would diverge; such
//! documents stay on the Python seam (this path declines them).

use serde_json::Value;

use crate::compress::{elide_middle, Plan};

/// `engine._compress_json_values` only rewrites strings above this
/// per-field threshold (`len(value) > max_bytes // 4`).
fn qualifies(text: &str, max_bytes: usize) -> bool {
    text.chars().count() > max_bytes / 4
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
            if !path.is_empty() && qualifies(text, max_bytes) {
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
/// escaping. Numbers and booleans serialize as Python does for the corpus
/// shapes (integers, booleans, short strings).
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
    let mut doc: Value = serde_json::from_str(trimmed).ok()?;
    let Value::Object(_) = doc else {
        // A list root is outside this path's scope: Python's compact or
        // multi-field handling stays on the seam.
        return None;
    };

    let mut fields: Vec<Field> = Vec::new();
    collect_fields(&doc, "", max_bytes, &mut fields);
    if fields.len() != 1 {
        // Zero qualifying fields: nothing to rewrite. Two-plus: Python
        // shares the budget between them; that shape stays on the seam.
        return None;
    }

    let share = usize::max(256, (max_bytes.saturating_sub(skeleton(max_bytes))) / fields.len());
    let field_head = share / 2;
    let field_tail = share / 4;

    let field = &fields[0];
    if field.text.len() <= share {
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

    set_field(&mut doc, &field.pointer, &out)?;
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
        (0..n).map(|i| format!("src/tests/test_module_{i:03d}.py::{i} passed\n")).collect()
    }

    #[test]
    fn a_single_large_field_is_elided_with_a_field_scoped_marker() {
        let content = big_line(400);
        let doc = format!(
            r#"{"content": {}, "total_lines": 400, "file_size": {}}"#,
            serde_json::to_string(&content).unwrap(),
            content.len()
        );
        let id = "su_0123456789abcdef0123456789abcdef";
        let plan = compress_json_document(&doc, 24_576, id, 168).expect("compressible");
        assert_eq!(plan.rule, "json-fields");
        assert!(plan.omitted > 0);
        assert!(plan.text.contains(r#"field="/content""#));
        assert!(plan.text.contains(&format!("id={id}")));
        assert!(plan.text.contains("[sutra: partial ·"));
        assert!(serde_json::from_str::<Value>(&plan.text).is_ok());
        assert!(plan.text.len() < doc.len());
    }

    #[test]
    fn a_list_root_is_declined() {
        let content = big_line(400);
        let doc = format!(r#"[{{"content": {}}}]"#, serde_json::to_string(&content).unwrap());
        assert!(compress_json_document(&doc, 24_576, "su_x", 0).is_none());
    }

    #[test]
    fn zero_or_two_qualifying_fields_are_declined() {
        let small = r#"{"content": "small", "total_lines": 3}"#;
        assert!(compress_json_document(small, 24_576, "su_x", 0).is_none());
        let content = big_line(400);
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
        let content = big_line(400);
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
}
