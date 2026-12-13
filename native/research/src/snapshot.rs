//! Select an operation or a review from one immutable journal generation.
//! Only the chosen original bytes cross the host boundary.
use serde::Deserialize;
use std::io::{self, BufRead, ErrorKind};

pub const VIEWS: &[&str] = &["state", "revision", "confirmation", "decision", "admission"];

#[derive(Deserialize)]
struct Header {
    record_type: Option<String>,
    #[serde(default = "pending")]
    status: String,
    revision: Option<u64>,
    fingerprint: Option<String>,
}

fn pending() -> String {
    "pending".into()
}

#[derive(Default)]
pub struct Snapshot {
    pub row: Vec<u8>,
    pub review: Option<String>,
}

pub fn latest(mut input: impl BufRead, kind: &str) -> io::Result<Snapshot> {
    let mut result = Snapshot::default();
    let mut revision = None;
    let mut decision = None;
    let mut activated = false;
    let mut buffer = Vec::new();
    loop {
        buffer.clear();
        if input.read_until(b'\n', &mut buffer)? == 0 {
            break;
        }
        let text = std::str::from_utf8(&buffer).map_err(|_| ErrorKind::InvalidData)?;
        let text = text
            .strip_suffix("\r\n")
            .map_or(text, |s| &text[..s.len() + 1]);
        for row in text.split_inclusive('\r') {
            if kind == "admission" {
                if !row.ends_with(['\r', '\n'])
                    || !matches!(crate::strict::decode(row.as_bytes()),Ok(v) if v.is_object())
                {
                    return Err(ErrorKind::InvalidData.into());
                }
                if result.row.is_empty() {
                    result.row.extend_from_slice(row.as_bytes());
                } else {
                    result.review = Some("needs_reconciliation".into());
                }
                continue;
            }
            if row.trim().is_empty() {
                continue;
            }
            let header = match serde_json::from_str::<Header>(row) {
                Ok(h) if row.trim_start().starts_with('{') => h,
                Err(e) if !row.ends_with(['\n', '\r']) && (e.is_eof() || e.is_syntax()) => break,
                _ => return Err(ErrorKind::InvalidData.into()),
            };
            let Some(event) = header.record_type.as_deref() else {
                continue;
            };
            if event == kind {
                if kind == "revision" {
                    revision = Some((
                        header.revision.ok_or(ErrorKind::InvalidData)?,
                        header.fingerprint.ok_or(ErrorKind::InvalidData)?,
                    ));
                    activated = false;
                }
                result.row.clear();
                result.row.extend_from_slice(row.as_bytes());
            } else if kind == "revision" {
                match event {
                    "decision" | "confirmation" => {
                        if header.status.is_empty() {
                            return Err(ErrorKind::InvalidData.into());
                        }
                        decision = Some(header.status);
                        activated = false;
                    }
                    "plan_activation"
                        if revision.as_ref().is_some_and(|(id, hash)| {
                            Some(*id) == header.revision
                                && Some(hash) == header.fingerprint.as_ref()
                        }) =>
                    {
                        activated = true;
                    }
                    _ => {}
                }
            }
        }
    }
    if kind == "admission" {
        return Ok(result);
    }
    result.review = if activated {
        Some("pending".into())
    } else {
        decision
    };
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn admission_validates_every_record_without_accepting_duplicates_or_torn_rows() {
        let first = b"{\"id\":1}\r\n{\"id\":2}\n";
        let saved = latest(&first[..], "admission").unwrap();
        assert_eq!(saved.review.as_deref(), Some("needs_reconciliation"));
        assert_eq!(saved.row, b"{\"id\":1}\r");
        for broken in ["{}\n{}", "{}\n{\"k\":1,\"k\":2}\n", "{}\n\n"] {
            assert!(latest(broken.as_bytes(), "admission").is_err());
        }
    }

    #[test]
    fn activation_is_bound_to_a_revision_and_later_decisions_take_precedence() {
        let revision = r#"{"record_type":"revision","revision":1,"fingerprint":"a","status":"plan_prepared","changes":{"exact":1.0000000000000001}}"#;
        let activate = r#"{"record_type":"plan_activation","revision":1,"fingerprint":"a"}"#;
        let mismatched = format!("{}\r{}", revision, activate.replace("\"a\"", "\"b\""));
        assert_eq!(
            latest(mismatched.as_bytes(), "revision").unwrap().review,
            None
        );
        let pending = format!("{mismatched}\n{activate}\n");
        let saved = latest(pending.as_bytes(), "revision").unwrap();
        assert_eq!(saved.row, format!("{revision}\r").as_bytes());
        assert_eq!(saved.review.as_deref(), Some("pending"));
        let accepted =
            format!("{pending}{{\"record_type\":\"confirmation\",\"status\":\"confirmed\"}}\n{{");
        assert_eq!(
            latest(accepted.as_bytes(), "revision")
                .unwrap()
                .review
                .as_deref(),
            Some("confirmed")
        );
        assert!(latest(format!("{accepted}\n").as_bytes(), "revision").is_err());
    }
}
