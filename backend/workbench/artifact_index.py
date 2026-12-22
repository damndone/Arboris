"""One directory-FD transaction lock for all writers of an owner index."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from .canonical import load_request_json


@contextmanager
def locked_owner_index(owner_fd):
    # Opening '.' creates a distinct file description. dup() would share the
    # flock with another thread using the same persistence admission.
    lock_fd = os.open('.', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=owner_fd)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock_fd)


def _verify_owners(owners):
    for root, fd in owners.items():
        if not os.path.samestat(os.stat(root, follow_symlinks=False), os.fstat(fd)):
            raise ValueError("Artifact owner changed during index transaction")


@contextmanager
def artifact_index_transaction(run_root, *, read_owners=(), owner_fd=None):
    """Hold all referenced owner indexes in physical order until the write is durable."""
    root = Path(run_root)
    with ExitStack() as stack:
        owners, locks = {}, {}
        for path in dict.fromkeys((root, *read_owners)):
            fd = (os.dup(owner_fd) if path == root and owner_fd is not None
                  else os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
            stack.callback(os.close, fd)
            owners[path] = fd
            info = os.fstat(fd)
            locks[info.st_dev, info.st_ino] = fd
        for key in sorted(locks):
            stack.enter_context(locked_owner_index(locks[key]))
        if read_owners or owner_fd is not None:
            _verify_owners(owners)
        owner = owners[root]
        fd = os.open('artifacts_index.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=owner)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('Artifact index must be a singly linked regular file')
            index = load_request_json(stream.read())
        before = json.dumps(index, sort_keys=True, ensure_ascii=False)
        yield index
        if json.dumps(index, sort_keys=True, ensure_ascii=False) == before:
            return
        _verify_owners(owners)
        temporary = '.artifacts-index-' + uuid4().hex + '.tmp'
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=owner)
        created = os.fstat(fd)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(index, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            _verify_owners(owners)
            os.rename(temporary, "artifacts_index.json", src_dir_fd=owner, dst_dir_fd=owner)
        except BaseException:
            try:
                if os.path.samestat(created, os.stat(temporary, dir_fd=owner, follow_symlinks=False)):
                    os.unlink(temporary, dir_fd=owner)
            except FileNotFoundError:
                pass
            raise
        os.fsync(owner)


def _directory(parent, name, *, create=False):
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError("Invalid export directory")
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)


class ArtifactOwner:
    def __init__(self, admission, stack, run_id):
        self.stack, self.admission, self.chain = stack, admission, []
        self.fd = self.directory(self.directory(admission.fd, "runs"), run_id)
        self.root = admission.validated.path / "runs" / run_id

    def directory(self, parent, name, *, create=False):
        fd = _directory(parent, name, create=create)
        self.stack.callback(os.close, fd)
        self.chain.append((parent, name, fd))
        return fd

    def verify(self):
        self.admission.require_current()
        for parent, name, fd in self.chain:
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if not os.path.samestat(current, os.fstat(fd)):
                raise ValueError("The export directory changed during publication")

    @contextmanager
    def transaction(self):
        with artifact_index_transaction(self.root, owner_fd=self.fd) as index:
            self.verify()
            yield index["artifacts"]
            self.verify()


@contextmanager
def artifact_owner(project, run_id):
    from .identity.root import open_validated_project_root

    with open_validated_project_root(project) as admission, ExitStack() as stack:
        owner = ArtifactOwner(admission, stack, run_id)
        yield owner
        owner.verify()


@contextmanager
def export_file(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid export file")
        yield stream
        verify_export_file(directory, name, info)


def verify_export_file(directory, name, info):
    after = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if (not os.path.samestat(info, after) or after.st_nlink != 1 or info.st_size != after.st_size
            or info.st_ctime_ns != after.st_ctime_ns or info.st_mtime_ns != after.st_mtime_ns):
        raise ValueError("The export file changed during verification")


def export_record(records, artifact_id, relative, kind, step):
    matches = [item for item in records if item.get("artifact_id") == artifact_id or item.get("path") == relative]
    if not matches:
        return None
    record = matches[0]
    if len(matches) != 1 or (record.get("artifact_id"), record.get("path"), record.get("artifact_type"),
                             record.get("step")) != (artifact_id, relative, kind, step):
        raise ValueError("Conflicting export identity or owner")
    return record
