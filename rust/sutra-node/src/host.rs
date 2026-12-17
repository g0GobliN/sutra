//! Publish a native result only after storage confirms the original.

use std::path::Path;
use sutra_core::pipeline::{process_text, Limits};
use sutra_store::{retain_with_quota, Quota};

/// One text block's outcome: the text a host should hand back.
#[derive(Debug)]
pub struct Processed {
    pub text: String,
    pub changed: bool,
    pub id: Option<String>,
}

pub fn process_and_retain(
    text: &str,
    limits: Limits,
    store: Option<&Path>,
    store_key_file: Option<&Path>,
    tool_name: &str,
    session_id: &str,
    quota: Option<Quota>,
) -> Option<Processed> {
    let store = store?;
    if quota.is_some_and(|q| !q.allows(text.len() as u64)) {
        return None;
    }
    let candidate = process_text(text, limits)?;
    if !retain_with_quota(
        store,
        store_key_file,
        &candidate.id,
        text,
        tool_name,
        session_id,
        limits.ttl_hours,
        quota,
    ) {
        return None;
    }
    Some(Processed {
        text: candidate.plan.text,
        changed: true,
        id: Some(candidate.id),
    })
}
