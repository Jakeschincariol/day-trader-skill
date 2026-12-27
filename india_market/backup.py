"""Backup archive for the paper ledger (Phase C, milestone M1): create, list, verify, show.

Nothing here writes to the ledger, its journal or anything in the ledger folder, and there is no restore.

    <archive>/<stem>-<12 hex of the ledger's real path>/
        owner.json  archive.lock  archive.lock.queue/
        generations/<id>/  snapshot.data  journal.data  reference/  manifest.json  durability.json

A generation is claimed with mkdir and each file in it is created exclusively, so the tool never writes into an
existing one. manifest.json is created last: a folder without a complete manifest is not a backup. Nothing is ever
deleted or renamed over (renames only give a new file its name, under the archive lock, when that name is absent).

Durability is a separate, fail-closed state. durability.json is created only after every flush of the backup and of
its folders succeeded; without it a generation is UNCONFIRMED, whatever its files look like. Reading commands never
create or repair it. It describes the original publication: it is not evidence about a copy of the archive.

What a backup does not show: that the ledger was complete, genuine or current. SHA-256 detects a change; anyone
who can edit a file can recompute it. A successful flush call is not proof of power-loss safety.
"""

import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from datetime import datetime, timezone

from .errors import IndiaMarketError, LedgerError
from .filelock import FileLock, consistent_read
from .journal import MAX_JOURNAL_BYTES, parse
from .ledger import PaperLedger, _CREDENTIAL_KEY, _read_state, _scan_for_credentials

DEFAULT_ARCHIVE = os.path.join("trader", "india-backups")
FORMAT = 1
KIND = "india-paper-ledger-backup"
SNAPSHOT, JOURNAL, MANIFEST, OWNER, REFERENCE = "snapshot.data", "journal.data", "manifest.json", "owner.json", "reference"
STATUS, PENDING, REVOKED = "durability.json", "durability.pending", "durability.revoked"
STATUS_KIND = "india-paper-ledger-backup-durability"
REFERENCE_FILES = ("config.json", "orders.json", "risk.json")
REFERENCE_STATUSES = ("present", "absent", "malformed", "refused", "excluded")
MAX_SOURCE = MAX_JOURNAL_BYTES
MAX_REFERENCE = 16 * 1024 * 1024
MAX_MANIFEST = 1024 * 1024
ID_PATTERN = re.compile(r"g(0|[1-9][0-9]{0,11})-[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}\Z")
MANIFEST_KEYS = frozenset(["format", "kind", "id", "reason", "captured_at_utc", "published_at_utc", "lock_held",
                           "validity", "problem", "data_flush", "ledger_name", "snapshot", "journal", "files",
                           "references", "references_status", "digest"])
PLATFORM = sys.platform                       # the tests replace it
_ZERO12 = "0" * 12
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_FILE_FLAGS = _NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_DIR_FLAGS = os.O_RDONLY | _DIRECTORY | _FILE_FLAGS
_FLUSH_UNSUPPORTED = frozenset(filter(None, [errno.EINVAL, errno.ENOTTY, errno.ENOTSUP,
                                             getattr(errno, "EOPNOTSUPP", None), errno.ENOSYS]))
_SUPPORTED = bool(_NOFOLLOW and _DIRECTORY and os.open in os.supports_dir_fd and os.mkdir in os.supports_dir_fd)


class ArchiveError(IndiaMarketError):
    pass


def _checkpoint(name):
    """Does nothing. The tests replace it to end a process at an exact step."""


def _now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _require_platform():
    if not _SUPPORTED:
        raise ArchiveError("this platform lacks no-follow or directory-relative file access, which backups need. "
                           "Nothing was done.")


# ---- flushing -------------------------------------------------------------------------

class _Flusher(object):
    """Strict flushing for the archive. An I/O error is raised and never retried. `level` drops to "reduced" when
    the platform cannot do a full flush (macOS without F_FULLFSYNC, or a platform this was not written for)."""

    def __init__(self):
        self.level = "full" if PLATFORM.startswith("linux") or PLATFORM == "darwin" else "reduced"

    def file(self, fd):
        os.fsync(fd)
        self.drive(fd)

    def folder(self, fd):
        os.fsync(fd)

    def drive(self, fd):
        """macOS only: ask the drive to empty its cache. Also covers folders fsync'ed just before."""
        if PLATFORM != "darwin":
            return
        full = getattr(fcntl, "F_FULLFSYNC", None)
        if full is None:
            self.level = "reduced"
            return
        try:
            fcntl.fcntl(fd, full)
        except OSError as exc:
            if exc.errno not in _FLUSH_UNSUPPORTED:
                raise
            self.level = "reduced"


# ---- safe access ----------------------------------------------------------------------

def _resolved(path):
    """The path with its PARENT resolved. The last component is left as it is, so a link there is seen."""
    path = path.rstrip(os.sep) or os.sep
    parent, name = os.path.split(path)
    if name in ("", ".", ".."):
        return os.path.realpath(path)
    return os.path.join(os.path.realpath(parent or "."), name)


def _within(path, folder):
    """True if `path` is `folder` or below it, compared by identity (so letter case and links do not matter)."""
    try:
        target = os.stat(folder)
    except OSError:
        return False
    path = os.path.realpath(path)
    while True:
        try:
            st = os.stat(path)
            if (st.st_dev, st.st_ino) == (target.st_dev, target.st_ino):
                return True
        except OSError:
            pass
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent


def _check_dir(fd, path):
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode):
        raise ArchiveError("%s is not a folder" % path)
    if st.st_uid != os.geteuid():
        raise ArchiveError("%s is not owned by you" % path)
    if st.st_mode & 0o022:
        raise ArchiveError("%s is writable by group or others (mode %o); run chmod go-w on it"
                           % (path, stat.S_IMODE(st.st_mode)))


def _open_dir(name, path, dir_fd=None):
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ArchiveError("%s cannot be used as a folder (a link, or not a folder): %s" % (path, exc.strerror))
    try:
        _check_dir(fd, path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _make_dir(name, path, dir_fd, flush):
    """Open the folder, creating it (owner only) first if absent."""
    try:
        os.mkdir(name, 0o700, dir_fd=dir_fd)
        created = True
    except FileExistsError:
        created = False
    fd = _open_dir(name, path, dir_fd)
    if created:
        try:
            os.fchmod(fd, 0o700)
            flush.folder(dir_fd)
        except BaseException:
            os.close(fd)
            raise
    return fd


def _read_regular(name, path, limit, dir_fd=None, owned=False):
    """The bytes of a regular file with exactly one name, without following a link; None if there is none."""
    try:
        fd = os.open(name, os.O_RDONLY | _FILE_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ArchiveError("%s is a symbolic link; it was not followed" % path)
        raise ArchiveError("cannot read %s: %s" % (path, exc.strerror))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ArchiveError("%s is not a regular file" % path)
        if st.st_nlink != 1:
            raise ArchiveError("%s has %d hard links; only a file with one name is read" % (path, st.st_nlink))
        if owned and (st.st_uid != os.geteuid() or st.st_mode & 0o022):
            raise ArchiveError("%s is not owned by you, or is writable by others" % path)
        chunks, total = [], 0
        while True:
            block = os.read(fd, 1 << 20)
            if not block:
                return b"".join(chunks)
            total += len(block)
            if total > limit:
                raise ArchiveError("%s is larger than %d bytes" % (path, limit))
            chunks.append(block)
    except OSError as exc:
        raise ArchiveError("cannot read %s: %s" % (path, exc.strerror))
    finally:
        os.close(fd)


def _write_new(name, path, data, dir_fd, flush):
    """Create the file (never an existing one), write all of it, flush it and read it back."""
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, 0o600, dir_fd=dir_fd)
    try:
        os.fchmod(fd, 0o600)
        _checkpoint("file_created")
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.EIO, "a write made no progress")
            view = view[written:]
        _checkpoint("file_written")
        flush.file(fd)
    finally:
        os.close(fd)
    if _read_regular(name, path, len(data), dir_fd=dir_fd) != data:
        raise OSError(errno.EIO, "%s read back differently from what was written" % path)


def _drive_flush(name, dir_fd, flush):
    fd = os.open(name, os.O_RDONLY | _FILE_FLAGS, dir_fd=dir_fd)
    try:
        flush.drive(fd)
    finally:
        os.close(fd)


# ---- what a captured pair is ----------------------------------------------------------

def _analyse(snapshot, journal, path, context):
    """Facts about a pair of byte strings (either may be None). `valid` means: a chained ledger that passes the
    normal load checks, with the snapshot at the journal's head and no uncommitted tail."""
    cal, master, charges = context
    info = {"validity": "invalid", "problem": None,
            "snapshot": {"present": snapshot is not None, "generation": None, "head": None},
            "journal": {"present": journal is not None, "generation": None, "head": None, "events": None,
                        "first_commit": None, "tail": None}}
    problems, view, state = [], None, None
    if journal is None:
        problems.append("there is no journal")
    else:
        try:
            view = parse(journal)
        except IndiaMarketError as exc:
            problems.append(str(exc))
        else:
            first = [h for h, rec in view.commits.items() if rec["generation"] == 1]
            info["journal"].update(generation=view.generation, head=view.head, events=len(view.committed),
                                   first_commit=first[0] if first else None, tail=view.has_tail)
    if snapshot is None:
        problems.append("there is no snapshot")
    else:
        try:
            state = _read_state(path, snapshot)
            block = state.get("journal")
            if isinstance(block, dict):
                if type(block.get("generation")) is int and block["generation"] >= 0:
                    info["snapshot"]["generation"] = block["generation"]
                if isinstance(block.get("head"), str) and re.match(r"[0-9a-f]{64}\Z", block["head"]):
                    info["snapshot"]["head"] = block["head"]
            reason = PaperLedger.check_pair(state, view, path, cal, master, charges)
            if reason:
                problems.append(reason)
        except (IndiaMarketError, ArithmeticError, AttributeError, KeyError, IndexError, TypeError, ValueError,
                RecursionError) as exc:
            problems.append(str(exc) or exc.__class__.__name__)
    if problems:
        info["problem"] = "; ".join(problems)[:600]
    else:
        info["validity"] = "valid"
    return info


def _has_credential(data):
    """A screen by FIELD NAME. Text that does not parse as JSON (or JSON lines) is searched as a whole, which can
    refuse harmless files. A secret stored under an innocent field name is not detected."""
    text = data.decode("utf-8", "replace")
    documents = []
    try:
        documents.append(json.loads(text))
    except (ValueError, RecursionError):
        try:
            documents = [json.loads(line) for line in text.split("\n") if line]
        except (ValueError, RecursionError):
            return _CREDENTIAL_KEY.search(text) is not None
    try:
        for document in documents:
            _scan_for_credentials(document)
    except (LedgerError, RecursionError):
        return True
    return False


def _reference(name, folder):
    """(manifest entry, bytes to copy or None). The files are copied for reading only and never copied back."""
    path = os.path.join(folder, name)
    entry = {"status": "absent", "path": path, "size": None, "sha256": None, "modified_utc": None, "detail": None}
    try:
        modified = os.lstat(path).st_mtime
        data = _read_regular(path, path, MAX_REFERENCE)
    except FileNotFoundError:
        return entry, None
    except (ArchiveError, OSError) as exc:
        entry.update(status="refused", detail=str(exc))
        return entry, None
    if data is None:
        return entry, None
    if _has_credential(data):                       # not even its size or hash is recorded
        entry.update(status="excluded", detail="holds a credential-like field")
        return entry, None
    entry.update(size=len(data), sha256=_sha(data),
                 modified_utc=datetime.fromtimestamp(modified, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    try:
        json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        entry.update(status="malformed", detail="not valid JSON, so it cannot be screened and was not copied")
        return entry, None
    entry["status"] = "present"
    return entry, data


# ---- where things live ----------------------------------------------------------------

def _locate(ledger_path, archive):
    ledger = _resolved(ledger_path)
    folder = os.path.dirname(ledger)
    stem = os.path.splitext(os.path.basename(ledger))[0]
    if stem in ("", ".", ".."):
        raise ArchiveError("%s is not a usable ledger file name" % ledger_path)
    root = _resolved(archive or DEFAULT_ARCHIVE)
    if _within(root, folder) or (os.path.isdir(root) and _within(folder, root)):
        raise ArchiveError("the backup folder %s and the ledger folder %s must not be inside one another. Use "
                           "--archive to choose another backup folder." % (root, folder))
    name = "%s-%s" % (stem, _sha(os.fsencode(ledger))[:12])
    return {"ledger": ledger, "folder": folder, "stem": stem, "root": root, "name": name,
            "home": os.path.join(root, name)}


def _owner_record(where):
    return {"format": FORMAT, "ledger": where["ledger"], "stem": where["stem"]}


def _check_owner(home_fd, where):
    path = os.path.join(where["home"], OWNER)
    data = _read_regular(OWNER, path, MAX_MANIFEST, dir_fd=home_fd, owned=True)
    if data is None:
        return False
    try:
        record = json.loads(data.decode("utf-8"))
    except ValueError:
        record = None
    if record != _owner_record(where):
        raise ArchiveError("%s does not belong to the ledger %s (or is damaged); the folder was not used"
                           % (path, where["ledger"]))
    return True


def _check_lock_file(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ArchiveError("%s is not a regular file with one name" % path)


# ---- create ---------------------------------------------------------------------------

def _capture(where):
    """Read both live files once, under the ledger's shared lock."""
    ledger = where["ledger"]
    journal, lock = PaperLedger.journal_path(ledger), PaperLedger.lock_path(ledger)
    _check_lock_file(lock)

    def reader():
        held = os.path.lexists(lock)
        return (_read_regular(ledger, ledger, MAX_SOURCE), _read_regular(journal, journal, MAX_SOURCE),
                held, _now_utc())

    return consistent_read(lock, reader)


def create(ledger_path, context, archive=None, keep_invalid=False):
    """Publish one new generation and return a report. Raises without publishing a backup on any failure up to the
    manifest; a failure after it is reported as durability unconfirmed."""
    _require_platform()
    where = _locate(ledger_path, archive)
    try:
        snapshot, journal, lock_held, captured = _capture(where)
    except (OSError, IndiaMarketError) as exc:
        raise ArchiveError("no backup made: the ledger could not be read (%s)" % exc)
    _checkpoint("captured")
    if snapshot is None and journal is None:
        raise ArchiveError("no backup made: there is no ledger at %s" % where["ledger"])
    info = _analyse(snapshot, journal, where["ledger"], context)
    if info["validity"] != "valid":
        if not keep_invalid:
            raise ArchiveError("no backup made: the ledger did not pass the checks (%s). Add --keep-invalid to keep "
                               "the files as evidence, marked INVALID." % info["problem"])
        if any(data is not None and _has_credential(data) for data in (snapshot, journal)):
            raise ArchiveError("no backup made: the ledger files hold something that looks like a credential field, "
                               "which is never copied")
    references, copies = {}, {}
    for name in REFERENCE_FILES:
        references[name], data = _reference(name, where["folder"])
        if data is not None:
            copies[name] = data
    partial = any(r["status"] in ("malformed", "refused", "excluded") for r in references.values())
    progress = {"folder": None, "manifest_complete": False}
    try:
        return _publish(where, snapshot, journal, info, references, copies, partial, lock_held, captured, progress)
    except (OSError, IndiaMarketError) as exc:
        if progress["manifest_complete"]:
            raise ArchiveError("the backup %s was written but could not be confirmed (%s): durability is NOT "
                               "confirmed. Do not rely on it; make another.%s" % (progress["folder"], exc,
                               " Its durability record could NOT be withdrawn, so `list` may show it as confirmed: "
                               "treat it as unconfirmed." if progress.get("not_withdrawn") else ""))
        left = ""
        if progress["folder"]:
            left = " An incomplete folder was left at %s; it is not a backup and is not reused." % progress["folder"]
        raise ArchiveError("no backup made: %s.%s" % (str(exc).rstrip("."), left))


def _publish(where, snapshot, journal, info, references, copies, partial, lock_held, captured, progress):
    flush = _Flusher()
    root, home = where["root"], where["home"]
    parent = os.path.dirname(root)
    missing = []
    while not os.path.isdir(parent):
        missing.append(parent)
        parent = os.path.dirname(parent)
    if missing:
        os.makedirs(os.path.dirname(root), exist_ok=True)
    for path in missing:                                        # make the new folder entries durable
        fd = os.open(os.path.dirname(path), os.O_RDONLY)
        try:
            flush.folder(fd)
        finally:
            os.close(fd)
    fds = []
    try:
        fds.append(os.open(os.path.dirname(root), os.O_RDONLY | _DIRECTORY))
        parent_fd = fds[-1]
        fds.append(_make_dir(os.path.basename(root), root, parent_fd, flush))
        root_fd = fds[-1]
        fds.append(_make_dir(where["name"], home, root_fd, flush))
        home_fd = fds[-1]
        lock = os.path.join(home, "archive.lock")
        _check_lock_file(lock)
        with FileLock(lock, exclusive=True, create=True):
            _checkpoint("archive_locked")
            if not _check_owner(home_fd, where):
                tmp = ".owner-%s.tmp" % os.urandom(8).hex()
                record = (json.dumps(_owner_record(where), sort_keys=True) + "\n").encode("utf-8")
                _write_new(tmp, os.path.join(home, tmp), record, home_fd, flush)
                os.rename(tmp, OWNER, src_dir_fd=home_fd, dst_dir_fd=home_fd)       # absent, and we hold the lock
                flush.folder(home_fd)
            generations = os.path.join(home, "generations")
            fds.append(_make_dir("generations", generations, home_fd, flush))
            gens_fd = fds[-1]

            source = info["journal"] if info["journal"]["head"] else info["snapshot"]
            generation = source["generation"] or 0
            head12 = (source["head"] or _ZERO12)[:12]
            stamp = captured[:19].replace("-", "").replace(":", "") + "Z"
            for _ in range(3):
                ident = "g%d-%s-%s-%s" % (generation, head12, stamp, os.urandom(4).hex())
                try:
                    os.mkdir(ident, 0o700, dir_fd=gens_fd)             # fails if the name is taken, by anything
                    break
                except FileExistsError:
                    continue
            else:
                raise ArchiveError("three generation names in a row were already taken; nothing was modified")
            path = os.path.join(generations, ident)
            progress["folder"] = path
            fds.append(_open_dir(ident, path, gens_fd))
            gen_fd = fds[-1]
            os.fchmod(gen_fd, 0o700)
            _checkpoint("generation_created")

            files = {}

            def put(directory_fd, name, label, data):
                _write_new(name, os.path.join(path, label), data, directory_fd, flush)
                files[label] = {"size": len(data), "sha256": _sha(data)}
                _checkpoint("file_flushed")

            if snapshot is not None:
                put(gen_fd, SNAPSHOT, SNAPSHOT, snapshot)
            if journal is not None:
                put(gen_fd, JOURNAL, JOURNAL, journal)
            if copies:
                fds.append(_make_dir(REFERENCE, os.path.join(path, REFERENCE), gen_fd, flush))
                ref_fd = fds[-1]
                for name in sorted(copies):
                    put(ref_fd, name, REFERENCE + "/" + name, copies[name])
                flush.folder(ref_fd)
            anchor = SNAPSHOT if snapshot is not None else JOURNAL
            flush.folder(gen_fd)
            flush.folder(gens_fd)
            _drive_flush(anchor, gen_fd, flush)
            _checkpoint("folders_flushed")

            manifest = {"format": FORMAT, "kind": KIND, "id": ident, "reason": "manual",
                        "captured_at_utc": captured, "published_at_utc": _now_utc(), "lock_held": lock_held,
                        "validity": info["validity"], "problem": info["problem"], "data_flush": flush.level,
                        "ledger_name": os.path.basename(where["ledger"]), "snapshot": info["snapshot"],
                        "journal": info["journal"], "files": files, "references": references,
                        "references_status": "partial" if partial else "complete"}
            manifest["digest"] = _digest(manifest)
            data = (json.dumps(manifest, sort_keys=True, indent=1) + "\n").encode("utf-8")
            _write_manifest(gen_fd, os.path.join(path, MANIFEST), data, flush, progress)
            for fd in (gen_fd, gens_fd, home_fd, root_fd, parent_fd):
                flush.folder(fd)
            above = os.path.dirname(root)
            if above != os.path.dirname(above):
                _flush_above(os.path.dirname(above), os.fstat(parent_fd).st_dev, flush)
            _drive_flush(MANIFEST, gen_fd, flush)
            here, there = os.fstat(gen_fd), os.lstat(path)
            if (here.st_dev, here.st_ino) != (there.st_dev, there.st_ino):
                raise OSError("%s no longer names the folder that was written" % path)
            confirmed = flush.level == "full" and _confirm(gen_fd, path, ident, data, flush, progress)
            _checkpoint("published")
    finally:
        for fd in reversed(fds):
            os.close(fd)
    return {"id": ident, "path": path, "ledger": where["ledger"], "archive": where["home"], "manifest": manifest,
            "flush": flush.level, "durability": "confirmed" if confirmed else "unconfirmed"}


def _write_manifest(gen_fd, path, data, flush, progress):
    fd = os.open(MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, 0o600, dir_fd=gen_fd)
    try:
        os.fchmod(fd, 0o600)
        _checkpoint("manifest_created")
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.EIO, "a write made no progress")
            view = view[written:]
        progress["manifest_complete"] = True          # from here a reader can see a complete manifest
        _checkpoint("manifest_written")
        flush.file(fd)
    finally:
        os.close(fd)
    if _read_regular(MANIFEST, path, MAX_MANIFEST, dir_fd=gen_fd) != data:
        raise OSError(errno.EIO, "the manifest read back differently from what was written")


def _flush_above(folder, device, flush):
    """Flush every folder from `folder` up to the filesystem boundary, so that the entry of a folder made by an
    earlier, unfinished run is flushed too. A folder we may not open or flush was not made by us."""
    while True:
        try:
            fd = os.open(folder, os.O_RDONLY | _DIRECTORY)
            try:
                if os.fstat(fd).st_dev != device:
                    return
                flush.folder(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS, errno.EINVAL):
                raise
        if folder == os.path.dirname(folder):
            return
        folder = os.path.dirname(folder)


def _status_record(ident, manifest_bytes):
    record = {"format": FORMAT, "kind": STATUS_KIND, "id": ident, "manifest_sha256": _sha(manifest_bytes)}
    record["digest"] = _digest(record)
    return (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")


def _confirm(gen_fd, path, ident, manifest_bytes, flush, progress):
    """Record that the publication's flushes succeeded. Called only after all of them did. Returns True if the
    record is in place and flushed; a failure leaves no durability.json behind."""
    _write_new(PENDING, os.path.join(path, PENDING), _status_record(ident, manifest_bytes), gen_fd, flush)
    _checkpoint("status_pending")
    if flush.level != "full":
        return False
    if os.path.lexists(os.path.join(path, STATUS)):
        raise OSError(errno.EEXIST, "a durability record is already there; it was not replaced")
    os.rename(PENDING, STATUS, src_dir_fd=gen_fd, dst_dir_fd=gen_fd)
    try:
        _checkpoint("status_renamed")
        flush.folder(gen_fd)
        _drive_flush(STATUS, gen_fd, flush)
    except BaseException:
        _withdraw(gen_fd, flush, progress)
        raise
    if flush.level != "full":
        _withdraw(gen_fd, flush, progress)
        return False
    return True


def _withdraw(gen_fd, flush, progress):
    """Take the record out of use by renaming it (nothing is deleted)."""
    try:
        os.rename(STATUS, REVOKED, src_dir_fd=gen_fd, dst_dir_fd=gen_fd)
    except OSError:
        progress["not_withdrawn"] = True
        return
    try:
        flush.folder(gen_fd)
    except OSError:
        pass                  # the publication is already being reported as unconfirmed


def _digest(manifest):
    body = dict((k, v) for k, v in manifest.items() if k != "digest")
    return _sha(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8"))


# ---- reading the archive (creates and changes nothing) --------------------------------

def _check_generation(gen_fd, ident, path, ledger, context):
    """Recompute everything from the files. Returns (status, detail, manifest): status is "valid", "invalid"
    (an intact copy of a pair that did not pass), "incomplete" or "damaged". An intact generation's manifest also
    gets "confirmed" in the returned copy: whether its durability record is there and matches."""
    data = _read_regular(MANIFEST, os.path.join(path, MANIFEST), MAX_MANIFEST, dir_fd=gen_fd, owned=True)
    if data is None:
        return "incomplete", "there is no manifest", None
    try:
        manifest = json.loads(data.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError
    except (ValueError, RecursionError):
        return "incomplete", "the manifest is not complete JSON", None
    try:
        if set(manifest) != MANIFEST_KEYS or manifest["format"] != FORMAT or manifest["kind"] != KIND:
            return "damaged", "the manifest has unknown fields or an unknown format", None
        if manifest["digest"] != _digest(manifest):
            return "damaged", "the manifest does not match its own digest", None
        if manifest["id"] != ident:
            return "damaged", "the manifest belongs to another generation", None
        files, references = manifest["files"], manifest["references"]
        if set(references) != set(REFERENCE_FILES) or \
                any(r["status"] not in REFERENCE_STATUSES for r in references.values()):
            return "damaged", "the reference list is not as expected", None
        copied = sorted(n for n, r in references.items() if r["status"] == "present")
        allowed = {SNAPSHOT, JOURNAL} | {REFERENCE + "/" + n for n in copied}
        if not set(files) <= allowed or not {REFERENCE + "/" + n for n in copied} <= set(files):
            return "damaged", "the file list is not as expected", None
        for key, name in (("snapshot", SNAPSHOT), ("journal", JOURNAL)):
            if manifest[key]["present"] != (name in files):
                return "damaged", "the file list is not as expected", None
        top = {MANIFEST} | {n for n in files if "/" not in n} | ({REFERENCE} if copied else set())
        present = set(os.listdir(gen_fd))
        state_files = present & {STATUS, PENDING, REVOKED}
        if len(state_files) > 1 or present - state_files != top:
            return "damaged", "files are missing from, or were added to, the folder", None
        contents = {}
        ref_fd = _open_dir(REFERENCE, os.path.join(path, REFERENCE), gen_fd) if copied else None
        try:
            if ref_fd is not None and sorted(os.listdir(ref_fd)) != copied:
                return "damaged", "reference files are missing or were added", None
            for label, expected in files.items():
                directory = ref_fd if "/" in label else gen_fd
                content = _read_regular(label.split("/")[-1], os.path.join(path, label), MAX_SOURCE,
                                        dir_fd=directory, owned=True)
                if content is None or len(content) != expected["size"] or _sha(content) != expected["sha256"]:
                    return "damaged", "%s does not match its recorded size and hash" % label, None
                contents[label] = content
        finally:
            if ref_fd is not None:
                os.close(ref_fd)
        info = _analyse(contents.get(SNAPSHOT), contents.get(JOURNAL), ledger, context)
        if (info["validity"], info["snapshot"], info["journal"]) != \
                (manifest["validity"], manifest["snapshot"], manifest["journal"]):
            return "damaged", "the manifest's description does not match what the files contain", None
        source = info["journal"] if info["journal"]["head"] else info["snapshot"]
        if not ident.startswith("g%d-%s-" % (source["generation"] or 0, (source["head"] or _ZERO12)[:12])):
            return "damaged", "the folder name does not match the files", None
        confirmed = False
        if STATUS in state_files:
            record = _read_regular(STATUS, os.path.join(path, STATUS), MAX_MANIFEST, dir_fd=gen_fd, owned=True)
            if record != _status_record(ident, data) or manifest["data_flush"] != "full":
                return "damaged", "the durability record does not match this backup", None
            confirmed = True
        manifest = dict(manifest, confirmed=confirmed)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return "damaged", "the manifest has a field of the wrong kind", None
    return info["validity"], info["problem"], manifest


def _entry(gens_fd, generations, name, ledger, context):
    path = os.path.join(generations, name)
    result = {"id": name, "path": path, "status": "damaged", "detail": None, "manifest": None}
    if not ID_PATTERN.match(name):
        result["detail"] = "not a generation name"
        return result
    try:
        gen_fd = _open_dir(name, path, gens_fd)
        try:
            result["status"], result["detail"], result["manifest"] = \
                _check_generation(gen_fd, name, path, ledger, context)
        finally:
            os.close(gen_fd)
    except FileNotFoundError:
        result["detail"] = "not found"
    except (ArchiveError, OSError) as exc:
        result["detail"] = str(exc)
    return result


def inspect(ledger_path, context, archive=None, ident=None):
    """The checked generations for this ledger (one of them if `ident` is given), oldest capture first."""
    _require_platform()
    if ident is not None and not ID_PATTERN.match(ident):
        raise ArchiveError("%r is not a backup ID" % ident)
    where = _locate(ledger_path, archive)
    home, generations = where["home"], os.path.join(where["home"], "generations")
    report = {"ledger": where["ledger"], "archive": home, "entries": []}

    def reader():
        fds, entries = [], []
        try:
            fds.append(_open_dir(where["root"], where["root"]))
            fds.append(_open_dir(where["name"], home, fds[-1]))
            _check_owner(fds[-1], where)
            fds.append(_open_dir("generations", generations, fds[-1]))
            names = [ident] if ident is not None else sorted(os.listdir(fds[-1]))
            for name in names:
                entries.append(_entry(fds[-1], generations, name, where["ledger"], context))
        except FileNotFoundError:
            pass                                             # no backups have been made
        finally:
            for fd in reversed(fds):
                os.close(fd)
        return entries

    lock = os.path.join(home, "archive.lock")
    try:
        _check_lock_file(lock)
        entries = consistent_read(lock, reader)
    except OSError as exc:
        raise ArchiveError("cannot read the backup folder %s: %s" % (home, exc))
    if ident is not None and (not entries or entries[0]["detail"] == "not found"):
        raise ArchiveError("there is no backup %s in %s" % (ident, home))
    report["entries"] = sorted(entries, key=lambda e: (e["manifest"]["captured_at_utc"] if e["manifest"] else "",
                                                       e["id"]))
    return report


# ---- command line ---------------------------------------------------------------------

def add_arguments(sub, common):
    parser = sub.add_parser("backup", help="make and check copies of the ledger (there is no restore)")
    actions = parser.add_subparsers(dest="action", required=True)
    for name, text in (("create", "copy the ledger and journal into a new backup"),
                       ("list", "list the backups of this ledger"),
                       ("verify", "re-check one backup, or all of them"),
                       ("show", "details of one backup")):
        p = actions.add_parser(name, parents=[common], help=text)
        p.add_argument("--archive", help="backup folder (default: %s)" % DEFAULT_ARCHIVE)
        if name == "create":
            p.add_argument("--keep-invalid", action="store_true",
                           help="also keep files that fail the checks, marked INVALID")
        if name in ("verify", "show"):
            p.add_argument("id", nargs="?" if name == "verify" else None, help="backup ID")
        if name == "list":
            p.add_argument("--all", action="store_true", help="also list incomplete and damaged folders")


def _position(manifest):
    part = manifest["journal"] if manifest["journal"]["head"] else manifest["snapshot"]
    if not part["head"]:
        return "generation unknown, head unknown"
    return "generation %d, head %s" % (part["generation"], part["head"])


def _durability(manifest):
    if manifest["confirmed"]:
        return ("durability: confirmed when created (the flush calls reported success; this is not proof of "
                "power-loss safety)")
    return "durability: UNCONFIRMED - do not rely on this backup as preservation"


def _captured(manifest):
    return "captured at %s, %s; later commits are not included" % (manifest["captured_at_utc"], _position(manifest))


def _flush_text(level):
    if level == "full":
        return "data flush: full flush calls succeeded (this is not proof of power-loss safety)"
    return "data flush: REDUCED - a full flush was not available; do not count this as preservation"


def run(args, context, say):
    """Exit codes: 0 ok; 4 done, with a warning (INVALID source or unconfirmed durability); 1 failed or damaged."""
    if args.action == "create":
        if args.now:
            raise ArchiveError("backup create is not allowed with --now: a session with a pinned time is read-only")
        rep = create(args.ledger, context, args.archive, args.keep_invalid)
        m = rep["manifest"]
        say("ledger:  %s" % rep["ledger"])
        say("backup:  %s" % rep["id"])
        say("folder:  %s" % rep["path"])
        say(_captured(m))
        say("source pair: %s" % ("passed the consistency checks" if m["validity"] == "valid"
                                 else "INVALID - %s" % m["problem"]))
        say(_flush_text(rep["flush"]))
        say(_durability(dict(m, confirmed=rep["durability"] == "confirmed")))
        say("reference files: %s (%s)" % (m["references_status"], ", ".join(
            "%s %s" % (n, m["references"][n]["status"]) for n in REFERENCE_FILES)))
        if not m["lock_held"]:
            say("note: no ledger lock file existed, so the files were read without a lock")
        return 0 if m["validity"] == "valid" and rep["durability"] == "confirmed" else 4
    rep = inspect(args.ledger, context, args.archive, getattr(args, "id", None))
    entries = rep["entries"]
    say("ledger:  %s" % rep["ledger"])
    say("archive: %s" % rep["archive"])
    if not entries:
        say("no backups found here")
        return 0
    if args.action == "list":
        hidden = 0
        for e in entries:
            if e["status"] in ("valid", "invalid"):
                m = e["manifest"]
                say("%s  %s  durability %s  %s  data flush %s  references %s" % (
                    e["id"], "consistent" if e["status"] == "valid" else "INVALID",
                    "confirmed" if m["confirmed"] else "UNCONFIRMED (do not rely on it)", _captured(m),
                    m["data_flush"], m["references_status"]))
            elif args.all:
                say("%s  %s - NOT A USABLE BACKUP: %s" % (e["id"], e["status"].upper(), e["detail"]))
            else:
                hidden += 1
        if hidden:
            say("%d incomplete or damaged folder(s) not listed; --all shows them" % hidden)
        return 0
    worst = 0
    for e in entries:
        if e["status"] == "valid":
            say("%s  internally consistent (not proof that it is complete, genuine or current)" % e["id"])
        elif e["status"] == "invalid":
            say("%s  intact copy of an INVALID pair: %s" % (e["id"], e["detail"]))
            worst = worst or 4
        else:
            say("%s  %s: %s" % (e["id"], e["status"].upper(), e["detail"]))
            worst = 1
        if e["manifest"]:
            say("  " + _durability(e["manifest"]))
            if not e["manifest"]["confirmed"]:
                worst = worst or 4
        if args.action == "show" and e["manifest"]:
            m = e["manifest"]
            say(_captured(m))
            say("published at %s; ledger lock held during capture: %s" % (
                m["published_at_utc"], "yes" if m["lock_held"] else "no"))
            say("data flush recorded at creation: %s (the manifest alone cannot show that the final flush "
                "succeeded; the durability line does)" % m["data_flush"])
            for name in sorted(m["files"]):
                say("  %s  %d bytes  sha256 %s" % (name, m["files"][name]["size"], m["files"][name]["sha256"]))
            say("reference files: %s (%s)" % (m["references_status"], ", ".join(
                "%s %s" % (n, m["references"][n]["status"]) for n in REFERENCE_FILES)))
    return worst
