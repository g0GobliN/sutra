//! The Rust port of `language.py`.
//!
//! The original builds three patterns the `regex` crate cannot express as written: the phrase
//! alternation is wrapped in a lookbehind/lookahead pair of Python `\w` guards, the
//! duplicate-word search uses a backreference, and the sentence split uses a lookbehind.
//! Each is replaced here by an explicit scanner over `char` slices. The guards are not the
//! crate's `\w`: Python matches `str.isalnum()` or `_`, so a combining mark (which `\w` in
//! Rust's Unicode tables includes) is *not* a word character there. `\s` and `str.strip()`
//! likewise include `\x1c`-`\x1f`, which Rust's `White_Space` does not. Both differences are
//! pinned by the recordings in `cases.jsonl`.
//!
//! `_phrase` indexes its replacement table with `match.group(0).lower()`. A non-ASCII
//! character that Python's case-insensitive match accepts for an ASCII letter (e.g. `ſ` for
//! `s`, `İ` for `i`) therefore raises `KeyError` in the original; this port returns the same
//! error rather than inventing a replacement.

#![forbid(unsafe_code)]

use serde_json::{Value, json};
use std::collections::HashSet;
use std::sync::OnceLock;

/// The replacement table, in source order (longest phrase first at a given position).
const PHRASES: &[(&str, &str)] = &[
    ("due to the fact that", "because"),
    ("in light of the fact that", "because"),
    ("owing to the fact that", "because"),
    ("because of the fact that", "because"),
    ("notwithstanding the fact that", "although"),
    ("in spite of the fact that", "although"),
    ("despite the fact that", "although"),
    ("for the reason that", "because"),
    ("in the majority of cases", "usually"),
    ("the vast majority of", "most"),
    ("a significant number of", "many"),
    ("in close proximity to", "near"),
    ("with the exception of", "except"),
    ("in the absence of", "without"),
    ("in conjunction with", "with"),
    ("with the aim of", "to"),
    ("conduct an investigation into", "investigate"),
    ("perform an analysis of", "analyze"),
    ("take into consideration", "consider"),
    ("give consideration to", "consider"),
    ("in such a way that", "so that"),
    ("at the present time", "now"),
    ("at this point in time", "now"),
    ("in the near future", "soon"),
    ("on the other hand", "however"),
    ("as a result of", "from"),
    ("with regard to", "about"),
    ("with respect to", "about"),
    ("in relation to", "about"),
    ("for the purpose of", "to"),
    ("in the event that", "if"),
    ("in order that", "so"),
    ("in order to", "to"),
    ("has the ability to", "can"),
    ("have the ability to", "can"),
    ("will be able to", "can"),
    ("is able to", "can"),
    ("is going to", "will"),
    ("are going to", "will"),
    ("make use of", "use"),
    ("make a decision", "decide"),
    ("provide assistance", "help"),
    ("a large number of", "many"),
    ("a small number of", "few"),
    ("a majority of", "most"),
    ("a number of", "some"),
    ("on a regular basis", "regularly"),
    ("on account of", "because of"),
    ("by means of", "via"),
    ("prior to", "before"),
    ("subsequent to", "after"),
    ("so as to", "to"),
    ("as well as", "and"),
    ("for this reason", "so"),
    ("in the process of", ""),
    ("it should be noted that", ""),
    ("it is important to note that", ""),
    ("please note that", ""),
    ("as a matter of fact", ""),
    ("could you please", ""),
    ("i would like you to", ""),
    ("the fact that", "that"),
    ("kindly", ""),
    ("please", ""),
    ("basically", ""),
    ("actually", ""),
];

/// Subordination rewrites, applied in order; pattern 1 must run before pattern 4.
const SUBORDINATE: &[(&str, &str)] = &[
    ("which means that", ", meaning "),
    ("and that means", ", so "),
    ("which is why", ", so "),
    ("which means", ", meaning "),
];

/// A line carrying any of these is not prose.
const CODE_HINTS: &[&str] = &[
    "\"", "'", "`", "${", "{{", "}}", "{", "}", ";", "=", "\t", "->", "::",
];

const MARKER_PREFIX: &str = "[sutra:";
const MAX_BYTES: usize = 64 * 1024;
const MIN_DUPLICATE_SENTENCE: usize = 32;

/// Python's `\s`: Unicode whitespace plus the four information separators Rust omits.
pub(crate) fn py_is_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

/// Python's `\w`: `str.isalnum()` or `_`. Unlike Rust's Unicode `\w` this excludes marks.
pub(crate) fn py_is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// `str.strip()` with no argument.
pub(crate) fn py_trim(text: &str) -> &str {
    text.trim_matches(py_is_space)
}

/// `str.strip(" ")`, which removes ASCII spaces only.
fn py_trim_spaces(text: &str) -> &str {
    text.trim_matches(' ')
}

/// One character of a case-insensitive literal match, using the same relation Python's
/// `re.IGNORECASE` does: an ASCII pattern letter matches when either simple lowercase or
/// simple uppercase agrees. The four non-ASCII letters whose simple case maps into ASCII are
/// the only extras. (`to_lowercase` is not used here because for `İ` it returns two chars.)
pub(crate) fn ci_eq(pattern: char, text: char) -> bool {
    if pattern.is_ascii_alphabetic() {
        if text.is_ascii() {
            return text.eq_ignore_ascii_case(&pattern);
        }
        return match text {
            '\u{017f}' => pattern.eq_ignore_ascii_case(&'s'), // ſ
            '\u{212a}' => pattern.eq_ignore_ascii_case(&'k'), // K (Kelvin sign)
            '\u{0130}' => pattern.eq_ignore_ascii_case(&'i'), // İ
            '\u{0131}' => pattern.eq_ignore_ascii_case(&'i'), // ı
            _ => false,
        };
    }
    pattern == text
}

fn ci_starts_with(chars: &[char], at: usize, pattern: &str) -> bool {
    if at + pattern.len() > chars.len() {
        return false;
    }
    pattern
        .chars()
        .zip(&chars[at..at + pattern.len()])
        .all(|(p, c)| ci_eq(p, *c))
}

/// Phrase indices bucketed by their first ASCII letter. Every phrase in the
/// table is lowercase ASCII, so an ordinary ASCII character can only match
/// one bucket; the full table is scanned only for a non-ASCII first character
/// (whose `re.IGNORECASE` equivalence can still match an ASCII letter).
fn phrase_index() -> &'static [Vec<usize>; 26] {
    static INDEX: OnceLock<[Vec<usize>; 26]> = OnceLock::new();
    INDEX.get_or_init(|| {
        let mut buckets: [Vec<usize>; 26] = std::array::from_fn(|_| Vec::new());
        for (index, (phrase, _)) in PHRASES.iter().enumerate() {
            let first = phrase.as_bytes()[0];
            debug_assert!(first.is_ascii_lowercase());
            buckets[(first - b'a') as usize].push(index);
        }
        buckets
    })
}

/// The longest table phrase matching at `at` with both `\w` guards satisfied. Sorting the
/// alternation by length and letting the engine backtrack a failing lookahead is equivalent
/// to taking the longest phrase whose trailing guard also holds.
fn match_phrase(chars: &[char], at: usize) -> Option<(&'static str, &'static str)> {
    if at > 0 {
        let previous = chars[at - 1];
        if py_is_word(previous) || previous == '-' {
            return None;
        }
    }
    let first = chars[at];
    let mut best: Option<(&'static str, &'static str)> = None;
    let mut best_len = 0;
    let check = |index: usize, best: &mut Option<(&'static str, &'static str)>, best_len: &mut usize| {
        let (phrase, replacement) = PHRASES[index];
        let len = phrase.len();
        if len <= *best_len || !ci_starts_with(chars, at, phrase) {
            return;
        }
        let after = at + len;
        if after < chars.len() {
            let next = chars[after];
            if py_is_word(next) || next == '-' {
                return;
            }
        }
        *best = Some((phrase, replacement));
        *best_len = len;
    };
    if first.is_ascii_alphabetic() {
        let bucket = &phrase_index()[(first.to_ascii_lowercase() as u8 - b'a') as usize];
        for &index in bucket {
            check(index, &mut best, &mut best_len);
        }
    } else if !first.is_ascii() {
        for index in 0..PHRASES.len() {
            check(index, &mut best, &mut best_len);
        }
    }
    best
}

fn phrase_replacement(key: &str) -> Option<&'static str> {
    PHRASES
        .iter()
        .find(|(phrase, _)| *phrase == key)
        .map(|(_, replacement)| *replacement)
}

/// `_keep_case`: the replacement inherits the matched text's starting capital.
fn keep_case(original: &str, replacement: &str) -> String {
    let capitalise = original.chars().next().is_some_and(|c| c.is_uppercase());
    if !capitalise {
        return replacement.to_string();
    }
    let mut chars = replacement.chars();
    let Some(first) = chars.next() else {
        return String::new();
    };
    format!("{}{}", first.to_ascii_uppercase(), chars.as_str())
}

/// One pass of `_COMPILED.sub(_phrase, ...)`.
fn phrase_sub(text: &str) -> Result<String, String> {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if let Some((phrase, replacement)) = match_phrase(&chars, i) {
            let matched: String = chars[i..i + phrase.len()].iter().collect();
            if matched.is_ascii() {
                out.push_str(&keep_case(&matched, replacement));
            } else {
                // A non-ASCII character Python's IGNORECASE accepts for an
                // ASCII letter can lower to a key outside the table.
                let key = matched.to_lowercase();
                let resolved = phrase_replacement(&key)
                    .ok_or_else(|| format!("KeyError: {key}"))?;
                out.push_str(&keep_case(&matched, resolved));
            }
            i += phrase.len();
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    Ok(out)
}

/// `,\s+<kind>\s+` replaced with `replacement`, all occurrences.
fn sub_subordinate(text: &str, kind: &str, replacement: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let len = chars.len();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < len {
        if chars[i] == ',' {
            let mut after_spaces = i + 1;
            while after_spaces < len && py_is_space(chars[after_spaces]) {
                after_spaces += 1;
            }
            if after_spaces > i + 1 && ci_starts_with(&chars, after_spaces, kind) {
                let mut after_kind = after_spaces + kind.len();
                if after_kind < len && py_is_space(chars[after_kind]) {
                    while after_kind < len && py_is_space(chars[after_kind]) {
                        after_kind += 1;
                    }
                    out.push_str(replacement);
                    i = after_kind;
                    continue;
                }
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// `^(?:also\s+|pls\s+)?(?:note|remember|keep in mind|bear in mind|be aware)\s+that\s+`
fn strip_opener(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let len = chars.len();
    let mut start = 0;
    for prefix in ["also", "pls"] {
        if ci_starts_with(&chars, 0, prefix) {
            let mut after = prefix.len();
            if after < len && py_is_space(chars[after]) {
                while after < len && py_is_space(chars[after]) {
                    after += 1;
                }
                start = after;
                break;
            }
        }
    }
    for verb in [
        "note",
        "remember",
        "keep in mind",
        "bear in mind",
        "be aware",
    ] {
        if !ci_starts_with(&chars, start, verb) {
            continue;
        }
        let mut after = start + verb.len();
        if after >= len || !py_is_space(chars[after]) {
            continue;
        }
        while after < len && py_is_space(chars[after]) {
            after += 1;
        }
        if !ci_starts_with(&chars, after, "that") {
            continue;
        }
        let mut end = after + 4;
        if end >= len || !py_is_space(chars[end]) {
            continue;
        }
        while end < len && py_is_space(chars[end]) {
            end += 1;
        }
        return chars[end..].iter().collect();
    }
    text.to_string()
}

fn is_word_start(chars: &[char], i: usize) -> bool {
    if !chars[i].is_ascii_alphabetic() {
        return false;
    }
    i == 0 || !py_is_word(chars[i - 1])
}

/// `\b([A-Za-z][A-Za-z'-]{1,})\s+\1\b`: `Some((word_end, repeat_end))` for one collapsed pair.
fn repeated_word(chars: &[char], i: usize) -> Option<(usize, usize)> {
    let len = chars.len();
    let mut word_end = i + 1;
    while word_end < len
        && (chars[word_end].is_ascii_alphabetic()
            || chars[word_end] == '\''
            || chars[word_end] == '-')
    {
        word_end += 1;
    }
    if word_end == i + 1 {
        return None;
    }
    let mut repeat = word_end;
    while repeat < len && py_is_space(chars[repeat]) {
        repeat += 1;
    }
    if repeat == word_end {
        return None;
    }
    let word_len = word_end - i;
    if repeat + word_len > len {
        return None;
    }
    for offset in 0..word_len {
        if !chars[repeat + offset].eq_ignore_ascii_case(&chars[i + offset]) {
            return None;
        }
    }
    let after = repeat + word_len;
    if after < len && py_is_word(chars[after]) {
        return None;
    }
    Some((word_end, after))
}

fn dedupe_words(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if let Some((word_end, repeat_end)) = is_word_start(&chars, i)
            .then(|| repeated_word(&chars, i)).flatten()
        {
            out.extend(chars[i..word_end].iter());
            i = repeat_end;
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// `(?<=[.!?])\s+` split.
pub(crate) fn split_sentences(chars: &[char]) -> Vec<String> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut i = 0;
    while i < chars.len() {
        if i > 0 && py_is_space(chars[i]) && matches!(chars[i - 1], '.' | '!' | '?') {
            out.push(chars[start..i].iter().collect());
            let mut after = i;
            while after < chars.len() && py_is_space(chars[after]) {
                after += 1;
            }
            start = after;
            i = after;
        } else {
            i += 1;
        }
    }
    out.push(chars[start..].iter().collect());
    out
}

fn dedupe_sentences(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let sentences = split_sentences(&chars);
    if sentences.len() < 2 {
        return text.to_string();
    }
    let mut seen: HashSet<String> = HashSet::new();
    let mut kept: Vec<&str> = Vec::new();
    let mut changed = false;
    for sentence in &sentences {
        let key = py_trim(sentence);
        let long_enough = key.chars().count() >= MIN_DUPLICATE_SENTENCE;
        if long_enough && seen.contains(key) {
            changed = true;
            continue;
        }
        if long_enough {
            seen.insert(key.to_string());
        }
        kept.push(sentence);
    }
    if !changed {
        return text.to_string();
    }
    kept.join(" ")
}

/// `re.sub(r" {2,}", " ", text).strip(" ")`.
fn squeeze(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut previous_space = false;
    for c in text.chars() {
        if c == ' ' && previous_space {
            continue;
        }
        previous_space = c == ' ';
        out.push(c);
    }
    out.trim_matches(' ').to_string()
}

fn rewrite(text: &str) -> Result<String, String> {
    let mut out = text.to_string();
    for _ in 0..3 {
        let rewritten = phrase_sub(&out)?;
        if rewritten == out {
            break;
        }
        out = rewritten;
    }
    for &(kind, replacement) in SUBORDINATE {
        out = sub_subordinate(&out, kind, replacement);
    }
    out = strip_opener(&out);
    out = dedupe_words(&out);
    out = dedupe_sentences(&out);
    Ok(squeeze(&out))
}

fn rewrite_line(text: &str) -> Result<String, String> {
    let capitalised_start = text.chars().next().is_some_and(|c| c.is_uppercase());
    let mut out = rewrite(text)?;
    let lowercase_start = out.chars().next().filter(|c| c.is_lowercase());
    if let Some(first) = lowercase_start.filter(|_| capitalised_start) {
        let rest = &out[first.len_utf8()..];
        out = format!("{}{rest}", first.to_uppercase());
    }
    Ok(out)
}

fn is_fence_marker(line: &str) -> Option<&'static str> {
    let marker: String = py_trim(line).chars().take(3).collect();
    match marker.as_str() {
        "```" => Some("```"),
        "~~~" => Some("~~~"),
        _ => None,
    }
}

/// Port of `compress_line` (`language.py:227`).
pub fn compress_line(line: String) -> Result<String, String> {
    let stripped = py_trim(&line);
    if stripped.is_empty() || stripped.starts_with(MARKER_PREFIX) {
        return Ok(line);
    }
    if CODE_HINTS.iter().any(|hint| line.contains(hint)) {
        return Ok(line);
    }
    let trimmed_start = line.trim_start_matches(' ');
    let indent = &line[..line.len() - trimmed_start.len()];
    let out = rewrite_line(py_trim_spaces(&line))?;
    if out.is_empty() {
        return Ok(line);
    }
    Ok(format!("{indent}{out}"))
}

/// Port of `compress_text` (`language.py:241`).
pub fn compress_text(text: String) -> Result<String, String> {
    if text.len() > MAX_BYTES {
        return Ok(text);
    }
    let mut lines: Vec<String> = Vec::new();
    let mut fence: Option<&'static str> = None;
    for line in text.split('\n') {
        if let Some(marker) = fence.is_none().then(|| is_fence_marker(line)).flatten() {
            fence = Some(marker);
            lines.push(line.to_string());
            continue;
        }
        if let Some(open) = fence {
            lines.push(line.to_string());
            if py_trim(line).starts_with(open) {
                fence = None;
            }
            continue;
        }
        lines.push(compress_line(line.to_string())?);
    }
    Ok(lines.join("\n"))
}

/// Port of `compress_tool_description` (`language.py:262`).
pub fn compress_tool_description(text: String) -> Result<String, String> {
    if text.is_empty() || text.len() > MAX_BYTES {
        // ``language.py`` publishes the same limit for descriptions, so an
        // oversized one is returned untouched on both paths.
        return Ok(text);
    }
    let mut lines: Vec<String> = Vec::new();
    let mut fence: Option<&'static str> = None;
    for line in text.split('\n') {
        if let Some(marker) = fence.is_none().then(|| is_fence_marker(line)).flatten() {
            fence = Some(marker);
            lines.push(line.to_string());
            continue;
        }
        if let Some(open) = fence {
            lines.push(line.to_string());
            if py_trim(line).starts_with(open) {
                fence = None;
            }
            continue;
        }
        if line.contains("${") || line.contains("{{") || line.contains("}}") || line.contains('`') {
            lines.push(line.to_string());
            continue;
        }
        let out = rewrite_line(py_trim_spaces(line))?;
        lines.push(if out.is_empty() {
            line.to_string()
        } else {
            out
        });
    }
    Ok(lines.join("\n"))
}

/// Port of `phrases` (`language.py:295`): the replacement table as a tuple of tuples.
pub fn phrases() -> Result<Value, String> {
    let pairs: Vec<Value> = PHRASES
        .iter()
        .map(|(phrase, replacement)| json!({"$tuple": [phrase, replacement]}))
        .collect();
    Ok(json!({"$tuple": pairs}))
}
