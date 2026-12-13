//! Workbench's local protocol and append-only journal. No interpreter or networking.
pub mod journal;
pub mod protocol;
pub mod snapshot;
mod strict;

use journal::Journal;
use protocol::{Action, Phase};
use serde_json::json;
use std::ffi::{c_char, CString, OsStr};
use std::os::unix::ffi::OsStrExt;
use std::panic::catch_unwind;
use std::path::Path;
use std::slice;
use std::sync::LazyLock;

#[no_mangle]
pub extern "C" fn arboris_research_abi() -> u32 {
    1
}

#[no_mangle]
pub extern "C" fn arboris_research_contract() -> *const c_char {
    static CONTRACT: LazyLock<CString> = LazyLock::new(|| {
        let finished = ["completed", "failed", "stale", "cancelled"];
        let terminal = [&finished[..], &["rejected", "aborted"]].concat();
        let unsuccessful: Vec<_> = terminal
            .iter()
            .copied()
            .filter(|s| *s != "completed")
            .collect();
        let mut actions = json!({
            "awaiting_confirmation": ["review_in_workbench"],
            "completed": ["inspect_evidence_in_workbench"]
        });
        for status in unsuccessful.iter().copied().chain(["refused"]) {
            actions[status] = json!(["inspect_failure_in_workbench"]);
        }
        let recoverable = ["submitted", "running", "recovering"];
        let next = |states: &[&'static str]| [&finished[..], states].concat();
        let contract = json!({
            "journal_views":snapshot::VIEWS, "version": protocol::VERSION, "identity": protocol::identity(), "line_limit": protocol::LIMIT,
            "final":finished, "terminal":terminal, "unsuccessful":unsuccessful, "recoverable":recoverable,
            "next_actions": actions, "transitions":{
                "pending": next(&recoverable),
                "submitted": next(&["running", "recovering"]),
                "running": next(&["recovering"]),
                "recovering": next(&["submitted", "running"])
            }
        });
        CString::new(contract.to_string()).expect("JSON escapes NUL bytes")
    });
    CONTRACT.as_ptr()
}

type Emit = extern "C" fn(i32, *const u8, usize);

/// # Safety
/// The line is readable for n bytes. Phase is a writable byte unique to this
/// connection. The callback copies its borrowed output before returning.
#[no_mangle]
pub unsafe extern "C" fn arboris_rpc(
    phase: *mut u8,
    expected: u64,
    line: *const u8,
    n: usize,
    emit: Emit,
) -> i32 {
    if phase.is_null() || line.is_null() || n > isize::MAX as usize {
        return -1;
    }
    catch_unwind(|| {
        let bytes = slice::from_raw_parts(line, n);
        let command = if expected == 0 {
            let mut state = match *phase {
                0 => Phase::Start,
                1 => Phase::Negotiated,
                2 => Phase::Ready,
                _ => return -1,
            };
            let command = state.receive(bytes);
            *phase = state as u8;
            command
        } else {
            protocol::response(expected, bytes)
        };
        match command {
            Action::Ignore => 0,
            Action::Reply(value) => {
                let mut out = value.to_string();
                out.push('\n');
                emit(1, out.as_ptr(), out.len());
                1
            }
            Action::List => 2,
            Action::Call => 3,
            Action::Result => 4,
            Action::Error(text) => {
                emit(5, text.as_ptr(), text.len());
                5
            }
        }
    })
    .unwrap_or(-1)
}

fn errno(error: std::io::Error) -> i32 {
    if error.kind() == std::io::ErrorKind::InvalidData {
        return -2;
    }
    error.raw_os_error().unwrap_or(-1)
}

/// # Safety
/// The path is readable for n bytes. The callback copies borrowed bytes before returning.
/// No fields are emitted for an absent row. A row always comes with its review flag.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_latest(
    path: *const u8,
    n: usize,
    kind: usize,
    emit: Emit,
) -> i32 {
    let Some(kind) = snapshot::VIEWS.get(kind) else {
        return -1;
    };
    if path.is_null() || n > isize::MAX as usize {
        return -1;
    }
    catch_unwind(|| {
        let path = Path::new(OsStr::from_bytes(slice::from_raw_parts(path, n)));
        let file = match std::fs::File::open(path) {
            Ok(file) => file,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return 0,
            Err(e) => return errno(e),
        };
        let result = match snapshot::latest(std::io::BufReader::new(file), kind) {
            Ok(result) => result,
            Err(e) => return errno(e),
        };
        if !result.row.is_empty() {
            emit(0, result.row.as_ptr(), result.row.len());
            let review = result.review.as_deref().unwrap_or("");
            emit(1, review.as_ptr(), review.len());
        }
        0
    })
    .unwrap_or(-1)
}

/// # Safety
/// The path is readable for n bytes. out is writable and receives one owned handle on success.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_open(
    path: *const u8,
    n: usize,
    out: *mut *mut Journal,
) -> i32 {
    if path.is_null() || out.is_null() || !out.is_aligned() || n > isize::MAX as usize {
        return -1;
    }
    catch_unwind(|| {
        let file = Path::new(OsStr::from_bytes(slice::from_raw_parts(path, n)));
        match Journal::open(file) {
            Ok(j) => {
                *out = Box::into_raw(Box::new(j));
                0
            }
            Err(e) => errno(e),
        }
    })
    .unwrap_or(-1)
}

/// # Safety
/// handle is exclusively held, live, and produced by arboris_journal_open.
/// data is a single serialized record readable for n bytes.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_publish(
    handle: *mut Journal,
    data: *const u8,
    n: usize,
) -> i32 {
    if handle.is_null() || !handle.is_aligned() || data.is_null() || n > isize::MAX as usize {
        return -1;
    }
    catch_unwind(|| match (*handle).publish(slice::from_raw_parts(data, n)) {
        Ok(()) => 0,
        Err(e) => errno(e),
    })
    .unwrap_or(-1)
}

/// # Safety
/// Release each successful open once, after all uses of the handle have ended.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_close(handle: *mut Journal) {
    if !handle.is_null() {
        drop(Box::from_raw(handle))
    }
}
