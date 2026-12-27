"""Phase B.1: complete, verified evidence copies before anything is cut or reused (W1, W1b), and the journal size
limit enforced before an append (W3).

Faults are injected (patched os calls, a process ended with os._exit at a named step) and also produced by the
kernel (a file-size limit, which makes a real short write; and, when LEDGER_ENOSPC_DIR names a small writable
filesystem, a really full disk). Ending a process does not simulate a power failure."""
import contextlib
import errno
import fcntl
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from india_support import ROOT
from india_market import cli, journal
from india_market import ledger as ledger_module
from india_market.errors import LedgerCommitError, LedgerError, OrderRejected, RecoveryRequiredError
from india_market.ledger import PaperLedger
from test_ledger_integrity import CAL, CHARGES, MASTER, T, open_bytes
from test_ledger_journal import JBase

TAIL = b'{"a torn write that never got its newline":"' + b"x" * 500
REAL_WRITE = os.write
NOSPC = OSError(errno.ENOSPC, "No space left on device")


def recover(path, apply=True):
    return PaperLedger.recover(path, CAL, MASTER, CHARGES, apply=apply)


def migrate(path, apply=True):
    return PaperLedger.migrate(path, CAL, MASTER, CHARGES, apply=apply)


def child(body, path, extra=""):
    """Run `body` in a new interpreter with `led` (the ledger module) and PATH set; die(step) ends it there."""
    code = textwrap.dedent("""
        import os, sys
        sys.path.insert(0, %r); sys.path.insert(0, %r)
        import india_support
        import india_market.ledger as led
        PATH = %r
        CFG = (india_support.test_calendar(), india_support.test_master(), india_support.test_charges())
        def die(step):
            def checkpoint(name):
                if name == step:
                    os._exit(9)
            led._checkpoint = checkpoint
    """) % (ROOT, os.path.join(ROOT, "tests"), path) + extra + textwrap.dedent(body)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)


class B1Base(JBase):
    def torn(self):
        """A ledger whose journal ends in an uncommitted fragment. Returns (snapshot, committed journal)."""
        self.gated()
        good = (self.file_bytes(), self.jbytes())
        self.put(journal_bytes=good[1] + TAIL)
        return good

    def named(self, mark):
        return sorted(os.path.join(self.dir, n) for n in os.listdir(self.dir) if mark in n)

    def assert_untouched(self, good):
        self.assertEqual((self.file_bytes(), self.jbytes()), (good[0], good[1] + TAIL))
        self.assertEqual(self.named(".copy-"), [])

    def assert_recovered(self, good):
        self.assertEqual((self.file_bytes(), self.jbytes()), good)
        copies = self.named(".quarantine")
        self.assertTrue(copies)
        for name in copies:                                      # nothing named like evidence is ever partial
            self.assertEqual(open_bytes(name), TAIL, name)
        self.assertEqual(len(self.load().trades()), 3)


class QuarantineIsCompleteBeforeTheCut(B1Base):
    def test_short_writes_are_continued_until_every_byte_is_saved(self):
        good = self.torn()
        with mock.patch("india_market.ledger.os.write", side_effect=lambda fd, d: REAL_WRITE(fd, bytes(d[:7]))):
            rep = recover(self.path)
        self.assertEqual(open_bytes(rep["quarantine_file"]), TAIL)
        self.assertEqual(os.stat(rep["quarantine_file"]).st_mode & 0o777, 0o600)
        self.assert_recovered(good)

    def failing(self, good, **patch):
        (target, value), = patch.items()
        with mock.patch("india_market.ledger." + target.replace("__", "."), **value):
            with self.assertRaises(LedgerCommitError):
                recover(self.path)
        self.assert_untouched(good)

    def test_a_write_that_makes_no_progress_changes_nothing(self):
        good = self.torn()
        self.failing(good, os__write={"return_value": 0})
        self.assertEqual(self.named(".quarantine"), [])

    def test_disk_full_part_way_through_the_copy_changes_nothing_and_can_be_retried(self):
        good = self.torn()

        def full(fd, data):
            REAL_WRITE(fd, bytes(data[:10]))
            raise NOSPC
        self.failing(good, os__write={"side_effect": full})
        self.assertEqual(self.named(".quarantine"), [])
        recover(self.path)
        self.assert_recovered(good)

    def test_a_failed_temp_file_or_file_flush_changes_nothing(self):
        good = self.torn()
        for target in ("tempfile__mkstemp", "sync"):
            with self.subTest(target):
                self.failing(good, **{target: {"side_effect": NOSPC}})
                self.assertEqual(self.named(".quarantine"), [])

    def test_a_failed_directory_flush_stops_before_the_cut(self):
        good = self.torn()
        with mock.patch("india_market.ledger.sync_dir", side_effect=OSError(errno.EIO, "I/O error")):
            with self.assertRaises(LedgerCommitError):
                recover(self.path)
        self.assertEqual((self.file_bytes(), self.jbytes()), (good[0], good[1] + TAIL))
        self.assertEqual([open_bytes(n) for n in self.named(".copy-")], [TAIL])     # not durable yet: kept
        recover(self.path)                                       # the earlier complete copy is kept, not reused
        self.assertEqual(len(self.named(".quarantine")), 2)
        self.assert_recovered(good)

    def test_a_copy_that_reads_back_differently_is_never_published(self):
        good = self.torn()
        self.failing(good, os__write={"side_effect": lambda fd, d: REAL_WRITE(fd, b"?" * len(d))})
        self.assertEqual(self.named(".quarantine"), [])

    def test_a_failed_truncate_keeps_the_complete_copy_and_can_be_retried(self):
        good = self.torn()
        with mock.patch("india_market.ledger.os.ftruncate", side_effect=OSError(errno.EIO, "I/O error")):
            with self.assertRaises(LedgerCommitError) as ctx:
                recover(self.path)
        self.assertIn("saved completely", str(ctx.exception))
        self.assertEqual(open_bytes(self.named(".quarantine")[0]), TAIL)
        self.assertEqual(self.jbytes(), good[1] + TAIL)
        recover(self.path)
        self.assert_recovered(good)

    def test_the_command_line_reports_the_failure_without_a_traceback(self):
        good = self.torn()
        out = io.StringIO()
        with mock.patch("india_market.ledger.os.write", side_effect=NOSPC), contextlib.redirect_stderr(out):
            code = cli.main(["recover", "--apply", "--ledger", self.path, "--calendar", self.cli_file("calendar"),
                             "--instruments", self.cli_file("instruments"), "--charges", self.cli_file("charges")],
                            out=out)
        self.assertEqual(code, 1)
        self.assertIn("could not save a complete, verified copy", out.getvalue())
        self.assert_untouched(good)

    def cli_file(self, kind):
        return os.path.join(ROOT, "tests", "fixtures", "india", kind + "-test.json")


class QuarantineCrashes(B1Base):
    STEPS = ("copy_created", "copy_written", "copy_verified", "copy_published", "copy_durable", "before_truncate",
             "truncated")

    def test_a_process_ended_at_every_step_loses_nothing(self):
        for step in self.STEPS:
            with self.subTest(step):
                self.setUp()
                good = self.torn()
                r = child("die(%r)\nled.PaperLedger.recover(PATH, *CFG, apply=True)" % step, self.path)
                self.assertEqual(r.returncode, 9, r.stderr)
                copies = self.named(".quarantine")
                for name in copies:
                    self.assertEqual(open_bytes(name), TAIL)
                if self.jbytes() != good[1] + TAIL:              # cut only when a complete copy exists
                    self.assertEqual(self.jbytes(), good[1])
                    self.assertTrue(copies)
                recover(self.path)
                if copies or step != "truncated":
                    self.assert_recovered(good)

    def test_a_process_ended_in_the_middle_of_the_copy_leaves_no_partial_evidence_file(self):
        good = self.torn()
        r = child("""
            real = os.write
            def half(fd, data):
                real(fd, bytes(data[:20]))
                os._exit(9)
            os.write = half
            led.PaperLedger.recover(PATH, *CFG, apply=True)
        """, self.path)
        self.assertEqual(r.returncode, 9, r.stderr)
        self.assertEqual(self.named(".quarantine"), [])
        self.assertEqual(self.jbytes(), good[1] + TAIL)
        recover(self.path)
        self.assert_recovered(good)

    def test_a_snapshot_behind_and_a_torn_tail_survive_a_crash_after_the_cut(self):
        s0, j0, s1, j1, _ = self.two_steps()
        self.put(snapshot=s0, journal_bytes=j1 + TAIL)
        r = child("die('truncated')\nled.PaperLedger.recover(PATH, *CFG, apply=True)", self.path)
        self.assertEqual(r.returncode, 9, r.stderr)
        recover(self.path)
        self.assertEqual((self.jbytes(), len(self.load().trades())), (j1, 4))
        self.assertEqual(open_bytes(self.named(".quarantine")[0]), TAIL)

    def test_every_named_step_in_the_code_has_a_crash_test(self):
        with open(ledger_module.__file__, encoding="utf-8") as fh:
            in_code = set(re.findall(r'_checkpoint\("([a-z_]+)"\)', fh.read()))
        self.assertEqual(in_code, set(self.STEPS) | set(MigrationCopy.STEPS))


class MigrationCopy(B1Base):
    STEPS = ("copy_created", "copy_written", "copy_verified", "copy_published", "copy_durable", "backup_ready",
             "journal_ready")

    def phase_a(self):
        self.gated()
        self.edit(lambda r: r.pop("journal"))
        os.remove(self.jpath())
        os.remove(self.lpath())
        shutil.rmtree(self.lpath() + ".queue")
        return self.file_bytes()

    @property
    def backup(self):
        return self.path + ".pre-migration"

    def assert_not_migrated(self, original):
        self.assertEqual(self.file_bytes(), original)
        self.assertFalse(os.path.exists(self.jpath()))
        self.assertEqual(self.named(".copy-"), [])

    def assert_migrated(self, original):
        self.assertEqual(open_bytes(self.backup), original)
        self.assertEqual((self.load().generation, len(self.load().trades())), (1, 3))

    def test_short_writes_still_produce_a_complete_copy(self):
        original = self.phase_a()
        with mock.patch("india_market.ledger.os.write", side_effect=lambda fd, d: REAL_WRITE(fd, bytes(d[:100]))):
            migrate(self.path)
        self.assert_migrated(original)

    def test_disk_full_during_the_copy_migrates_nothing_and_can_be_retried(self):
        original = self.phase_a()

        def full(fd, data):
            REAL_WRITE(fd, bytes(data[:10]))
            raise NOSPC
        with mock.patch("india_market.ledger.os.write", side_effect=full):
            with self.assertRaises(LedgerCommitError):
                migrate(self.path)
        self.assert_not_migrated(original)
        self.assertFalse(os.path.exists(self.backup))
        migrate(self.path)
        self.assert_migrated(original)

    def test_disk_full_while_writing_the_new_journal_or_snapshot_keeps_the_original_copy(self):
        original = self.phase_a()
        real_link = os.link

        def no_room_for_the_journal(src, dst):
            if dst == self.jpath():
                raise NOSPC
            return real_link(src, dst)
        with mock.patch("india_market.ledger.os.link", side_effect=no_room_for_the_journal):
            with self.assertRaises(OSError):
                migrate(self.path)
        self.assert_not_migrated(original)
        self.assertEqual(open_bytes(self.backup), original)
        with mock.patch("india_market.ledger.json.dump", side_effect=NOSPC):
            with self.assertRaises(OSError):
                migrate(self.path)
        self.assertEqual((self.file_bytes(), open_bytes(self.backup)), (original, original))
        migrate(self.path)                                       # resumes from the journal already written
        self.assert_migrated(original)

    def test_an_existing_copy_that_is_not_exact_is_refused_and_left_alone(self):
        original = self.phase_a()
        cases = {"empty": b"", "partial": original[:50], "one byte short": original[:-1], "longer": original + b" ",
                 "same size, different": original.replace(b"RELIANCE", b"RELIANCF", 1)}
        for label, content in cases.items():
            with self.subTest(label):
                with open(self.backup, "wb") as fh:
                    fh.write(content)
                for apply in (False, True):
                    with self.assertRaises(LedgerError) as ctx:
                        migrate(self.path, apply)
                    self.assertIn("not trusted", str(ctx.exception))
                self.assertEqual(open_bytes(self.backup), content)
                self.assert_not_migrated(original)
        os.rename(self.backup, self.backup + ".kept")
        migrate(self.path)
        self.assert_migrated(original)

    def test_a_link_directory_or_fifo_in_the_copy_s_place_is_refused(self):
        original = self.phase_a()
        elsewhere = os.path.join(self.dir, "elsewhere")
        with open(elsewhere, "wb") as fh:
            fh.write(original)                                   # even a link to identical bytes is not a copy
        for label, make, undo in (("link", lambda: os.symlink(elsewhere, self.backup), os.remove),
                                  ("dangling", lambda: os.symlink(elsewhere + "-no", self.backup), os.remove),
                                  ("directory", lambda: os.mkdir(self.backup), os.rmdir),
                                  ("fifo", lambda: os.mkfifo(self.backup), os.remove)):
            with self.subTest(label):
                make()
                with self.assertRaises(LedgerError):
                    migrate(self.path)
                self.assert_not_migrated(original)
                undo(self.backup)

    def test_an_exact_existing_copy_is_accepted_and_not_rewritten(self):
        original = self.phase_a()
        with open(self.backup, "wb") as fh:
            fh.write(original)
        inode = os.stat(self.backup).st_ino
        migrate(self.path)
        self.assertEqual(os.stat(self.backup).st_ino, inode)
        self.assert_migrated(original)

    def test_a_process_ended_at_every_step_can_be_run_again(self):
        for step in self.STEPS:
            with self.subTest(step):
                self.setUp()
                original = self.phase_a()
                r = child("die(%r)\nled.PaperLedger.migrate(PATH, *CFG, apply=True)" % step, self.path)
                self.assertEqual(r.returncode, 9, r.stderr)
                self.assertEqual(self.file_bytes(), original)
                if os.path.lexists(self.backup):
                    self.assertEqual(open_bytes(self.backup), original)
                migrate(self.path)
                self.assert_migrated(original)


class RealKernelFaults(B1Base):
    def test_a_kernel_short_write_from_a_file_size_limit_changes_nothing(self):
        good = self.torn()
        r = child("""
            import resource, signal
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (100, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
            try:
                led.PaperLedger.recover(PATH, *CFG, apply=True)
            except led.LedgerCommitError:
                sys.exit(3)
        """, self.path)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(self.named(".quarantine"), [])
        self.assert_untouched(good)

    @unittest.skipUnless(os.environ.get("LEDGER_ENOSPC_DIR"), "set LEDGER_ENOSPC_DIR to a small filesystem")
    def test_a_really_full_disk_changes_nothing(self):
        root = tempfile.mkdtemp(dir=os.environ["LEDGER_ENOSPC_DIR"])
        self.addCleanup(shutil.rmtree, root)
        path = os.path.join(root, "ledger.json")
        PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=path).save()
        jpath, tail = PaperLedger.journal_path(path), b"y" * 40000
        with open(jpath, "ab") as fh:
            fh.write(tail)
        before = (open_bytes(path), open_bytes(jpath))
        stats = os.statvfs(root)
        self.assertLess(stats.f_blocks * stats.f_frsize, 64 * 1024 * 1024, "use a SMALL filesystem")
        filler = os.path.join(root, "filler")
        with open(filler, "wb") as fh:                           # leave two blocks: the copy starts, then fails
            fh.write(b"f" * ((stats.f_bavail - 2) * stats.f_frsize))
        with self.assertRaises(LedgerCommitError) as ctx:
            recover(path)
        self.assertIn("No space left", str(ctx.exception))
        self.assertEqual((open_bytes(path), open_bytes(jpath)), before)
        self.assertEqual([n for n in os.listdir(root) if "quarantine" in n or ".copy-" in n], [])
        os.remove(filler)
        self.assertEqual(open_bytes(recover(path)["quarantine_file"]), tail)


class JournalCapacity(B1Base):
    def sale(self):
        led = self.load()
        led.sell("RELIANCE", 2, "101", T("2030-03-05 11:00"))
        return led

    def next_size(self):
        """(led with one unsaved sale, size the journal will have once it is saved)."""
        self.gated()
        before = (self.file_bytes(), self.jbytes())
        self.sale().save()
        size = len(self.jbytes())
        self.put(*before)
        return self.sale(), size

    def test_a_save_that_lands_exactly_on_the_limit_is_accepted_and_loads(self):
        led, size = self.next_size()
        with mock.patch.object(journal, "MAX_JOURNAL_BYTES", size):
            led.save()
            self.assertEqual((len(self.jbytes()), len(self.load().trades())), (size, 4))

    def test_one_byte_over_is_refused_before_anything_is_written(self):
        led, size = self.next_size()
        before = (self.file_bytes(), self.jbytes(), self.tree())
        with mock.patch.object(journal, "MAX_JOURNAL_BYTES", size - 1):
            with mock.patch("india_market.journal.os.write", side_effect=AssertionError("wrote")):
                with self.assertRaises(LedgerCommitError) as ctx:
                    led.save()
            self.assertIn("at capacity", str(ctx.exception))
            self.assertEqual((self.file_bytes(), self.jbytes(), self.tree()), before)
            self.assertEqual(len(led.trades()), 3)               # memory is back at the committed state
            self.assertEqual(len(self.load().trades()), 3)       # and the ledger still loads

    def test_a_refusal_log_entry_cannot_push_the_journal_over_either(self):
        led = self.gated()
        before = self.jbytes()
        with mock.patch.object(journal, "MAX_JOURNAL_BYTES", len(before) + 10):
            with self.assertRaises(OrderRejected):
                led.sell("RELIANCE", 99, "100", led.clock.now())
            with self.assertRaises(LedgerCommitError):
                led.save()
            self.assertEqual(self.jbytes(), before)
            self.load()

    def test_a_new_ledger_that_would_not_fit_creates_no_journal_or_snapshot(self):
        with mock.patch.object(journal, "MAX_JOURNAL_BYTES", 100):
            with self.assertRaises(LedgerCommitError):
                PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path).save()
        self.assertFalse(os.path.exists(self.path) or os.path.exists(self.jpath()))

    def test_the_limit_is_judged_under_the_writer_lock_on_the_size_verified_there(self):
        led, _ = self.next_size()
        seen, real = [], ledger_module.journal_append

        def spy(path, payload, expected, create_new=False):
            with open(PaperLedger.lock_path(self.path), "rb") as fh:
                with self.assertRaises(BlockingIOError):         # the save holds the exclusive lock here
                    fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            seen.append(expected)
            return real(path, payload, expected, create_new)
        on_disk = len(self.jbytes())
        with mock.patch.object(ledger_module, "journal_append", side_effect=spy):
            led.save()
        self.assertEqual(seen, [on_disk])

    def test_a_migration_whose_journal_would_not_fit_writes_nothing(self):
        self.gated()
        self.edit(lambda r: r.pop("journal"))
        os.remove(self.jpath())
        before = self.file_bytes()
        with mock.patch.object(journal, "MAX_JOURNAL_BYTES", 100):
            with self.assertRaises(LedgerError):
                migrate(self.path)
        self.assertEqual(self.file_bytes(), before)
        self.assertFalse(os.path.exists(self.jpath()) or os.path.exists(self.path + ".pre-migration"))


if __name__ == "__main__":
    unittest.main()
