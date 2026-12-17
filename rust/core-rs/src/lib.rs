//! Compiled plan helpers for the sutra engine.

use pyo3::prelude::*;

mod elide;

use sutra_core::plain::compress_plain as plan_plain;
use elide::elide_middle;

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

#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(compress_plain, m)?)?;
    m.add_function(wrap_pyfunction!(elide_middle, m)?)?;
    m.add_function(wrap_pyfunction!(compress_traceback, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    Ok(())
}
