//! Local recovery persistence for trusted application store directories.
//! This crate has no host runtime, networking, or optimization dependencies.

pub mod crypto;

use crate::crypto::{
    create_keyring_file, decode_hex, new_keyring, parse_header, read_keyring, replace_keyring_file,
    resolve_key_path, seal, sha256_hex, open_record, RECORD_ALGORITHM_NAME, RECORD_FORMAT,
    RECORD_OVERHEAD,
};
use serde_json::{json, Value};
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

fn read_regular(path: &Path, max: usize) -> std::io::Result<Vec<u8>> {
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW);
    }
    #[cfg(not(unix))]
    {
        let info = fs::symlink_metadata(path)?;
        if !info.file_type().is_file() || info.file_type().is_symlink() {
            return Err(std::io::ErrorKind::InvalidInput.into());
        }
    }
    let file = options.open(path)?;
    let info = file.metadata()?;
    if !info.is_file() {
        return Err(std::io::ErrorKind::InvalidData.into());
    }
    let mut data = Vec::with_capacity(info.len().min(max as u64) as usize);
    file.take((max as u64) + 1).read_to_end(&mut data)?;
    if data.len() > max {
        return Err(std::io::ErrorKind::InvalidData.into());
    }
    Ok(data)
}

fn read_meta(path: &Path) -> Option<serde_json::Value> {
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW);
    }
    #[cfg(not(unix))]
    {
        let info = fs::symlink_metadata(path).ok()?;
        if !info.file_type().is_file() || info.file_type().is_symlink() {
            return None;
        }
    }
    let file = options.open(path).ok()?;
    let info = file.metadata().ok()?;
    if !info.is_file() || info.len() > 65536 {
        return None;
    }
    let mut data = Vec::new();
    file.take(65537).read_to_end(&mut data).ok()?;
    if data.len() > 65536 {
        return None;
    }
    serde_json::from_slice(&data).ok()
}

fn is_su_name(name: &str, suffix: &str) -> Option<String> {
    let hex = name.strip_prefix("su_")?.strip_suffix(suffix)?;
    if hex.len() == 32
        && hex
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    {
        Some(format!("su_{hex}"))
    } else {
        None
    }
}

fn has_encrypted_entries(store: &Path) -> bool {
    let Ok(entries) = fs::read_dir(store) else {
        return false;
    };
    for item in entries.flatten() {
        let name = item.file_name();
        let Some(name) = name.to_str() else { continue };
        let Some(stem) = is_su_name(name, ".json") else { continue };
        if let Some(meta) = read_meta(&store.join(format!("{stem}.json"))) {
            if meta["version"] == 2 || meta.get("encryption").is_some() {
                return true;
            }
        }
    }
    // A crash between writing encrypted data and its v2 metadata can leave a
    // v2 record under legacy metadata.
    let Ok(entries) = fs::read_dir(store) else {
        return false;
    };
    for item in entries.flatten() {
        let name = item.file_name();
        let Some(name) = name.to_str() else { continue };
        let Some(stem) = is_su_name(name, ".txt") else { continue };
        let Ok(info) = fs::symlink_metadata(store.join(format!("{stem}.txt"))) else {
            continue;
        };
        if !info.is_file() {
            continue;
        }
        if let Some(meta) = read_meta(&store.join(format!("{stem}.json"))) {
            if let Some(size) = meta["original_bytes"].as_u64() {
                if meta["version"] != 2 && info.len() != size + RECORD_OVERHEAD as u64 {
                    continue;
                }
            }
        }
        if let Ok(bytes) = read_regular(&store.join(format!("{stem}.txt")), 8) {
            if bytes.starts_with(crypto::RECORD_MAGIC) {
                return true;
            }
        }
    }
    false
}

fn load_existing_keyring(path: &Path) -> Option<crypto::Keyring> {
    read_keyring(path).ok().flatten()
}

fn ensure_keyring(path: &Path, store: &Path, create: bool) -> Option<crypto::Keyring> {
    match read_keyring(path) {
        Ok(Some(ring)) => return Some(ring),
        Ok(None) => {
            if !create || has_encrypted_entries(store) {
                return None;
            }
        }
        Err(_) => return None,
    }
    let fresh = new_keyring()?;
    match create_keyring_file(path, &fresh) {
        Ok(()) => Some(fresh),
        Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => {
            read_keyring(path).ok().flatten()
        }
        Err(_) => None,
    }
}

struct V2Meta {
    created_at: f64,
    stored_bytes: usize,
    key_id: String,
}

fn validate_v2_meta(meta: &Value, id: &str, original_bytes: usize, digest: &str) -> Option<V2Meta> {
    let object = meta.as_object()?;
    if object.get("version")?.as_u64()? != 2 {
        return None;
    }
    if object.get("id")?.as_str()? != id {
        return None;
    }
    let created_at = object.get("created_at")?.as_f64()?;
    if object.get("original_bytes")?.as_u64()? != original_bytes as u64 {
        return None;
    }
    let stored_bytes = object.get("stored_bytes")?.as_u64()? as usize;
    if stored_bytes != original_bytes + RECORD_OVERHEAD {
        return None;
    }
    if object.get("sha256")?.as_str()? != digest {
        return None;
    }
    let encryption = object.get("encryption")?.as_object()?;
    if encryption.get("format")?.as_u64()? != RECORD_FORMAT as u64 {
        return None;
    }
    if encryption.get("algorithm")?.as_str()? != RECORD_ALGORITHM_NAME {
        return None;
    }
    let key_id = encryption.get("key_id")?.as_str()?.to_string();
    if decode_hex(&key_id, 8).is_none() {
        return None;
    }
    Some(V2Meta {
        created_at,
        stored_bytes,
        key_id,
    })
}

/// Limits count original UTF-8 bytes for the per-entry cap and actual stored
/// bytes (including the 48-byte record overhead) for the total cap.
#[derive(Clone, Copy)]
pub struct Quota {
    pub entry_bytes: u64,
    pub total_bytes: u64,
    pub entries: u64,
}

impl Quota {
    pub fn allows(&self, bytes: u64) -> bool {
        self.entries > 0
            && bytes <= self.entry_bytes
            && bytes.saturating_add(RECORD_OVERHEAD as u64) <= self.total_bytes
    }

    // Count existing originals, including orphans, at their stored size. Defer
    // eviction and repair to the compatibility store instead of unlinking
    // another session's data.
    fn fits(&self, store: &Path, additional: u64) -> std::io::Result<bool> {
        let mut bytes = additional;
        let mut count = 1u64;
        for item in fs::read_dir(store)? {
            let entry = item?;
            let name = entry.file_name();
            let Some(name) = name.to_str() else { continue };
            let Some(_) = is_su_name(name, ".txt") else {
                continue;
            };
            let meta = entry.metadata()?;
            if !meta.is_file() {
                return Ok(false);
            }
            count += 1;
            bytes = bytes.saturating_add(meta.len());
            if count > self.entries || bytes > self.total_bytes {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

/// Confirm or create a recoverable encrypted entry for the exact payload.
/// Refuse mismatched identifiers before accessing any paths derived from them.
pub fn retain(
    store: &Path,
    id: &str,
    text: &str,
    tool_name: &str,
    session_id: &str,
    ttl_hours: u32,
) -> bool {
    retain_with_quota(store, None, id, text, tool_name, session_id, ttl_hours, None)
}

fn ensure_private_store_dir(store: &Path) -> std::io::Result<()> {
    match fs::symlink_metadata(store) {
        Ok(info) => {
            if info.file_type().is_symlink() || !info.is_dir() {
                return Err(std::io::ErrorKind::InvalidInput.into());
            }
        }
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            let mut directory = fs::DirBuilder::new();
            directory.recursive(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::DirBuilderExt;
                directory.mode(0o700);
            }
            directory.create(store)?;
        }
        Err(err) => return Err(err),
    }
    let info = fs::symlink_metadata(store)?;
    if info.file_type().is_symlink() || !info.is_dir() {
        return Err(std::io::ErrorKind::InvalidInput.into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        if info.uid() != unsafe { libc::geteuid() } {
            return Err(std::io::Error::new(
                std::io::ErrorKind::PermissionDenied,
                "store directory is owned by another user",
            ));
        }
        if info.mode() & 0o077 != 0 {
            // Match Python: an owned directory on a filesystem without chmod
            // support stays usable; ownership was verified above.
            let _ = fs::set_permissions(store, fs::Permissions::from_mode(0o700));
        }
    }
    Ok(())
}

/// Use the same lock as store.py. The file is persistent, but the OS
/// releases the lock when the handle closes, including on process exit.
fn admission(store: &Path) -> std::io::Result<fs::File> {
    ensure_private_store_dir(store)?;
    let path = store.join(".sutra.lock");
    match fs::symlink_metadata(&path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => (),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        _ => return Err(std::io::ErrorKind::InvalidInput.into()),
    }
    let mut options = fs::OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
        options.custom_flags(libc::O_NOFOLLOW);
    }
    let file = options.open(&path)?;
    let info = file.metadata()?;
    if !info.is_file() {
        return Err(std::io::ErrorKind::InvalidInput.into());
    }
    if !fs::symlink_metadata(path)?.is_file() {
        return Err(std::io::ErrorKind::InvalidInput.into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if info.nlink() != 1 || info.uid() != unsafe { libc::geteuid() } {
            return Err(std::io::ErrorKind::InvalidInput.into());
        }
    }
    // The host delegates busy stores to the compatibility path.
    fs2::FileExt::try_lock_exclusive(&file)?;
    Ok(file)
}

/// Python caches quota totals across writes. Invalidate only its known
/// ownership cookie before creating data. Never truncate an unrelated file.
fn invalidate_accounting(mut file: &fs::File) -> std::io::Result<()> {
    if file.metadata()?.len() == 0 {
        return Ok(());
    }
    let mut cookie = [0; 24];
    file.read_exact(&mut cookie)?;
    if !cookie.starts_with(b"SUTRA01:") || file.metadata()?.len() != 24 {
        return Err(std::io::ErrorKind::InvalidData.into());
    }
    file.set_len(0)
}

/// Check capacity, encrypt and publish the pair under one cross-process guard.
/// Legacy v1 plaintext entries are left for the Python compatibility store to
/// migrate; this path never writes plaintext.
pub fn retain_with_quota(
    store: &Path,
    key_file: Option<&Path>,
    id: &str,
    text: &str,
    tool_name: &str,
    session_id: &str,
    ttl_hours: u32,
    quota: Option<Quota>,
) -> bool {
    if quota.is_some_and(|q| !q.allows(text.len() as u64)) {
        return false;
    }
    let digest = sha256_hex(text.as_bytes());
    if id != format!("su_{}", &digest[..32]) {
        return false;
    }
    let data_path = store.join(format!("{id}.txt"));
    let meta_path = store.join(format!("{id}.json"));
    // Refuse unexpected paths before taking the store lock.
    if fs::symlink_metadata(&meta_path).is_ok_and(|m| !m.is_file()) {
        return false;
    }
    let Ok(guard) = admission(store) else {
        return false;
    };
    let Ok(key_path) = resolve_key_path(store, key_file) else {
        return false;
    };
    let created = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs_f64())
        .unwrap_or(0.0);

    let meta_exists = fs::symlink_metadata(&meta_path).is_ok();
    let data_exists = fs::symlink_metadata(&data_path).is_ok();

    if meta_exists {
        // A directory, symlink, broken JSON or unsupported metadata is never
        // overwritten: the host falls back to the Python seam.
        let Some(meta) = read_meta(&meta_path) else {
            return false;
        };
        if meta["version"] == 2 || meta.get("encryption").is_some() {
            let Some(fields) = validate_v2_meta(&meta, id, text.len(), &digest) else {
                return false;
            };
            if ttl_hours != 0 && created - fields.created_at > f64::from(ttl_hours) * 3600.0 {
                return false;
            }
            let Some(ring) = load_existing_keyring(&key_path) else {
                return false;
            };
            if !ring.keys.contains_key(&fields.key_id) {
                return false;
            }
            let Ok(data) = read_regular(&data_path, fields.stored_bytes) else {
                return false;
            };
            if data.len() != fields.stored_bytes {
                return false;
            }
            match open_record(&data, id, text.len() as u64, &digest, &ring, Some(&fields.key_id)) {
                Ok(plaintext) => return plaintext == text.as_bytes(),
                Err(_) => return false,
            }
        }
        // Legacy v1 entry: decline and let Python read/migrate it.
        return false;
    }

    if data_exists {
        // Accept only a fully authenticated encrypted orphan under this id.
        // Legacy plaintext or corrupt data is declined, never overwritten.
        let Some(ring) = load_existing_keyring(&key_path) else {
            return false;
        };
        let expected = text.len() + RECORD_OVERHEAD;
        let Ok(data) = read_regular(&data_path, expected) else {
            return false;
        };
        if data.len() != expected {
            return false;
        }
        let Ok((_, header_key_id, _)) = parse_header(&data) else {
            return false;
        };
        if !ring.keys.contains_key(&header_key_id) {
            return false;
        }
        match open_record(&data, id, text.len() as u64, &digest, &ring, Some(&header_key_id)) {
            Ok(plaintext) if plaintext == text.as_bytes() => {}
            _ => return false,
        }
        if invalidate_accounting(&guard).is_err() {
            return false;
        }
        let meta = json!({
            "id": id,
            "created_at": created,
            "original_bytes": text.len(),
            "stored_bytes": expected,
            "sha256": digest,
            "tool": tool_name.chars().take(64).collect::<String>(),
            "session_id": session_id.chars().take(64).collect::<String>(),
            "version": 2,
            "encryption": {
                "format": RECORD_FORMAT,
                "algorithm": RECORD_ALGORITHM_NAME,
                "key_id": header_key_id,
            },
        });
        return serde_json::to_vec(&meta)
            .map(|bytes| write_atomic(&meta_path, &bytes).is_ok())
            .unwrap_or(false);
    }

    let stored_len = text.len() + RECORD_OVERHEAD;
    if quota.is_some_and(|q| !q.fits(store, stored_len as u64).unwrap_or(false)) {
        return false;
    }
    let Some(ring) = ensure_keyring(&key_path, store, true) else {
        return false;
    };
    let Ok(blob) = seal(text.as_bytes(), id, text.len() as u64, &digest, &ring) else {
        return false;
    };
    if blob.len() != stored_len {
        return false;
    }
    if invalidate_accounting(&guard).is_err() {
        return false;
    }
    let meta = json!({
        "id": id,
        "created_at": created,
        "original_bytes": text.len(),
        "stored_bytes": stored_len,
        "sha256": digest,
        "tool": tool_name.chars().take(64).collect::<String>(),
        "session_id": session_id.chars().take(64).collect::<String>(),
        "version": 2,
        "encryption": {
            "format": RECORD_FORMAT,
            "algorithm": RECORD_ALGORITHM_NAME,
            "key_id": ring.active_key_id,
        },
    });
    // The data file lands first: a data file without metadata is invisible to
    // readers, while metadata without data would claim an entry that is not
    // there.
    if write_atomic(&data_path, &blob).is_err() {
        return false;
    }
    // A failed metadata writer must never unlink a concurrent writer's
    // successful data file. Readers ignore orphans and a retry validates it.
    match serde_json::to_vec(&meta) {
        Ok(bytes) => write_atomic(&meta_path, &bytes).is_ok(),
        Err(_) => false,
    }
}

/// Add a fresh active key while retaining old keys for existing entries.
pub fn rotate_key(store: &Path, key_file: Option<&Path>) -> Option<String> {
    let _guard = admission(store).ok()?;
    let key_path = resolve_key_path(store, key_file).ok()?;
    match read_keyring(&key_path) {
        Err(_) => None,
        Ok(None) => {
            if has_encrypted_entries(store) {
                return None;
            }
            let fresh = new_keyring()?;
            match create_keyring_file(&key_path, &fresh) {
                Ok(()) => Some(fresh.active_key_id.clone()),
                Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => {
                    read_keyring(&key_path)
                        .ok()
                        .flatten()
                        .map(|r| r.active_key_id.clone())
                }
                Err(_) => None,
            }
        }
        Ok(Some(ring)) => {
            let updated = crypto::add_key(&ring)?;
            replace_keyring_file(&key_path, &updated).ok()?;
            Some(updated.active_key_id.clone())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::crypto::{read_keyring, Keyring};
    use sha2::{Digest, Sha256};
    use std::thread;

    // SHA-256("abc") prefix as used by the content-addressed id scheme.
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

        fn store(&self) -> PathBuf {
            self.0.join("store")
        }
    }

    impl Drop for Directory {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn decrypt(data_path: &Path, key_path: &Path) -> Vec<u8> {
        let meta = read_meta(&data_path.with_extension("json")).unwrap();
        let ring = read_keyring(key_path).unwrap().unwrap();
        let id = meta["id"].as_str().unwrap();
        let blob = fs::read(data_path).unwrap();
        open_record(
            &blob,
            id,
            meta["original_bytes"].as_u64().unwrap(),
            meta["sha256"].as_str().unwrap(),
            &ring,
            meta["encryption"]["key_id"].as_str(),
        )
        .unwrap()
    }

    #[test]
    fn rejects_unrelated_ids_before_writing() {
        let dir = Directory::new();
        let store = dir.store();
        assert!(!retain(&store, "../other", "abc", "", "", 0));
        assert!(!retain(&store, ID, "xyz", "", "", 0));
        assert!(!store.exists() || fs::read_dir(&store).unwrap().count() == 0);
        assert!(!dir.0.join("store.key").exists());
    }

    #[test]
    fn completes_verified_orphans_and_refuses_corruption() {
        let dir = Directory::new();
        let store = dir.store();
        let data = store.join(format!("{ID}.txt"));
        let meta = store.join(format!("{ID}.json"));
        fs::create_dir_all(&store).unwrap();
        fs::create_dir(&meta).unwrap();
        assert!(!retain(&store, ID, "abc", "", "", 0));
        fs::remove_dir(&meta).unwrap();
        assert!(retain(&store, ID, "abc", "", "", 0));
        let parsed = read_meta(&meta).unwrap();
        assert_eq!(parsed["original_bytes"], 3);
        assert_eq!(parsed["version"], 2);
        assert_eq!(parsed["stored_bytes"], 3 + RECORD_OVERHEAD as u64);
        let raw = fs::read(&data).unwrap();
        assert_eq!(raw.len(), 3 + RECORD_OVERHEAD);
        assert!(!raw.windows(3).any(|w| w == b"abc"));
        // Valid encrypted orphan with missing metadata is completed.
        fs::remove_file(&meta).unwrap();
        assert!(retain(&store, ID, "abc", "shell", "", 0));
        assert_eq!(read_meta(&meta).unwrap()["version"], 2);
        // Flipping a ciphertext byte fails reuse without rewriting.
        let mut damaged = fs::read(&data).unwrap();
        let last = damaged.len() - 1;
        damaged[last] ^= 1;
        fs::write(&data, &damaged).unwrap();
        assert!(!retain(&store, ID, "abc", "", "", 0));
        assert_eq!(fs::read(&data).unwrap(), damaged);
    }

    #[test]
    fn simultaneous_writers_leave_a_readable_pair() {
        let dir = Directory::new();
        let store = dir.store();
        let accepted = thread::scope(|scope| {
            let workers: Vec<_> = (0..8)
                .map(|_| scope.spawn(|| retain(&store, ID, "abc", "shell", "", 1)))
                .collect();
            workers
                .into_iter()
                .map(|h| h.join().unwrap())
                .filter(|ok| *ok)
                .count()
        });
        assert!(accepted > 0);
        assert!(retain(&store, ID, "abc", "another", "", 1));
        assert_eq!(fs::read_dir(&store).unwrap().count(), 3);
        let data = store.join(format!("{ID}.txt"));
        assert_eq!(decrypt(&data, &dir.0.join("store.key")), b"abc");
    }

    #[test]
    fn limits_count_stored_bytes_and_allow_identical_reuse() {
        let dir = Directory::new();
        let store = dir.store();
        fs::create_dir_all(&store).unwrap();
        let stored = |len: u64| len + RECORD_OVERHEAD as u64;
        let quota = Quota {
            entries: 2,
            total_bytes: stored(3) + stored(2),
            entry_bytes: 3,
        };
        let save = |s: &str, q: Quota| {
            let hex = format!("{:x}", Sha256::digest(s.as_bytes()));
            retain_with_quota(&store, None, &format!("su_{}", &hex[..32]), s, "", "", 0, Some(q))
        };
        fs::write(store.join("unrelated.txt"), b"unrelated").unwrap();
        assert!(!save("雪a", quota));
        assert!(save("abc", quota));
        assert!(!save("雪", quota));
        assert!(!save("x", Quota { entries: 1, ..quota }));
        assert!(save("xy", quota));
        assert!(save("abc", quota));
        assert!(!save("z", quota));
        assert_eq!(fs::read_dir(&store).unwrap().count(), 6);
    }

    #[test]
    fn legacy_plaintext_entries_are_declined_without_rewriting() {
        let dir = Directory::new();
        let store = dir.store();
        fs::create_dir_all(&store).unwrap();
        let data = store.join(format!("{ID}.txt"));
        let meta = store.join(format!("{ID}.json"));
        fs::write(&data, b"abc").unwrap();
        fs::write(
            &meta,
            br#"{"id":"su_ba7816bf8f01cfea414140de5dae2223","created_at":1.0,"original_bytes":3,"sha256":"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad","version":1}"#,
        )
        .unwrap();
        assert!(!retain(&store, ID, "abc", "", "", 0));
        assert_eq!(fs::read(&data).unwrap(), b"abc");
        assert_eq!(read_meta(&meta).unwrap()["version"], 1);
        assert!(!dir.0.join("store.key").exists());
        // A plaintext orphan without metadata is also left for Python.
        fs::remove_file(&meta).unwrap();
        assert!(!retain(&store, ID, "abc", "", "", 0));
        assert_eq!(fs::read(&data).unwrap(), b"abc");
    }

    #[test]
    fn missing_key_with_encrypted_entries_refuses_new_key_and_writes() {
        let dir = Directory::new();
        let store = dir.store();
        assert!(retain(&store, ID, "abc", "", "", 0));
        let key_path = dir.0.join("store.key");
        fs::remove_file(&key_path).unwrap();
        // Existing entry cannot be verified without its key; no new key is made.
        assert!(!retain(&store, ID, "abc", "", "", 0));
        assert!(!key_path.exists());
        // A new payload also refuses to generate a key over encrypted entries.
        let other = "xyz";
        let hex = format!("{:x}", Sha256::digest(other.as_bytes()));
        assert!(!retain(
            &store,
            &format!("su_{}", &hex[..32]),
            other,
            "",
            "",
            0
        ));
        assert!(!key_path.exists());
    }

    #[test]
    fn loose_key_file_permissions_fail_closed() {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let dir = Directory::new();
            let store = dir.store();
            assert!(retain(&store, ID, "abc", "", "", 0));
            let key_path = dir.0.join("store.key");
            fs::set_permissions(&key_path, fs::Permissions::from_mode(0o644)).unwrap();
            assert!(read_keyring(&key_path).is_err());
            assert!(!retain(&store, ID, "abc", "", "", 0));
        }
    }

    #[test]
    fn rotation_keeps_old_keys_readable_and_new_writes_use_active() {
        let dir = Directory::new();
        let store = dir.store();
        assert!(retain(&store, ID, "abc", "", "", 0));
        let old_key = dir.0.join("store.key");
        let old_ring: Keyring = read_keyring(&old_key).unwrap().unwrap();
        let new_id = rotate_key(&store, None).unwrap();
        assert_ne!(new_id, old_ring.active_key_id);
        let new_ring = read_keyring(&old_key).unwrap().unwrap();
        assert!(new_ring.keys.contains_key(&old_ring.active_key_id));
        assert_eq!(new_ring.active_key_id, new_id);
        // Old entry remains readable under its old key id.
        let data = store.join(format!("{ID}.txt"));
        assert_eq!(decrypt(&data, &old_key), b"abc");
        // A new payload seals under the new active key.
        let other = "xyz";
        let hex = format!("{:x}", Sha256::digest(other.as_bytes()));
        let other_id = format!("su_{}", &hex[..32]);
        assert!(retain(&store, &other_id, other, "", "", 0));
        let meta = read_meta(&store.join(format!("{other_id}.json"))).unwrap();
        assert_eq!(meta["encryption"]["key_id"], new_id.as_str());
    }

    #[test]
    fn a_busy_store_declines_and_a_released_store_invalidates_accounting() {
        let dir = Directory::new();
        let store = dir.store();
        fs::create_dir_all(&store).unwrap();
        let lock = store.join(".sutra.lock");
        fs::write(&lock, b"SUTRA01:0123456789abcdef").unwrap();
        let held = admission(&store).unwrap();
        assert!(!retain(&store, ID, "abc", "", "", 0));
        assert!(!store.join(format!("{ID}.txt")).exists());
        drop(held);
        assert!(retain(&store, ID, "abc", "", "", 0));
        assert_eq!(fs::metadata(lock).unwrap().len(), 0);
    }

    #[cfg(unix)]
    #[test]
    fn loose_preexisting_store_directory_is_tightened() {
        use std::os::unix::fs::PermissionsExt;
        let dir = Directory::new();
        let store = dir.store();
        fs::create_dir(&store).unwrap();
        fs::set_permissions(&store, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(retain(&store, ID, "abc", "", "", 0));
        let mode = fs::symlink_metadata(&store).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o700);
    }

    #[cfg(unix)]
    #[test]
    fn symlink_or_nondirectory_store_is_refused() {
        let dir = Directory::new();
        let real = dir.0.join("real-store");
        fs::create_dir(&real).unwrap();
        let link = dir.store();
        std::os::unix::fs::symlink(&real, &link).unwrap();
        assert!(!retain(&link, ID, "abc", "", "", 0));
        assert!(fs::read_dir(&real).unwrap().next().is_none());
        assert!(!dir.0.join("store.key").exists());
        let file_store = dir.0.join("plain-file");
        fs::write(&file_store, b"not a directory").unwrap();
        assert!(!retain(&file_store, ID, "abc", "", "", 0));
        assert_eq!(fs::read(&file_store).unwrap(), b"not a directory");
    }

    #[cfg(unix)]
    #[test]
    fn symlink_lock_and_metadata_are_refused() {
        let dir = Directory::new();
        let store = dir.store();
        fs::create_dir(&store).unwrap();
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&store, fs::Permissions::from_mode(0o700)).unwrap();
        let target = dir.0.join("target");
        fs::write(&target, b"do not touch").unwrap();
        let lock = store.join(".sutra.lock");
        std::os::unix::fs::symlink(&target, &lock).unwrap();
        assert!(!retain(&store, ID, "abc", "", "", 0));
        assert_eq!(fs::read(&target).unwrap(), b"do not touch");
        fs::remove_file(&lock).unwrap();

        let meta_target = dir.0.join("meta-target");
        fs::write(&meta_target, br#"{"version":2}"#).unwrap();
        let meta = store.join(format!("{ID}.json"));
        std::os::unix::fs::symlink(&meta_target, &meta).unwrap();
        assert!(read_meta(&meta).is_none());
        assert!(!retain(&store, ID, "abc", "", "", 0));
        assert_eq!(fs::read(&meta_target).unwrap(), br#"{"version":2}"#);
        assert!(meta.symlink_metadata().unwrap().file_type().is_symlink());
    }
}
