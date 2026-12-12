//! PyO3 surface for the SUTRA engine helpers.

use sutra_core::patch;

use pyo3::prelude::*;

/// ``engine._looks_like_patch``: a diff must stay byte-identical.
#[pyfunction]
fn looks_like_patch(text: &str) -> bool {
    patch::looks_like_patch(text)
}

#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(looks_like_patch, module)?)?;
    module.add_function(wrap_pyfunction!(version, module)?)?;
    Ok(())
}
