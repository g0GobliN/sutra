//! Validate edits to visible text after elision. Keep the Python reference's
//! overlap priority, duplicate counts, and separate numeric-count contract.
use crate::chars::is_word;
use regex::Regex;
use std::collections::HashMap;
use std::sync::OnceLock;

// Ordering resolves ties at the same offset, matching PROTECTED_KINDS.
#[derive(Clone, Copy, Eq, Hash, Ord, PartialEq, PartialOrd)]
enum Kind {
    Fence,
    Inline,
    Url,
    Path,
    Command,
    Negation,
    Security,
    Error,
    Identifier,
    Number,
}

use Kind::*;

fn patterns() -> &'static [(Kind, Regex)] {
    static PATTERNS: OnceLock<Vec<(Kind, Regex)>> = OnceLock::new();
    PATTERNS.get_or_init(|| [
        (Fence, r"(?s)```[^\n]*\n.*?(?:```|\z)|~~~[^\n]*\n.*?(?:~~~|\z)"),
        (Inline, r"`[^`\n]+`"),
        (Url, r#"(?i)\b(?:https?|ftp|ssh|git)://[^\s<>"'`]+|\bgit@[\w.\-]+:[\w./\-]+|\bwww\.[\w.\-]+\.[a-z]{2,}[^\s<>"'`]*"#),
        // Capture the body separately from the preceding boundary. Rust's
        // regex engine does not implement negative lookbehind.
        (Path, r"(?:\A|[^\w/])((?:~|\.{1,2})?/(?:[\w.\-]+/)*[\w.\-]+|(?:[\w.\-]+/)+[\w.\-]+\.[A-Za-z0-9]{1,8}\b)|(?:\A|\W)([A-Za-z]:\\(?:[\w.\- ]+\\)*[\w.\-]+)"),
        (Command, r"(?m)^[ \t]*(?:\$|>|#|PS>)[ \t]+\S.*$"),
        (Negation, r"(?i)\b(not|never|no|none|without|cannot|can't|won't|don't|doesn't|isn't|aren't|except|avoid|neither|nor|must\s+not|should\s+not|do\s+not|does\s+not)\b|\b(password|passwd|secret|token|credential|api[_-]?key|access[_-]?key|bearer|authorization|cookie|session[_-]?id|private[_-]?key|chmod|chown|sudo|ssh-rsa)\b|\b(error|exception|traceback|fatal|panic|failed|failure|denied|refused|timeout|timed\s+out|segfault|abort(?:ed)?)\b"),
        (Identifier, r"\b[A-Za-z_][A-Za-z0-9]*_[A-Za-z0-9_]+\b|\b[a-z][a-z0-9]*[A-Z][A-Za-z0-9]*\b|\b[A-Z][A-Za-z0-9]*[A-Z][A-Za-z0-9]*\b|\b\w+(?:\.\w+)+\b"),
        (Number, r"(?:\A|[^\w.])(-?\d+(?:[.,]\d+)*\b)"),
    ].into_iter().map(|(kind, p)| (kind, Regex::new(p).expect("protected span pattern"))).collect())
}

fn canonical(text: &str) -> Option<String> {
    static WORD: OnceLock<Regex> = OnceLock::new();
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        // Decline inputs where Rust and Python can disagree on boundaries,
        // case folding or whitespace. Never treat an unknown as a pass.
        if matches!(c, '\u{1c}'..='\u{1f}' | 'İ' | 'ı')
            || (!c.is_ascii()
                && c != '·'
                && WORD
                    .get_or_init(|| Regex::new(r"\w").unwrap())
                    .is_match(c.encode_utf8(&mut [0; 4]))
                    != is_word(c))
        {
            return None;
        }
        if matches!(c, ' ' | '\t') {
            if !out.ends_with(' ') {
                out.push(' ');
            }
        } else {
            out.push(c);
        }
    }
    Some(out)
}

#[derive(Default)]
struct Inventory<'a> {
    strict: HashMap<(Kind, &'a str), usize>,
    numbers: usize,
}

fn inventory(text: &str) -> Inventory<'_> {
    let mut found = Vec::new();
    let mut add = |kind, m: regex::Match<'_>| {
        if m.len() <= 4000 || m.as_str().chars().count() <= 4000 {
            found.push((m.start(), kind, m.end()));
        }
    };
    for &(kind, ref re) in patterns() {
        match kind {
            Fence if !text.contains('\n') => continue,
            Url if !["://", "git@", "www."].iter().any(|lit| text.contains(lit)) => continue,
            Path if !text.contains(['/', '\\']) => continue,
            Path => {
                let mut pos = 0;
                while let Some(groups) = re.captures_at(text, pos) {
                    let m = groups.get(1).or_else(|| groups.get(2)).unwrap();
                    add(Path, m);
                    // A final punctuation byte can be the next left boundary.
                    pos = m.end() - usize::from(m.as_str().ends_with(['.', '-']));
                }
            }
            // One combined pattern scans all three keyword families.
            Negation => {
                for groups in re.captures_iter(text) {
                    let kind = if groups.get(1).is_some() {
                        Negation
                    } else if groups.get(2).is_some() {
                        Security
                    } else {
                        Error
                    };
                    add(kind, groups.get(0).unwrap());
                }
            }
            Number => {
                for groups in re.captures_iter(text) {
                    add(Number, groups.get(1).unwrap());
                }
            }
            _ => {
                for m in re.find_iter(text) {
                    add(kind, m);
                }
            }
        }
    }
    found.sort_unstable();
    let mut inventory = Inventory::default();
    let mut cursor = 0;
    for (start, kind, end) in found {
        if start < cursor {
            continue;
        }
        cursor = end;
        if kind == Number {
            inventory.numbers += 1;
        } else {
            *inventory
                .strict
                .entry((kind, &text[start..end]))
                .or_default() += 1;
        }
    }
    inventory
}

/// None delegates to the compatibility validator. A rejection also lets
/// Python compute its full list of diagnostic reasons.
pub fn preserved(original: &str, candidate: &str) -> Option<bool> {
    if candidate.is_empty() || candidate.chars().count() > original.chars().count() {
        return Some(false);
    }
    if candidate == original {
        return Some(true);
    }
    let before = canonical(original)?;
    let after = canonical(candidate)?;
    let left = inventory(&before);
    let right = inventory(&after);
    Some(
        left.numbers <= right.numbers
            && left
                .strict
                .iter()
                .all(|(key, n)| right.strict.get(key).unwrap_or(&0) >= n),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_multiplicity_and_canonical_spaces() {
        assert_eq!(preserved("error error", "error"), Some(false));
        assert_eq!(preserved("1 2 3", "1 2"), Some(false));
        assert_eq!(preserved("1 2", "2 3"), Some(true));
        assert_eq!(preserved("    $ echo  1", "  $ echo 1"), Some(true));
        assert_eq!(preserved("`keep  this`", "`drop`"), Some(false));
        assert_eq!(preserved("e\u{301}  1", "x"), None);
    }

    #[test]
    fn every_kind_can_block_a_rewrite() {
        for token in [
            "```txt\nbody\n```",
            "`x`",
            "https://example.org",
            "src/foo.py",
            r"C:\app\config",
            "/etc/config",
            "$ echo x",
            "not",
            "private_key",
            "error",
            "getUser",
            "123",
            "timeout",
            "do not",
            "42.1",
            "雪.txt",
        ] {
            assert_eq!(preserved(token, "x"), Some(false), "{token}");
        }
    }
}
