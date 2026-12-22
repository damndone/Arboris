//! A locked read-modify-publish cycle. Historical bytes are never re-encoded.
use std::ffi::{c_char, CString, OsString};
use std::fs::{self, File, Metadata, OpenOptions, Permissions};
use std::io::{self, ErrorKind, IoSlice, Seek, SeekFrom, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{FileExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

type Generation = (u64, u64, u64, i64, i64);

fn identity(m: Metadata) -> io::Result<Generation> {
    if !m.is_file() || m.nlink() != 1 {
        return Err(ErrorKind::PermissionDenied.into());
    }
    Ok((m.dev(), m.ino(), m.len(), m.ctime(), m.ctime_nsec()))
}

fn generation(path: &Path) -> io::Result<Option<Generation>> {
    match path.symlink_metadata() {
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        m => identity(m?).map(Some),
    }
}

#[cfg(target_os = "macos")]
const FLAGS: [i32; 5] = [0x1000000 | 0x100 | 4, 0x100000, 8, 0x200, 0x800];
#[cfg(all(target_os = "linux", any(target_arch = "arm", target_arch = "aarch64")))]
const FLAGS: [i32; 5] = [0x80000 | 0x8000 | 0x800, 0x4000, 0x400, 0x40, 0x80];
#[cfg(all(
    target_os = "linux",
    not(any(target_arch = "arm", target_arch = "aarch64"))
))]
const FLAGS: [i32; 5] = [0x80000 | 0x20000 | 0x800, 0x10000, 0x400, 0x40, 0x80];
const PRIVATE: i32 = FLAGS[0];
const DIR: i32 = FLAGS[1];
const APPEND: i32 = FLAGS[2];
const CREATE: i32 = FLAGS[3];
const EXCLUSIVE: i32 = FLAGS[4];

unsafe extern "C" {
    fn openat(dir: i32, name: *const c_char, flags: i32, ...) -> i32;
    fn mkdirat(dir: i32, name: *const c_char, mode: u32) -> i32;
    fn renameat(dir: i32, from: *const c_char, dst: i32, to: *const c_char) -> i32;
    fn unlinkat(dir: i32, name: *const c_char, flags: i32) -> i32;
}

fn name(path: &Path) -> io::Result<CString> {
    Ok(CString::new(
        path.file_name().ok_or(ErrorKind::InvalidInput)?.as_bytes(),
    )?)
}

fn open_at(dir: &File, path: &Path, flags: i32) -> io::Result<File> {
    let fd = unsafe {
        openat(
            dir.as_raw_fd(),
            name(path)?.as_ptr(),
            flags | PRIVATE,
            0o600i32,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { File::from_raw_fd(fd) })
}

fn parent(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

fn check_directory(dir: &File, path: &Path) -> io::Result<()> {
    let actual = dir.metadata()?;
    let folder = parent(path);
    let named = folder.symlink_metadata()?;
    if !parent(folder).symlink_metadata()?.is_dir()
        || !named.is_dir()
        || (actual.dev(), actual.ino()) != (named.dev(), named.ino())
    {
        return Err(ErrorKind::PermissionDenied.into());
    }
    Ok(())
}

fn directory(path: &Path, create: bool) -> io::Result<File> {
    let folder = parent(path);
    let base = parent(folder);
    if create && !base.try_exists()? {
        fs::create_dir_all(base)?;
    }
    let owner = OpenOptions::new()
        .read(true)
        .custom_flags(PRIVATE | DIR)
        .open(base)?;
    let dir = if folder == Path::new(".") || folder == Path::new("/") {
        OpenOptions::new()
            .read(true)
            .custom_flags(PRIVATE | DIR)
            .open(folder)?
    } else {
        match open_at(&owner, folder, DIR) {
            Err(e) if create && e.kind() == ErrorKind::NotFound => {
                if unsafe { mkdirat(owner.as_raw_fd(), name(folder)?.as_ptr(), 0o700) } != 0 {
                    let e = io::Error::last_os_error();
                    if e.kind() != ErrorKind::AlreadyExists {
                        return Err(e);
                    }
                }
                open_at(&owner, folder, DIR)?
            }
            result => result?,
        }
    };
    check_directory(&dir, path)?;
    Ok(dir)
}

fn checked(dir: &File, path: &Path, flags: i32) -> io::Result<File> {
    let file = open_at(dir, path, flags)?;
    let m = file.metadata()?;
    if m.nlink() == 0 || Some(identity(m)?) != generation(path)? {
        return Err(ErrorKind::WouldBlock.into());
    }
    Ok(file)
}

pub fn reader(path: &Path) -> io::Result<File> {
    let dir = directory(path, false)?;
    for _ in 0..4 {
        match checked(&dir, path, 0) {
            Err(e) if e.kind() == ErrorKind::WouldBlock => continue,
            result => return result,
        }
    }
    Err(ErrorKind::WouldBlock.into())
}

fn object(bytes: &[u8]) -> bool {
    matches!(crate::strict::decode(bytes),Ok(v) if v.is_object())
}

pub fn interrupted_event(raw: &[u8]) -> bool {
    let Ok(text) = std::str::from_utf8(raw) else {
        return false;
    };
    let text = text.trim_matches([' ', '\r', '\n', '\t']);
    text.starts_with('{') && crate::strict::decode(text.as_bytes()).is_err_and(|e| e.is_eof())
}

fn needs_separator(previous: &File, mut end: u64, events: bool) -> io::Result<bool> {
    let mut block = [0; 4096];
    let mut tail = Vec::new();
    let mut separator = None;
    'blocks: while end > 0 {
        let n = end.min(block.len() as u64) as usize;
        end -= n as u64;
        previous.read_exact_at(&mut block[..n], end)?;
        separator.get_or_insert(block[n - 1] != b'\n');
        for &b in block[..n].iter().rev() {
            if tail.is_empty() && matches!(b, b' ' | b'\t' | b'\r' | b'\n') {
                continue;
            }
            if matches!(b, b'\r' | b'\n') {
                break 'blocks;
            }
            tail.push(b);
        }
    }
    tail.reverse();
    if !tail.is_empty() && !object(&tail) && !(events && interrupted_event(&tail)) {
        return Err(ErrorKind::InvalidData.into());
    }
    Ok(separator.unwrap_or(false))
}

#[cfg(target_os = "macos")]
fn clone_history(previous: &File, dir: &File, path: &Path) -> io::Result<bool> {
    unsafe extern "C" {
        fn fclonefileat(src: i32, dir: i32, dst: *const c_char, flags: u32) -> i32;
    }
    const CLONE_NOOWNERCOPY: u32 = 2;
    let name = name(path)?;
    if unsafe {
        fclonefileat(
            previous.as_raw_fd(),
            dir.as_raw_fd(),
            name.as_ptr(),
            CLONE_NOOWNERCOPY,
        )
    } == 0
    {
        return Ok(true);
    }
    let error = io::Error::last_os_error();
    match error.raw_os_error() {
        Some(18 | 45 | 78 | 102) => Ok(false),
        _ => Err(error),
    }
}

#[cfg(not(target_os = "macos"))]
fn clone_history(_: &File, _: &File, _: &Path) -> io::Result<bool> {
    Ok(false)
}

struct Pending<'a> {
    dir: &'a File,
    path: PathBuf,
    file: File,
}

impl Drop for Pending<'_> {
    fn drop(&mut self) {
        let Ok(name) = name(&self.path) else { return };
        let Ok(open) = self.file.metadata() else {
            return;
        };
        if let Ok(named) = open_at(self.dir, &self.path, 0).and_then(|f| f.metadata()) {
            if (named.dev(), named.ino()) == (open.dev(), open.ino()) {
                unsafe {
                    unlinkat(self.dir.as_raw_fd(), name.as_ptr(), 0);
                }
            }
        }
    }
}

impl<'a> Pending<'a> {
    fn create(dir: &'a File, path: &Path, source: Option<&File>) -> io::Result<(Self, bool)> {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        loop {
            let n = NEXT.fetch_add(1, Ordering::Relaxed);
            let tmp = path.with_file_name(format!(".arboris-{}-{n}.tmp", std::process::id()));
            let cloned = match source.map(|f| clone_history(f, dir, &tmp)).transpose() {
                Ok(v) => v.unwrap_or(false),
                Err(e) if e.kind() == ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e),
            };
            if cloned {
                let mut pending = Self {
                    dir,
                    file: checked(dir, &tmp, 0)?,
                    path: tmp,
                };
                pending
                    .file
                    .set_permissions(Permissions::from_mode(0o600))?;
                let output = checked(dir, &pending.path, 1 | APPEND)?;
                if identity(output.metadata()?)? != identity(pending.file.metadata()?)? {
                    return Err(ErrorKind::PermissionDenied.into());
                }
                pending.file = output;
                return Ok((pending, true));
            }
            match checked(dir, &tmp, 1 | APPEND | CREATE | EXCLUSIVE) {
                Ok(file) => {
                    return Ok((
                        Self {
                            dir,
                            path: tmp,
                            file,
                        },
                        false,
                    ))
                }
                Err(e) if e.kind() == ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e),
            }
        }
    }
}

fn check_batch(rows: &[u8]) -> io::Result<()> {
    for row in rows.split(|&b| b == b'\n') {
        Journal::check_object(row)?;
    }
    Ok(())
}

fn write_append(
    out: &mut File,
    start: u64,
    rows: &[u8],
    separate: bool,
    stream: Option<&Path>,
    write: impl FnOnce(&mut File, &[IoSlice<'_>]) -> io::Result<usize>,
) -> io::Result<usize> {
    let line = [IoSlice::new(b"\n"), IoSlice::new(rows), IoSlice::new(b"\n")];
    let parts = &line[usize::from(!separate)..];
    let total = rows.len() + 1 + usize::from(separate);
    let n = write(out, parts)?;
    if n == 0 || n > total {
        return Err(ErrorKind::WriteZero.into());
    }
    if n == total || (n + 1 == total && stream.is_some()) {
        return Ok(n);
    }
    let mut partial = vec![0; n];
    out.read_exact_at(&mut partial, start)?;
    let current = identity(out.metadata()?)?;
    if current.2 == start + n as u64
        && (match stream {
            Some(path) => Some(current) == generation(path)?,
            None => true,
        })
        && parts
            .iter()
            .flat_map(|part| part.iter())
            .take(n)
            .eq(partial.iter())
    {
        out.set_len(start)?;
        out.sync_all()?;
    }
    Err(ErrorKind::WriteZero.into())
}

pub fn append_locked(out: &mut File, start: u64, limit: u64, rows: &[u8]) -> io::Result<bool> {
    if limit.saturating_sub(start) <= rows.len() as u64 {
        return Err(ErrorKind::FileTooLarge.into());
    }
    check_batch(rows)?;
    if identity(out.metadata()?)?.2 != start || out.seek(SeekFrom::End(0))? != start {
        return Err(ErrorKind::WouldBlock.into());
    }
    if start != 0 {
        let mut tail = [0];
        out.read_exact_at(&mut tail, start - 1)?;
        if tail != [b'\n'] {
            return Err(ErrorKind::InvalidData.into());
        }
    }
    let n = write_append(out, start, rows, false, None, |file, parts| {
        file.write_vectored(parts)
    })?;
    Ok(out.sync_all().is_ok()
        && out
            .metadata()
            .and_then(identity)
            .is_ok_and(|m| m.2 == start + n as u64))
}

pub struct Journal {
    dir: File,
    path: PathBuf,
    lock_path: PathBuf,
    lock: File,
    expected: Option<Generation>,
}

impl Journal {
    pub fn open(path: &Path) -> io::Result<Self> {
        let dir = directory(path, true)?;
        let mut name = OsString::from(".");
        name.push(path.file_name().ok_or(ErrorKind::InvalidInput)?);
        name.push(".lock");
        let lock_path = parent(path).join(name);
        let lock = match open_at(&dir, &lock_path, 2) {
            Err(e) if e.kind() == ErrorKind::NotFound => {
                match open_at(&dir, &lock_path, 2 | CREATE | EXCLUSIVE) {
                    Err(e) if e.kind() == ErrorKind::AlreadyExists => open_at(&dir, &lock_path, 2)?,
                    result => result?,
                }
            }
            result => result?,
        };
        identity(lock.metadata()?)?;
        lock.lock()?;
        let journal = Self {
            dir,
            path: path.to_owned(),
            lock_path,
            lock,
            expected: generation(path)?,
        };
        journal.check()?;
        Ok(journal)
    }

    fn check(&self) -> io::Result<()> {
        check_directory(&self.dir, &self.path)?;
        if generation(&self.lock_path)? != Some(identity(self.lock.metadata()?)?)
            || generation(&self.path)? != self.expected
        {
            return Err(ErrorKind::PermissionDenied.into());
        }
        Ok(())
    }

    pub fn append_event(&mut self, record: &[u8]) -> io::Result<bool> {
        self.append_via(
            record,
            |file, parts| file.write_vectored(parts),
            File::sync_data,
        )
    }

    fn append_via(
        &mut self,
        record: &[u8],
        write: impl FnOnce(&mut File, &[IoSlice<'_>]) -> io::Result<usize>,
        sync: fn(&File) -> io::Result<()>,
    ) -> io::Result<bool> {
        let Some((_, _, start, _, _)) = self.expected else {
            return self.publish(record);
        };
        self.check()?;
        let mut out = checked(&self.dir, &self.path, 2 | APPEND)?;
        let separate = needs_separator(&out, start, true)?;
        Self::check_object(record)?;
        if Some(identity(out.metadata()?)?) != self.expected {
            return Err(ErrorKind::WouldBlock.into());
        }
        self.check()?;
        let written = write_append(&mut out, start, record, separate, Some(&self.path), write)?;
        let Ok(current) = out.metadata().and_then(identity) else {
            return Ok(false);
        };
        self.expected = Some(current);
        Ok(current.2 == start + written as u64
            && sync(&out).is_ok()
            && self.check().is_ok()
            && written == record.len() + 1 + usize::from(separate))
    }

    fn check_object(record: &[u8]) -> io::Result<()> {
        if record.iter().any(|&b| b == b'\n' || b == b'\r') || !object(record) {
            return Err(ErrorKind::InvalidInput.into());
        }
        Ok(())
    }

    pub fn publish(&mut self, record: &[u8]) -> io::Result<bool> {
        Self::check_object(record)?;
        self.write_records(record)
    }

    pub fn publish_batch(&mut self, rows: &[u8]) -> io::Result<bool> {
        check_batch(rows)?;
        self.write_records(rows)
    }

    fn write_records(&mut self, records: &[u8]) -> io::Result<bool> {
        self.commit(File::sync_all, |file| {
            file.write_all(records)?;
            file.write_all(b"\n")
        })
    }

    fn commit(
        &mut self,
        sync: fn(&File) -> io::Result<()>,
        append: impl FnOnce(&mut File) -> io::Result<()>,
    ) -> io::Result<bool> {
        self.check()?;
        let source = self
            .expected
            .map(|_| checked(&self.dir, &self.path, 0))
            .transpose()?;
        let separate = match &source {
            Some(f) => needs_separator(f, f.metadata()?.len(), false)?,
            None => false,
        };
        let (mut pending, shared) = Pending::create(&self.dir, &self.path, source.as_ref())?;
        if let Some(mut source) = source {
            if !shared {
                io::copy(&mut source, &mut pending.file)?;
            }
            if separate {
                pending.file.write_all(b"\n")?;
            }
        }
        append(&mut pending.file)?;
        pending.file.sync_all()?;
        if generation(&pending.path)? != Some(identity(pending.file.metadata()?)?) {
            return Err(ErrorKind::PermissionDenied.into());
        }
        self.check()?;
        let fd = self.dir.as_raw_fd();
        if unsafe {
            renameat(
                fd,
                name(&pending.path)?.as_ptr(),
                fd,
                name(&self.path)?.as_ptr(),
            )
        } != 0
        {
            return Err(io::Error::last_os_error());
        }
        pending.path.clear();
        let durable = sync(&self.dir).is_ok();
        let Ok(current) = pending.file.metadata().and_then(identity) else {
            return Ok(false);
        };
        self.expected = Some(current);
        Ok(durable && self.check().is_ok())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn root() -> PathBuf {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let root = std::env::temp_dir().join(format!(
            "arboris-journal-{}-{}-{}",
            NEXT.fetch_add(1, Ordering::Relaxed),
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        root
    }

    #[test]
    fn validate_all_rows_before_one_publication() {
        let root = root();
        let path = root.join("options");
        let old = br#"{"old":1}"#;
        fs::write(&path, old).unwrap();
        let mut journal = Journal::open(&path).unwrap();
        let rows = b"{\"head\":1}\n{\"value\":2}\n{}";
        assert!(journal.publish(rows).is_err());
        for invalid in [
            b"{}\n[]".as_slice(),
            b"{}\n",
            b"{\"k\":1,\"k\":1}\n{}",
            b"{}\n\n{}",
            b"{}\r\n{}",
        ] {
            assert!(journal.publish_batch(invalid).is_err());
            assert_eq!(fs::read(&path).unwrap(), old);
        }
        assert!(journal.publish_batch(rows).unwrap());
        assert_eq!(
            fs::read(&path).unwrap(),
            [old.as_slice(), b"\n", rows, b"\n"].concat()
        );
        drop(journal);
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn stream_retains_the_inode_and_rolls_back_only_its_own_short_write() {
        let root = root();
        let path = root.join("stream");
        let history = b"{\"i\":1}\n".repeat(2048);
        fs::write(&path, &history).unwrap();
        let inode = generation(&path).unwrap().unwrap().1;
        let record = br#"{"i":2}"#;
        let mut journal = Journal::open(&path).unwrap();
        let err = journal.append_via(
            record,
            |file, parts| file.write(&parts[0][..4]),
            File::sync_data,
        );
        assert_eq!(err.unwrap_err().kind(), ErrorKind::WriteZero);
        assert_eq!(fs::read(&path).unwrap(), history);
        drop(journal);
        let mut journal = Journal::open(&path).unwrap();
        assert!(journal.append_event(b"[]").is_err());
        assert!(journal.append_event(record).unwrap());
        assert!(!journal
            .append_via(
                br#"{"i":3}"#,
                |file, parts| file.write_vectored(parts),
                |_| Err(ErrorKind::StorageFull.into()),
            )
            .unwrap());
        assert_eq!(
            fs::read(&path).unwrap(),
            [history.as_slice(), b"{\"i\":2}\n{\"i\":3}\n"].concat()
        );
        assert_eq!(generation(&path).unwrap().unwrap().1, inode);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn locked_batches_require_the_expected_end_and_a_final_newline() {
        let root = root();
        let path = root.join("bounded");
        fs::write(&path, b"{}\n").unwrap();
        let mut f = OpenOptions::new()
            .read(true)
            .append(true)
            .open(&path)
            .unwrap();
        let rows = b"{}\n{}";
        for n in 0..=rows.len() {
            let result = write_append(&mut f, 3, rows, false, None, |out, parts| {
                out.write(&parts[0][..n])
            });
            assert!(result.is_err());
            assert_eq!(fs::read(&path).unwrap(), b"{}\n");
        }
        assert!(append_locked(&mut f, 3, 8, rows).is_err());
        assert!(append_locked(&mut f, 2, 9, rows).is_err());
        assert!(append_locked(&mut f, 3, 9, b"{}\n[]").is_err());
        assert!(append_locked(&mut f, 3, 9, rows).unwrap());
        f.set_len(8).unwrap();
        assert!(append_locked(&mut f, 8, 20, rows).is_err());
        assert_eq!(fs::read(&path).unwrap(), b"{}\n{}\n{}");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn short_write_after_the_whole_object_keeps_the_visible_identity() {
        let root = root();
        let path = root.join("stream");
        fs::write(&path, b"{}\n").unwrap();
        let mut journal = Journal::open(&path).unwrap();
        let result = journal.append_via(
            br#"{"seq":1}"#,
            |file, parts| file.write(&parts[0]),
            File::sync_data,
        );
        assert!(!result.unwrap());
        assert_eq!(fs::read(&path).unwrap(), b"{}\n{\"seq\":1}");
        assert!(journal.append_event(br#"{"seq":2}"#).unwrap());
        assert_eq!(fs::read(&path).unwrap(), b"{}\n{\"seq\":1}\n{\"seq\":2}\n");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn separate_complete_legacy_records_and_preserve_torn_tails() {
        let root = root();
        let path = root.join("events.jsonl");
        let original = format!("{{}}\r\n{{\"note\":\"{}\u{2028}\"}}", "x".repeat(5000));
        fs::write(&path, &original).unwrap();
        Journal::open(&path).unwrap().publish(b"{}").unwrap();
        assert_eq!(
            fs::read_to_string(&path).unwrap(),
            format!("{original}\n{{}}\n")
        );
        let torn = b"{}\n{\"id\":";
        fs::write(&path, torn).unwrap();
        assert_eq!(
            Journal::open(&path)
                .unwrap()
                .publish(b"{}")
                .unwrap_err()
                .kind(),
            io::ErrorKind::InvalidData
        );
        assert_eq!(fs::read(&path).unwrap(), torn);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn concurrent_first_writers_bind_to_one_new_folder_and_lock() {
        let root = root();
        for i in 0..16 {
            let path = root.join(i.to_string()).join("events");
            let barrier = std::sync::Barrier::new(6);
            std::thread::scope(|scope| {
                for _ in 0..6 {
                    scope.spawn(|| {
                        barrier.wait();
                        Journal::open(&path).unwrap().append_event(b"{}").unwrap();
                    });
                }
            });
            assert_eq!(fs::read(path).unwrap(), b"{}\n".repeat(6));
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_replaced_directory_cannot_receive_a_publish_or_keep_a_stage() {
        let root = root();
        let dir = root.join("logs");
        let moved = root.join("moved");
        let path = dir.join("history");
        let mut log = Journal::open(&path).unwrap();
        log.publish(b"{}").unwrap();
        assert!(log
            .commit(File::sync_all, |out| {
                out.write_all(b"{}\n")?;
                fs::rename(&dir, &moved)?;
                std::os::unix::fs::symlink(&moved, &dir)
            })
            .is_err());
        assert_eq!(fs::read(&path).unwrap(), b"{}\n");
        assert_eq!(fs::read_dir(moved).unwrap().count(), 2);
        assert!(reader(&path).is_err());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn unpublished_stages_leave_complete_history_even_on_disk_full() {
        let root = root();
        let path = root.join("history");
        let block = b"{\"i\":1}\n".repeat(8192);
        fs::write(&path, &block).unwrap();
        fs::set_permissions(&path, Permissions::from_mode(0o400)).unwrap();
        let mut journal = Journal::open(&path).unwrap();
        let source = reader(&path).unwrap();
        let (pending, shared) = Pending::create(&journal.dir, &path, Some(&source)).unwrap();
        if shared {
            assert_eq!(fs::read(&pending.path).unwrap(), block);
        }
        eprintln!("history_bytes={} shared={shared}", block.len());
        drop(pending);
        let error = journal.commit(File::sync_all, |out| {
            out.write_all(b"{\"i\":")?;
            Err(io::Error::from(ErrorKind::StorageFull))
        });
        assert_eq!(error.unwrap_err().kind(), ErrorKind::StorageFull);
        assert_eq!(fs::read(&path).unwrap(), block);
        assert_eq!(fs::read_dir(&root).unwrap().count(), 2);
        for row in [b"{}".as_slice(), b"{}"] {
            journal.publish(row).unwrap();
        }
        assert_eq!(
            fs::read(&path).unwrap(),
            [block.as_slice(), b"{}\n{}\n"].concat()
        );
        assert!(!journal
            .commit(
                |_| Err(ErrorKind::StorageFull.into()),
                |file| file.write_all(b"{}\n")
            )
            .unwrap());
        assert_eq!(
            fs::read(&path).unwrap(),
            [block.as_slice(), b"{}\n{}\n{}\n"].concat()
        );
        let fresh = b"{\"other\":1}\n";
        fs::write(&path, fresh).unwrap();
        assert!(journal.publish(b"{}").is_err());
        assert_eq!(fs::read(&path).unwrap(), fresh);
        fs::remove_dir_all(root).unwrap()
    }
}
