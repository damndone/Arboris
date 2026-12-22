//! Input uses JSON objects with unique keys, including nested tool arguments.
use serde::de::{self, DeserializeSeed, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value};
use std::{
    cell::Cell,
    fmt,
    io::{self, Read},
};

struct Frame<'a> {
    bytes: &'a [u8],
    offset: Cell<usize>,
}

impl Read for &Frame<'_> {
    fn read(&mut self, dst: &mut [u8]) -> io::Result<usize> {
        let at = self.offset.get();
        let n = (&self.bytes[at..]).read(dst)?;
        self.offset.set(at + n);
        Ok(n)
    }
}

impl Frame<'_> {
    fn integer_token(&self) -> Option<&[u8]> {
        let read = &self.bytes[..self.offset.get()];
        let end = read.len() - usize::from(!read.last()?.is_ascii_digit());
        let digits = &read[..end];
        let start = digits
            .iter()
            .rposition(|b| !b.is_ascii_digit() && *b != b'-')
            .map_or(0, |n| n + 1);
        if start > 0 && matches!(digits[start - 1], b'.' | b'e' | b'E' | b'+') {
            return None;
        }
        Some(&digits[start..])
    }
}

#[derive(Default)]
struct Unique<'a> {
    input: Option<&'a Frame<'a>>,
    output: Vec<u8>,
    object_depth: usize,
}

impl Unique<'_> {
    fn token(&mut self, kind: u8, bytes: &[u8]) {
        if self.input.is_some() {
            let out = &mut self.output;
            out.push(kind);
            if matches!(kind, b's' | b'I') {
                out.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
            }
            out.extend_from_slice(bytes)
        }
    }
}

impl<'de> DeserializeSeed<'de> for &mut Unique<'_> {
    type Value = Value;
    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<Value, D::Error> {
        deserializer.deserialize_any(self)
    }
}

impl<'de> Visitor<'de> for &mut Unique<'_> {
    type Value = Value;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("a JSON value with unique fields")
    }
    fn visit_unit<E>(self) -> Result<Value, E> {
        self.token(b'n', &[]);
        Ok(Value::Null)
    }
    fn visit_bool<E>(self, v: bool) -> Result<Value, E> {
        self.token(if v { b't' } else { b'f' }, &[]);
        Ok(v.into())
    }
    fn visit_str<E>(self, v: &str) -> Result<Value, E> {
        self.token(b's', v.as_bytes());
        Ok(v.into())
    }
    fn visit_u64<E>(self, v: u64) -> Result<Value, E> {
        self.token(b'u', &v.to_le_bytes());
        Ok(v.into())
    }
    fn visit_i64<E>(self, v: i64) -> Result<Value, E> {
        self.token(b'i', &v.to_le_bytes());
        Ok(v.into())
    }
    fn visit_f64<E: de::Error>(self, v: f64) -> Result<Value, E> {
        if !v.is_finite() {
            return Err(E::custom("non-finite number"));
        }
        if let Some(frame) = self.input {
            if let Some(text) = frame.integer_token() {
                self.token(b'I', text);
            } else {
                self.token(b'd', &v.to_le_bytes());
            }
        }
        Ok(v.into())
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Value, A::Error> {
        self.token(b'[', &[]);
        let mut entries = Vec::new();
        while let Some(v) = seq.next_element_seed(&mut *self)? {
            if self.input.is_none() {
                entries.push(v)
            }
        }
        self.token(b']', &[]);
        Ok(Value::Array(entries))
    }
    fn visit_map<A: MapAccess<'de>>(self, mut input: A) -> Result<Value, A::Error> {
        self.token(b'{', &[]);
        self.object_depth += 1;
        let mut fields = Map::new();
        while let Some(key) = input.next_key::<String>()? {
            if fields.contains_key(&key) {
                return Err(de::Error::custom("duplicate field"));
            }
            self.token(b's', key.as_bytes());
            let value = input.next_value_seed(&mut *self)?;
            fields.insert(
                key,
                if self.input.is_none() || self.object_depth <= 2 {
                    value
                } else {
                    Value::Null
                },
            );
        }
        self.object_depth -= 1;
        self.token(b'}', &[]);
        Ok(Value::Object(fields))
    }
}

pub fn decode(line: &[u8]) -> Result<Value, serde_json::Error> {
    let mut decoder = serde_json::Deserializer::from_slice(line);
    let value = Unique::default().deserialize(&mut decoder)?;
    decoder.end()?;
    Ok(value)
}

/// Only the envelope and its immediate fields are used for routing.
/// The typed stream carries every field and element, in wire order.
pub fn rpc(line: &[u8]) -> Result<(Value, Vec<u8>), serde_json::Error> {
    let input = Frame {
        bytes: line,
        offset: Cell::new(0),
    };
    let mut decoder = serde_json::Deserializer::from_reader(&input);
    let mut visitor = Unique {
        input: Some(&input),
        ..Unique::default()
    };
    let value = visitor.deserialize(&mut decoder)?;
    decoder.end()?;
    Ok((value, visitor.output))
}
