//! Workbench's local protocol and append-only journal. No interpreter or networking.
pub mod journal;
pub mod protocol;
pub mod snapshot;
mod strict;

use journal::Journal;
use protocol::{Action, Phase};
use serde_json::json;
use std::ffi::{c_char, CString, OsStr};
use std::os::fd::BorrowedFd;
use std::os::unix::ffi::OsStrExt;
use std::panic::catch_unwind;
use std::path::Path;
use std::slice;
use std::sync::LazyLock;

#[no_mangle]
pub extern "C" fn arboris_research_abi() -> u32 {
    2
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
/// ABI 2 emits a typed stream for list, call and result. Replies remain JSON.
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
        let output = |kind, bytes: &[u8]| {
            emit(kind, bytes.as_ptr(), bytes.len());
            kind
        };
        match command {
            Action::Ignore => 0,
            Action::Reply(value) => {
                let mut out = value.to_string();
                out.push('\n');
                output(1, out.as_bytes())
            }
            Action::List(frame) => output(2, &frame),
            Action::Call(frame) => output(3, &frame),
            Action::Result(frame) => output(4, &frame),
            Action::Error(text) => output(5, text.as_bytes()),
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
        let file = match journal::reader(path) {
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
    persist(handle, data, n, Journal::publish)
}

/// # Safety
/// Same exclusive journal handle and borrowed record requirements as arboris_journal_publish.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_publish_batch(
    handle: *mut Journal,
    data: *const u8,
    n: usize,
) -> i32 {
    persist(handle, data, n, Journal::publish_batch)
}

/// # Safety
/// Same exclusive journal handle and borrowed record requirements as arboris_journal_publish.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_append_event(
    handle: *mut Journal,
    data: *const u8,
    n: usize,
) -> i32 {
    persist(handle, data, n, Journal::append_event)
}

/// # Safety
/// The caller holds the exclusive journal lock and a live read/append descriptor.
/// data points to n readable bytes for this call.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_append_locked(
    fd: i32,
    start: u64,
    limit: u64,
    data: *const u8,
    n: usize,
) -> i32 {
    if fd < 0 || data.is_null() || n > isize::MAX as usize {
        return -1;
    }
    catch_unwind(|| {
        let result = BorrowedFd::borrow_raw(fd)
            .try_clone_to_owned()
            .and_then(|copy| {
                journal::append_locked(
                    &mut copy.into(),
                    start,
                    limit,
                    slice::from_raw_parts(data, n),
                )
            });
        publication_status(result)
    })
    .unwrap_or(-1)
}

fn publication_status(result: std::io::Result<bool>) -> i32 {
    match result {
        Ok(true) => 0,
        Ok(false) => -3,
        Err(e) => errno(e),
    }
}

unsafe fn persist(
    handle: *mut Journal,
    data: *const u8,
    n: usize,
    publish: fn(&mut Journal, &[u8]) -> std::io::Result<bool>,
) -> i32 {
    if handle.is_null() || !handle.is_aligned() || data.is_null() || n > isize::MAX as usize {
        return -1;
    }
    catch_unwind(|| publication_status(publish(&mut *handle, slice::from_raw_parts(data, n))))
        .unwrap_or(-1)
}

/// # Safety
/// The borrowed input must be readable for n bytes.
#[no_mangle]
pub unsafe extern "C" fn arboris_interrupted_event(data: *const u8, n: usize) -> bool {
    if data.is_null() || n > isize::MAX as usize {
        return false;
    }
    catch_unwind(|| journal::interrupted_event(slice::from_raw_parts(data, n))).unwrap_or(false)
}

/// # Safety
/// Release each successful open once, after all uses of the handle have ended.
#[no_mangle]
pub unsafe extern "C" fn arboris_journal_close(handle: *mut Journal) {
    if !handle.is_null() {
        drop(Box::from_raw(handle))
    }
}
