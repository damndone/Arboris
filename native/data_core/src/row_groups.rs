//! Groups of equal rows over several typed keys, numbered by first appearance.
use crate::table::{borrow_columns, Column, ColumnView, Key};
use std::slice;

fn mix(state: u64, word: u64) -> u64 {
    let product = u128::from(state ^ word) * 0x9E37_79B9_7F4A_7C15_F39C_C060_5CED_C835;
    (product >> 64) as u64 ^ product as u64
}

fn hash_key(state: u64, key: Key) -> u64 {
    match key {
        Key::Missing => mix(state, 0x6D69_7373_696E_6721),
        Key::Integer(value) => mix(mix(state, value as u64), (value >> 64) as u64),
        Key::Real(value) => mix(mix(state, value.to_bits()), 1),
        Key::Text(bytes) => {
            let mut state = mix(state, bytes.len() as u64);
            for chunk in bytes.chunks(8) {
                let mut word = [0; 8];
                word[..chunk.len()].copy_from_slice(chunk);
                state = mix(state, u64::from_le_bytes(word));
            }
            state
        }
    }
}

pub fn hash_row(columns: &[Column], row: usize) -> u64 {
    columns.iter().fold(0x243F_6A88_85A3_08D3, |state, column| {
        hash_key(state, column.key(row))
    })
}

pub fn equal_rows(left: &[Column], a: usize, right: &[Column], b: usize) -> bool {
    left.iter().zip(right).all(|(x, y)| x.key(a) == y.key(b))
}

/// Open addressing over stored hashes. An entry is a row or group number chosen by the caller.
pub struct RowIndex {
    slots: Vec<(u64, usize)>,
    used: usize,
}

const EMPTY: usize = usize::MAX;

impl RowIndex {
    pub fn new() -> Self {
        Self {
            slots: vec![(0, EMPTY); 64],
            used: 0,
        }
    }

    pub fn find(&self, hash: u64, same: impl Fn(usize) -> bool) -> Option<usize> {
        let entry = self.slots[self.probe(hash, same)].1;
        (entry != EMPTY).then_some(entry)
    }

    /// The entry already present for this key, or None after recording the new one.
    pub fn insert(
        &mut self,
        hash: u64,
        entry: usize,
        same: impl Fn(usize) -> bool,
    ) -> Option<usize> {
        let slot = self.probe(hash, same);
        if self.slots[slot].1 != EMPTY {
            return Some(self.slots[slot].1);
        }
        self.slots[slot] = (hash, entry);
        self.used += 1;
        if self.used * 2 > self.slots.len() {
            self.grow();
        }
        None
    }

    fn probe(&self, hash: u64, same: impl Fn(usize) -> bool) -> usize {
        let mask = self.slots.len() - 1;
        let mut slot = hash as usize & mask;
        loop {
            let (stored, entry) = self.slots[slot];
            if entry == EMPTY || (stored == hash && same(entry)) {
                return slot;
            }
            slot = (slot + 1) & mask;
        }
    }

    fn grow(&mut self) {
        let mask = self.slots.len() * 2 - 1;
        let previous = std::mem::replace(&mut self.slots, vec![(0, EMPTY); mask + 1]);
        for (hash, entry) in previous.into_iter().filter(|slot| slot.1 != EMPTY) {
            let mut slot = hash as usize & mask;
            while self.slots[slot].1 != EMPTY {
                slot = (slot + 1) & mask;
            }
            self.slots[slot] = (hash, entry);
        }
    }
}

/// # Safety
/// Columns addresses width descriptors that each cover rows. Codes and first address rows
/// aligned positions, disjoint from one another and from the inputs.
/// Returns the number of groups, with that many first rows written.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_row_groups(
    columns: *const ColumnView,
    width: usize,
    rows: usize,
    codes: *mut usize,
    first: *mut usize,
) -> i64 {
    let Some(columns) = borrow_columns(columns, width, rows) else {
        return -1;
    };
    if codes.is_null() || !codes.is_aligned() || first.is_null() || !first.is_aligned() {
        return -1;
    }
    let codes = slice::from_raw_parts_mut(codes, rows);
    let first = slice::from_raw_parts_mut(first, rows);
    let mut index = RowIndex::new();
    let mut groups = 0;
    for (row, code) in codes.iter_mut().enumerate() {
        let found = index.insert(hash_row(&columns, row), groups, |group| {
            equal_rows(&columns, first[group], &columns, row)
        });
        *code = found.unwrap_or_else(|| {
            first[groups] = row;
            groups += 1;
            groups - 1
        });
    }
    groups as i64
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn colliding_hashes_stay_separate_through_growth() {
        let mut index = RowIndex::new();
        for entry in 0..500 {
            assert_eq!(
                index.insert(entry as u64 % 3, entry, |other| other == entry),
                None
            );
        }
        for entry in 0..500 {
            let hash = entry as u64 % 3;
            assert_eq!(index.find(hash, |other| other == entry), Some(entry));
            assert_eq!(index.insert(hash, 999, |other| other == entry), Some(entry));
        }
        assert_eq!(index.find(1, |_| false), None);
    }
}
