//! Compiled plan helpers for the sutra engine.

use pyo3::prelude::*;

use sutra_core::plain::{collapse_repeats as plan_collapse, compress_plain as plan_plain, cut_line_text, elide_middle as plan_elide, elide_middle_traceback, preview_salient_text, salient_middle_text, shape_line};

/// Reproduce `engine.compress`'s plain-text path, or `None` to let Python decide.
#[pyfunction]
#[pyo3(signature = (text, max_bytes, head_bytes, tail_bytes, ref_id=None, ref_field=None, ttl_hours=0, patch=false, parser_claims=false, widen_failures=true))]
#[allow(clippy::too_many_arguments)]
fn compress_plain(
    text: &str,
    max_bytes: usize,
    head_bytes: usize,
    tail_bytes: usize,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    patch: bool,
    parser_claims: bool,
    widen_failures: bool,
) -> Option<(String, String, usize, bool)> {
    plan_plain(
        text,
        max_bytes,
        head_bytes,
        tail_bytes,
        ref_id,
        ref_field,
        ttl_hours,
        patch,
        parser_claims,
        widen_failures,
    )
    .map(|plan| (plan.text, plan.rule.to_string(), plan.omitted, plan.deduped))
}

#[pyfunction]
#[pyo3(signature = (text, max_bytes, head_bytes, tail_bytes, ref_id=None, ref_field=None, ttl_hours=0))]
fn compress_traceback(
    text: &str,
    max_bytes: usize,
    head_bytes: usize,
    tail_bytes: usize,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
) -> Option<(String, String, usize, bool)> {
    sutra_core::plain::compress_traceback(
        text, max_bytes, head_bytes, tail_bytes, ref_id, ref_field, ttl_hours,
    )
    .map(|plan| (plan.text, plan.rule.to_string(), plan.omitted, plan.deduped))
}

/// Reproduce `engine._elide_middle`; `traceback` selects the frame-quoting
/// patterns used for traceback previews.
#[pyfunction]
#[pyo3(signature = (text, head_bytes, tail_bytes, reason, ref_id=None, ref_field=None, ttl_hours=0, widen_failures=true, traceback=false))]
#[allow(clippy::too_many_arguments)]
fn elide_middle(
    text: &str,
    head_bytes: usize,
    tail_bytes: usize,
    reason: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    ttl_hours: u32,
    widen_failures: bool,
    traceback: bool,
) -> (String, usize, bool) {
    if traceback {
        elide_middle_traceback(
            text, head_bytes, tail_bytes, reason, ref_id, ref_field, ttl_hours,
            widen_failures,
        )
    } else {
        plan_elide(
            text, head_bytes, tail_bytes, reason, ref_id, ref_field, ttl_hours,
            widen_failures,
        )
    }
}

#[pyfunction]
#[pyo3(signature = (text, limit, traceback=false, widen_failures=true, suppressed=false))]
fn salient_middle(
    text: &str,
    limit: usize,
    traceback: bool,
    widen_failures: bool,
    suppressed: bool,
) -> String {
    salient_middle_text(text, limit, traceback, widen_failures, suppressed)
}

#[pyfunction]
fn shape(line: &str) -> String {
    shape_line(line)
}

#[pyfunction]
fn cut_line(line: &str) -> String {
    cut_line_text(line)
}

#[pyfunction]
fn preview_salient(text: &str, limit: i64) -> String {
    if limit <= 0 {
        return String::new();
    }
    preview_salient_text(text, limit as usize)
}

#[pyfunction]
#[pyo3(signature = (text, ref_id=None, ref_field=None, line_base=0, line_numbers=true, keep=2))]
#[allow(clippy::too_many_arguments)]
fn collapse_repeats(
    text: &str,
    ref_id: Option<&str>,
    ref_field: Option<&str>,
    line_base: usize,
    line_numbers: bool,
    keep: usize,
) -> String {
    plan_collapse(text, ref_id, ref_field, line_base, line_numbers, keep)
}

#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(compress_plain, m)?)?;
    m.add_function(wrap_pyfunction!(elide_middle, m)?)?;
    m.add_function(wrap_pyfunction!(compress_traceback, m)?)?;
    m.add_function(wrap_pyfunction!(salient_middle, m)?)?;
    m.add_function(wrap_pyfunction!(shape, m)?)?;
    m.add_function(wrap_pyfunction!(cut_line, m)?)?;
    m.add_function(wrap_pyfunction!(preview_salient, m)?)?;
    m.add_function(wrap_pyfunction!(collapse_repeats, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    Ok(())
}
