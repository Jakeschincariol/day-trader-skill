"""The ledger's commit lock: an advisory flock(2) on a small side file (macOS and Linux only).

Writers take it EXCLUSIVELY, only while they commit (never for the whole session). Readers take it SHARED
while they read the snapshot and the journal, so they see a consistent pair; they never create the file, so a
read-only session writes nothing at all.

The one window is a reader that finds NO lock file: either no writer has ever touched this ledger (a file written
before the journal existed), or a first-time writer (a new ledger, a migration) has not created it yet. Every
writer creates the lock file BEFORE it changes any ledger file, so `consistent_read` reads without a lock and then
checks the lock file again: if it is still absent no writer had started, so nothing can have changed under the
reader; if it has appeared (or the unlocked read failed and it has appeared) the read is repeated under a shared
lock, which waits for the writer to finish. A mixed snapshot/journal pair is therefore never accepted.
The operating system drops the lock when the process dies, so there is no stale lock to clean up.

WRITER QUEUE. flock has no writer priority, so readers that overlap can keep a writer out. Beside the lock file,
`<lock>.queue/` holds a permanent `mutex` and one ticket per queued or committing writer.

  writer: create the lock file; under the mutex publish ticket number highest+1 (locked BEFORE it is renamed into
          view); wait until no lower-numbered ticket is live; lock the lock file exclusively; afterwards unlock it,
          remove the ticket, and only then drop the ticket's lock.
  reader: wait while any ticket is live; lock the lock file shared; look AGAIN while holding it and back off if a
          ticket has appeared.

A ticket is live while its owner holds it exclusively (probed with a non-blocking shared lock; PIDs are never used).
Stale tickets and unfinished `tmp-` files are removed only by a writer holding the mutex. Readers never create or
remove anything. Writers are served strictly in publication order (not the order they asked in: the mutex itself is
not a queue). Readers have no fairness guarantee. Every process must use this protocol for it to hold; an older one
is still excluded by the lock file but ignores the queue. The queue directory and mutex are never removed.
"""

import errno
import fcntl
import os
import re
import stat
import time

from .errors import LedgerBusyError, LedgerError

TIMEOUT = 10.0               # seconds a commit waits for another session; read at call time
_POLL = 0.02
QUEUE_SUFFIX = ".queue"
MUTEX = "mutex"
_TICKET = re.compile(r"t-([0-9]{20})-[0-9a-f]{16}\Z")
_UNFINISHED = re.compile(r"tmp-[0-9a-f]{16}\Z")
_NOFOLLOW = os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)     # O_NONBLOCK: a planted FIFO cannot hang


def _checkpoint(name):
    """Does nothing. The tests replace it to pause or end a process at an exact step of the protocol."""


def _flock(fd, how, path):
    """One non-blocking attempt: True if the lock was taken, False if someone else holds it."""
    try:
        fcntl.flock(fd, how | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            raise LedgerError("cannot lock %s: %s" % (path, exc))
        return False
    return True


def _pause_or_give_up(deadline, path, blocked):
    _checkpoint(blocked)
    if time.monotonic() >= deadline:
        raise LedgerBusyError("another session holds the ledger lock (%s) and did not release it within "
                              "%.1f seconds. Nothing was written. Try again in a moment." % (path, TIMEOUT))
    time.sleep(_POLL)


def _open_regular(name, flags, path, dir_fd=None):
    """Open a lock, mutex or ticket file. Links and anything that is not a regular file are refused."""
    try:
        fd = os.open(name, flags | _NOFOLLOW, 0o600, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LedgerError("the lock path %s is a symbolic link; it is refused" % path)
        raise LedgerError("cannot open the ledger lock %s: %s" % (path, exc))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise LedgerError("the lock path %s is not a regular file; it is refused" % path)
    return fd


def _open_queue(path, owner):
    """A descriptor for the queue directory, or None if there is none. It must be a real directory (not a link),
    belong to the owner of the lock file and be writable by nobody else."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LedgerError("cannot open the writer queue %s (it must be a directory, not a link): %s" % (path, exc))
    info = os.fstat(fd)
    if info.st_uid != owner or info.st_mode & 0o022:
        os.close(fd)
        raise LedgerError("the writer queue %s has the wrong owner or is writable by others; it is refused" % path)
    return fd


def _is_live(queue_fd, name, path):
    """True while the ticket's owner holds it. A ticket that has vanished is not live; one that cannot be examined
    is an error, never "stale"."""
    try:
        fd = _open_regular(name, os.O_RDONLY, os.path.join(path, name), dir_fd=queue_fd)
    except FileNotFoundError:
        return False
    try:
        return not _flock(fd, fcntl.LOCK_SH, os.path.join(path, name))
    finally:
        os.close(fd)                                        # also drops the probe's shared lock


def _discard(name, queue_fd):
    """Remove a queue entry if possible. A leftover unlocked entry blocks nobody and is retried by a later writer."""
    try:
        os.unlink(name, dir_fd=queue_fd)
    except OSError:
        pass


def _clean(queue_fd, path):
    """ONLY under the mutex. Remove stale tickets and unfinished files; return the highest ticket number left."""
    highest = 0
    for name in os.listdir(queue_fd):
        ticket = _TICKET.match(name)
        if ticket:
            highest = max(highest, int(ticket.group(1)))
            if not _is_live(queue_fd, name, path):
                _checkpoint("stale_probed")
                _discard(name, queue_fd)
                _checkpoint("stale_removed")
        elif _UNFINISHED.match(name):
            _discard(name, queue_fd)                        # its creator held the mutex, so it is gone
    return highest


def consistent_read(lock_path, reader):
    """Call reader() (which reads the ledger files) so that it sees one consistent set of files; see above."""
    with FileLock(lock_path, exclusive=False, create=False) as held:
        unlocked = held.fd is None
        if not unlocked:
            return reader()
        try:
            result = reader()
        except Exception:
            if not os.path.lexists(lock_path):
                raise                                   # no writer ever started: the failure is real
        else:
            if not os.path.lexists(lock_path):
                return result                           # no writer started before we finished: nothing changed
    with FileLock(lock_path, exclusive=False, create=False):
        return reader()                                 # a writer appeared meanwhile: read again, behind it


class FileLock(object):
    """Shared and never creating (a reader), or exclusive and creating (a writer, through the queue).
    `fd` stays None for a reader that found no lock file. TIMEOUT bounds the whole acquisition."""

    def __init__(self, path, exclusive, create):
        if bool(exclusive) != bool(create):
            raise ValueError("a ledger lock is either a reader (shared, no create) or a writer (exclusive, create)")
        self.path, self.exclusive, self.create = path, bool(exclusive), bool(create)
        self.queue = path + QUEUE_SUFFIX
        self.fd = self._queue_fd = self._ticket_fd = self._ticket = None
        self._locked = False

    def __enter__(self):
        deadline = time.monotonic() + max(0.0, TIMEOUT)
        try:
            if self.exclusive:
                self._enter_writer(deadline)
            else:
                self._enter_reader(deadline)
        except FileNotFoundError:
            self._release()
            raise
        except OSError as exc:                              # read-only folder, full disk, ...: before any commit
            self._release()
            raise LedgerError("cannot use the ledger lock %s or its writer queue: %s. Nothing was written."
                              % (self.path, exc))
        except BaseException:
            self._release()
            raise
        return self

    def __exit__(self, *exc_info):
        self._release()
        return False

    # ---- reader: creates nothing, removes nothing --------------------------------
    def _enter_reader(self, deadline):
        try:
            self.fd = _open_regular(self.path, os.O_RDONLY, self.path)
        except FileNotFoundError:
            return                                          # never created: nobody has ever committed
        owner = os.fstat(self.fd).st_uid
        while True:
            if not self._writers_waiting(owner):
                if _flock(self.fd, fcntl.LOCK_SH, self.path):
                    self._locked = True
                    _checkpoint("reader_shared_locked")
                    if not self._writers_waiting(owner):    # look again WHILE holding the shared lock
                        _checkpoint("reader_admitted")
                        return
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                    self._locked = False
                    _checkpoint("reader_backed_off")
            _pause_or_give_up(deadline, self.path, "reader_deferred")

    def _writers_waiting(self, owner):
        queue_fd = _open_queue(self.queue, owner)
        if queue_fd is None:
            return False
        try:
            return any(_is_live(queue_fd, name, self.queue)
                       for name in os.listdir(queue_fd) if _TICKET.match(name))
        finally:
            os.close(queue_fd)

    # ---- writer -------------------------------------------------------------------
    def _enter_writer(self, deadline):
        self.fd = _open_regular(self.path, os.O_RDWR | os.O_CREAT, self.path)      # BEFORE any ledger change
        _checkpoint("lock_created")
        owner = os.fstat(self.fd).st_uid
        try:
            os.mkdir(self.queue, 0o700)
        except FileExistsError:
            pass
        else:
            os.chmod(self.queue, 0o700)                     # whatever the umask said
        _checkpoint("queue_created")
        self._queue_fd = _open_queue(self.queue, owner)
        if self._queue_fd is None:
            raise LedgerError("the writer queue %s disappeared" % self.queue)
        self._publish(deadline)
        number = self._ticket
        while any(name < number and _is_live(self._queue_fd, name, self.queue)
                  for name in os.listdir(self._queue_fd) if _TICKET.match(name)):
            _pause_or_give_up(deadline, self.path, "turn_blocked")
        _checkpoint("turn_reached")
        while not _flock(self.fd, fcntl.LOCK_EX, self.path):
            _pause_or_give_up(deadline, self.path, "main_blocked")
        self._locked = True
        _checkpoint("main_locked")

    def _publish(self, deadline):
        mutex_path = os.path.join(self.queue, MUTEX)
        mutex = _open_regular(MUTEX, os.O_RDWR | os.O_CREAT, mutex_path, dir_fd=self._queue_fd)
        try:
            os.fchmod(mutex, 0o600)
            _checkpoint("mutex_created")
            while not _flock(mutex, fcntl.LOCK_EX, mutex_path):
                _pause_or_give_up(deadline, self.path, "mutex_blocked")
            _checkpoint("mutex_locked")
            number = _clean(self._queue_fd, self.queue) + 1
            suffix = os.urandom(8).hex()
            unfinished = "tmp-" + suffix
            fd = os.open(unfinished, os.O_RDWR | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=self._queue_fd)
            try:
                os.fchmod(fd, 0o600)
                _checkpoint("ticket_created")
                if not _flock(fd, fcntl.LOCK_EX, unfinished):
                    raise LedgerError("cannot lock a new ticket in %s" % self.queue)
                _checkpoint("ticket_locked")
                name = "t-%020d-%s" % (number, suffix)
                os.rename(unfinished, name, src_dir_fd=self._queue_fd, dst_dir_fd=self._queue_fd)    # atomic
            except BaseException:
                os.close(fd)
                _discard(unfinished, self._queue_fd)
                raise
            self._ticket_fd, self._ticket = fd, name
            _checkpoint("ticket_published")
        finally:
            os.close(mutex)
        _checkpoint("mutex_released")

    # ---- release: safe to repeat, and never raises OSError after a commit ---------
    def _release(self):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            try:
                if self._locked:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass                                        # closing drops it
            finally:
                self._locked = False
                _close_quietly(fd)
            if self.exclusive:
                _checkpoint("main_released")
        if self._ticket is not None:
            name, self._ticket = self._ticket, None
            _discard(name, self._queue_fd)                  # remove while still locked, then drop the lock
            _checkpoint("ticket_removed")
        for attribute in ("_ticket_fd", "_queue_fd"):
            fd = getattr(self, attribute)
            if fd is not None:
                setattr(self, attribute, None)
                _close_quietly(fd)


def _close_quietly(fd):
    try:
        os.close(fd)
    except OSError:
        pass
