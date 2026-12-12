//! Local recovery persistence for trusted application store directories.
//! This crate has no host runtime, networking, or optimization dependencies.

use sha2::{Digest, Sha256};
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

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
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&temp)?;
    let result = file.write_all(data).and_then(|_| file.sync_all());
    drop(file);
    let result = result.and_then(|_| fs::rename(&temp, path));
    if result.is_err() {
        let _ = fs::remove_file(&temp);
    }
    result
}

/// Never return a recovery marker for a stale or damaged entry. In
/// particular, two matching filenames do not prove the original survived.
fn matches_data(path: &Path, text: &str) -> std::io::Result<bool> {
    let info = fs::symlink_metadata(path)?;
    if !info.is_file() || info.len() != text.len() as u64 {
        return Ok(false);
    }
    let mut file = fs::File::open(path)?;
    let mut buffer = [0; 8192];
    for chunk in text.as_bytes().chunks(buffer.len()) {
        file.read_exact(&mut buffer[..chunk.len()])?;
        if &buffer[..chunk.len()] != chunk {
            return Ok(false);
        }
    }
    Ok(file.read(&mut buffer)? == 0)
}

fn read_meta(path: &Path) -> Option<serde_json::Value> {
    let info = fs::symlink_metadata(path).ok()?;
    if !info.is_file() || info.len() > 65536 {
        return None;
    }
    let file = fs::File::open(path).ok()?;
    serde_json::from_reader(file.take(65537)).ok()
}

/// Confirm or create a recoverable version-one entry for the exact payload.
/// Refuse mismatched identifiers before accessing any paths derived from them.
pub fn retain(
    store: &Path,
    id: &str,
    text: &str,
    tool_name: &str,
    session_id: &str,
    ttl_hours: u32,
) -> bool {
    let hex = format!("{:x}", Sha256::digest(text.as_bytes()));
    if id != format!("su_{}", &hex[..32]) {
        return false;
    }
    let data_path = store.join(format!("{}.txt", id));
    let meta_path = store.join(format!("{}.json", id));
    let existing = match matches_data(&data_path, text) {
        Ok(true) => true,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => false,
        _ => return false,
    };
    if fs::create_dir_all(store).is_err() {
        return false;
    }
    let created = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs_f64())
        .unwrap_or(0.0);
    if existing && meta_path.try_exists().unwrap_or(true) {
        let Some(meta) = read_meta(&meta_path) else {
            return false;
        };
        let Some(timestamp) = meta["created_at"].as_f64() else {
            return false;
        };
        return meta["id"] == id
            && meta["original_bytes"] == text.len()
            && meta["sha256"] == hex
            && (ttl_hours == 0 || created - timestamp <= f64::from(ttl_hours) * 3600.0);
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
    if !existing && write_atomic(&data_path, text.as_bytes()).is_err() {
        return false;
    }
    // A failed metadata writer must never unlink a concurrent writer's
    // successful data file. Readers ignore orphans and a retry validates it.
    match serde_json::to_vec(&meta) {
        Ok(bytes) => write_atomic(&meta_path, &bytes).is_ok(),
        Err(_) => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread;

    const ID: &str = "su_ba7816bf8f01cfea414140de5dae2223";

    struct Directory(PathBuf);

    impl Directory {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "sutra-store-{}-{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos(),
                TEMP_COUNTER.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
            ));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }

    impl Drop for Directory {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn rejects_unrelated_ids_before_writing() {
        let dir = Directory::new();
        assert!(!retain(&dir.0, "../other", "abc", "", "", 0));
        assert!(!retain(&dir.0, ID, "xyz", "", "", 0));
        assert_eq!(fs::read_dir(&dir.0).unwrap().count(), 0);
    }

    #[test]
    fn completes_verified_orphans_and_refuses_corruption() {
        let dir = Directory::new();
        let data = dir.0.join(format!("{ID}.txt"));
        let meta = dir.0.join(format!("{ID}.json"));
        fs::create_dir(&meta).unwrap();
        assert!(!retain(&dir.0, ID, "abc", "", "", 0));
        fs::remove_dir(&meta).unwrap();
        assert!(retain(&dir.0, ID, "abc", "", "", 0));
        assert_eq!(read_meta(&meta).unwrap()["original_bytes"], 3);
        fs::write(data, "xyz").unwrap();
        assert!(!retain(&dir.0, ID, "abc", "", "", 0));
    }

    #[test]
    fn simultaneous_writers_leave_a_readable_pair() {
        let dir = Directory::new();
        let accepted = thread::scope(|scope| {
            let workers: Vec<_> = (0..8)
                .map(|_| scope.spawn(|| retain(&dir.0, ID, "abc", "shell", "", 1)))
                .collect();
            workers
                .into_iter()
                .map(|h| h.join().unwrap())
                .filter(|ok| *ok)
                .count()
        });
        assert!(accepted > 0);
        assert!(retain(&dir.0, ID, "abc", "another", "", 1));
        assert_eq!(fs::read_dir(&dir.0).unwrap().count(), 2);
        assert_eq!(fs::read(dir.0.join(format!("{ID}.txt"))).unwrap(), b"abc");
    }
}
