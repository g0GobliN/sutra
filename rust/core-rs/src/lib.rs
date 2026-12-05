//! Compiled plan helpers for the sutra engine.

use pyo3::prelude::*;

mod elide;

use elide::elide_middle;

#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(elide_middle, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    Ok(())
}
