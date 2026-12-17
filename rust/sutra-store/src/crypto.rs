//! Keyring and encrypted record support, byte-compatible with store_crypto.py.

use aes_gcm::aead::{Aead, Payload};
use aes_gcm::{Aes256Gcm, KeyInit, Nonce};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fmt;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use zeroize::Zeroize;

pub const RECORD_MAGIC: &[u8; 8] = b"SUTRAENC";
pub const RECORD_FORMAT: u8 = 1;
pub const RECORD_ALGORITHM: u8 = 1;
pub const RECORD_ALGORITHM_NAME: &str = "aes-256-gcm";
pub const RECORD_HEADER_BYTES: usize = 32;
pub const RECORD_TAG_BYTES: usize = 16;
pub const RECORD_OVERHEAD: usize = RECORD_HEADER_BYTES + RECORD_TAG_BYTES;
pub const NONCE_BYTES: usize = 12;
pub const KEY_BYTES: usize = 32;
pub const KEYRING_VERSION: u64 = 1;
pub const MAX_KEYRING_BYTES: usize = 65_536;
pub const MAX_KEYRING_KEYS: usize = 16;
const AAD_PREFIX: &[u8] = b"SUTRASTORE-AAD-V1\0";

static TEMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Clone)]
pub struct Keyring {
    pub active_key_id: String,
    pub keys: HashMap<String, [u8; KEY_BYTES]>,
}

impl fmt::Debug for Keyring {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let mut ids: Vec<&String> = self.keys.keys().collect();
        ids.sort();
        f.debug_struct("Keyring")
            .field("active_key_id", &self.active_key_id)
            .field("keys", &ids)
            .finish()
    }
}

impl Drop for Keyring {
    fn drop(&mut self) {
        for key in self.keys.values_mut() {
            key.zeroize();
        }
    }
}

fn invalid(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg)
}

fn is_lower_hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn decode_hex(value: &str, expected_bytes: usize) -> Option<Vec<u8>> {
    if !is_lower_hex(value, expected_bytes * 2) {
        return None;
    }
    let mut out = Vec::with_capacity(expected_bytes);
    let raw = value.as_bytes();
    for pair in raw.chunks_exact(2) {
        let hi = (pair[0] as char).to_digit(16)? as u8;
        let lo = (pair[1] as char).to_digit(16)? as u8;
        out.push((hi << 4) | lo);
    }
    Some(out)
}

fn encode_hex(data: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(data.len() * 2);
    for byte in data {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0x0f) as usize] as char);
    }
    out
}

pub fn default_key_path(store: &Path) -> io::Result<PathBuf> {
    let absolute = std::path::absolute(store)?;
    let text = absolute.to_string_lossy();
    let trimmed = text.trim_end_matches(std::path::MAIN_SEPARATOR);
    Ok(PathBuf::from(format!("{trimmed}.key")))
}

pub fn resolve_key_path(store: &Path, override_path: Option<&Path>) -> io::Result<PathBuf> {
    match override_path {
        Some(path) if !path.as_os_str().is_empty() => std::path::absolute(path),
        _ => default_key_path(store),
    }
}

fn new_key() -> Option<([u8; KEY_BYTES], String)> {
    let mut key = [0u8; KEY_BYTES];
    let mut id = [0u8; 8];
    getrandom::fill(&mut key).ok()?;
    getrandom::fill(&mut id).ok()?;
    Some((key, encode_hex(&id)))
}

pub fn new_keyring() -> Option<Keyring> {
    let (key, id) = new_key()?;
    let mut keys = HashMap::new();
    keys.insert(id.clone(), key);
    Some(Keyring {
        active_key_id: id,
        keys,
    })
}

pub fn keyring_to_bytes(keyring: &Keyring) -> Vec<u8> {
    let mut keys = Map::new();
    for (id, key) in &keyring.keys {
        keys.insert(id.clone(), Value::String(encode_hex(key)));
    }
    let payload = json!({
        "version": KEYRING_VERSION,
        "active_key_id": keyring.active_key_id,
        "keys": Value::Object(keys),
    });
    serde_json::to_vec(&payload).unwrap_or_default()
}

pub fn parse_keyring(raw: &[u8]) -> Option<Keyring> {
    if raw.is_empty() || raw.len() > MAX_KEYRING_BYTES {
        return None;
    }
    let data: Value = serde_json::from_slice(raw).ok()?;
    let object = data.as_object()?;
    if object.len() != 3
        || !object.contains_key("version")
        || !object.contains_key("active_key_id")
        || !object.contains_key("keys")
    {
        return None;
    }
    if object.get("version")?.as_u64()? != KEYRING_VERSION {
        return None;
    }
    let active = object.get("active_key_id")?.as_str()?;
    if !is_lower_hex(active, 16) {
        return None;
    }
    let raw_keys = object.get("keys")?.as_object()?;
    if raw_keys.is_empty() || raw_keys.len() > MAX_KEYRING_KEYS {
        return None;
    }
    let mut keys = HashMap::new();
    for (id, value) in raw_keys {
        if !is_lower_hex(id, 16) {
            return None;
        }
        let mut decoded = decode_hex(value.as_str()?, KEY_BYTES)?;
        let mut key = [0u8; KEY_BYTES];
        key.copy_from_slice(&decoded);
        decoded.zeroize();
        keys.insert(id.clone(), key);
    }
    if !keys.contains_key(active) {
        return None;
    }
    Some(Keyring {
        active_key_id: active.to_string(),
        keys,
    })
}

/// Read and validate a keyring. Ok(None) means the file is absent; Err means
/// it exists but is invalid (permissions, links, owner, format).
pub fn read_keyring(path: &Path) -> io::Result<Option<Keyring>> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW);
    }
    #[cfg(not(unix))]
    {
        match fs::symlink_metadata(path) {
            Ok(meta) => {
                if !meta.file_type().is_file() || meta.file_type().is_symlink() {
                    return Err(invalid("key file is not a regular file"));
                }
            }
            Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(err) => return Err(err),
        }
    }
    let file = match options.open(path) {
        Ok(file) => file,
        Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(err) if err.kind() == io::ErrorKind::PermissionDenied => {
            return Err(invalid("key file permissions are invalid"))
        }
        Err(err) => return Err(invalid(&format!("key file could not be opened ({})", err.kind()))),
    };
    let meta = file.metadata()?;
    if !meta.is_file() {
        return Err(invalid("key file is not a regular file"));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.nlink() != 1 {
            return Err(invalid("key file has multiple links"));
        }
        if meta.uid() != unsafe { libc::geteuid() } {
            return Err(invalid("key file is owned by another user"));
        }
        if meta.mode() & 0o777 != 0o600 {
            return Err(invalid("key file mode must be 0600"));
        }
    }
    let mut raw = Vec::new();
    file.take((MAX_KEYRING_BYTES + 1) as u64)
        .read_to_end(&mut raw)?;
    if raw.len() > MAX_KEYRING_BYTES {
        return Err(invalid("key file is too large"));
    }
    parse_keyring(&raw)
        .map(Some)
        .ok_or_else(|| invalid("key file format is invalid"))
}

fn ensure_parent(path: &Path) -> io::Result<()> {
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    let existed = parent.exists();
    fs::create_dir_all(parent)?;
    #[cfg(unix)]
    if !existed {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
    }
    Ok(())
}

fn write_private_file_impl<W, S>(
    path: &Path,
    data: &[u8],
    sync: bool,
    mut write: W,
    mut sync_file: S,
) -> io::Result<()>
where
    W: FnMut(&mut fs::File, &[u8]) -> io::Result<()>,
    S: FnMut(&mut fs::File) -> io::Result<()>,
{
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(path)?;
    let result = (|| -> io::Result<()> {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
        }
        write(&mut file, data)?;
        if sync {
            sync_file(&mut file)?;
        }
        Ok(())
    })();
    drop(file);
    if result.is_err() {
        let _ = fs::remove_file(path);
    }
    result
}

fn write_private_file(path: &Path, data: &[u8], sync: bool) -> io::Result<()> {
    write_private_file_impl(
        path,
        data,
        sync,
        |file, bytes| file.write_all(bytes),
        |file| file.sync_all(),
    )
}

fn temp_path(parent: &Path) -> PathBuf {
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_nanos() as u64)
        .unwrap_or(0);
    let unique = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    parent.join(format!(
        ".tmp-key-{}-{}-{}",
        std::process::id(),
        stamp,
        unique
    ))
}

fn create_keyring_file_impl<W, L>(
    path: &Path,
    keyring: &Keyring,
    mut write_file: W,
    mut link_file: L,
) -> io::Result<()>
where
    W: FnMut(&Path, &[u8], bool) -> io::Result<()>,
    L: FnMut(&Path, &Path) -> io::Result<()>,
{
    ensure_parent(path)?;
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    let tmp = temp_path(parent);
    let mut data = keyring_to_bytes(keyring);
    let result = (|| -> io::Result<()> {
        if let Err(err) = write_file(&tmp, &data, true) {
            let _ = fs::remove_file(&tmp);
            return Err(err);
        }
        let publish = match link_file(&tmp, path) {
            Ok(()) => Ok(()),
            Err(err) if err.kind() == io::ErrorKind::AlreadyExists => Err(err),
            Err(_) => match write_file(path, &data, true) {
                Ok(()) => Ok(()),
                Err(err) => {
                    let _ = fs::remove_file(path);
                    Err(err)
                }
            },
        };
        let _ = fs::remove_file(&tmp);
        publish
    })();
    data.zeroize();
    result
}

/// Create a key file atomically; an existing file is never replaced.
pub fn create_keyring_file(path: &Path, keyring: &Keyring) -> io::Result<()> {
    create_keyring_file_impl(
        path,
        keyring,
        |file_path, data, sync| write_private_file(file_path, data, sync),
        |tmp, target| fs::hard_link(tmp, target),
    )
}

/// Atomically replace an already validated keyring (rotation).
pub fn replace_keyring_file(path: &Path, keyring: &Keyring) -> io::Result<()> {
    ensure_parent(path)?;
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    let tmp = temp_path(parent);
    let mut data = keyring_to_bytes(keyring);
    let result = (|| -> io::Result<()> {
        write_private_file(&tmp, &data, true)?;
        let result = fs::rename(&tmp, path);
        if result.is_err() {
            let _ = fs::remove_file(&tmp);
        }
        result
    })();
    data.zeroize();
    result
}

pub fn add_key(keyring: &Keyring) -> Option<Keyring> {
    if keyring.keys.len() >= MAX_KEYRING_KEYS {
        return None;
    }
    let mut keys = keyring.keys.clone();
    loop {
        let (key, id) = new_key()?;
        if !keys.contains_key(&id) {
            keys.insert(id.clone(), key);
            return Some(Keyring {
                active_key_id: id,
                keys,
            });
        }
    }
}

pub fn record_aad(
    header: &[u8],
    entry_id: &str,
    original_bytes: u64,
    sha256_hex: &str,
) -> Vec<u8> {
    let mut aad = Vec::with_capacity(AAD_PREFIX.len() + header.len() + entry_id.len() + 80);
    aad.extend_from_slice(AAD_PREFIX);
    aad.extend_from_slice(header);
    aad.extend_from_slice(entry_id.as_bytes());
    aad.push(0);
    aad.extend_from_slice(original_bytes.to_string().as_bytes());
    aad.push(0);
    aad.extend_from_slice(sha256_hex.as_bytes());
    aad
}

pub fn parse_header(blob: &[u8]) -> io::Result<([u8; RECORD_HEADER_BYTES], String, [u8; NONCE_BYTES])> {
    if blob.len() < RECORD_HEADER_BYTES {
        return Err(invalid("encrypted record is truncated"));
    }
    let mut header = [0u8; RECORD_HEADER_BYTES];
    header.copy_from_slice(&blob[..RECORD_HEADER_BYTES]);
    if &header[..8] != RECORD_MAGIC {
        return Err(invalid("encrypted record magic is invalid"));
    }
    if header[8] != RECORD_FORMAT || header[9] != RECORD_ALGORITHM || header[10] != 0 || header[11] != 0 {
        return Err(invalid("encrypted record header is unsupported"));
    }
    let key_id = encode_hex(&header[12..20]);
    let mut nonce = [0u8; NONCE_BYTES];
    nonce.copy_from_slice(&header[20..32]);
    Ok((header, key_id, nonce))
}

/// Test-only known-answer helper; production callers use `seal` so every
/// record gets a fresh random nonce.
fn seal_with_nonce(
    plaintext: &[u8],
    entry_id: &str,
    original_bytes: u64,
    sha256_hex: &str,
    keyring: &Keyring,
    nonce: [u8; NONCE_BYTES],
) -> io::Result<Vec<u8>> {
    let key = keyring
        .keys
        .get(&keyring.active_key_id)
        .ok_or_else(|| invalid("active key is missing from the keyring"))?;
    if !is_lower_hex(&keyring.active_key_id, 16)
        || decode_hex(&keyring.active_key_id, 8).is_none()
        || !is_lower_hex(sha256_hex, 64)
    {
        return Err(invalid("invalid record metadata"));
    }
    let mut header = [0u8; RECORD_HEADER_BYTES];
    header[..8].copy_from_slice(RECORD_MAGIC);
    header[8] = RECORD_FORMAT;
    header[9] = RECORD_ALGORITHM;
    header[12..20].copy_from_slice(&decode_hex(&keyring.active_key_id, 8).unwrap());
    header[20..32].copy_from_slice(&nonce);
    let aad = record_aad(&header, entry_id, original_bytes, sha256_hex);
    let cipher = Aes256Gcm::new_from_slice(key).map_err(|_| invalid("invalid key length"))?;
    let sealed = cipher
        .encrypt(&Nonce::from(nonce), Payload { msg: plaintext, aad: &aad })
        .map_err(|_| invalid("could not encrypt record"))?;
    if sealed.len() != plaintext.len() + RECORD_TAG_BYTES {
        return Err(invalid("unexpected ciphertext length"));
    }
    let mut out = Vec::with_capacity(RECORD_HEADER_BYTES + sealed.len());
    out.extend_from_slice(&header);
    out.extend_from_slice(&sealed);
    Ok(out)
}

pub fn seal(
    plaintext: &[u8],
    entry_id: &str,
    original_bytes: u64,
    sha256_hex: &str,
    keyring: &Keyring,
) -> io::Result<Vec<u8>> {
    let mut nonce = [0u8; NONCE_BYTES];
    getrandom::fill(&mut nonce).map_err(|_| invalid("nonce generation failed"))?;
    seal_with_nonce(plaintext, entry_id, original_bytes, sha256_hex, keyring, nonce)
}

pub fn open_record(
    blob: &[u8],
    entry_id: &str,
    original_bytes: u64,
    sha256_hex: &str,
    keyring: &Keyring,
    expected_key_id: Option<&str>,
) -> io::Result<Vec<u8>> {
    let (header, key_id, nonce) = parse_header(blob)?;
    if let Some(expected) = expected_key_id {
        if key_id != expected {
            return Err(invalid("record key id does not match metadata"));
        }
    }
    if blob.len() as u64 != original_bytes.saturating_add(RECORD_OVERHEAD as u64) {
        return Err(invalid("encrypted record length does not match metadata"));
    }
    let key = keyring
        .keys
        .get(&key_id)
        .ok_or_else(|| invalid("record key id is missing from the keyring"))?;
    let aad = record_aad(&header, entry_id, original_bytes, sha256_hex);
    let cipher = Aes256Gcm::new_from_slice(key).map_err(|_| invalid("invalid key length"))?;
    let plaintext = cipher
        .decrypt(
            &Nonce::from(nonce),
            Payload {
                msg: &blob[RECORD_HEADER_BYTES..],
                aad: &aad,
            },
        )
        .map_err(|_| invalid("encrypted record failed authentication"))?;
    if plaintext.len() as u64 != original_bytes {
        return Err(invalid("decrypted length does not match metadata"));
    }
    if encode_hex(&Sha256::digest(&plaintext)) != sha256_hex {
        return Err(invalid("decrypted hash does not match metadata"));
    }
    Ok(plaintext)
}

pub fn sha256_hex(data: &[u8]) -> String {
    encode_hex(&Sha256::digest(data))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixed_keyring() -> Keyring {
        let mut key = [0u8; 32];
        for (i, byte) in key.iter_mut().enumerate() {
            *byte = i as u8;
        }
        let mut keys = HashMap::new();
        keys.insert("0123456789abcdef".to_string(), key);
        Keyring {
            active_key_id: "0123456789abcdef".to_string(),
            keys,
        }
    }

    #[test]
    fn keyring_roundtrip_and_validation() {
        let ring = fixed_keyring();
        let raw = keyring_to_bytes(&ring);
        let parsed = parse_keyring(&raw).unwrap();
        assert_eq!(parsed.active_key_id, ring.active_key_id);
        assert_eq!(parsed.keys, ring.keys);
        let text = String::from_utf8(raw.clone()).unwrap();
        assert!(parse_keyring(text.replace("\"version\":1", "\"version\":2").as_bytes()).is_none());
        assert!(parse_keyring(b"{}").is_none());
        assert!(parse_keyring(&vec![b' '; MAX_KEYRING_BYTES + 1]).is_none());
    }

    #[test]
    fn record_vector_and_tamper_rejection() {
        let ring = fixed_keyring();
        let nonce = [0u8, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];
        let plaintext = b"fixed vector payload\n";
        let sha = sha256_hex(plaintext);
        let entry_id = "su_ba7816bf8f01cfea414140de5dae2223";
        let blob = seal_with_nonce(plaintext, entry_id, plaintext.len() as u64, &sha, &ring, nonce).unwrap();
        assert_eq!(blob.len(), plaintext.len() + RECORD_OVERHEAD);
        assert_eq!(
            encode_hex(&blob),
            "5355545241454e43010100000123456789abcdef000102030405060708090a0b216bae7ea1c5b47eee35f8f991991914efb9e650fa8ef598414d837054e5ecbb00f150a6a3"
        );
        assert!(!blob.windows(plaintext.len()).any(|w| w == plaintext));
        assert_eq!(open_record(&blob, entry_id, plaintext.len() as u64, &sha, &ring, Some("0123456789abcdef")).unwrap(), plaintext);
        for index in [0usize, 8, 9, 10, 12, 20, 32, blob.len() - 1] {
            let mut bad = blob.clone();
            bad[index] ^= 1;
            assert!(open_record(&bad, entry_id, plaintext.len() as u64, &sha, &ring, Some("0123456789abcdef")).is_err(), "index {index}");
        }
        assert!(open_record(&blob, "su_00000000000000000000000000000000", plaintext.len() as u64, &sha, &ring, Some("0123456789abcdef")).is_err());
        assert!(open_record(&blob, entry_id, plaintext.len() as u64, &sha256_hex(b"other"), &ring, None).is_err());
        let mut wrong = ring.clone();
        for value in wrong.keys.values_mut() {
            value[0] ^= 0xff;
        }
        assert!(open_record(&blob, entry_id, plaintext.len() as u64, &sha, &wrong, None).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn key_file_permissions_and_links_are_checked() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!(
            "sutra-crypto-test-{}-{}",
            std::process::id(),
            TEMP_COUNTER.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("store.key");
        let ring = new_keyring().unwrap();
        create_keyring_file(&path, &ring).unwrap();
        assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        assert!(read_keyring(&path).unwrap().is_some());
        fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(read_keyring(&path).is_err());
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        let hard = dir.join("store.key.hard");
        fs::hard_link(&path, &hard).unwrap();
        assert!(read_keyring(&path).is_err());
        fs::remove_file(&hard).unwrap();
        let link = dir.join("store.key.link");
        std::os::unix::fs::symlink(&path, &link).unwrap();
        assert!(read_keyring(&link).is_err());
        // An existing key is never replaced.
        let err = create_keyring_file(&path, &new_keyring().unwrap()).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::AlreadyExists);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn failed_key_file_write_and_sync_cleanup() {
        let dir = std::env::temp_dir().join(format!(
            "sutra-crypto-fail-{}-{}",
            std::process::id(),
            TEMP_COUNTER.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        let partial = dir.join("partial");
        let err = write_private_file_impl(
            &partial,
            b"secret key bytes",
            true,
            |file, _| {
                file.write_all(b"part")?;
                Err(io::Error::new(io::ErrorKind::Other, "write failed"))
            },
            |_| Ok(()),
        )
        .unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::Other);
        assert!(!partial.exists());

        let partial_sync = dir.join("partial-sync");
        let err = write_private_file_impl(
            &partial_sync,
            b"secret key bytes",
            true,
            |file, bytes| file.write_all(bytes),
            |_| Err(io::Error::new(io::ErrorKind::Other, "sync failed")),
        )
        .unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::Other);
        assert!(!partial_sync.exists());

        let ring = new_keyring().unwrap();
        let target = dir.join("store.key");
        create_keyring_file_impl(
            &target,
            &ring,
            |path, data, sync| {
                write_private_file_impl(
                    path,
                    data,
                    sync,
                    |file, _| {
                        file.write_all(b"partial key")?;
                        Err(io::Error::new(io::ErrorKind::Other, "write failed"))
                    },
                    |file| file.sync_all(),
                )
            },
            |tmp, final_path| fs::hard_link(tmp, final_path),
        )
        .unwrap_err();
        assert!(!target.exists());
        let leftovers: Vec<String> = fs::read_dir(&dir)
            .unwrap()
            .flatten()
            .map(|entry| entry.file_name().to_string_lossy().into_owned())
            .filter(|name| name.starts_with(".tmp-key-"))
            .collect();
        assert!(leftovers.is_empty(), "leftover temp key files: {leftovers:?}");

        // Hard-link fallback writes the final path; a failed write removes the
        // partial final file and the temp file.
        let final_path = target.clone();
        create_keyring_file_impl(
            &target,
            &ring,
            move |path, data, sync| {
                if path == final_path.as_path() {
                    let mut options = OpenOptions::new();
                    options.write(true).create_new(true);
                    let mut file = options.open(path)?;
                    file.write_all(b"partial final")?;
                    return Err(io::Error::new(
                        io::ErrorKind::Other,
                        "final write failed",
                    ));
                }
                write_private_file(path, data, sync)
            },
            |_tmp, _final_path| {
                Err(io::Error::new(
                    io::ErrorKind::Unsupported,
                    "no hard links",
                ))
            },
        )
        .unwrap_err();
        assert!(!target.exists());
        let leftovers: Vec<String> = fs::read_dir(&dir)
            .unwrap()
            .flatten()
            .map(|entry| entry.file_name().to_string_lossy().into_owned())
            .filter(|name| name.starts_with(".tmp-key-"))
            .collect();
        assert!(leftovers.is_empty(), "leftover temp key files: {leftovers:?}");
        let _ = fs::remove_dir_all(&dir);
    }
}
