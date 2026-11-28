//! Zero-dependency native Rust shared library for QwenPaw hot paths (`cdylib` via `ctypes`).
//!
//! Exports:
//!   - `qp_redact_forms(text, packed_forms) -> *mut c_char` (`forms` separated by `\n`, or NUL-free control byte `\x1e`)
//!   - `qp_has_secret_shape(text) -> i32` (1 if ghp_/github_pat_/sk-/AKIA secret present, 0 otherwise)
//!   - `qp_jaccard_similarity(a, b) -> f64` (exact FNV-1a token Jaccard of `[a-z0-9]{2,}`)
//!   - `qp_estimate_tokens(text) -> i64` (`max(1, utf8_char_count / 3.6)` matching AGENTS.md section 7)
//!   - `qp_free_string(ptr)`

use std::ffi::{CStr, CString};
use std::os::raw::{c_char, c_double, c_int};

const REDACTED: &str = "[redacted]";

fn alloc_cstring(s: String) -> *mut c_char {
    match CString::new(s) {
        Ok(c) => c.into_raw(),
        Err(_) => CString::new("").unwrap().into_raw(),
    }
}

/// Free a string previously returned by `qp_*`.
#[no_mangle]
pub unsafe extern "C" fn qp_free_string(ptr: *mut c_char) {
    if !ptr.is_null() {
        drop(CString::from_raw(ptr));
    }
}

fn merge_ranges(text: &str, forms: &[&str]) -> Vec<(usize, usize)> {
    let mut ranges: Vec<(usize, usize)> = Vec::new();
    for &f in forms {
        if f.is_empty() {
            continue;
        }
        let mut start = 0usize;
        while start <= text.len() {
            match text[start..].find(f) {
                Some(rel) => {
                    let s = start + rel;
                    let e = s + f.len();
                    ranges.push((s, e));
                    // Advance to next UTF-8 codepoint boundary matching Python `start = i + 1`
                    if let Some(ch) = text[s..].chars().next() {
                        start = s + ch.len_utf8();
                    } else {
                        break;
                    }
                }
                None => break,
            }
        }
    }
    if ranges.is_empty() {
        return ranges;
    }
    ranges.sort_unstable_by(|a, b| a.0.cmp(&b.0).then_with(|| b.1.cmp(&a.1)));
    let mut merged: Vec<(usize, usize)> = Vec::with_capacity(ranges.len());
    for (s, e) in ranges {
        if let Some(last) = merged.last_mut() {
            if s <= last.1 {
                if e > last.1 {
                    last.1 = e;
                }
                continue;
            }
        }
        merged.push((s, e));
    }
    merged
}

/// Replace all exact occurrences of `\x1e`-delimited secret forms in `text` with `[redacted]`,
/// merging overlapping spans identically to `features/vault/redact.py`.
#[no_mangle]
pub unsafe extern "C" fn qp_redact_forms(
    text_ptr: *const c_char,
    forms_ptr: *const c_char,
) -> *mut c_char {
    if text_ptr.is_null() {
        return std::ptr::null_mut();
    }
    let text = match CStr::from_ptr(text_ptr).to_str() {
        Ok(s) => s,
        Err(_) => return std::ptr::null_mut(),
    };
    if text.is_empty() || forms_ptr.is_null() {
        return alloc_cstring(text.to_string());
    }
    let raw_forms = match CStr::from_ptr(forms_ptr).to_str() {
        Ok(s) => s,
        Err(_) => return alloc_cstring(text.to_string()),
    };
    if raw_forms.is_empty() {
        return alloc_cstring(text.to_string());
    }
    let forms: Vec<&str> = raw_forms.split('\x1e').filter(|f| !f.is_empty()).collect();
    if forms.is_empty() {
        return alloc_cstring(text.to_string());
    }
    let merged = merge_ranges(text, &forms);
    if merged.is_empty() {
        return alloc_cstring(text.to_string());
    }
    let mut out = String::with_capacity(text.len());
    let mut pos = 0usize;
    for (s, e) in merged {
        out.push_str(&text[pos..s]);
        out.push_str(REDACTED);
        pos = e;
    }
    out.push_str(&text[pos..]);
    alloc_cstring(out)
}

fn is_alnum_ascii(b: u8) -> bool {
    b.is_ascii_alphanumeric()
}

fn match_run_len(bytes: &[u8], idx: usize, allow_underscore: bool, upper_alnum_only: bool) -> usize {
    let mut n = 0usize;
    for &b in &bytes[idx..] {
        let ok = if upper_alnum_only {
            b.is_ascii_uppercase() || b.is_ascii_digit()
        } else if allow_underscore {
            is_alnum_ascii(b) || b == b'_'
        } else {
            is_alnum_ascii(b)
        };
        if !ok {
            break;
        }
        n += 1;
    }
    n
}

fn has_prefix_ci(bytes: &[u8], i: usize, pat: &[u8]) -> bool {
    if i + pat.len() > bytes.len() {
        return false;
    }
    bytes[i..i + pat.len()].eq_ignore_ascii_case(pat)
}

/// Fast single-pass secret-shape scanner (ghp_, github_pat_, sk-, AKIA, AWS-style keys).
#[no_mangle]
pub unsafe extern "C" fn qp_has_secret_shape(text_ptr: *const c_char) -> c_int {
    if text_ptr.is_null() {
        return 0;
    }
    let Ok(text) = CStr::from_ptr(text_ptr).to_str() else {
        return 0;
    };
    let b = text.as_bytes();
    let mut i = 0usize;
    while i < b.len() {
        let at_word_start = i == 0 || !is_alnum_ascii(b[i - 1]);
        if at_word_start {
            if has_prefix_ci(b, i, b"ghp_") && match_run_len(b, i + 4, false, false) >= 20 {
                return 1;
            }
            if has_prefix_ci(b, i, b"github_pat_") && match_run_len(b, i + 11, true, false) >= 20 {
                return 1;
            }
            if has_prefix_ci(b, i, b"sk-") && match_run_len(b, i + 3, false, false) >= 20 {
                return 1;
            }
            if i + 20 <= b.len()
                && &b[i..i + 4] == b"AKIA"
                && match_run_len(b, i + 4, false, true) >= 16
            {
                return 1;
            }
        }
        i += 1;
    }
    0
}

fn word_hashes(s: &str) -> Vec<u64> {
    let mut out = Vec::new();
    let mut hash: u64 = 0xcbf29ce484222325;
    let mut len = 0usize;
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() {
            let lb = b.to_ascii_lowercase();
            hash ^= lb as u64;
            hash = hash.wrapping_mul(0x100000001b3);
            len += 1;
        } else if len >= 2 {
            out.push(hash);
            hash = 0xcbf29ce484222325;
            len = 0;
        } else {
            hash = 0xcbf29ce484222325;
            len = 0;
        }
    }
    if len >= 2 {
        out.push(hash);
    }
    out.sort_unstable();
    out.dedup();
    out
}

/// Native FNV-1a token Jaccard similarity across `[a-z0-9]{2,}` without heap String sets.
#[no_mangle]
pub unsafe extern "C" fn qp_jaccard_similarity(
    a_ptr: *const c_char,
    b_ptr: *const c_char,
) -> c_double {
    if a_ptr.is_null() || b_ptr.is_null() {
        return 0.0;
    }
    let (Ok(a), Ok(b)) = (CStr::from_ptr(a_ptr).to_str(), CStr::from_ptr(b_ptr).to_str()) else {
        return 0.0;
    };
    let ha = word_hashes(a);
    let hb = word_hashes(b);
    if ha.is_empty() || hb.is_empty() {
        return 0.0;
    }
    let (mut ia, mut ib, mut inter) = (0usize, 0usize, 0usize);
    while ia < ha.len() && ib < hb.len() {
        match ha[ia].cmp(&hb[ib]) {
            std::cmp::Ordering::Equal => {
                inter += 1;
                ia += 1;
                ib += 1;
            }
            std::cmp::Ordering::Less => ia += 1,
            std::cmp::Ordering::Greater => ib += 1,
        }
    }
    let union = ha.len() + hb.len() - inter;
    if union == 0 {
        0.0
    } else {
        inter as f64 / union as f64
    }
}

/// Token estimate mirroring `facts.estimate_tokens`: `max(1, floor(chars / 3.6))`.
#[no_mangle]
pub unsafe extern "C" fn qp_estimate_tokens(text_ptr: *const c_char) -> i64 {
    if text_ptr.is_null() {
        return 0;
    }
    let Ok(s) = CStr::from_ptr(text_ptr).to_str() else {
        return 0;
    };
    if s.is_empty() {
        return 0;
    }
    let count = s.chars().count() as f64;
    let est = (count / 3.6) as i64;
    est.max(1)
}
