//! Commit a shared engine candidate to the Node adapter's recovery store.

use sutra_core::pipeline::{process_text, Limits};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

use sha2::{Digest, Sha256};

/// One text block's outcome: the text a host should hand back.
#[derive(Debug)]
pub struct Processed {
    pub text: String,
    pub changed: bool,
    pub id: Option<String>,
}

/// Distinguishes two temp files written inside one nanosecond.
static TEMP_COUNTER: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

fn write_atomic(path: &Path, data: &[u8]) -> std::io::Result<()> {
    let dir = path.parent().unwrap_or_else(|| Path::new("."));
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_nanos() as u64)
        .unwrap_or(0);
    // Two calls in one process can share a nanosecond, and a name that collides
    // would have the second writer read the first writer's file.
    let unique = TEMP_COUNTER.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let temp: PathBuf = dir.join(format!(".tmp-{}-{}-{}", std::process::id(), stamp, unique));
    {
        let mut file = fs::File::create(&temp)?;
        file.write_all(data)?;
        file.sync_all()?;
    }
    let result = fs::rename(&temp, path);
    if result.is_err() {
        let _ = fs::remove_file(&temp);
    }
    result
}

/// Retain `text` under `id` so `sutra restore` can return it.
///
/// An entry that is already on disk is left alone: ids are content-addressed,
/// so equal bytes are the same entry and the file must not be rewritten. A
/// reader needs both files, so the pair counts as present only when both are
/// there; a data file whose metadata never landed is completed rather than
/// treated as an entry.
fn retain(store: &Path, id: &str, text: &str, tool_name: &str, session_id: &str) -> bool {
    let data_path = store.join(format!("{}.txt", id));
    let meta_path = store.join(format!("{}.json", id));
    if data_path.exists() && meta_path.exists() {
        return true;
    }
    if fs::create_dir_all(store).is_err() {
        return false;
    }
    let created = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs_f64())
        .unwrap_or(0.0);
    let digest = Sha256::digest(text.as_bytes());
    let mut hex = String::with_capacity(64);
    for byte in digest {
        hex.push_str(&format!("{:02x}", byte));
    }
    let meta = serde_json::json!({
        "id": id,
        "created_at": created,
        "original_bytes": text.len(),
        "sha256": hex,
        "tool": tool_name.chars().take(64).collect::<String>(),
        "session_id": session_id.chars().take(64).collect::<String>(),
        "version": 1,
    });
    // The data file lands first: a data file without metadata is invisible to
    // readers, while metadata without data would claim an entry that is not
    // there.
    let created_data = if data_path.exists() {
        false
    } else {
        if write_atomic(&data_path, text.as_bytes()).is_err() {
            return false;
        }
        true
    };
    let written = match serde_json::to_vec(&meta) {
        Ok(bytes) => write_atomic(&meta_path, &bytes).is_ok(),
        Err(_) => false,
    };
    if !written && created_data {
        // An entry is either complete or absent. A data file without metadata
        // is invisible to `sutra restore`, so leaving one behind would only
        // make the next call skip the write it needs.
        let _ = fs::remove_file(&data_path);
    }
    written
}

pub fn process_and_retain(
    text: &str,
    limits: Limits,
    store: Option<&Path>,
    tool_name: &str,
    session_id: &str,
) -> Option<Processed> {
    let store = store?;
    let candidate = process_text(text, limits)?;
    if !retain(store, &candidate.id, text, tool_name, session_id) {
        return None;
    }
    Some(Processed {
        text: candidate.plan.text,
        changed: true,
        id: Some(candidate.id),
    })
}
