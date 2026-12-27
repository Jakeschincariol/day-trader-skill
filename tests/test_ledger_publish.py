"""Evidence copies (the quarantine file and the .pre-migration file) are published with os.link: atomic, and never
over an existing file, whether or not whoever created that file respected the writer lock.

Faults are injected except where a test says otherwise. Ending a process does not simulate a power failure."""
import errno
import os
import shutil
import tempfile
import unittest
from unittest import mock

import india_support                                        # noqa: F401 (puts the package on the path)
from india_market.errors import LedgerCommitError, LedgerError
from test_ledger_b1 import B1Base, MigrationCopy, NOSPC, REAL_WRITE, TAIL, child, migrate, recover
from test_ledger_integrity import open_bytes
from india_market import ledger as ledger_module

OTHER = b"written by a process that ignores the writer lock"
EIO = OSError(errno.EIO, "I/O error")


class Publish(unittest.TestCase):
    """The publication step on its own."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.target = os.path.join(self.dir, "evidence")
        self.data = b"evidence " * 1000
        for name in ("replace", "rename"):                       # neither may ever be used to publish
            p = mock.patch("india_market.ledger.os." + name, side_effect=AssertionError(name + " was used"))
            p.start()
            self.addCleanup(p.stop)

    def save(self):
        ledger_module._save_copy(self.target, self.data)

    def temps(self):
        return [open_bytes(os.path.join(self.dir, n)) for n in sorted(os.listdir(self.dir)) if n.startswith(".copy-")]

    def refused(self):
        with self.assertRaises(LedgerCommitError) as ctx:
            self.save()
        return str(ctx.exception)

    def test_success_leaves_one_complete_private_file_and_no_temp(self):
        self.save()
        self.assertEqual(os.listdir(self.dir), ["evidence"])
        st = os.stat(self.target)
        self.assertEqual((open_bytes(self.target), st.st_mode & 0o777, st.st_nlink), (self.data, 0o600, 1))

    def test_an_existing_destination_of_any_kind_is_refused_and_preserved(self):
        for label, content in (("other", OTHER), ("empty", b""), ("partial", self.data[:10]), ("identical", self.data)):
            with self.subTest(label):
                with open(self.target, "wb") as fh:
                    fh.write(content)
                before = os.stat(self.target)
                self.assertIn("already taken", self.refused())
                after = os.stat(self.target)
                self.assertEqual(open_bytes(self.target), content)
                self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                self.assertEqual(self.temps()[-1], self.data)    # our verified copy is preserved too
                for name in os.listdir(self.dir):
                    os.remove(os.path.join(self.dir, name))

    def test_a_link_directory_or_fifo_in_the_way_is_refused(self):
        outside = os.path.join(self.dir, "outside")
        for label, make, undo in (("dangling link", lambda: os.symlink(outside, self.target), os.remove),
                                  ("directory", lambda: os.mkdir(self.target), os.rmdir),
                                  ("fifo", lambda: os.mkfifo(self.target), os.remove)):
            with self.subTest(label):
                make()
                self.refused()
                self.assertFalse(os.path.exists(outside))        # nothing was written through the link
                undo(self.target)

    def test_a_destination_created_after_verification_is_refused_and_both_files_are_preserved(self):
        def intrude(step):
            if step == "copy_verified":
                with open(self.target, "wb") as fh:
                    fh.write(OTHER)
        with mock.patch("india_market.ledger._checkpoint", side_effect=intrude):
            message = self.refused()
        self.assertEqual(open_bytes(self.target), OTHER)
        self.assertEqual(self.temps(), [self.data])
        self.assertIn(".copy-", message)

    def test_hard_links_unsupported_fails_safely_with_an_explanation_and_no_fallback(self):
        for code in sorted(ledger_module._NO_HARD_LINKS):
            with self.subTest(errno.errorcode[code]):
                with mock.patch("india_market.ledger.os.link", side_effect=OSError(code, "no links here")):
                    message = self.refused()
                self.assertIn("may not support hard links", message)
                self.assertFalse(os.path.lexists(self.target))
                self.assertEqual(self.temps()[-1], self.data)

    def test_short_writes_are_continued(self):
        with mock.patch("india_market.ledger.os.write", side_effect=lambda fd, d: REAL_WRITE(fd, bytes(d[:13]))):
            self.save()
        self.assertEqual((open_bytes(self.target), self.temps()), (self.data, []))

    def test_every_failure_before_verification_removes_the_temp_and_publishes_nothing(self):
        def full(fd, d):
            REAL_WRITE(fd, bytes(d[:10]))
            raise NOSPC
        for label, patch in (("disk full", ("os.write", {"side_effect": full})),
                             ("no progress", ("os.write", {"return_value": 0})),
                             ("flush", ("sync", {"side_effect": EIO})),
                             ("read back", ("os.write", {"side_effect": lambda fd, d: REAL_WRITE(fd, b"?" * len(d))}))):
            with self.subTest(label):
                with mock.patch("india_market.ledger." + patch[0], **patch[1]):
                    self.refused()
                self.assertEqual(os.listdir(self.dir), [])
        with mock.patch("india_market.ledger.sync", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.save()
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_directory_flush_failure_is_an_error_at_either_flush(self):
        with mock.patch("india_market.ledger.sync_dir", side_effect=EIO):
            self.refused()
        self.assertEqual((open_bytes(self.target), self.temps()), (self.data, [self.data]))   # temp NOT yet removed
        for name in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, name))
        with mock.patch("india_market.ledger.sync_dir", side_effect=[None, EIO]):             # after the unlink
            self.refused()
        self.assertEqual((open_bytes(self.target), self.temps()), (self.data, []))

    def test_the_directory_is_flushed_before_the_temp_name_is_removed(self):
        events, real_link, real_remove = [], os.link, os.remove
        with mock.patch("india_market.ledger.os.link", side_effect=lambda a, b: events.append("link") or real_link(a, b)), \
                mock.patch("india_market.ledger.sync_dir", side_effect=lambda d: events.append("flush dir")), \
                mock.patch("india_market.ledger.os.remove", side_effect=lambda p: events.append("unlink") or real_remove(p)):
            self.save()
        self.assertEqual(events, ["link", "flush dir", "unlink", "flush dir"])


class Contention(unittest.TestCase):
    def test_of_many_processes_publishing_at_once_exactly_one_succeeds(self):
        """Real processes, no lock. Each holds at 'copy_verified' until all are ready, so all meet at os.link."""
        import concurrent.futures
        writers = 8
        for round_ in range(5):
            with self.subTest(round=round_):
                d = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, d)
                target = os.path.join(d, "evidence")

                def run(n):
                    return child("""
                        import time
                        def checkpoint(name):
                            if name == "copy_verified":
                                open(os.path.join(os.path.dirname(PATH), "ready-%%d" %% %d), "w").close()
                                end = time.time() + 60
                                while not os.path.exists(os.path.join(os.path.dirname(PATH), "go")):
                                    if time.time() > end:
                                        sys.exit(5)
                                    time.sleep(0.002)
                        led._checkpoint = checkpoint
                        try:
                            led._save_copy(PATH, bytes([65 + %d]) * 5000)
                        except led.LedgerCommitError:
                            sys.exit(3)
                    """ % (n, n), target)
                with concurrent.futures.ThreadPoolExecutor(writers) as pool:
                    jobs = [pool.submit(run, n) for n in range(writers)]
                    import time
                    end = time.time() + 60
                    while sum(x.startswith("ready-") for x in os.listdir(d)) < writers and time.time() < end:
                        time.sleep(0.005)
                    open(os.path.join(d, "go"), "w").close()
                    codes = [j.result().returncode for j in jobs]
                self.assertEqual(sorted(codes), [0] + [3] * (writers - 1))
                winner = codes.index(0)
                self.assertEqual(open_bytes(target), bytes([65 + winner]) * 5000)
                kept = sorted(open_bytes(os.path.join(d, x)) for x in os.listdir(d) if x.startswith(".copy-"))
                self.assertEqual(kept, sorted(bytes([65 + n]) * 5000 for n in range(writers) if n != winner))


class JournalStaysUntilEvidenceIsSafe(B1Base):
    def quarantine_name_taken(self, content):
        """Run recover --apply while something else takes the quarantine name after our copy is verified."""
        real = os.link

        def intrude(src, dst):
            if ".quarantine" in dst:
                with open(dst, "wb") as fh:
                    fh.write(content)
            return real(src, dst)
        return mock.patch("india_market.ledger.os.link", side_effect=intrude)

    def test_a_quarantine_name_taken_mid_publication_leaves_the_journal_whole(self):
        good = self.torn()
        with self.quarantine_name_taken(OTHER):
            with self.assertRaises(LedgerCommitError):
                recover(self.path)
        self.assertEqual((self.file_bytes(), self.jbytes()), (good[0], good[1] + TAIL))
        self.assertEqual([open_bytes(n) for n in self.named(".quarantine")], [OTHER])
        self.assertEqual([open_bytes(n) for n in self.named(".copy-")], [TAIL])
        rep = recover(self.path)                                 # the next run takes the next free name
        self.assertEqual(open_bytes(rep["quarantine_file"]), TAIL)
        self.assertEqual(self.jbytes(), good[1])
        self.assertIn(OTHER, [open_bytes(n) for n in self.named(".quarantine")])

    def test_every_publication_failure_leaves_the_journal_whole(self):
        good = self.torn()
        for label, target, effect in (("no hard links", "os.link", OSError(errno.EOPNOTSUPP, "no")),
                                      ("disk full at link", "os.link", NOSPC),
                                      ("first directory flush", "sync_dir", EIO),
                                      ("second directory flush", "sync_dir", [None, EIO])):
            with self.subTest(label):
                with mock.patch("india_market.ledger." + target, side_effect=effect), \
                        mock.patch("india_market.ledger.os.ftruncate", side_effect=AssertionError("cut")):
                    with self.assertRaises(LedgerCommitError):
                        recover(self.path)
                self.assertEqual((self.file_bytes(), self.jbytes()), (good[0], good[1] + TAIL))

    def test_the_cut_comes_only_after_link_and_both_directory_flushes(self):
        self.torn()
        events, real_link, real_cut, real_flush = [], os.link, os.ftruncate, ledger_module.sync_dir
        with mock.patch("india_market.ledger.os.link", side_effect=lambda a, b: events.append("link") or real_link(a, b)), \
                mock.patch("india_market.ledger.sync_dir", side_effect=lambda d: events.append("flush") or real_flush(d)), \
                mock.patch("india_market.ledger.os.ftruncate", side_effect=lambda f, n: events.append("cut") or real_cut(f, n)):
            recover(self.path)
        self.assertEqual(events, ["link", "flush", "flush", "cut"])

    def test_a_crash_before_publication_leaves_the_temp_only_and_after_it_a_complete_file(self):
        for step, published in (("copy_verified", False), ("copy_published", True)):
            with self.subTest(step):
                self.setUp()
                good = self.torn()
                r = child("die(%r)\nled.PaperLedger.recover(PATH, *CFG, apply=True)" % step, self.path)
                self.assertEqual(r.returncode, 9, r.stderr)
                self.assertEqual(self.jbytes(), good[1] + TAIL)
                self.assertEqual([open_bytes(n) for n in self.named(".quarantine")], [TAIL] if published else [])
                self.assertEqual([open_bytes(n) for n in self.named(".copy-")], [TAIL])
                recover(self.path)
                self.assert_recovered(good)

    def test_two_recoveries_at_once_apply_once(self):
        good = self.torn()
        import concurrent.futures
        body = "print(led.PaperLedger.recover(PATH, *CFG, apply=True)['needed'])"
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: child(body, self.path), range(2)))
        self.assertEqual(sorted(r.stdout.strip() for r in results), ["False", "True"], [r.stderr for r in results])
        self.assertEqual(len(self.named(".quarantine")), 1)
        self.assert_recovered(good)


class MigrationNameTakenMidPublication(B1Base):
    phase_a = MigrationCopy.phase_a

    def test_it_is_refused_and_nothing_is_migrated_or_modified(self):
        original = self.phase_a()
        backup, real = self.path + ".pre-migration", os.link

        def intrude(src, dst):
            if dst == backup:
                with open(dst, "wb") as fh:
                    fh.write(OTHER)
            return real(src, dst)
        with mock.patch("india_market.ledger.os.link", side_effect=intrude):
            with self.assertRaises(LedgerCommitError):
                migrate(self.path)
        self.assertEqual((open_bytes(backup), self.file_bytes()), (OTHER, original))
        self.assertFalse(os.path.exists(self.jpath()))
        self.assertEqual([open_bytes(n) for n in self.named(".copy-")], [original])
        with self.assertRaises(LedgerError):                     # and it is still not trusted next time
            migrate(self.path)


if __name__ == "__main__":
    unittest.main()
