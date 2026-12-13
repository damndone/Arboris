//! A locked read-modify-publish cycle. Historical bytes are never re-encoded.
use std::ffi::OsString;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufReader, Seek, SeekFrom, Write};
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

pub struct Journal {
    path: PathBuf,
    _lock: File,
}

fn copy_history(mut previous: File, target: &mut File) -> io::Result<()> {
    let mut end = io::copy(&mut previous, target)?;
    if end == 0 {
        return Ok(());
    }
    let mut last = [0];
    previous.read_exact_at(&mut last, end - 1)?;
    if last == [b'\n'] {
        return Ok(());
    }
    let mut block = [0; 4096];
    let start = loop {
        let n = end.min(block.len() as u64) as usize;
        end -= n as u64;
        previous.read_exact_at(&mut block[..n], end)?;
        if let Some(i) = block[..n].iter().rposition(|&b| b == b'\n' || b == b'\r') {
            break end + i as u64 + 1;
        }
        if end == 0 {
            break 0;
        }
    };
    previous.seek(SeekFrom::Start(start))?;
    let mut rows = serde_json::Deserializer::from_reader(BufReader::new(previous))
        .into_iter::<std::collections::BTreeMap<String, serde::de::IgnoredAny>>();
    if matches!(rows.next(), Some(Err(_))) || rows.next().is_some() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    target.write_all(b"\n")
}

impl Journal {
    pub fn open(path: &Path) -> io::Result<Self> {
        let directory = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
        fs::create_dir_all(directory)?;
        let mut name = OsString::from(".");
        name.push(path.file_name().ok_or(io::ErrorKind::InvalidInput)?);
        name.push(".lock");
        let lock = OpenOptions::new()
            .create(true)
            .read(true)
            .append(true)
            .mode(0o600)
            .open(directory.join(name))?;
        lock.lock()?;
        Ok(Self {
            path: path.to_owned(),
            _lock: lock,
        })
    }

    pub fn publish(&self, record: &[u8]) -> io::Result<()> {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        if record.is_empty() || record.iter().any(|&b| b == b'\n' || b == b'\r') {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let (temporary, mut file) = loop {
            let serial = NEXT.fetch_add(1, Ordering::Relaxed);
            let tmp = self
                .path
                .with_file_name(format!(".arboris-{}-{serial}.tmp", std::process::id()));
            match OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(&tmp)
            {
                Ok(file) => break (tmp, file),
                Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(error),
            }
        };
        let write = || -> io::Result<()> {
            match File::open(&self.path) {
                Ok(previous) => copy_history(previous, &mut file)?,
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                Err(error) => return Err(error),
            }
            file.write_all(record)?;
            file.write_all(b"\n")?;
            file.flush()?;
            drop(file);
            fs::rename(&temporary, &self.path)
        };
        let result = write();
        if result.is_err() {
            let _ = fs::remove_file(temporary);
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn separate_complete_legacy_records_and_preserve_torn_tails() {
        let root = std::env::temp_dir().join(format!(
            "arboris-journal-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        let path = root.join("events.jsonl");
        let journal = Journal::open(&path).unwrap();
        let original = format!("{{}}\r\n{{\"note\":\"{}\u{2028}\"}}", "x".repeat(5000));
        fs::write(&path, &original).unwrap();
        journal.publish(b"{}").unwrap();
        assert_eq!(
            fs::read_to_string(&path).unwrap(),
            format!("{original}\n{{}}\n")
        );
        let torn = b"{}\n{\"id\":";
        fs::write(&path, torn).unwrap();
        assert_eq!(
            journal.publish(b"{}").unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(fs::read(&path).unwrap(), torn);
        drop(journal);
        fs::remove_dir_all(root).unwrap();
    }
}
