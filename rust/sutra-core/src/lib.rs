//! Shared SUTRA processing logic with no Python, Node, or host dependency.

mod chars;
pub mod scan;
#[cfg(feature = "wording")]
pub mod wording;
#[cfg(feature = "pipeline")]
mod json_fields;
#[cfg(feature = "pipeline")]
pub mod pipeline;
pub mod patch;
pub mod plain;
#[cfg(feature = "pipeline")]
pub mod preserve;
