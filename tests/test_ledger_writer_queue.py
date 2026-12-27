"""The writer queue (india_market/filelock.py). Separate processes are stopped at exact protocol steps through
filelock._checkpoint and released by a message on a per-checkpoint pipe, so no ordering here depends on timing. The
only real waits are the timeout tests (against a lock that is never released). Every wait has a watchdog.

Pipes, not multiprocessing.Event: Event.set() blocks for ever if a process that was waiting on the event has been
killed, which would hang the very run whose watchdog killed it."""
import contextlib
import errno
import fcntl
import io
import multiprocessing
import os
import re
import signal
import stat
import unittest
from unittest import mock

import india_support
from india_support import fixture
from india_market import cli, filelock
from india_market import ledger as ledger_module
from india_market.errors import LedgerBusyError, LedgerError, StaleLedgerError
from india_market.ledger import PaperLedger
from test_ledger_integrity import CAL, CHARGES, MASTER, T, open_bytes
from test_ledger_journal import JBase

WATCHDOG = 60
REAP = 10                                            # how long a killed child may take to disappear
CTX = multiprocessing.get_context("spawn")          # the same start method on Linux and macOS
TICKET = re.compile(r"t-[0-9]{20}-[0-9a-f]{16}\Z")


# ---- the child process ---------------------------------------------------------------------
def _load(path, read_only=False):
    return PaperLedger.load(path, CAL, MASTER, CHARGES, read_only=read_only)


def _op(spec, hook, barrier):
    op, path = spec["op"], spec["path"]
    lock = PaperLedger.lock_path(path)
    if op in ("writer", "reader"):
        with filelock.FileLock(lock, exclusive=op == "writer", create=op == "writer"):
            hook("inside")
        return None
    if op == "save":
        led = _load(path)
        led.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        hook("loaded")
        real = PaperLedger._write_snapshot

        def snapshot(self, folder):
            hook("journal_written")
            real(self, folder)
            hook("snapshot_written")
        PaperLedger._write_snapshot = snapshot
        led.save()
        return led.generation
    if op == "load":
        led = _load(path, read_only=True)
        return (led.generation, len(led.trades()))
    if op in ("migrate", "migrate_dry", "recover", "recover_dry"):
        fn = PaperLedger.migrate if op.startswith("migrate") else PaperLedger.recover
        return fn(path, CAL, MASTER, CHARGES, apply=not op.endswith("_dry"))["applied"]
    barrier.wait(WATCHDOG)
    if op == "compete_writer":
        for _ in range(3):
            for _attempt in range(100):
                led = _load(path)
                led.buy("TCS", 1, "100", T("2030-03-05 11:00"))
                try:
                    led.save()
                    break
                except StaleLedgerError:
                    continue
            else:
                raise AssertionError("never won a save")
        return None
    for _ in range(10):                                         # compete_reader
        if not _load(path, read_only=True).verify():
            raise AssertionError("inconsistent read")
    return None


def _child(spec, pipe, gates, barrier):
    filelock.TIMEOUT = spec["timeout"]
    seen = set()
    log = os.open(spec["log"], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)

    def hook(name):
        first = name not in seen
        seen.add(name)
        if not first and name.endswith(("blocked", "deferred")):
            return                                              # polling loops report once
        os.write(log, ("%s %s\n" % (spec["name"], name)).encode())
        if spec["quiet"]:
            return
        if first:
            pipe.send(name)
            if name == spec["die_at"]:
                os._exit(9)
            if name in gates:
                if not gates[name].poll(WATCHDOG):
                    os._exit(3)
                gates[name].recv()
    filelock._checkpoint = hook
    try:
        pipe.send(("done", "ok", _op(spec, hook, barrier)))
    except BaseException as exc:
        pipe.send(("done", type(exc).__name__, str(exc)))
    finally:
        filelock._checkpoint = lambda name: None
        os.close(log)
        pipe.close()
        for gate in gates.values():
            gate.close()


class Actor(object):
    def __init__(self, case, name, op, pause=(), die_at=None, timeout=30, barrier=None, quiet=False):
        self.case, self.name, self.die_at, self.stopped = case, name, die_at, False
        ends = dict((p, CTX.Pipe(duplex=False)) for p in pause)         # checkpoint -> (child's end, ours)
        self.gates = dict((p, ours) for p, (_, ours) in ends.items())
        child_gates = dict((p, theirs) for p, (theirs, _) in ends.items())
        self.pipe, child_end = CTX.Pipe(duplex=False)
        spec = {"name": name, "op": op, "path": case.path, "die_at": die_at, "timeout": timeout,
                "log": case.log, "quiet": quiet}
        self.proc = CTX.Process(target=_child, args=(spec, child_end, child_gates, barrier), daemon=True)
        case.addCleanup(self.stop)                                      # before start: nothing can leak
        try:
            self.proc.start()
        finally:
            child_end.close()
            for theirs in child_gates.values():
                theirs.close()

    def _next(self):
        if not self.pipe.poll(WATCHDOG):
            self.case.fail("watchdog: %s (pid %s) sent nothing for %ss" % (self.name, self.proc.pid, WATCHDOG))
        try:
            return self.pipe.recv()
        except EOFError:
            self.case.fail("%s exited without a result (exit code %r)" % (self.name, self.proc.exitcode))

    def expect(self, checkpoint):
        while True:
            message = self._next()
            if message == checkpoint:
                return self
            if isinstance(message, tuple):
                self.case.fail("%s finished before reaching %s: %r" % (self.name, checkpoint, message))

    def resume(self, checkpoint):
        try:
            self.gates[checkpoint].send(True)
        except OSError:
            self.case.fail("%s is gone and cannot be resumed at %s" % (self.name, checkpoint))

    def result(self):
        while True:
            message = self._next()
            if isinstance(message, tuple):
                self.proc.join(WATCHDOG)
                self.case.assertEqual(self.proc.exitcode, 0, "%s reported a result but did not exit" % self.name)
                return message[1], message[2]

    def ok(self):
        status, value = self.result()
        self.case.assertEqual(status, "ok", "%s: %s" % (self.name, value))
        return value

    def died(self):
        self.proc.join(WATCHDOG)
        self.case.assertEqual(self.proc.exitcode, 9, "%s did not die at %s" % (self.name, self.die_at))

    def stop(self):
        """Idempotent, never waits without a limit, and fails the test if the child cannot be reaped."""
        if self.stopped:
            return
        self.stopped = True
        ends = [self.pipe] + list(self.gates.values())
        if self.proc.pid is None:                                       # start() failed
            for end in ends:
                end.close()
            return
        if self.proc.is_alive():                                        # kill BEFORE closing: no EOF traceback
            self.proc.kill()                                            # SIGKILL also ends a stopped process
        self.proc.join(REAP)
        for end in ends:
            end.close()
        if self.proc.exitcode is None:
            raise AssertionError("child %s (pid %s) survived SIGKILL for %ss" % (self.name, self.proc.pid, REAP))
        self.proc.close()


# ---- helpers -------------------------------------------------------------------------------
class QueueBase(JBase):
    def setUp(self):
        JBase.setUp(self)
        self.addCleanup(self.assertNoChildren)                          # registered first, so it runs last
        self.log = os.path.join(self.dir, "events.log")
        self.queue = self.lpath() + ".queue"
        self.addCleanup(setattr, filelock, "TIMEOUT", filelock.TIMEOUT)
        self.bare()

    def assertNoChildren(self):
        self.assertEqual(multiprocessing.active_children(), [])

    def actor(self, name, op, **kw):
        return Actor(self, name, op, **kw)

    def events(self):
        with open(self.log) as fh:
            return [tuple(line.split()) for line in fh.read().splitlines()]

    def assertBefore(self, first, second):
        events = self.events()
        self.assertLess(events.index(first), events.index(second), events)

    def tickets(self):
        return sorted(n for n in os.listdir(self.queue) if TICKET.match(n))

    def assertQueueClean(self):
        self.assertEqual(os.listdir(self.queue), ["mutex"])

    def main_is_free(self):
        fd = os.open(self.lpath(), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(fd)

    def write_once(self):
        with filelock.FileLock(self.lpath(), exclusive=True, create=True):
            pass

    def ledger_files(self):
        return (self.file_bytes(), self.jbytes())

    def fresh(self):
        self.clear_ledger_files()
        self.bare()

    def phase_a(self):
        self.edit(lambda r: r.pop("journal"))
        os.remove(self.jpath())

    def whole_tree(self):
        out = {}
        for folder, dirs, files in os.walk(self.dir):
            for name in dirs + files:
                p = os.path.join(folder, name)
                info = os.lstat(p)
                out[os.path.relpath(p, self.dir)] = (info.st_mode, info.st_mtime_ns, info.st_ino,
                                                     open_bytes(p) if stat.S_ISREG(info.st_mode) else None)
        return out

    def leave_stale(self):
        self.actor("dead-published", "writer", die_at="ticket_published").died()
        # written directly: a second writer would clean the first one's leftovers
        with open(os.path.join(self.queue, "tmp-%s" % ("0" * 16)), "wb"):
            pass
        self.assertEqual(len(os.listdir(self.queue)), 3)


# ---- ordering and exclusion ----------------------------------------------------------------
class ReadersAndAQueuedWriter(QueueBase):
    def test_an_existing_reader_finishes_normally_and_only_then_the_writer_gets_in(self):
        r = self.actor("r", "reader", pause=["inside"]).expect("inside")
        w = self.actor("w", "writer").expect("main_blocked")
        r.resume("inside")
        r.ok(); w.ok()
        self.assertBefore(("r", "inside"), ("w", "main_locked"))
        self.assertQueueClean()

    def test_a_reader_arriving_after_the_writer_never_overtakes_it_or_even_touches_the_lock(self):
        r1 = self.actor("r1", "reader", pause=["inside"]).expect("inside")
        w = self.actor("w", "writer").expect("main_blocked")
        r2 = self.actor("r2", "reader").expect("reader_deferred")
        self.assertNotIn(("r2", "reader_shared_locked"), self.events())
        r1.resume("inside")
        r1.ok(); w.ok(); r2.ok()
        self.assertBefore(("w", "main_released"), ("r2", "reader_admitted"))

    def test_a_reader_arriving_just_before_publication_is_admitted(self):
        w = self.actor("w", "writer", pause=["ticket_locked"]).expect("ticket_locked")
        self.assertEqual(self.tickets(), [])
        self.actor("r", "reader").ok()
        w.resume("ticket_locked")
        w.ok()
        self.assertBefore(("r", "reader_admitted"), ("w", "ticket_published"))

    def test_a_reader_arriving_just_after_publication_is_deferred(self):
        w = self.actor("w", "writer", pause=["ticket_published"]).expect("ticket_published")
        r = self.actor("r", "reader").expect("reader_deferred")
        self.assertTrue(self.main_is_free())                    # deferred by the ticket alone
        w.resume("ticket_published")
        w.ok(); r.ok()
        self.assertBefore(("w", "main_released"), ("r", "reader_admitted"))

    def test_a_ticket_published_between_the_two_checks_makes_the_reader_back_off(self):
        r = self.actor("r", "reader", pause=["reader_shared_locked", "reader_backed_off"])
        r.expect("reader_shared_locked")
        w = self.actor("w", "writer").expect("main_blocked")
        r.resume("reader_shared_locked")
        r.expect("reader_backed_off")
        w.ok()                                                  # completes while r is still paused: r let go
        r.resume("reader_backed_off")
        r.ok()
        self.assertBefore(("w", "main_released"), ("r", "reader_admitted"))

    def test_the_second_check_is_made_while_the_shared_lock_is_held(self):
        held = []
        real = filelock.FileLock._writers_waiting

        def spy(lock, owner):
            held.append(not self.main_is_free())
            return real(lock, owner)
        with mock.patch.object(filelock.FileLock, "_writers_waiting", spy):
            with filelock.FileLock(self.lpath(), exclusive=False, create=False):
                pass
        self.assertEqual(held, [False, True])


class WritersInOrder(QueueBase):
    def test_queued_writers_are_served_in_publication_order_and_stale_saves_are_still_refused(self):
        actors = dict((n, self.actor(n, "save", pause=["loaded"])) for n in ("w3", "w2", "w1"))
        for a in actors.values():
            a.expect("loaded")
        r = self.actor("r", "reader", pause=["inside"]).expect("inside")
        for name, step in (("w1", "main_blocked"), ("w2", "turn_blocked"), ("w3", "turn_blocked")):
            actors[name].resume("loaded")
            actors[name].expect(step)
        self.assertEqual([int(n[2:22]) for n in self.tickets()], [1, 2, 3])
        r.resume("inside")
        r.ok()
        self.assertEqual(actors["w1"].result()[0], "ok")
        self.assertEqual(actors["w2"].result()[0], "StaleLedgerError")
        self.assertEqual(actors["w3"].result()[0], "StaleLedgerError")
        self.assertBefore(("w1", "main_locked"), ("w2", "main_locked"))
        self.assertBefore(("w2", "main_locked"), ("w3", "main_locked"))
        self.assertEqual(len(self.load().trades()), 4)
        self.assertQueueClean()

    def test_publication_is_serialised_by_the_mutex(self):
        w1 = self.actor("w1", "writer", pause=["mutex_locked"]).expect("mutex_locked")
        w2 = self.actor("w2", "writer").expect("mutex_blocked")
        w1.resume("mutex_locked")
        w1.ok(); w2.ok()
        self.assertBefore(("w1", "main_locked"), ("w2", "main_locked"))

    def test_the_ticket_is_already_locked_when_an_atomic_rename_makes_it_visible(self):
        seen = []
        real = os.rename

        def spy(src, dst, src_dir_fd=None, dst_dir_fd=None):
            fd = os.open(src, os.O_RDONLY, dir_fd=src_dir_fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                seen.append("unlocked")
            except BlockingIOError:
                seen.append((src_dir_fd == dst_dir_fd, bool(TICKET.match(dst))))
            finally:
                os.close(fd)
            real(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        with mock.patch.object(filelock.os, "rename", spy):
            self.write_once()
        self.assertEqual(seen, [(True, True)])

    def test_many_writers_and_readers_compete_and_no_read_overlaps_a_commit(self):
        barrier = CTX.Barrier(8)
        actors = [self.actor("%s%d" % (op[8], i), op, barrier=barrier, quiet=True)
                  for op in ("compete_writer", "compete_reader") for i in range(4)]
        for a in actors:
            a.ok()
        writing = None
        for who, what in self.events():
            if what == "main_locked":
                self.assertIsNone(writing)
                writing = who
            elif what == "main_released":
                writing = None
            elif what == "reader_admitted":
                self.assertIsNone(writing, "%s read during %s's commit" % (who, writing))
        self.assertEqual(len(self.load().trades()), 3 + 4 * 3)
        self.assertQueueClean()


# ---- crashes and cleanup -------------------------------------------------------------------
class CrashesAndCleanup(QueueBase):
    STAGES = ("lock_created", "queue_created", "mutex_created", "mutex_locked", "ticket_created", "ticket_locked",
              "ticket_published", "mutex_released", "turn_reached", "main_locked", "journal_written",
              "snapshot_written", "main_released", "ticket_removed")

    def test_a_writer_that_dies_at_any_stage_blocks_nobody(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                self.fresh()
                os.remove(self.lpath())
                for name in os.listdir(self.queue):
                    os.remove(os.path.join(self.queue, name))
                os.rmdir(self.queue)
                self.actor(stage, "save", die_at=stage).died()
                before = self.whole_tree()
                led = self.load(read_only=True)                 # a reader is never blocked or made to clean up
                self.assertTrue(led.verify())
                self.assertEqual(self.whole_tree(), before)
                if stage == "journal_written":                  # existing crash-state rules still apply
                    self.assertTrue(led.recovery)
                    self.assertTrue(PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)["applied"])
                w = self.load()
                w.buy("TCS", 1, "100", T("2030-03-05 11:05"))
                w.save()
                committed = stage in self.STAGES[self.STAGES.index("journal_written"):]
                self.assertEqual(len(self.load().trades()), 5 if committed else 4)
                self.assertQueueClean()

    def test_writers_that_die_while_queued_do_not_block_those_behind(self):
        r = self.actor("r", "reader", pause=["inside"]).expect("inside")
        self.actor("head", "writer", die_at="main_blocked").died()
        first = self.actor("first", "writer").expect("main_blocked")
        self.actor("second", "writer", die_at="turn_blocked").died()
        third = self.actor("third", "writer").expect("turn_blocked")
        r.resume("inside")
        r.ok(); first.ok(); third.ok()
        self.write_once()
        self.assertQueueClean()

    def test_two_simultaneous_cleanups_are_serialised(self):
        self.leave_stale()
        a = self.actor("a", "writer", pause=["stale_probed"]).expect("stale_probed")
        b = self.actor("b", "writer").expect("mutex_blocked")
        a.resume("stale_probed")
        a.ok(); b.ok()
        self.assertQueueClean()

    def test_a_crash_during_cleanup_leaves_a_usable_queue(self):
        for stage in ("stale_probed", "stale_removed"):
            with self.subTest(stage=stage):
                self.leave_stale()
                self.actor(stage, "writer", die_at=stage).died()
                self.write_once()
                self.assertQueueClean()

    def test_cleanup_never_removes_a_live_ticket(self):
        r = self.actor("r", "reader", pause=["inside"]).expect("inside")
        w1 = self.actor("w1", "writer").expect("main_blocked")
        mine = self.tickets()
        w2 = self.actor("w2", "writer").expect("turn_blocked")      # w2 has run a cleanup pass
        self.assertEqual(self.tickets()[0], mine[0])
        self.assertEqual(len(self.tickets()), 2)
        r.resume("inside")
        r.ok(); w1.ok(); w2.ok()

    def test_a_failed_ticket_unlink_after_a_commit_is_harmless_and_is_cleaned_later(self):
        led = self.load()
        led.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        with mock.patch.object(filelock.os, "unlink", side_effect=PermissionError(errno.EPERM, "no")):
            led.save()                                              # must not report a failed commit
        self.assertEqual(len(self.tickets()), 1)
        self.assertEqual(len(self.load(read_only=True).trades()), 4)   # stale: readers are not held up
        self.write_once()
        self.assertQueueClean()

    def test_a_stale_ticket_that_cannot_be_removed_blocks_nobody(self):
        self.leave_stale()
        with mock.patch.object(filelock.os, "unlink", side_effect=PermissionError(errno.EPERM, "no")):
            self.write_once()
            self.write_once()
        self.write_once()
        self.assertQueueClean()

    def test_release_is_idempotent_and_a_vanished_ticket_is_not_an_error(self):
        with filelock.FileLock(self.lpath(), exclusive=True, create=True) as held:
            os.remove(os.path.join(self.queue, self.tickets()[0]))
        held.__exit__(None, None, None)
        fd = os.open(self.queue, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        self.assertFalse(filelock._is_live(fd, "t-%020d-%s" % (1, "a" * 16), self.queue))
        self.assertQueueClean()

    def test_the_queue_directory_and_mutex_are_permanent(self):
        def identity():
            return tuple(os.stat(p).st_ino for p in (self.queue, os.path.join(self.queue, "mutex")))
        before = identity()
        self.leave_stale()
        for _ in range(3):
            self.write_once()
        self.assertEqual(identity(), before)


# ---- timeouts ------------------------------------------------------------------------------
class Timeouts(QueueBase):
    def busy(self, exclusive):
        filelock.TIMEOUT = 0.3
        with self.assertRaises(LedgerBusyError):
            with filelock.FileLock(self.lpath(), exclusive=exclusive, create=exclusive):
                self.fail("acquired")

    def test_a_writer_blocked_by_a_reader_times_out_writes_nothing_and_leaves_no_ticket(self):
        r = self.actor("r", "reader", pause=["inside"]).expect("inside")
        led = self.load()
        led.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        before = self.ledger_files()
        filelock.TIMEOUT = 0.3
        with self.assertRaises(LedgerBusyError):
            led.save()
        self.assertEqual(self.ledger_files(), before)
        self.assertQueueClean()
        r.resume("inside")
        r.ok()

    def test_a_queued_writer_and_a_reader_time_out_and_leave_the_live_ticket_alone(self):
        w = self.actor("w", "writer", pause=["inside"]).expect("inside")
        mine = self.tickets()
        self.busy(True)
        self.busy(False)
        self.assertEqual(self.tickets(), mine)
        w.resume("inside")
        w.ok()

    def test_a_held_mutex_times_a_writer_out_but_does_not_hold_readers(self):
        w = self.actor("w", "writer", pause=["mutex_locked"]).expect("mutex_locked")
        self.busy(True)
        self.assertTrue(self.load(read_only=True).verify())
        w.resume("mutex_locked")
        w.ok()


# ---- migration, recovery, dry runs ---------------------------------------------------------
class MaintenanceUnderContention(QueueBase):
    def queued_behind_a_reader(self, op):
        self.write_once()                                       # the lock file exists, so readers take it
        r = self.actor("r", "reader", pause=["inside"]).expect("inside")
        w = self.actor("w", op).expect("main_blocked")
        later = [self.actor(n, n).expect("reader_deferred") for n in ("load", "migrate_dry", "recover_dry")]
        r.resume("inside")
        r.ok()
        self.assertTrue(w.ok())
        return later

    def test_migration_apply_queues_like_a_writer_and_later_readers_see_only_its_result(self):
        self.phase_a()
        os.remove(self.lpath())
        load, migrate_dry, recover_dry = self.queued_behind_a_reader("migrate")
        self.assertEqual(load.ok(), (1, 3))
        self.assertEqual(migrate_dry.result()[0], "LedgerError")        # already chained
        self.assertFalse(recover_dry.ok())
        for name in ("load", "migrate_dry", "recover_dry"):
            self.assertBefore(("w", "main_released"), (name, "reader_admitted"))

    def test_recovery_apply_queues_like_a_writer_and_later_readers_see_only_its_result(self):
        self.actor("crash", "save", die_at="journal_written").died()
        load, migrate_dry, recover_dry = self.queued_behind_a_reader("recover")
        self.assertEqual(load.ok(), (2, 4))
        self.assertEqual(migrate_dry.result()[0], "LedgerError")
        self.assertFalse(recover_dry.ok())

    def test_a_migration_dry_run_that_races_a_first_migration_reads_again(self):
        self.phase_a()
        os.remove(self.lpath())
        real, fired = ledger_module._read_state, []

        def then_migrate(path, data=None):
            state = real(path, data)
            if not fired:
                fired.append(1)
                PaperLedger.migrate(path, CAL, MASTER, CHARGES, apply=True)
            return state
        with mock.patch.object(ledger_module, "_read_state", side_effect=then_migrate):
            with self.assertRaisesRegex(LedgerError, "already chained"):
                PaperLedger.migrate(self.path, CAL, MASTER, CHARGES)

    def test_read_only_sessions_and_dry_runs_change_nothing_even_with_stale_tickets(self):
        self.leave_stale()
        flags = ["--ledger", self.path, "--calendar", fixture("calendar-test.json"), "--instruments",
                 fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json"),
                 "--now", "2030-03-05 11:00"]
        for label in ("chained", "phase_a"):
            if label == "phase_a":
                self.phase_a()
            before = self.whole_tree()
            self.load(read_only=True)
            for cmd in ("verify", "history", "recover", "migrate"):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    cli.main([cmd] + flags, out=out)
                self.assertEqual(self.whole_tree(), before, (label, cmd))

    def test_dry_runs_create_no_lock_or_queue_at_all(self):
        self.phase_a()
        os.remove(self.lpath())
        os.remove(os.path.join(self.queue, "mutex"))
        os.rmdir(self.queue)
        before = self.whole_tree()
        PaperLedger.migrate(self.path, CAL, MASTER, CHARGES)
        with self.assertRaises(LedgerError):
            PaperLedger.recover(self.path, CAL, MASTER, CHARGES)        # chainless: refused, as before
        self.assertEqual(self.whole_tree(), before)


# ---- the harness itself --------------------------------------------------------------------
class HarnessCleanup(QueueBase):
    def test_resuming_a_child_that_was_killed_while_paused_fails_instead_of_hanging(self):
        a = self.actor("a", "reader", pause=["inside"]).expect("inside")
        a.proc.kill()
        a.proc.join(REAP)
        with self.assertRaisesRegex(AssertionError, "cannot be resumed"):
            a.resume("inside")

    def test_cleanup_reaps_paused_and_frozen_children_and_may_be_repeated(self):
        paused = self.actor("paused", "reader", pause=["inside"]).expect("inside")
        frozen = self.actor("frozen", "reader", pause=["inside"]).expect("inside")
        os.kill(frozen.proc.pid, signal.SIGSTOP)
        for a in (paused, frozen):
            a.stop()
            a.stop()
        self.assertNoChildren()


# ---- substitution and permissions ----------------------------------------------------------
class HostileEntries(QueueBase):
    def assertRefused(self):
        before = self.ledger_files()
        for exclusive in (True, False):
            with self.subTest(writer=exclusive):
                with self.assertRaises(LedgerError) as ctx:
                    with filelock.FileLock(self.lpath(), exclusive=exclusive, create=exclusive):
                        self.fail("acquired")
                self.assertNotIsInstance(ctx.exception, LedgerBusyError)
        self.assertEqual(self.ledger_files(), before)

    def empty_queue(self):
        os.remove(os.path.join(self.queue, "mutex"))
        os.rmdir(self.queue)

    def test_the_queue_replaced_by_a_link_or_a_file(self):
        self.empty_queue()
        elsewhere = os.path.join(self.dir, "elsewhere")
        os.mkdir(elsewhere, 0o700)
        os.symlink(elsewhere, self.queue)
        self.assertRefused()
        self.assertEqual(os.listdir(elsewhere), [])
        os.remove(self.queue)
        with open(self.queue, "wb"):
            pass
        self.assertRefused()

    def test_a_queue_writable_by_others(self):
        os.chmod(self.queue, 0o722)
        self.assertRefused()

    def test_a_queue_owned_by_somebody_else(self):
        fd = os.open(self.queue, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with self.assertRaises(LedgerError):
            filelock._open_queue(self.queue, os.fstat(fd).st_uid + 1)

    def test_a_mutex_that_is_a_link_is_refused_for_writers(self):
        os.remove(os.path.join(self.queue, "mutex"))
        target = os.path.join(self.dir, "target")
        os.symlink(target, os.path.join(self.queue, "mutex"))
        with self.assertRaises(LedgerError):
            self.write_once()
        self.assertFalse(os.path.exists(target))

    def test_ticket_entries_that_are_not_regular_files(self):
        entry = os.path.join(self.queue, "t-%020d-%s" % (1, "a" * 16))
        for make, unmake in ((lambda: os.symlink(self.path, entry), os.remove), (lambda: os.mkdir(entry), os.rmdir),
                             (lambda: os.mkfifo(entry), os.remove)):
            make()
            self.assertRefused()
            unmake(entry)

    def test_an_unreadable_ticket_is_an_error_and_is_never_treated_as_stale(self):
        name = "t-%020d-%s" % (1, "a" * 16)
        with open(os.path.join(self.queue, name), "wb"):
            pass
        real = os.open

        def deny(path, *args, **kw):
            if path == name:
                raise PermissionError(errno.EACCES, "denied")
            return real(path, *args, **kw)
        with mock.patch.object(filelock.os, "open", deny):
            self.assertRefused()
        self.assertEqual(self.tickets(), [name])

    def test_a_failed_probe_lock_is_an_error_not_a_stale_ticket(self):
        with open(os.path.join(self.queue, "t-%020d-%s" % (1, "a" * 16)), "wb"):
            pass
        with mock.patch.object(filelock.fcntl, "flock", side_effect=OSError(errno.ENOLCK, "no locks")):
            fd = os.open(self.queue, os.O_RDONLY)
            self.addCleanup(os.close, fd)
            with self.assertRaises(LedgerError):
                filelock._is_live(fd, self.tickets()[0], self.queue)

    def test_a_folder_or_disk_error_while_queueing_is_a_ledger_error_and_writes_nothing(self):
        for call, code in (("mkdir", errno.EROFS), ("rename", errno.ENOSPC), ("listdir", errno.EIO)):
            with self.subTest(call=call):
                led = self.load()
                led.buy("TCS", 1, "100", T("2030-03-05 11:00"))
                before = self.ledger_files()
                with mock.patch.object(filelock.os, call, side_effect=OSError(code, os.strerror(code))):
                    with self.assertRaisesRegex(LedgerError, "Nothing was written"):
                        led.save()
                self.assertEqual(self.ledger_files(), before)
                self.assertQueueClean()

    @unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
    def test_real_permission_failures(self):
        name = os.path.join(self.queue, "t-%020d-%s" % (1, "a" * 16))
        with open(name, "wb"):
            pass
        os.chmod(name, 0)
        self.assertRefused()
        os.remove(name)
        os.chmod(self.queue, 0)
        self.addCleanup(os.chmod, self.queue, 0o700)
        self.assertRefused()


if __name__ == "__main__":
    unittest.main()
