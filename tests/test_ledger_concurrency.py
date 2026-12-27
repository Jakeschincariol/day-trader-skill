"""Ledger journal, Phase B: concurrent sessions. Optimistic generation checking plus a commit-time exclusive lock:
a session that loaded an older generation is refused (StaleLedgerError) and nothing is merged or written; a held
lock times out cleanly (LedgerBusyError); real separate processes racing to save produce exactly one winner."""
import fcntl
import os
import shutil
import subprocess
import sys
import textwrap
import time
import unittest
from unittest import mock

import india_support
from india_support import ROOT
from india_market import filelock
from india_market.errors import LedgerBusyError, LedgerError, StaleLedgerError
from india_market.ledger import PaperLedger
from test_ledger_integrity import CAL, CHARGES, MASTER, T, open_bytes
from test_ledger_journal import JBase


class StaleSessions(JBase):
    def test_the_second_session_to_save_is_refused_and_nothing_is_merged(self):
        self.bare()
        a, b = self.load(), self.load()
        a.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        b.buy("TCS", 2, "100", T("2030-03-05 11:01"))
        a.save()
        after_a = (self.file_bytes(), self.jbytes())
        with self.assertRaises(StaleLedgerError):
            b.save()
        self.assertEqual((self.file_bytes(), self.jbytes()), after_a)               # B wrote nothing
        self.assertEqual(len(b.trades()), 3)                                        # and B no longer shows its own trade
        on_disk = self.load()
        self.assertEqual([t["qty"] for t in on_disk.trades()][-1], 1)               # only A's trade exists
        self.assertEqual(len(on_disk.trades()), 4)
        b2 = self.load()                                                            # B reloads and decides again
        b2.buy("TCS", 2, "100", T("2030-03-05 11:02"))
        b2.save()
        self.assertEqual(len(self.load().trades()), 5)

    def test_a_refusal_log_entry_alone_also_moves_the_generation(self):
        self.bare()
        a, b = self.load(), self.load()
        with self.assertRaises(LedgerError):
            a.buy("NOPE", 1, "100", T("2030-03-05 11:00"))
        a.save()
        b.buy("TCS", 1, "100", T("2030-03-05 11:01"))
        with self.assertRaises(StaleLedgerError):
            b.save()

    def test_the_same_session_can_keep_saving_and_stays_current(self):
        self.bare()
        a = self.load()
        for minute in (1, 2, 3):
            a.buy("TCS", 1, "100", T("2030-03-05 11:0%d" % minute))
            a.save()
        self.assertEqual(a.generation, 4)
        self.assertEqual(len(self.load().trades()), 6)

    def test_a_session_whose_files_were_edited_under_it_is_refused_not_overwritten(self):
        self.bare()
        a = self.load()
        a.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        self.edit(lambda r: r["trades"][0].update(note="edited elsewhere"))
        before = (self.file_bytes(), self.jbytes())
        with self.assertRaises(LedgerError):
            a.save()
        self.assertEqual((self.file_bytes(), self.jbytes()), before)

    def test_a_ledger_that_was_never_saved_cannot_overwrite_one_created_meanwhile(self):
        first = PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path)
        second = PaperLedger.create("9999", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path)
        first.save()
        before = (self.file_bytes(), self.jbytes())
        with self.assertRaises(LedgerError):
            second.save()
        self.assertEqual((self.file_bytes(), self.jbytes()), before)
        self.assertEqual(str(self.load().cash), "1000.00")


class TheCommitLock(JBase):
    def setUp(self):
        JBase.setUp(self)
        self.saved_timeout = filelock.TIMEOUT
        filelock.TIMEOUT = 0.3
        self.addCleanup(setattr, filelock, "TIMEOUT", self.saved_timeout)

    def hold(self, shared=False):
        fd = os.open(self.lpath(), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        self.addCleanup(self.release, fd)
        return fd

    def release(self, fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        except OSError:
            pass

    def test_a_held_lock_makes_save_time_out_cleanly_and_write_nothing(self):
        self.bare()
        a = self.load()
        a.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        fd = self.hold()
        before = (self.file_bytes(), self.jbytes())
        started = time.monotonic()
        with self.assertRaises(LedgerBusyError) as ctx:
            a.save()
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("Nothing was written", str(ctx.exception))
        self.assertEqual((self.file_bytes(), self.jbytes()), before)
        self.assertEqual(len(a.trades()), 3)                                        # memory forgot the unsaved trade
        self.release(fd)
        a.buy("TCS", 1, "100", T("2030-03-05 11:00"))                               # once free, the same object works
        a.save()
        self.assertEqual(len(self.load().trades()), 4)

    def test_a_reader_waits_for_a_writer_and_times_out_cleanly_rather_than_reading_a_half_state(self):
        self.bare()
        self.hold()
        with self.assertRaises(LedgerBusyError):
            self.load()
        with self.assertRaises(LedgerBusyError):
            self.load(read_only=True)

    def test_readers_do_not_block_each_other_or_a_shared_holder(self):
        self.bare()
        self.hold(shared=True)
        self.assertTrue(self.load(read_only=True).verify())
        self.assertTrue(self.load().verify())

    def test_the_lock_dies_with_its_process(self):
        self.bare()
        code = ("import os, fcntl, sys\nfd = os.open(%r, os.O_RDWR | os.O_CREAT, 0o600)\n"
                "fcntl.flock(fd, fcntl.LOCK_EX)\nos._exit(7)\n") % self.lpath()
        self.assertEqual(subprocess.run([sys.executable, "-c", code]).returncode, 7)
        a = self.load()
        a.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        a.save()                                                                    # no stale lock, no cleanup needed
        self.assertEqual(len(self.load().trades()), 4)

    def test_a_symbolic_link_in_place_of_the_lock_file_is_refused(self):
        self.bare()
        a = self.load()
        a.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        os.remove(self.lpath())
        os.symlink(os.path.join(self.dir, "somewhere"), self.lpath())
        before = (self.file_bytes(), self.jbytes())
        with self.assertRaises(LedgerError):
            a.save()
        self.assertEqual((self.file_bytes(), self.jbytes()), before)


class ReadersAndFirstTimeWriters(JBase):
    """A reader that finds no lock file reads without one. Every writer creates the lock file BEFORE it changes any
    ledger file, and the reader checks again afterwards, so a reader never accepts a mixed snapshot/journal pair
    during a first-time creation or a migration. (Each race below is forced deterministically.)"""

    def phase_a(self):
        self.gated()
        self.edit(lambda r: r.pop("journal"))
        for p in (self.jpath(), self.lpath()):
            os.remove(p)
        shutil.rmtree(self.lpath() + ".queue")

    def test_a_migration_that_completes_between_the_readers_two_reads_is_never_seen_half_done(self):
        self.phase_a()
        import india_market.ledger as ledger_module
        real = ledger_module._read_state
        fired = []

        def snapshot_then_migrate(path, data=None):
            state = real(path, data)                                    # the reader has read the OLD snapshot ...
            if not fired:
                fired.append(1)
                PaperLedger.migrate(path, CAL, MASTER, CHARGES, apply=True)       # ... then a writer migrates
            return state
        self.assertFalse(os.path.exists(self.lpath()))
        with mock.patch.object(ledger_module, "_read_state", side_effect=snapshot_then_migrate):
            led = PaperLedger.load(self.path, CAL, MASTER, CHARGES, read_only=True)
        self.assertEqual(fired, [1])
        self.assertEqual((led.generation, len(led.trades())), (1, 3))          # the NEW, consistent pair, read again
        self.assertTrue(led.verify())

    def test_without_the_second_look_that_same_race_would_be_an_error(self):
        """The control: the unguarded read of a chainless snapshot beside a fresh journal is refused outright
        (fails closed); the guarded loader above simply reads again and succeeds."""
        self.phase_a()
        old = open_bytes(self.path)
        PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        with open(self.path, "wb") as fh:
            fh.write(old)
        with self.assertRaises(LedgerError):
            PaperLedger.load(self.path, CAL, MASTER, CHARGES, read_only=True)

    def test_a_first_time_creation_that_lands_during_an_unlocked_read_is_read_again(self):
        import india_market.ledger as ledger_module
        fired = []

        def missing_then_create(path, data=None):
            if not fired:
                fired.append(1)
                led = PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=path)
                led.save()                                              # the writer finishes first ...
                raise LedgerError("cannot read ledger %s: no such file (as it was a moment ago)" % path)
            return real(path, data)
        real = ledger_module._read_state
        with mock.patch.object(ledger_module, "_read_state", side_effect=missing_then_create):
            led = PaperLedger.load(self.path, CAL, MASTER, CHARGES, read_only=True)
        self.assertEqual((led.generation, str(led.cash)), (1, "1000.00"))

    def test_a_real_failure_with_no_writer_anywhere_is_still_reported(self):
        with self.assertRaises(LedgerError):
            PaperLedger.load(os.path.join(self.dir, "nothing.json"), CAL, MASTER, CHARGES, read_only=True)
        self.assertEqual(sorted(os.listdir(self.dir)), ["config.json"])        # and nothing was created by trying

    def test_a_reader_never_creates_the_lock_file_even_on_the_retry_path(self):
        self.phase_a()
        self.load(read_only=True)
        self.assertFalse(os.path.exists(self.lpath()))

    def test_every_writer_creates_the_lock_file_before_it_changes_any_ledger_file(self):
        """The invariant the reader relies on, checked on the real code paths: at the moment the journal or the
        snapshot is first written, the lock file already exists."""
        import india_market.ledger as ledger_module
        seen = []
        real_append, real_link = ledger_module.journal_append, os.link

        def spy_append(path, payload, size, create_new=False):
            seen.append(("append", os.path.exists(self.lpath())))
            return real_append(path, payload, size, create_new)

        def spy_link(src, dst):
            seen.append(("link " + os.path.basename(dst), os.path.exists(self.lpath())))
            return real_link(src, dst)
        with mock.patch.object(ledger_module, "journal_append", side_effect=spy_append):
            PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path).save()
        os.remove(self.path); os.remove(self.jpath()); os.remove(self.lpath())
        self.bare()
        self.edit(lambda r: r.pop("journal"))
        os.remove(self.jpath()); os.remove(self.lpath())
        with mock.patch.object(ledger_module.os, "link", side_effect=spy_link):
            PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual(seen, [("append", True), ("link ledger.json.pre-migration", True),
                                ("link ledger.journal", True)])

    def jpath(self):
        return PaperLedger.journal_path(self.path)

    def lpath(self):
        return PaperLedger.lock_path(self.path)

    def test_a_stress_of_readers_during_real_migrations_only_ever_sees_whole_ledgers(self):
        code = textwrap.dedent("""
            import sys
            sys.path.insert(0, %r); sys.path.insert(0, %r)
            import india_support
            from india_market.ledger import PaperLedger
            PaperLedger.migrate(%r, india_support.test_calendar(), india_support.test_master(),
                                india_support.test_charges(), apply=True)
        """)
        outcomes = {"old": 0, "new": 0}
        for round_ in range(6):
            self.phase_a() if round_ == 0 else self.rebuild_phase_a()
            with subprocess.Popen([sys.executable, "-c", code % (ROOT, os.path.join(ROOT, "tests"), self.path)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                deadline = time.monotonic() + 60                      # watchdog: this test can never hang
                while proc.poll() is None:
                    if time.monotonic() > deadline:
                        proc.kill()
                        _, err = proc.communicate(timeout=30)
                        self.fail("watchdog: round %d, migrating child %d still running after 60s; reads %r; queue %r; "
                                  "stderr %s" % (round_, proc.pid, outcomes, sorted(os.listdir(self.dir)), err))
                    led = PaperLedger.load(self.path, CAL, MASTER, CHARGES, read_only=True)     # must NEVER raise
                    outcomes["new" if led.generation else "old"] += 1
                    self.assertEqual(len(led.trades()), 3)
                _, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
        self.assertGreater(outcomes["old"] + outcomes["new"], 6)

    def rebuild_phase_a(self):
        for name in os.listdir(self.dir):
            if name != "config.json":
                leftover = os.path.join(self.dir, name)
                shutil.rmtree(leftover) if os.path.isdir(leftover) else os.remove(leftover)
        self.phase_a()


def _reap(proc):
    """Leave no child or pipe behind, even when an assertion failed before the child was collected."""
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=30)
    for stream in (proc.stdout, proc.stderr):
        stream.close()


class RacingProcesses(JBase):
    CHILD = textwrap.dedent("""
        import os, sys, time
        sys.path.insert(0, %(root)r); sys.path.insert(0, %(tests)r)
        import india_support
        from india_market.clock import parse_ist
        from india_market.errors import StaleLedgerError, LedgerError
        from india_market.ledger import PaperLedger
        led = PaperLedger.load(%(path)r, india_support.test_calendar(), india_support.test_master(),
                               india_support.test_charges())
        open(%(ready)r, "w").close()
        deadline = time.time() + 30
        while not os.path.exists(%(go)r) and time.time() < deadline:
            time.sleep(0.005)
        led.buy("TCS", %(qty)d, "100", parse_ist("2030-03-05 11:00"))
        try:
            led.save()
            print("WON")
        except StaleLedgerError:
            print("STALE")
        except LedgerError as exc:
            print("OTHER", type(exc).__name__)
    """)

    def test_six_sessions_loaded_at_the_same_generation_have_exactly_one_winner(self):
        self.bare()
        go = os.path.join(self.dir, "go")
        procs = []
        for i in range(6):
            ready = os.path.join(self.dir, "ready%d" % i)
            code = self.CHILD % {"root": ROOT, "tests": os.path.join(ROOT, "tests"), "path": self.path,
                                 "ready": ready, "go": go, "qty": i + 1}
            procs.append((ready, subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                                  stderr=subprocess.PIPE, text=True)))
            self.addCleanup(_reap, procs[-1][1])
        deadline = time.time() + 30
        while not all(os.path.exists(r) for r, _ in procs) and time.time() < deadline:
            time.sleep(0.01)
        open(go, "w").close()
        results = []
        for _, p in procs:
            out, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
            results.append(out.strip())
        self.assertEqual(sorted(results), ["STALE"] * 5 + ["WON"], results)
        led = self.load()
        self.assertTrue(led.verify())
        self.assertEqual(len(led.trades()), 4)                                       # three before, ONE added: no merge
        self.assertEqual(led.generation, 2)

    def test_two_processes_creating_the_same_new_ledger_have_exactly_one_winner(self):
        code = textwrap.dedent("""
            import sys
            sys.path.insert(0, %r); sys.path.insert(0, %r)
            import india_support
            from india_market.clock import parse_ist
            from india_market.errors import LedgerError
            from india_market.ledger import PaperLedger
            led = PaperLedger.create(%r, parse_ist("2030-03-05 09:00"), india_support.test_calendar(),
                                     india_support.test_master(), india_support.test_charges(), path=%r)
            try:
                led.save()
                print("WON")
            except LedgerError:
                print("REFUSED")
        """)
        procs = [subprocess.Popen([sys.executable, "-c", code % (ROOT, os.path.join(ROOT, "tests"), cash, self.path)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for cash in ("1000", "2000")]
        for p in procs:
            self.addCleanup(_reap, p)
        results = []
        for p in procs:
            out, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
            results.append(out.strip())
        self.assertEqual(sorted(results), ["REFUSED", "WON"])
        self.assertTrue(self.load().verify())


if __name__ == "__main__":
    unittest.main()
