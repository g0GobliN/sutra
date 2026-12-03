//! PyO3 surface for the SUTRA parser scanner.

mod chars;
mod scan;

use pyo3::prelude::*;

/// Return ``[[id, flag]]`` with at most one entry, or an empty list.
#[pyfunction]
fn find(text: &str) -> Vec<(String, String)> {
    scan::find(text)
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

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(find, m)?)?;
    m.add_function(wrap_pyfunction!(word_in, m)?)?;
    m.add_function(wrap_pyfunction!(parser_order, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    Ok(())
}
