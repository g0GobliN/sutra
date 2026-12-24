//! Python-compatible helpers for request-wide optimization and prompt policy.
//!
//! These functions are the single implementation for the helpers the Python
//! runtime calls: canonical JSON size/digest/text, and line-run collapsing.
//! Unsupported Python values return `None`; the caller treats that as a
//! serialization failure (its historical exception path) rather than running a
//! second serializer.

use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyStringMethods, PyTuple,
};
use pyo3::PyTypeInfo;
use regex::Regex;
use sha2::{Digest, Sha256};
use std::sync::OnceLock;

const MAX_DEPTH: usize = 256;

struct JsonSink {
    len: u64,
    buffer: Option<Vec<u8>>,
}

impl JsonSink {
    fn count() -> Self {
        Self { len: 0, buffer: None }
    }

    fn buffered() -> Self {
        Self { len: 0, buffer: Some(Vec::new()) }
    }

    fn write(&mut self, bytes: &[u8]) {
        self.len += bytes.len() as u64;
        if let Some(buffer) = self.buffer.as_mut() {
            buffer.extend_from_slice(bytes);
        }
    }

    fn push(&mut self, byte: u8) {
        self.len += 1;
        if let Some(buffer) = self.buffer.as_mut() {
            buffer.push(byte);
        }
    }

    fn json_string(&mut self, text: &str) {
        const HEX: &[u8; 16] = b"0123456789abcdef";
        self.push(b'"');
        let bytes = text.as_bytes();
        let mut chunk_start = 0usize;
        for (index, &byte) in bytes.iter().enumerate() {
            let escaped: Option<[u8; 6]> = match byte {
                b'"' => Some([b'\\', b'"', 0, 0, 0, 0]),
                b'\\' => Some([b'\\', b'\\', 0, 0, 0, 0]),
                0x08 => Some([b'\\', b'b', 0, 0, 0, 0]),
                0x0c => Some([b'\\', b'f', 0, 0, 0, 0]),
                0x0a => Some([b'\\', b'n', 0, 0, 0, 0]),
                0x0d => Some([b'\\', b'r', 0, 0, 0, 0]),
                0x09 => Some([b'\\', b't', 0, 0, 0, 0]),
                0x00..=0x1f => Some([
                    b'\\', b'u', b'0', b'0',
                    HEX[(byte >> 4) as usize], HEX[(byte & 0x0f) as usize],
                ]),
                _ => None,
            };
            if let Some(sequence) = escaped {
                if chunk_start < index {
                    self.write(&bytes[chunk_start..index]);
                }
                let width = if sequence[1] == b'u' { 6 } else { 2 };
                self.write(&sequence[..width]);
                chunk_start = index + 1;
            }
        }
        if chunk_start < bytes.len() {
            self.write(&bytes[chunk_start..]);
        }
        self.push(b'"');
    }

    fn finish_text(self) -> Option<String> {
        String::from_utf8(self.buffer?).ok()
    }

    fn finish_digest(self) -> Option<String> {
        let digest = Sha256::digest(self.buffer?);
        let mut out = String::with_capacity(digest.len() * 2);
        for byte in digest {
            use std::fmt::Write;
            let _ = write!(out, "{byte:02x}");
        }
        Some(out)
    }
}

enum JsonKey {
    Str(String),
    Int(i64),
    Float(f64),
    Bool(bool),
    Null,
}

impl JsonKey {
    fn encoded(&self, py: Python<'_>) -> Option<String> {
        match self {
            JsonKey::Str(text) => Some(text.clone()),
            JsonKey::Int(value) => Some(value.to_string()),
            JsonKey::Float(value) => PythonFloat(*value).repr(py),
            JsonKey::Bool(value) => Some(if *value { "true" } else { "false" }.to_string()),
            JsonKey::Null => Some("null".to_string()),
        }
    }

    fn numeric(&self) -> Option<f64> {
        match self {
            JsonKey::Int(value) => Some(*value as f64),
            JsonKey::Float(value) => Some(*value),
            JsonKey::Bool(value) => Some(if *value { 1.0 } else { 0.0 }),
            JsonKey::Str(_) | JsonKey::Null => None,
        }
    }
}

struct PythonFloat(f64);

impl PythonFloat {
    fn repr(&self, py: Python<'_>) -> Option<String> {
        if self.0.is_nan() {
            return Some("NaN".to_string());
        }
        if self.0.is_infinite() {
            return Some(if self.0 > 0.0 { "Infinity" } else { "-Infinity" }.to_string());
        }
        PyFloat::new(py, self.0).repr().ok()?.extract::<String>().ok()
    }
}

fn float_repr_from_obj(value: &Bound<'_, PyAny>) -> Option<String> {
    let py = value.py();
    if !value.get_type().is(&PyFloat::type_object(py)) {
        return None;
    }
    let number = value.extract::<f64>().ok()?;
    PythonFloat(number).repr(py)
}

fn encode_value(value: &Bound<'_, PyAny>, sink: &mut JsonSink, depth: usize) -> Option<()> {
    if depth > MAX_DEPTH {
        return None;
    }
    if value.is_none() {
        sink.write(b"null");
        return Some(());
    }
    if value.is_instance_of::<PyBool>() {
        sink.write(if value.extract::<bool>().ok()? { b"true" } else { b"false" });
        return Some(());
    }
    if value.is_instance_of::<PyInt>() {
        match value.extract::<i64>() {
            Ok(number) => sink.write(number.to_string().as_bytes()),
            Err(_) => {
                let text = value.str().ok()?.extract::<String>().ok()?;
                let bytes = text.as_bytes();
                let valid = !bytes.is_empty()
                    && bytes.iter().enumerate().all(|(index, b)| {
                        b.is_ascii_digit() || (index == 0 && *b == b'-' && bytes.len() > 1)
                    });
                if !valid {
                    return None;
                }
                sink.write(bytes);
            }
        }
        return Some(());
    }
    if value.is_instance_of::<PyFloat>() {
        sink.write(float_repr_from_obj(value)?.as_bytes());
        return Some(());
    }
    if value.is_instance_of::<PyString>() {
        let text = value.cast::<PyString>().ok()?.to_cow().ok()?;
        sink.json_string(&text);
        return Some(());
    }
    if value.is_instance_of::<PyList>() {
        let list = value.cast::<PyList>().ok()?;
        sink.push(b'[');
        for (index, item) in list.iter().enumerate() {
            if index > 0 {
                sink.push(b',');
            }
            encode_value(&item, sink, depth + 1)?;
        }
        sink.push(b']');
        return Some(());
    }
    if value.is_instance_of::<PyTuple>() {
        let tuple = value.cast::<PyTuple>().ok()?;
        sink.push(b'[');
        for (index, item) in tuple.iter().enumerate() {
            if index > 0 {
                sink.push(b',');
            }
            encode_value(&item, sink, depth + 1)?;
        }
        sink.push(b']');
        return Some(());
    }
    if value.is_instance_of::<PyDict>() {
        let dict = value.cast::<PyDict>().ok()?;
        let mut pairs: Vec<(JsonKey, Bound<'_, PyAny>)> = Vec::with_capacity(dict.len());
        for (key, item) in dict.iter() {
            let parsed = if key.is_instance_of::<PyBool>() {
                JsonKey::Bool(key.extract::<bool>().ok()?)
            } else if key.is_instance_of::<PyString>() {
                JsonKey::Str(key.extract::<String>().ok()?)
            } else if key.is_instance_of::<PyInt>() {
                JsonKey::Int(key.extract::<i64>().ok()?)
            } else if key.is_instance_of::<PyFloat>() {
                let number = key.extract::<f64>().ok()?;
                if !number.is_finite() {
                    return None;
                }
                JsonKey::Float(number)
            } else if key.is_none() {
                JsonKey::Null
            } else {
                return None;
            };
            pairs.push((parsed, item));
        }
        let all_str = pairs.iter().all(|(key, _)| matches!(key, JsonKey::Str(_)));
        let all_numeric = pairs.iter().all(|(key, _)| key.numeric().is_some());
        if all_str {
            pairs.sort_by(|left, right| match (&left.0, &right.0) {
                (JsonKey::Str(a), JsonKey::Str(b)) => a.cmp(b),
                _ => std::cmp::Ordering::Equal,
            });
        } else if all_numeric {
            let mut failed = false;
            pairs.sort_by(|left, right| {
                left.0
                    .numeric()
                    .partial_cmp(&right.0.numeric())
                    .unwrap_or_else(|| {
                        failed = true;
                        std::cmp::Ordering::Equal
                    })
            });
            if failed {
                return None;
            }
        } else if pairs.len() <= 1 && pairs.first().is_some_and(|(key, _)| matches!(key, JsonKey::Null)) {
            // A single None key is valid Python JSON input.
        } else {
            return None;
        }
        let py = value.py();
        sink.push(b'{');
        for (index, (key, item)) in pairs.iter().enumerate() {
            if index > 0 {
                sink.push(b',');
            }
            let encoded = key.encoded(py)?;
            sink.json_string(&encoded);
            sink.push(b':');
            encode_value(item, sink, depth + 1)?;
        }
        sink.push(b'}');
        return Some(());
    }
    None
}

/// `len(json.dumps(value, ensure_ascii=False, sort_keys=True,
/// separators=(",", ":")).encode("utf-8"))`.
#[pyfunction]
pub(crate) fn canonical_json_len(value: &Bound<'_, PyAny>) -> Option<u64> {
    let mut sink = JsonSink::count();
    encode_value(value, &mut sink, 0)?;
    Some(sink.len)
}

/// `hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
/// separators=(",", ":")).encode("utf-8")).hexdigest()`.
#[pyfunction]
pub(crate) fn canonical_json_sha256(value: &Bound<'_, PyAny>) -> Option<String> {
    let mut sink = JsonSink::buffered();
    encode_value(value, &mut sink, 0)?;
    sink.finish_digest()
}

/// `json.dumps(value, ensure_ascii=False, sort_keys=True,
/// separators=(",", ":"))` UTF-8 text.
#[pyfunction]
pub(crate) fn canonical_json_text(value: &Bound<'_, PyAny>) -> Option<String> {
    let mut sink = JsonSink::buffered();
    encode_value(value, &mut sink, 0)?;
    sink.finish_text()
}

fn is_py_line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r' | '\u{0b}' | '\u{0c}' | '\u{1c}' | '\u{1d}'
            | '\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

fn py_is_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

fn py_trim(text: &str) -> &str {
    text.trim_matches(py_is_space)
}

fn py_splitlines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    if text.is_empty() {
        return out;
    }
    let bytes = text.as_bytes();
    let mut start = 0usize;
    let mut index = 0usize;
    while index < bytes.len() {
        let ch = text[index..].chars().next().expect("valid boundary");
        let width = ch.len_utf8();
        if is_py_line_break(ch) {
            out.push(&text[start..index]);
            index += width;
            if ch == '\r' && index < bytes.len() && bytes[index] == b'\n' {
                index += 1;
            }
            start = index;
        } else {
            index += width;
        }
    }
    if start < bytes.len() {
        out.push(&text[start..]);
    }
    out
}

fn shape_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d+").expect("shape regex"))
}

fn shape_line(line: &str) -> String {
    let stripped = py_trim(line);
    shape_regex()
        .replace_all(stripped, "#")
        .chars()
        .take(160)
        .collect()
}

fn cut_line(line: &str) -> String {
    const BOUND: usize = 400;
    const MARK: &str = " [sutra: line cut]";
    if line.chars().count() <= BOUND {
        line.to_string()
    } else {
        let head: String = line.chars().take(BOUND).collect();
        if head.ends_with(MARK) {
            head
        } else {
            format!("{head}{MARK}")
        }
    }
}

/// `prompt._collapse_runs`.
#[pyfunction]
pub(crate) fn collapse_runs(text: &str) -> String {
    let lines = py_splitlines(text);
    let shapes: Vec<String> = lines.iter().map(|line| shape_line(line)).collect();
    let run_min = 8usize;
    let mut out: Vec<String> = Vec::new();
    let mut index = 0usize;
    while index < lines.len() {
        let line = lines[index];
        if py_trim(line).is_empty() {
            out.push(line.to_string());
            index += 1;
            continue;
        }
        let shape = &shapes[index];
        let mut end = index + 1;
        while end < lines.len() && &shapes[end] == shape {
            end += 1;
        }
        let run = end - index;
        if run >= run_min {
            out.push(cut_line(line));
            out.push(format!(
                "[sutra: {} more line(s) shaped the same omitted in place]",
                run - 1
            ));
        } else {
            for item in &lines[index..end] {
                out.push(cut_line(item));
            }
        }
        index = end;
    }
    out.join("\n")
}
