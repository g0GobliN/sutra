//! PyO3 surface for the SUTRA engine helpers.

use sutra_core::{patch, pipeline};

use pyo3::prelude::*;

mod helpers;

/// ``engine._looks_like_patch``: a diff must stay byte-identical.
#[pyfunction]
fn looks_like_patch(text: &str) -> bool {
    patch::looks_like_patch(text)
}

/// Produce a balanced candidate without committing storage or changing host state.
/// The caller must retain the original before publishing its recovery marker.
#[pyfunction]
fn plan_balanced(
    text: &str,
    max_bytes: usize,
    head_bytes: usize,
    tail_bytes: usize,
    ttl_hours: u32,
) -> Option<(String, String, String, usize, bool)> {
    let limits = pipeline::Limits { max_bytes, head_bytes, tail_bytes, ttl_hours };
    let candidate = pipeline::process_text(text, limits)?;
    let plan = candidate.plan;
    Some((plan.text, candidate.id, plan.rule.to_owned(), plan.omitted, plan.deduped))
}

/// ``engine._looks_like_test_or_log``: log/test-line shape check using the
/// exact Python regex semantics.
#[pyfunction]
fn looks_like_test_or_log(text: &str) -> bool {
    pipeline::looks_like_test_or_log_exact(text)
}

#[pyfunction]
fn format_strategy(name: &str, text: &str) -> Option<String> {
    pipeline::format_strategy(name, text)
}

#[pyfunction]
fn preserved(original: &str, candidate: &str) -> Option<bool> {
    sutra_core::preserve::preserved(original, candidate)
}

#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(looks_like_patch, module)?)?;
    module.add_function(wrap_pyfunction!(plan_balanced, module)?)?;
    module.add_function(wrap_pyfunction!(format_strategy, module)?)?;
    module.add_function(wrap_pyfunction!(looks_like_test_or_log, module)?)?;
    module.add_function(wrap_pyfunction!(helpers::canonical_json_len, module)?)?;
    module.add_function(wrap_pyfunction!(helpers::canonical_json_sha256, module)?)?;
    module.add_function(wrap_pyfunction!(helpers::canonical_json_text, module)?)?;
    module.add_function(wrap_pyfunction!(helpers::collapse_runs, module)?)?;
    module.add_function(wrap_pyfunction!(preserved, module)?)?;
    module.add_function(wrap_pyfunction!(version, module)?)?;
    Ok(())
}
