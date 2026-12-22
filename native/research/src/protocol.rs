//! One protocol session per stdio connection. Only the host resolves tools and data.
use crate::strict::rpc;
use serde_json::{json, Value};

pub const LIMIT: usize = 1 << 20;
pub const VERSION: &str = "2025-11-25";

pub fn identity() -> Value {
    json!({"name":"arboris-research","version":"1"})
}

#[derive(Debug, PartialEq)]
pub enum Action {
    Ignore,
    Reply(Value),
    List(Vec<u8>),
    Call(Vec<u8>),
    Result(Vec<u8>),
    Error(String),
}

fn error(id: &Value, code: i32, message: &str) -> Action {
    Action::Reply(json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}}))
}

#[derive(Default, Clone, Copy, Debug, PartialEq)]
#[repr(u8)]
pub enum Phase {
    #[default]
    Start,
    Negotiated,
    Ready,
}

fn id_size(id: &Value) -> usize {
    match id.as_str() {
        None => 0,
        Some(text) => text
            .chars()
            .map(|ch| match ch {
                '"' | '\\' | '\n' | '\r' | '\t' | '\u{8}' | '\u{c}' => 2,
                ' '..='~' => 1,
                _ => 6 * ch.len_utf16(),
            })
            .sum(),
    }
}

impl Phase {
    pub fn receive(&mut self, line: &[u8]) -> Action {
        let invalid = |reason| error(&Value::Null, -32600, reason);
        if line.len() > LIMIT {
            return invalid("Message exceeds 1 MiB");
        }
        let Ok((request, frame)) = rpc(line) else {
            return error(&Value::Null, -32700, "Invalid JSON");
        };
        let Some(method) = request["method"]
            .as_str()
            .filter(|_| request["jsonrpc"] == "2.0")
        else {
            return invalid("Invalid request");
        };
        let Some(id) = request.get("id") else {
            if method == "notifications/initialized" && *self == Phase::Negotiated {
                *self = Phase::Ready
            }
            return Action::Ignore;
        };
        if !(id.is_string() || id.is_i64() || id.is_u64()) {
            return invalid("Invalid request");
        }
        const ERROR_FRAME: &[u8] = br#"{"jsonrpc":"2.0","id":"","error":{"code":-32603,"message":"Response exceeds 1 MiB or is invalid"}}"#;
        let size = id_size(id);
        if size + ERROR_FRAME.len() + 1 > LIMIT {
            return invalid("Request ID exceeds the response budget");
        }
        if request.get("params").is_some_and(|p| !p.is_object()) {
            return error(id, -32602, "Expected object parameters");
        }
        let reply = |result: Value| Action::Reply(json!({"jsonrpc":"2.0","id":id,"result":result}));
        match method {
            "ping" => reply(json!({})),
            "initialize" if *self == Phase::Start => {
                let params = &request["params"];
                let Some(version) = params["protocolVersion"].as_str().filter(|_| {
                    params["clientInfo"].is_object() && params["capabilities"].is_object()
                }) else {
                    return error(id, -32602, "Invalid initialization");
                };
                let version = match version {
                    "2025-06-18" | "2025-03-26" => version,
                    _ => VERSION,
                };
                let greeting = json!({"protocolVersion":version, "capabilities":{"tools":{}},
                    "serverInfo":identity()});
                const ENVELOPE: &[u8] = br#"{"jsonrpc":"2.0","id":"","result":}"#;
                if size + greeting.to_string().len() + ENVELOPE.len() + 1 > LIMIT {
                    return error(id, -32603, "Response exceeds 1 MiB or is invalid");
                }
                *self = Phase::Negotiated;
                reply(greeting)
            }
            _ if *self != Phase::Ready => error(id, -32600, "Initialize before requesting tools"),
            "tools/list" => Action::List(frame),
            "tools/call" => Action::Call(frame),
            _ => error(id, -32601, "Method not found"),
        }
    }
}

pub fn response(expected: u64, line: &[u8]) -> Action {
    let invalid = || Action::Error("Invalid JSON-RPC response".into());
    if line.len() > LIMIT {
        return Action::Error("MCP response exceeds 1 MiB".into());
    }
    let Ok((reply, frame)) = rpc(line) else {
        return invalid();
    };
    if reply["jsonrpc"] != "2.0" {
        return invalid();
    }
    if reply.get("id").is_none() && reply["method"].is_string() {
        return Action::Ignore;
    }
    if reply["id"].as_u64() != Some(expected) {
        return Action::Error("Response ID mismatch".into());
    }
    match (reply.get("result"), reply.get("error")) {
        (Some(result), None) if result.is_object() => Action::Result(frame),
        (None, Some(err)) => err["message"]
            .as_str()
            .map(|s| Action::Error(s.into()))
            .unwrap_or_else(invalid),
        _ => invalid(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn initialize_then_call_requires_notification_and_unambiguous_bindings() {
        let mut session = Phase::Start;
        let call = br#"{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"read"}}"#;
        assert!(matches!(session.receive(call),Action::Reply(v) if v["error"]["code"]==-32600));
        let Action::Reply(info)=session.receive(br#"{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"clientInfo":{},"capabilities":{},"protocolVersion":"2025-06-18"}}"#) else {panic!()};
        assert_eq!(info["result"]["protocolVersion"], "2025-06-18");
        assert!(matches!(
            response(1, info.to_string().as_bytes()),
            Action::Result(_)
        ));
        assert!(matches!(session.receive(call),Action::Reply(v) if v.get("error").is_some()));
        assert_eq!(
            session.receive(br#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#),
            Action::Ignore
        );
        assert!(matches!(session.receive(call), Action::Call(_)));
        for line in [
            r#"{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"arguments":{"x":1,"\u0078":2}}}"#,
            r#"{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"x":1e500}}"#,
        ] {
            assert!(
                matches!(session.receive(line.as_bytes()),Action::Reply(v) if v["error"]["code"]==-32700)
            );
        }
        assert!(matches!(
            response(1, br#"{"jsonrpc":"2.0","id":true,"result":{}}"#),
            Action::Error(_)
        ));
    }
}
