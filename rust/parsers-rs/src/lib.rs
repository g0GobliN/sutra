//! PyO3 surface for the SUTRA parser scanner.

use sutra_core::scan;

use pyo3::prelude::*;

/// Return ``[[id, flag]]`` with at most one entry, or an empty list.
#[pyfunction]
fn find(text: &str) -> PyResult<Vec<(String, String)>> {
    scan::try_find(text).ok_or_else(|| {
        pyo3::exceptions::PyRuntimeError::new_err(
            "parsers_rs scan panicked; falling back to Python",
        )
    })
}

/// ``parsers._word_in``: literal ``word`` with ASCII word boundaries.
#[pyfunction]
fn word_in(text: &str, word: &str) -> bool {
    scan::word_in(text, word)
}

/// Detection order implemented by :func:`find` (checked against the registry).
#[pyfunction]
fn parser_order() -> Vec<&'static str> {
    scan::ORDER.to_vec()
}

#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pyfunction]
fn compiler_lines(name: &str, text: &str) -> Option<String> {
    scan::compiler_lines(name, text)
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(find, m)?)?;
    m.add_function(wrap_pyfunction!(compiler_lines, m)?)?;
    m.add_function(wrap_pyfunction!(word_in, m)?)?;
    m.add_function(wrap_pyfunction!(parser_order, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    Ok(())
}
