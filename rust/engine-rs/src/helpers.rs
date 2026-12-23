//! Python-compatible helpers for request-wide optimization and prompt policy.

use pyo3::prelude::*;
use pyo3::PyTypeInfo;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyStringMethods, PyTuple};
use sha2::{Digest, Sha256};

const MAX_DEPTH: usize = 128;

struct JsonSink {
    len: u64,
    buffer: Option<Vec<u8>>,
}

impl JsonSink {
    fn count() -> Self {
        Self { len: 0, buffer: None }
    }

    fn hashed() -> Self {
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

    fn finish_digest(self) -> Option<String> {
        let digest = Sha256::digest(self.buffer?);
        let mut out = String::with_capacity(digest.len() * 2);
        for byte in digest {
            use std::fmt::Write;
            let _ = write!(out, "{byte:02x}");
        }
        Some(out)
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
                // Large Python ints keep their exact decimal spelling.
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
        let number = value.extract::<f64>().ok()?;
        if number.is_nan() {
            sink.write(b"NaN");
        } else if number.is_infinite() {
            sink.write(if number > 0.0 { b"Infinity" } else { b"-Infinity" });
        } else {
            // Python's json encoder uses float.__repr__; ask Python so the
            // exponent spelling matches byte for byte. Exact float instances
            // only: a subclass could override __repr__ in a way json ignores.
            let py = value.py();
            if !value.get_type().is(&PyFloat::type_object(py)) {
                return None;
            }
            let text = value.repr().ok()?.extract::<String>().ok()?;
            sink.write(text.as_bytes());
        }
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
        let mut pairs: Vec<(String, Bound<'_, PyAny>)> = Vec::with_capacity(dict.len());
        for (key, item) in dict.iter() {
            // Requests are JSON-shaped; non-string keys and lone surrogates
            // stay on the Python reference instead of guessing coercion order.
            if !key.is_instance_of::<PyString>() {
                return None;
            }
            let name = key.extract::<String>().ok()?;
            pairs.push((name, item));
        }
        // UTF-8 byte order equals Unicode code-point order, matching Python's
        // sort_keys for str keys.
        pairs.sort_by(|left, right| left.0.cmp(&right.0));
        sink.push(b'{');
        for (index, (key, item)) in pairs.iter().enumerate() {
            if index > 0 {
                sink.push(b',');
            }
            sink.json_string(key);
            sink.push(b':');
            encode_value(item, sink, depth + 1)?;
        }
        sink.push(b'}');
        return Some(());
    }
    None
}

/// `len(json.dumps(value, ensure_ascii=False, sort_keys=True,
/// separators=(",", ":")).encode("utf-8"))`, or `None` to use Python.
#[pyfunction]
pub(crate) fn canonical_json_len(value: &Bound<'_, PyAny>) -> Option<u64> {
    let mut sink = JsonSink::count();
    encode_value(value, &mut sink, 0)?;
    Some(sink.len)
}

/// `hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
/// separators=(",", ":")).encode("utf-8")).hexdigest()`, or `None` to use Python.
#[pyfunction]
pub(crate) fn canonical_json_sha256(value: &Bound<'_, PyAny>) -> Option<String> {
    let mut sink = JsonSink::hashed();
    encode_value(value, &mut sink, 0)?;
    sink.finish_digest()
}

fn is_ascii_lf_only(text: &str) -> bool {
    text.is_ascii()
        && !text.bytes().any(|b| {
            matches!(b, b'\r' | 0x0b | 0x0c | 0x1c..=0x1f)
        })
}

fn py_strip_ascii(line: &str) -> &str {
    line.trim_matches(|c: char| matches!(c, ' ' | '\t' | '\n' | '\r' | '\x0b' | '\x0c'))
}

/// `prompt._shape` for ASCII lines.
fn shape_line(line: &str) -> String {
    let trimmed = py_strip_ascii(line);
    let mut out = String::with_capacity(trimmed.len());
    let mut in_digits = false;
    for byte in trimmed.bytes() {
        if byte.is_ascii_digit() {
            if !in_digits {
                out.push('#');
                in_digits = true;
            }
        } else {
            out.push(byte as char);
            in_digits = false;
        }
    }
    if out.len() > 160 {
        out.truncate(160);
    }
    out
}

fn cut_line(line: &str) -> String {
    if line.len() <= 400 {
        line.to_string()
    } else {
        let mut out = String::with_capacity(417);
        out.push_str(&line[..400]);
        out.push_str(" [sutra: line cut]");
        out
    }
}

fn split_lines_lf(text: &str) -> Vec<&str> {
    if text.is_empty() {
        return Vec::new();
    }
    let mut lines: Vec<&str> = text.split('\n').collect();
    if text.ends_with('\n') {
        lines.pop();
    }
    lines
}

/// `prompt._collapse_runs(text)` for ASCII LF-only payloads, or `None` to use
/// the Python reference for exotic line terminators or non-ASCII input.
#[pyfunction]
pub(crate) fn collapse_runs(text: &str) -> Option<String> {
    if !is_ascii_lf_only(text) {
        return None;
    }
    let lines = split_lines_lf(text);
    let shapes: Vec<String> = lines.iter().map(|line| shape_line(line)).collect();
    let run_min = 8usize;
    let mut out: Vec<String> = Vec::new();
    let mut index = 0usize;
    while index < lines.len() {
        let line = lines[index];
        if py_strip_ascii(line).is_empty() {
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
    Some(out.join("\n"))
}
