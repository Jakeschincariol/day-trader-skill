"""Phase C milestone M1: the backup archive (create, list, verify, show). Synthetic data, temporary folders only."""

import ast
import contextlib
import errno
import glob
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from india_support import ROOT
from test_ledger_journal import JBase
from test_ledger_integrity import CAL, CHARGES, MASTER

from india_market import backup, cli, filelock
from india_market.backup import ArchiveError

CTX = (CAL, MASTER, CHARGES)
SECRET = "hunter2-do-not-copy"


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def every_file(top):
    return sorted(os.path.join(d, f) for d, _, files in os.walk(top) for f in files)


class Base(JBase):
    def setUp(self):
        super().setUp()
        self.two_steps()
        self.box = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.box, True)
        self.archive = os.path.join(self.box, "archive")

    def live(self):
        """Everything in the ledger folder: names, bytes, inode, mode and modification time."""
        out = {}
        for path in every_file(self.dir):
            st = os.lstat(path)
            out[path] = (read(path) if os.path.isfile(path) else None, st.st_ino, st.st_mode, st.st_mtime_ns)
        return out

    def make(self, **kw):
        return backup.create(self.path, CTX, self.archive, **kw)

    def entries(self, ident=None):
        return backup.inspect(self.path, CTX, self.archive, ident)["entries"]

    def statuses(self):
        return [e["status"] for e in self.entries()]

    def command(self, *args):
        out = io.StringIO()
        code = cli.main(["backup"] + list(args) + ["--ledger", self.path, "--archive", self.archive], out=out)
        return code, out.getvalue()

    def generations(self):
        return sorted(glob.glob(os.path.join(self.archive, "*", "generations", "*")))

    def usable(self):
        return [e for e in self.entries() if e["status"] in ("valid", "invalid")]

    def ref(self, name, data):
        write(os.path.join(self.dir, name), data)

    def assert_refused(self, pattern, **kw):
        with self.assertRaisesRegex(ArchiveError, pattern):
            self.make(**kw)


class CreateAndRead(Base):
    def test_the_copies_are_exact_and_the_ledger_folder_is_untouched(self):
        self.ref("config.json", b'{"max_trades_per_day": 3}')
        self.ref("orders.json", b"[]")
        before = self.live()
        rep = self.make()
        self.assertEqual(self.live(), before)
        path, m = rep["path"], rep["manifest"]
        self.assertEqual(read(os.path.join(path, "snapshot.data")), self.file_bytes())
        self.assertEqual(read(os.path.join(path, "journal.data")), self.jbytes())
        self.assertEqual(read(os.path.join(path, "reference", "orders.json")), b"[]")
        for copy, source in (("snapshot.data", self.path), ("journal.data", self.jpath())):
            self.assertNotEqual(os.stat(os.path.join(path, copy)).st_ino, os.stat(source).st_ino, "a copy, not a link")
        self.assertEqual((m["validity"], m["lock_held"], m["data_flush"], m["reason"]), ("valid", True, "full", "manual"))
        self.assertEqual((m["journal"]["generation"], m["snapshot"]["generation"]), (2, 2))
        self.assertEqual(m["journal"]["head"], json.loads(self.file_bytes())["journal"]["head"])
        self.assertEqual(m["references"]["risk.json"]["status"], "absent")
        self.assertTrue(rep["id"].startswith("g2-%s-" % m["journal"]["head"][:12]))

    def test_everything_created_is_owner_only_whatever_the_umask(self):
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        self.ref("config.json", b"{}")
        self.make()
        for d, dirs, files in os.walk(self.archive):
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700, d)
            for f in files:
                self.assertEqual(os.stat(os.path.join(d, f)).st_mode & 0o777, 0o600, f)

    def test_list_verify_and_show(self):
        first, second = self.make()["id"], self.make()["id"]
        before, archive = self.live(), every_file(self.archive)
        code, out = self.command("list")
        self.assertEqual(code, 0, out)
        self.assertLess(out.index(first), out.index(second))
        self.assertIn("later commits are not included", out)
        self.assertNotIn("latest", out.lower())
        code, out = self.command("verify")
        self.assertEqual((code, out.count("internally consistent")), (0, 2), out)
        code, out = self.command("show", first)
        self.assertEqual(code, 0, out)
        for text in ("journal.data", "snapshot.data", "sha256", "generation 2", "cannot show"):
            self.assertIn(text, out)
        self.assertEqual((self.live(), every_file(self.archive)), (before, archive))

    def test_reading_a_missing_archive_creates_nothing(self):
        for args in (["list"], ["verify"]):
            code, out = self.command(*args)
            self.assertEqual(code, 0, out)
            self.assertIn("no backups found", out)
        self.assertFalse(os.path.exists(self.archive))

    def test_create_is_refused_under_now(self):
        code, out = self.command("create", "--now", "2030-03-05 11:00")
        self.assertEqual(code, 1, out)
        self.assertFalse(os.path.exists(self.archive))

    def test_a_ledger_without_a_lock_file_is_read_without_one_and_says_so(self):
        os.remove(self.lpath())
        self.assertFalse(self.make()["manifest"]["lock_held"])
        self.assertFalse(os.path.exists(self.lpath()), "a backup never creates the ledger lock")

    def test_the_only_actions_are_the_four_and_nothing_records_a_trade(self):
        parser = cli.build_parser()._subparsers._group_actions[0].choices["backup"]
        self.assertEqual(set(parser._subparsers._group_actions[0].choices), {"create", "list", "verify", "show"})
        tree = ast.parse(read(os.path.join(ROOT, "india_market", "backup.py")))
        called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertFalse(called & {"buy", "sell", "save", "recover", "migrate", "remove", "unlink", "rmtree",
                                   "truncate", "link"})
        self.assertNotIn(b"os.replace", read(os.path.join(ROOT, "india_market", "backup.py")))


class InvalidSources(Base):
    def cases(self):
        s, j = self.file_bytes(), self.jbytes()
        behind_s, behind_j, new_s, new_j, _ = self.two_steps()
        edited = json.loads(new_s)
        edited["cash"] = "999999.00"
        return {"torn tail": (new_s, new_j + b'{"torn'),
                "behind": (behind_s, new_j),
                "ahead": (new_s, behind_j),
                "edited": (json.dumps(edited).encode(), new_j),
                "corrupt journal": (new_s, new_j[:40] + b"X" + new_j[41:]),
                "corrupt snapshot": (b"{", new_j),
                "no journal": (new_s, None),
                "no snapshot": (None, new_j)}

    def put_exact(self, snapshot, journal):
        for path, data in ((self.path, snapshot), (self.jpath(), journal)):
            if data is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                write(path, data)

    def test_each_is_refused_and_kept_only_when_asked_and_marked(self):
        for name, (snapshot, journal) in self.cases().items():
            with self.subTest(name):
                shutil.rmtree(self.archive, True)
                self.put_exact(snapshot, journal)
                before = self.live()
                self.assert_refused("--keep-invalid")
                self.assertEqual(self.generations(), [])
                code, out = self.command("create", "--keep-invalid")
                self.assertEqual(code, 4, out)
                self.assertIn("INVALID", out)
                self.assertEqual(self.statuses(), ["invalid"])
                code, out = self.command("list")
                self.assertIn("INVALID", out)
                self.assertNotIn(" consistent ", out)
                code, out = self.command("verify")
                self.assertEqual(code, 4, out)
                path = self.generations()[0]
                for copy, data in (("snapshot.data", snapshot), ("journal.data", journal)):
                    target = os.path.join(path, copy)
                    self.assertEqual(read(target) if os.path.exists(target) else None, data)
                self.assertEqual(self.live(), before)

    def test_nothing_to_back_up(self):
        self.put_exact(None, None)
        self.assert_refused("there is no ledger", keep_invalid=True)

    def test_keep_invalid_never_copies_a_credential_field(self):
        state = json.loads(self.file_bytes())
        state["api_key"] = SECRET
        for snapshot in (json.dumps(state).encode(), b'{"api_key": "' + SECRET.encode() + b'", torn'):
            write(self.path, snapshot)
            self.assert_refused("never copied", keep_invalid=True)
        self.assertFalse(os.path.exists(self.archive))


class CollisionsAndPaths(Base):
    def test_an_existing_generation_is_never_opened_or_changed(self):
        with mock.patch("os.urandom", return_value=b"\x01" * 8), \
                mock.patch.object(backup, "_now_utc", return_value="2030-03-05T05:30:00.000000Z"):
            first = self.make()
            before = dict((p, read(p)) for p in every_file(first["path"]))
            self.assert_refused("already taken")
        self.assertEqual(dict((p, read(p)) for p in every_file(first["path"])), before)
        self.assertEqual(len(self.generations()), 1)

    def test_a_taken_name_of_any_kind_is_skipped(self):
        self.make()
        where = os.path.dirname(self.generations()[0])
        head = json.loads(self.file_bytes())["journal"]["head"][:12]
        name = "g2-%s-20300305T053000Z-%s" % (head, "01" * 4)
        other = os.path.join(self.box, "elsewhere")
        os.mkdir(other)
        for make in (lambda p: os.mkdir(p), lambda p: write(p, b"x"), lambda p: os.symlink(other, p)):
            target = os.path.join(where, name)
            make(target)
            with mock.patch("os.urandom", side_effect=[b"\x01" * 4, b"\x02" * 4]), \
                    mock.patch.object(backup, "_now_utc", return_value="2030-03-05T05:30:00.000000Z"):
                rep = self.make()
            self.assertTrue(rep["id"].endswith("02020202"))
            self.assertEqual(os.listdir(other), [])
            shutil.rmtree(rep["path"])
            if os.path.isdir(target) and not os.path.islink(target):
                os.rmdir(target)
            else:
                os.remove(target)

    def test_linked_ledger_files_are_refused(self):
        for path in (self.path, self.jpath()):
            for kind in ("symlink", "hard link"):
                with self.subTest(os.path.basename(path), kind=kind):
                    real = os.path.join(self.box, "real")
                    if kind == "symlink":
                        os.rename(path, real)
                        os.symlink(real, path)
                    else:
                        os.link(path, real)
                    self.assert_refused("symbolic link|hard links", keep_invalid=True)
                    if kind == "symlink":
                        os.remove(path)
                        os.rename(real, path)
                    else:
                        os.remove(real)
                    self.assertEqual(self.generations(), [])

    def test_linked_or_loose_archive_folders_are_refused(self):
        self.make()
        home = os.path.dirname(os.path.dirname(self.generations()[0]))
        for folder in (self.archive, home, os.path.join(home, "generations")):
            with self.subTest(folder, kind="symlink"):
                moved = os.path.join(self.box, "moved")
                os.rename(folder, moved)
                os.symlink(moved, folder)
                self.assert_refused("link, or not a folder")
                with self.assertRaises(ArchiveError):
                    self.entries()
                os.remove(folder)
                os.rename(moved, folder)
            with self.subTest(folder, kind="writable by others"):
                os.chmod(folder, 0o770)
                self.assert_refused("writable by group or others")
                with self.assertRaises(ArchiveError):
                    self.entries()
                os.chmod(folder, 0o700)
        self.assertEqual(len(self.generations()), 1)

    def test_a_folder_owned_by_someone_else_is_refused(self):
        self.make()
        with mock.patch("os.geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(ArchiveError, "not owned by you"):
                self.make()

    def test_an_existing_folder_of_another_owner_is_refused_before_anything_is_put_in_it(self):
        os.mkdir(self.archive, 0o700)
        with mock.patch("os.geteuid", return_value=os.geteuid() + 1):
            self.assert_refused("not owned by you")
        self.assertEqual(os.listdir(self.archive), [])

    def test_owner_record_and_locks(self):
        self.make()
        home = os.path.dirname(os.path.dirname(self.generations()[0]))
        owner = os.path.join(home, "owner.json")
        good = read(owner)
        for bad in (good.replace(b'"stem": "', b'"stem": "x'), b"{", b""):
            write(owner, bad)
            self.assert_refused("does not belong")
            with self.assertRaisesRegex(ArchiveError, "does not belong"):
                self.entries()
        write(owner, good)
        for name in (os.path.join(home, "archive.lock"), self.lpath(), owner):
            os.link(name, os.path.join(self.box, "second-name"))
            self.assert_refused("one name|hard links")
            os.remove(os.path.join(self.box, "second-name"))
        self.assertEqual(len(self.generations()), 1)

    def test_the_archive_and_the_ledger_folder_must_be_apart(self):
        link = os.path.join(self.box, "link")
        os.symlink(self.dir, link)
        for archive in (self.dir, os.path.join(self.dir, "b"), os.path.join(link, "b"), os.path.dirname(self.dir)):
            with self.subTest(archive):
                before = self.live()
                with self.assertRaisesRegex(ArchiveError, "inside one another"):
                    backup.create(self.path, CTX, archive)
                self.assertEqual(self.live(), before)

    def test_ids_cannot_walk_out_of_the_archive(self):
        self.make()
        for ident in ("..", "../..", "g1-000000000000-20300305T053000Z-00000000/..", "/etc", ""):
            with self.subTest(ident):
                with self.assertRaisesRegex(ArchiveError, "not a backup ID"):
                    self.entries(ident)


class FailuresWhileWriting(Base):
    """Every failure leaves the ledger alone and yields no usable backup."""

    def fail_nth(self, name, n, code):
        real, seen = getattr(os, name), [0]

        def wrapper(*args, **kw):
            seen[0] += 1
            if seen[0] == n:
                raise OSError(code, os.strerror(code))
            return real(*args, **kw)

        return mock.patch("os." + name, wrapper), seen

    def count(self, name):
        patch, seen = self.fail_nth(name, 0, errno.EIO)
        with patch:
            self.make()
        shutil.rmtree(self.archive)
        return seen[0]

    def every_call(self, name, code):
        self.ref("config.json", b"{}")
        total = self.count(name)
        self.assertGreater(total, 2)
        for n in range(1, total + 1):
            with self.subTest(call=name, n=n, of=total):
                shutil.rmtree(self.archive, True)
                before = self.live()
                patch, _ = self.fail_nth(name, n, code)
                with patch:
                    with self.assertRaisesRegex(ArchiveError, "no backup made|NOT confirmed") as caught:
                        self.make()
                self.assertEqual(self.live(), before)
                if "no backup made" in str(caught.exception):
                    self.assertEqual(self.usable(), [])
                self.make()                                     # a later run works and reuses nothing
                self.assertIn("valid", self.statuses())

    def test_disk_full_at_every_write(self):
        self.every_call("write", errno.ENOSPC)

    def test_io_error_at_every_flush(self):
        self.every_call("fsync", errno.EIO)

    def test_disk_full_at_every_mkdir(self):
        total = self.count("mkdir")
        for n in range(1, total + 1):
            patch, _ = self.fail_nth("mkdir", n, errno.ENOSPC)
            shutil.rmtree(self.archive, True)
            with patch, self.assertRaises(ArchiveError):
                self.make()
            self.assertEqual(self.usable(), [])

    def test_a_failure_after_the_manifest_is_reported_as_unconfirmed(self):
        total = self.count("fsync")
        patch, _ = self.fail_nth("fsync", total, errno.EIO)
        with patch, self.assertRaisesRegex(ArchiveError, "durability is NOT confirmed"):
            self.make()

    def test_short_writes_are_completed(self):
        real = os.write
        with mock.patch("os.write", lambda fd, data: real(fd, bytes(data[:7]))):
            rep = self.make()
        self.assertEqual(read(os.path.join(rep["path"], "journal.data")), self.jbytes())
        self.assertEqual(self.statuses(), ["valid"])

    def test_a_write_that_makes_no_progress_fails(self):
        with mock.patch("os.write", return_value=0):
            self.assert_refused("no progress")

    def test_a_read_back_that_differs_fails(self):
        real = backup._read_regular
        for target in ("snapshot.data", "journal.data", "manifest.json"):
            def wrong(name, path, limit, dir_fd=None, owned=False, target=target):
                data = real(name, path, limit, dir_fd=dir_fd, owned=owned)
                return data[:-1] if name == target and dir_fd is not None and data else data
            shutil.rmtree(self.archive, True)
            with self.subTest(target), mock.patch.object(backup, "_read_regular", wrong):
                self.assert_refused("read back differently")
                if target == "manifest.json":
                    self.assert_refused("durability is NOT confirmed")        # a manifest is there, so say so
            if target != "manifest.json":
                self.assertEqual(self.usable(), [])

    def test_a_file_planted_in_the_new_folder_is_not_written_over(self):
        for step, name in (("generation_created", "snapshot.data"), ("folders_flushed", "manifest.json")):
            shutil.rmtree(self.archive, True)

            def plant(reached, step=step, name=name):
                if reached == step:
                    write(os.path.join(self.generations()[-1], name), b"planted")

            with self.subTest(name), mock.patch.object(backup, "_checkpoint", plant):
                self.assert_refused("no backup made")
            self.assertEqual(read(os.path.join(self.generations()[0], name)), b"planted")
            self.assertEqual(self.usable(), [])

    def test_everything_is_flushed_and_the_manifest_comes_after_the_data(self):
        self.ref("config.json", b"{}")
        real, order = os.fsync, []

        def record(fd):
            order.append(os.fstat(fd).st_ino)
            real(fd)

        with mock.patch("os.fsync", record):
            path = self.make()["path"]
        ino = lambda *parts: os.stat(os.path.join(path, *parts)).st_ino
        data = [ino("snapshot.data"), ino("journal.data"), ino("reference", "config.json")]
        folders = [ino(), ino(".."), ino("reference")]
        manifest = order.index(ino("manifest.json"))
        for number in data + folders:
            self.assertIn(number, order[:manifest])
        for number in (ino(), ino(".."), ino("..", ".."), os.stat(self.archive).st_ino, os.stat(self.box).st_ino):
            self.assertIn(number, order[manifest + 1:])

    def test_both_locks_are_honoured(self):
        self.make()
        home = os.path.dirname(os.path.dirname(self.generations()[0]))
        for lock in (self.lpath(), os.path.join(home, "archive.lock")):
            with self.subTest(os.path.basename(lock)), mock.patch.object(filelock, "TIMEOUT", 0.2):
                with filelock.FileLock(lock, exclusive=True, create=True):
                    self.assert_refused("no backup made")
        self.assertEqual(len(self.generations()), 1)


class FullFlush(Base):
    """The macOS path, simulated: this shows the branches, not anything about a real Mac."""

    def darwin(self, effect):
        fake = mock.Mock(side_effect=effect)
        return (mock.patch.object(backup, "PLATFORM", "darwin"),
                mock.patch.object(backup.fcntl, "F_FULLFSYNC", 51, create=True),
                mock.patch.object(backup.fcntl, "fcntl", fake)), fake

    def run_with(self, effect):
        patches, fake = self.darwin(effect)
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            return self.command("create") + (fake,)

    def test_supported(self):
        code, out, fake = self.run_with(None)
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(fake.call_count, 5, "both data files, the folders, the manifest, the folders again")
        self.assertEqual({c.args[1] for c in fake.call_args_list}, {51})

    def test_unsupported_is_reported_reduced_and_never_full(self):
        code, out, _ = self.run_with(OSError(errno.ENOTSUP, "no"))
        self.assertEqual(code, 4, out)
        self.assertIn("REDUCED", out)
        self.assertEqual(self.entries()[0]["manifest"]["data_flush"], "reduced")

    def test_no_full_flush_constant_is_reduced(self):
        with mock.patch.object(backup, "PLATFORM", "darwin"), \
                mock.patch.object(backup.fcntl, "F_FULLFSYNC", None, create=True):
            self.assertEqual(self.make()["flush"], "reduced")

    def test_an_io_error_is_not_downgraded(self):
        code, out, _ = self.run_with(OSError(errno.EIO, "bad disk"))
        self.assertEqual(code, 1, out)
        self.assertEqual(self.usable(), [])

    def test_an_unknown_platform_is_reduced(self):
        with mock.patch.object(backup, "PLATFORM", "sunos5"):
            self.assertEqual(self.make()["flush"], "reduced")


CHILD = """
import os, sys
sys.path.insert(0, sys.argv[1])
from india_market import backup, cli
at, nth, seen = sys.argv[2], int(sys.argv[3]), [0]
def stop(name):
    if name == at:
        seen[0] += 1
        if seen[0] == nth:
            os._exit(77)
backup._checkpoint = stop
sys.exit(cli.main(["backup", "create", "--ledger", sys.argv[4], "--archive", sys.argv[5]]))
"""


class Crashes(Base):
    def child(self, at, nth):
        return subprocess.run([sys.executable, "-c", CHILD, ROOT, at, str(nth), self.path, self.archive],
                              capture_output=True, timeout=60).returncode

    def test_a_process_ended_at_every_step(self):
        self.ref("config.json", b"{}")
        steps = [("captured", 1), ("archive_locked", 1), ("file_created", 1), ("file_written", 1),
                 ("generation_created", 1), ("file_created", 2), ("file_written", 2), ("file_flushed", 1),
                 ("file_flushed", 2), ("file_flushed", 3), ("folders_flushed", 1), ("manifest_created", 1),
                 ("manifest_written", 1), ("published", 1)]
        complete = {"manifest_written", "published"}
        for at, nth in steps:
            with self.subTest(at=at, nth=nth):
                shutil.rmtree(self.archive, True)
                before = self.live()
                self.assertEqual(self.child(at, nth), 77)
                self.assertEqual(self.live(), before)
                left = self.generations()
                self.assertEqual(len(self.usable()), 1 if at in complete else 0)
                for entry in self.entries():
                    if at not in complete:
                        self.assertEqual(entry["status"], "incomplete")
                        code, out = self.command("list")
                        self.assertNotIn(entry["id"], out)
                        self.assertIn("not listed", out)
                kept = dict((p, read(p)) for d in left for p in every_file(d))
                rep = self.make()
                self.assertNotIn(rep["path"], left)
                self.assertEqual(dict((p, read(p)) for p in kept), kept)
                self.assertIn("valid", self.statuses())


class Tampering(Base):
    def setUp(self):
        super().setUp()
        self.ref("config.json", b'{"a": 1}')
        self.path_made = self.make()["path"]
        self.pristine = os.path.join(self.box, "pristine")
        shutil.copytree(self.path_made, self.pristine)

    def restore_pristine(self):
        shutil.rmtree(self.path_made)
        shutil.copytree(self.pristine, self.path_made)

    def check(self, change, expected="damaged"):
        self.restore_pristine()
        change(self.path_made)
        self.assertEqual(self.statuses(), [expected])
        code, out = self.command("verify")
        self.assertEqual(code, 1, out)
        code, out = self.command("list")
        self.assertIn("not listed", out)

    def manifest(self, edit, redigest):
        def change(path):
            target = os.path.join(path, "manifest.json")
            m = json.loads(read(target))
            edit(m)
            if redigest:
                m["digest"] = backup._digest(m)
            write(target, json.dumps(m).encode())
        return change

    def test_control(self):
        self.restore_pristine()
        self.assertEqual(self.statuses(), ["valid"])

    def test_payloads(self):
        def flip(name):
            def change(path):
                data = bytearray(read(os.path.join(path, name)))
                data[len(data) // 2] ^= 1
                write(os.path.join(path, name), bytes(data))
            return change
        for name in ("snapshot.data", "journal.data", "reference/config.json"):
            with self.subTest(name):
                self.check(flip(name))
                self.check(lambda p: os.truncate(os.path.join(p, name), 3))
                self.check(lambda p: os.remove(os.path.join(p, name)))
                self.check(lambda p: os.link(os.path.join(p, name), os.path.join(self.box, "n%d" % len(os.listdir(self.box)))))

                def linked(path, name=name):
                    target = os.path.join(path, name)
                    copy = os.path.join(self.box, "outside-%d" % len(os.listdir(self.box)))
                    os.rename(target, copy)
                    os.symlink(copy, target)
                self.check(linked)
        self.check(lambda p: write(os.path.join(p, "extra"), b"x"))
        self.check(lambda p: write(os.path.join(p, "reference", "risk.json"), b"{}"))

    def test_manifest(self):
        edits = {"validity": lambda m: m.update(validity="invalid"),
                 "generation": lambda m: m["journal"].update(generation=9),
                 "snapshot head": lambda m: m["snapshot"].update(head="0" * 64),
                 "file hash": lambda m: m["files"]["journal.data"].update(sha256="0" * 64),
                 "file size": lambda m: m["files"]["journal.data"].update(size=1),
                 "file removed": lambda m: m["files"].pop("journal.data"),
                 "path walking": lambda m: m["files"].update({"../x": {"size": 0, "sha256": "0"}}),
                 "id": lambda m: m.update(id="g2-000000000000-20300305T053000Z-00000000"),
                 "extra key": lambda m: m.update(note="x"),
                 "wrong type": lambda m: m.update(files=[])}
        for name, edit in edits.items():
            for redigest in (False, True):
                with self.subTest(name, redigest=redigest):
                    self.check(self.manifest(edit, redigest))
        with self.subTest("digest only"):
            self.check(self.manifest(lambda m: m.update(captured_at_utc="2000"), False))
        with self.subTest("cut short"):
            self.check(lambda p: os.truncate(os.path.join(p, "manifest.json"), 50), "incomplete")
        with self.subTest("absent"):
            self.check(lambda p: os.remove(os.path.join(p, "manifest.json")), "incomplete")

    def test_a_folder_renamed_to_another_head_is_damaged(self):
        other = os.path.join(os.path.dirname(self.path_made), "g2-000000000000-20300305T053000Z-00000000")
        os.rename(self.path_made, other)
        self.manifest(lambda m: m.update(id=os.path.basename(other)), True)(other)
        self.assertEqual(self.statuses(), ["damaged"])


class ReferenceFiles(Base):
    def statuses_of(self, rep):
        return dict((n, r["status"]) for n, r in rep["manifest"]["references"].items())

    def archive_bytes(self):
        return b"".join(read(p) for p in every_file(self.archive) if os.path.isfile(p))

    def test_credential_like_fields_are_not_copied_hashed_or_printed(self):
        secret = SECRET.encode()
        self.ref("config.json", b'{"api_key": "' + secret + b'"}')
        self.ref("orders.json", b'[{"a": {"Access-Token": "' + secret + b'"}}]')
        self.ref("risk.json", b'{"password": "' + secret + b'", broken')
        code, out = self.command("create")
        self.assertEqual(code, 0, out)
        self.assertNotIn(SECRET, out)
        m = self.entries()[0]["manifest"]
        self.assertEqual(set(r["status"] for r in m["references"].values()), {"excluded"})
        self.assertEqual(m["references_status"], "partial")
        self.assertTrue(all(r["sha256"] is None and r["size"] is None for r in m["references"].values()))
        self.assertNotIn(secret, self.archive_bytes())

    def test_malformed_is_recorded_and_not_copied(self):
        self.ref("config.json", b"{ unscreenable-marker")
        rep = self.make()
        self.assertEqual(self.statuses_of(rep)["config.json"], "malformed")
        self.assertIsNotNone(rep["manifest"]["references"]["config.json"]["sha256"])
        self.assertNotIn(b"unscreenable-marker", self.archive_bytes())
        self.assertEqual(self.statuses(), ["valid"])

    def test_links_and_special_files_are_not_followed(self):
        outside = os.path.join(self.box, "outside")
        write(outside, b'{"outside-marker": 1}')
        for name in backup.REFERENCE_FILES:
            if os.path.lexists(os.path.join(self.dir, name)):
                os.remove(os.path.join(self.dir, name))
        os.symlink(outside, os.path.join(self.dir, "config.json"))
        os.link(outside, os.path.join(self.dir, "orders.json"))
        os.mkfifo(os.path.join(self.dir, "risk.json"))
        rep = self.make()
        self.assertEqual(set(self.statuses_of(rep).values()), {"refused"})
        self.assertNotIn(b"outside-marker", self.archive_bytes())

    def test_oversize_is_refused(self):
        self.ref("config.json", b"[]")
        with mock.patch.object(backup, "MAX_REFERENCE", 1):
            self.assertEqual(self.statuses_of(self.make())["config.json"], "refused")


class Concurrency(Base):
    def command_line(self):
        return [sys.executable, "-m", "india_market", "backup", "create", "--ledger", self.path, "--archive",
                self.archive]

    def test_many_at_once_from_a_new_archive(self):
        before = self.live()
        running = [subprocess.Popen(self.command_line(), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                   for _ in range(8)]
        results = [(p.communicate(timeout=90)[0], p.returncode) for p in running]
        self.assertEqual([code for _, code in results], [0] * 8, results)
        self.assertEqual(self.statuses(), ["valid"] * 8)
        self.assertEqual(self.live(), before)

    def test_backups_taken_while_another_process_commits_are_each_consistent(self):
        writer = subprocess.Popen([sys.executable, "-c", WRITER, ROOT, self.path], stdout=subprocess.PIPE)
        try:
            writer.stdout.readline()
            for _ in range(15):
                self.make()
        finally:
            writer.kill()
            writer.communicate()
        self.assertEqual(self.statuses(), ["valid"] * 15)


WRITER = """
import sys, time
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[1] + "/tests")
from test_ledger_integrity import CAL, CHARGES, MASTER
from india_market.ledger import PaperLedger
for i in range(100000):
    led = PaperLedger.load(sys.argv[2], CAL, MASTER, CHARGES)
    record = {"time": "2030-03-06T10:00:00+05:30", "side": "BUY", "symbol": "TCS", "code": "PROBE", "reason": str(i)}
    led._state["rejections"].append(record); led._staged_rejections.append(dict(record)); led.save()
    if i == 0:
        print("started", flush=True)
    time.sleep(0.005)
"""


if __name__ == "__main__":
    unittest.main()
