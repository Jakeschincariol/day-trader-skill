"""Phase C M1 correction: durability is a persistent, fail-closed state. Synthetic data, temporary folders only."""

import errno
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

import test_backup_m1
from india_support import ROOT
from test_backup_m1 import Base, CHILD, every_file, read, write

from india_market import backup
from india_market.backup import ArchiveError

STATUS, PENDING, REVOKED = "durability.json", "durability.pending", "durability.revoked"


class Durability(Base):
    def folder(self, n=0):
        return self.generations()[n]

    def has(self, name, n=0):
        return os.path.lexists(os.path.join(self.folder(n), name))

    def fresh_process(self, *args):
        r = subprocess.run([sys.executable, "-m", "india_market", "backup"] + list(args)
                           + ["--ledger", self.path, "--archive", self.archive], cwd=ROOT, capture_output=True,
                           text=True, timeout=60)
        return r.returncode, r.stdout

    def assert_reported(self, confirmed):
        """list, verify and show, each in a new process, agree."""
        ident = os.path.basename(self.folder())
        for args, code in ((["list"], 0), (["verify"], 0 if confirmed else 4), (["show", ident], 0 if confirmed else 4)):
            got, out = self.fresh_process(*args)
            self.assertEqual(got, code, out)
            self.assertIn(ident, out)
            self.assertEqual("UNCONFIRMED" in out, not confirmed, out)
            self.assertEqual("durability confirmed" in out or "durability: confirmed" in out, confirmed, out)

    def fail_after(self, step, action="fsync", error=OSError(errno.EIO, "injected")):
        """From checkpoint `step` on, the next call of os.<action> fails, once."""
        armed = [False]
        real = getattr(os, action)

        def reached(name):
            armed[0] = armed[0] or name == step

        def call(*a, **kw):
            if armed[0]:
                armed[0] = False
                raise error
            return real(*a, **kw)

        return mock.patch.object(backup, "_checkpoint", reached), mock.patch("os." + action, call)

    def make_failing(self, step, action="fsync"):
        first, second = self.fail_after(step, action)
        before = self.live()
        with first, second, self.assertRaisesRegex(ArchiveError, "NOT confirmed") as caught:
            self.make()
        self.assertEqual(self.live(), before)
        return str(caught.exception)


class Success(Durability):
    def test_a_successful_backup_is_confirmed_in_all_three_commands(self):
        before = self.live()
        code, out = self.command("create")
        self.assertEqual(code, 0, out)
        self.assertIn("durability: confirmed when created", out)
        self.assertEqual([self.has(n) for n in (STATUS, PENDING, REVOKED)], [True, False, False])
        self.assert_reported(True)
        self.assertEqual(self.live(), before)

    def test_reading_never_creates_or_changes_the_record(self):
        self.make()
        os.remove(os.path.join(self.folder(), STATUS))
        before = dict((p, read(p)) for p in every_file(self.archive))
        for _ in range(3):
            self.assert_reported(False)
        self.assertEqual(dict((p, read(p)) for p in every_file(self.archive)), before)


class FailedFlush(Durability):
    def test_the_final_flush(self):
        self.assertIn("NOT confirmed", self.make_failing("status_renamed"))
        self.assertEqual([self.has(n) for n in (STATUS, PENDING, REVOKED)], [False, False, True])
        self.assert_reported(False)

    def test_a_flush_after_the_manifest_and_before_the_record(self):
        self.make_failing("manifest_written")
        self.assertFalse(self.has(STATUS))
        self.assert_reported(False)

    def test_every_single_flush_can_fail_and_none_leaves_a_confirmed_backup(self):
        real, count = os.fsync, [0]

        def counting(fd):
            count[0] += 1
            real(fd)

        with mock.patch("os.fsync", counting):
            self.make()
        total = count[0]
        self.assertGreater(total, 15)
        for n in range(1, total + 1):
            with self.subTest(n=n, of=total):
                shutil.rmtree(self.archive, True)
                seen = [0]

                def failing(fd):
                    seen[0] += 1
                    if seen[0] == n:
                        raise OSError(errno.EIO, "injected")
                    real(fd)

                before = self.live()
                with mock.patch("os.fsync", failing), self.assertRaises(ArchiveError):
                    self.make()
                self.assertEqual(self.live(), before)
                for entry in self.usable():
                    self.assertFalse(entry["manifest"]["confirmed"])

    def test_an_interrupt_during_the_final_flush_withdraws_the_record(self):
        first, second = self.fail_after("status_renamed", error=KeyboardInterrupt())
        with first, second, self.assertRaises(KeyboardInterrupt):
            self.make()
        self.assertFalse(self.has(STATUS))
        self.assert_reported(False)

    def test_a_later_good_backup_does_not_upgrade_or_touch_the_failed_one(self):
        self.make_failing("status_renamed")
        first = self.folder()
        kept = dict((p, read(p)) for p in every_file(first))
        self.make()
        self.assertEqual(dict((p, read(p)) for p in every_file(first)), kept)
        states = dict((e["path"], e["manifest"]["confirmed"]) for e in self.entries())
        self.assertEqual(sorted(states.values()), [False, True])
        self.assertFalse(states[first])

    def test_a_folder_above_the_archive_is_flushed_and_its_failure_counts(self):
        above = os.stat(os.path.dirname(self.box)).st_ino
        real, seen = os.fsync, []

        def fail_above(fd):
            seen.append(os.fstat(fd).st_ino)
            if seen[-1] == above:
                raise OSError(errno.EIO, "injected")
            real(fd)

        with mock.patch("os.fsync", fail_above), self.assertRaisesRegex(ArchiveError, "NOT confirmed"):
            self.make()
        self.assertIn(above, seen)
        self.assert_reported(False)


class PersistingTheRecord(Durability):
    def test_each_failure(self):
        for step, action in (("folders_flushed", "rename"), ("status_pending", "rename"),
                             ("status_renamed", "fsync")):
            with self.subTest(step=step, action=action):
                shutil.rmtree(self.archive, True)
                if step == "folders_flushed":
                    step = "manifest_written"
                self.make_failing(step, action)
                self.assertFalse(self.has(STATUS))
                self.assert_reported(False)

    def test_disk_full_or_io_error_while_writing_it(self):
        real = os.write
        for code in (errno.ENOSPC, errno.EIO):
            with self.subTest(errno.errorcode[code]):
                shutil.rmtree(self.archive, True)

                def write_fails(fd, data, code=code):
                    if b"-durability" in bytes(data):
                        raise OSError(code, "injected")
                    return real(fd, data)

                with mock.patch("os.write", write_fails), self.assertRaisesRegex(ArchiveError, "NOT confirmed"):
                    self.make()
                self.assertFalse(self.has(STATUS))
                self.assert_reported(False)

    def test_the_stated_residual_the_record_cannot_be_withdrawn(self):
        real = os.rename

        def stuck(src, dst, **kw):
            if dst == REVOKED:
                raise OSError(errno.EROFS, "injected")
            real(src, dst, **kw)

        first, second = self.fail_after("status_renamed")
        with first, second, mock.patch("os.rename", stuck), \
                self.assertRaisesRegex(ArchiveError, "could NOT be withdrawn"):
            self.make()
        self.assertTrue(self.has(STATUS), "a known limit: the user is told to treat it as unconfirmed")

    def test_reduced_flushing_never_writes_it(self):
        with mock.patch.object(backup, "PLATFORM", "sunos5"):
            self.assertEqual(self.make()["durability"], "unconfirmed")
        self.assertEqual([self.has(STATUS), self.has(REVOKED)], [False, False], "never written, not even briefly")
        self.assert_reported(False)

    def test_full_flush_lost_only_at_the_last_step_withdraws_the_record(self):
        lost = [False]

        def reached(name):
            lost[0] = lost[0] or name == "status_renamed"

        def full(fd, command):
            if lost[0]:
                raise OSError(errno.ENOTSUP, "injected")

        with mock.patch.object(backup, "PLATFORM", "darwin"), mock.patch.object(backup, "_checkpoint", reached), \
                mock.patch.object(backup.fcntl, "F_FULLFSYNC", 51, create=True), \
                mock.patch.object(backup.fcntl, "fcntl", full):
            self.assertEqual(self.make()["durability"], "unconfirmed")
        self.assertEqual([self.has(STATUS), self.has(REVOKED)], [False, True])
        self.assert_reported(False)

    def test_a_planted_record_is_not_written_over(self):
        def plant(name):
            if name == "status_pending":
                write(os.path.join(self.folder(), STATUS), b"planted")

        with mock.patch.object(backup, "_checkpoint", plant), self.assertRaisesRegex(ArchiveError, "not replaced"):
            self.make()
        self.assertEqual(read(os.path.join(self.folder(), STATUS)), b"planted")
        self.assertEqual(self.statuses(), ["damaged"])


class Crashes(Durability):
    def test_a_process_ended_at_each_step_around_the_record(self):
        expected = {"manifest_created": None, "manifest_written": False, "status_pending": False,
                    "status_renamed": True, "published": True}
        for step, confirmed in expected.items():
            nth = 1
            with self.subTest(step):
                shutil.rmtree(self.archive, True)
                before = self.live()
                run = subprocess.run([sys.executable, "-c", CHILD, ROOT, step, str(nth), self.path, self.archive],
                                     capture_output=True, timeout=60)
                self.assertEqual(run.returncode, 77)
                self.assertEqual(self.live(), before)
                if confirmed is None:
                    self.assertEqual(self.statuses(), ["incomplete"])
                else:
                    self.assert_reported(confirmed)

    def test_dying_while_the_record_is_being_flushed_reads_as_unconfirmed(self):
        script = CHILD.replace("backup._checkpoint = stop", """
real = os.fsync
def fsync(fd):
    if os.path.basename(os.readlink('/proc/self/fd/%d' % fd)) == 'durability.pending':
        os._exit(77)
    real(fd)
os.fsync = fsync""")
        if not os.path.isdir("/proc/self/fd"):
            self.skipTest("needs /proc")
        run = subprocess.run([sys.executable, "-c", script, ROOT, "-", "1", self.path, self.archive],
                             capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 77)
        self.assertEqual([self.has(PENDING), self.has(STATUS)], [True, False])
        self.assert_reported(False)


class Tampering(Durability):
    def setUp(self):
        super().setUp()
        self.make()
        self.record = os.path.join(self.folder(), STATUS)
        self.good = read(self.record)

    def damaged(self):
        self.assertEqual(self.statuses(), ["damaged"])
        for args, code in ((["verify"], 1), (["list"], 0)):
            got, out = self.command(*args)
            self.assertEqual(got, code, out)
            self.assertNotIn("durability confirmed", out)
            self.assertNotIn("durability: confirmed", out)

    def edited(self, redigest, **change):
        record = json.loads(self.good)
        record.update(change)
        if redigest:
            record["digest"] = backup._digest(record)
        return (json.dumps(record, sort_keys=True) + "\n").encode()

    def test_contents(self):
        for data in (b"", b"{", self.good[:-5], self.good + b" ", self.edited(False, id="x"),
                     self.edited(True, id="g1-000000000000-20300305T053000Z-00000000"),
                     self.edited(True, manifest_sha256="0" * 64), self.edited(True, kind="other")):
            with self.subTest(data[:40]):
                write(self.record, data)
                self.damaged()

    def test_links_and_extra_state_files(self):
        outside = os.path.join(self.box, "outside")
        os.link(self.record, outside)
        self.damaged()
        os.remove(self.record)
        os.symlink(outside, self.record)
        self.damaged()
        os.remove(self.record)
        write(self.record, self.good)
        for name in (PENDING, REVOKED):
            write(os.path.join(self.folder(), name), self.good)
            self.damaged()
            os.remove(os.path.join(self.folder(), name))

    def test_a_record_taken_from_another_generation(self):
        other = self.make()["path"]
        self.assertNotEqual(os.path.join(other, STATUS), self.record)
        write(self.record, read(os.path.join(other, STATUS)))
        self.assertEqual(sorted(self.statuses()), ["damaged", "valid"])

    def test_a_record_cannot_confirm_a_reduced_backup(self):
        path = os.path.join(self.folder(), "manifest.json")
        manifest = json.loads(read(path))
        manifest["data_flush"] = "reduced"
        manifest["digest"] = backup._digest(manifest)
        data = json.dumps(manifest).encode()
        write(path, data)
        write(self.record, backup._status_record(manifest["id"], data))
        self.damaged()

    def test_what_it_cannot_detect_a_recomputed_record(self):
        os.remove(self.record)
        with open(os.path.join(self.folder(), "manifest.json"), "rb") as fh:
            write(self.record, backup._status_record(os.path.basename(self.folder()), fh.read()))
        self.assertTrue(self.entries()[0]["manifest"]["confirmed"], "there is no key: this is a stated limit")


class TamperingWithoutARecord(test_backup_m1.Tampering):
    """The same tampering cases on an UNCONFIRMED backup, where no durability record can mask a missing check."""

    def setUp(self):
        super().setUp()
        os.remove(os.path.join(self.pristine, STATUS))
        self.restore_pristine()


if __name__ == "__main__":
    unittest.main()
