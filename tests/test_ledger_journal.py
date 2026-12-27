"""Ledger journal, Phase B: the hash chain, the transaction boundaries, snapshot-to-journal reconciliation, crash
injection, the explicit `recover` and `migrate` commands, and read-only (--now) sessions.

What these tests do NOT claim: that someone with write access to the folder cannot rewrite the WHOLE history
(journal and snapshot, every hash recomputed). That is not detectable without a secret, and the chain does not
pretend otherwise; `test_a_coherent_rewrite_of_both_files_is_not_detectable` states it as a test."""
import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import textwrap
import unittest
from unittest import mock

import india_support
from india_support import ROOT, fixture
from india_market import cli, journal
from india_market.errors import (ChainlessLedgerError, JournalCorruptError, JournalMismatchError, LedgerCommitError,
                                 LedgerError, LegacyLedgerError, OrderRejected, ReadOnlyLedgerError,
                                 ReadOnlySessionError, RecoveryRequiredError)
from india_market.ledger import PaperLedger
from test_ledger_integrity import Base, CAL, CHARGES, MASTER, T, TUE_10, open_bytes, plan_of, proposal, SEC


class JBase(Base):
    def jpath(self):
        return PaperLedger.journal_path(self.path)

    def lpath(self):
        return PaperLedger.lock_path(self.path)

    def jbytes(self):
        return open_bytes(self.jpath())

    def jlines(self):
        return self.jbytes().split(b"\n")[:-1]

    def put(self, snapshot=None, journal_bytes=None):
        if snapshot is not None:
            with open(self.path, "wb") as fh:
                fh.write(snapshot)
        if journal_bytes is not None:
            with open(self.jpath(), "wb") as fh:
                fh.write(journal_bytes)

    def multi(self):
        """A gated ledger committed in three transactions: genesis+3 trades, one more trade, a refusal and a trade."""
        led = self.gated()
        led.clock.set("2030-03-05 11:00")
        led.sell("RELIANCE", 2, "101", led.clock.now())
        led.save()
        with self.assertRaises(OrderRejected):
            led.sell("RELIANCE", 99, "100", led.clock.now())
        led.clock.set("2030-03-05 11:05")
        led.sell("RELIANCE", 1, "99", led.clock.now())
        led.save()
        return led

    def two_steps(self):
        """(snapshot0, journal0, snapshot1, journal1): the files before and after ONE more committed save."""
        led = self.gated()
        s0, j0 = self.file_bytes(), self.jbytes()
        led.clock.set("2030-03-05 11:00")
        led.sell("RELIANCE", 2, "101", led.clock.now())
        led.save()
        return s0, j0, self.file_bytes(), self.jbytes(), led

    def tree(self):
        return sorted(os.listdir(self.dir))

    def refused_both_ways(self, msg=None):
        with self.assertRaises(LedgerError, msg=msg):
            self.load()
        with self.assertRaises(LedgerError, msg=msg):
            self.load(read_only=True)


# ---------------------------------------------------------------------------------------------------------------
class TheChain(JBase):
    def test_a_save_is_one_transaction_with_boundaries_and_a_verifiable_chain(self):
        self.gated()
        lines = [json.loads(l) for l in self.jlines()]
        kinds = [l["kind"] for l in lines]
        self.assertEqual(kinds[0], "begin")
        self.assertEqual(kinds[1], "genesis")
        self.assertEqual(kinds[-1], "commit")
        self.assertEqual(kinds.count("begin"), 1)
        self.assertEqual(kinds.count("commit"), 1)
        self.assertEqual(lines[0]["data"], {"tx": 0, "events": len(lines) - 2, "what": "genesis"})
        prev = "0" * 64
        for i, line in enumerate(lines):
            self.assertEqual((line["seq"], line["prev"]), (i, prev))
            body = dict((k, v) for k, v in line.items() if k != "hash")
            # an INDEPENDENT recomputation of the documented hash, not the module's own function
            canon = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
            self.assertEqual(line["hash"], hashlib.sha256(b"india-paper-ledger-event-v1\0" + canon.encode()).hexdigest())
            prev = line["hash"]
        digest = hashlib.sha256("\n".join(l["hash"] for l in lines[:-1]).encode()).hexdigest()
        self.assertEqual(lines[-1]["data"], {"tx": 0, "events": len(lines) - 2, "digest": digest})
        block = self.raw()["journal"]
        self.assertEqual(block, {"version": 1, "generation": 1, "events": len(lines), "head": lines[-1]["hash"]})

    def test_each_later_save_is_its_own_numbered_transaction(self):
        led = self.multi()
        lines = [json.loads(l) for l in self.jlines()]
        begins = [l for l in lines if l["kind"] == "begin"]
        commits = [l for l in lines if l["kind"] == "commit"]
        self.assertEqual([b["data"]["tx"] for b in begins], [0, 1, 2])
        self.assertEqual([c["data"]["tx"] for c in commits], [0, 1, 2])
        self.assertEqual(begins[2]["data"]["events"], 2)                      # the refusal and the trade, together
        self.assertEqual((led.generation, led.head), (3, lines[-1]["hash"]))
        again = self.load()
        self.assertEqual((again.generation, again.head), (3, led.head))
        self.assertEqual(again.state, led.state)

    def test_a_save_with_nothing_new_writes_nothing(self):
        led = self.multi()
        before = (self.file_bytes(), self.jbytes())
        led.save()
        led.save()
        self.assertEqual((self.file_bytes(), self.jbytes()), before)

    def test_files_are_private(self):
        self.multi()
        for p in (self.path, self.jpath(), self.lpath()):
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600, p)

    def test_refusals_are_journaled_too_and_the_capped_log_matches_the_journals_tail(self):
        led = self.gated()
        for _ in range(205):
            with self.assertRaises(OrderRejected):
                led.sell("RELIANCE", 99, "100", led.clock.now())
        led.save()
        again = self.load()
        self.assertEqual(len(again.rejections()), 200)                         # the snapshot's cap
        rej = [json.loads(l) for l in self.jlines() if json.loads(l)["kind"] == "rejection"]
        self.assertEqual(len(rej), 205)                                        # the journal keeps all of them
        self.assertEqual([r["data"]["rejection"] for r in rej][-200:], again.rejections())

    def test_a_wiped_refusal_log_is_now_detected(self):
        self.multi()
        self.edit(lambda r: r.update(rejections=[]))
        self.refused_both_ways()

    def test_a_ledger_over_an_existing_ledger_is_refused_and_changes_nothing(self):
        self.multi()
        before = (self.file_bytes(), self.jbytes())
        fresh = PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path)
        with self.assertRaises(LedgerError):
            fresh.save()
        self.assertEqual((self.file_bytes(), self.jbytes()), before)

    def test_a_new_ledger_never_overwrites_an_old_snapshot_that_has_no_journal(self):
        self.multi()
        os.remove(self.jpath())                                                # e.g. a legacy file with no journal
        before = self.file_bytes()
        fresh = PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path)
        with self.assertRaises(LedgerError):
            fresh.save()
        self.assertEqual(self.file_bytes(), before)
        self.assertFalse(os.path.exists(self.jpath()))

    def test_the_init_command_never_replaces_a_ledger_even_with_force(self):
        self.multi()
        before = (self.file_bytes(), self.jbytes(), self.tree())
        base = ["--ledger", self.path, "--calendar", fixture("calendar-test.json"),
                "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]
        for extra in ([], ["--force"]):
            buf = io.StringIO()
            code = cli.main(["init", "--cash", "1000"] + extra + base, out=buf)
            self.assertEqual(code, 1)
            self.assertIn("will not run", buf.getvalue())
        os.remove(self.path)                                                   # a journal alone is also enough to refuse
        buf = io.StringIO()
        self.assertEqual(cli.main(["init", "--cash", "1000", "--force"] + base, out=buf), 1)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.jbytes(), before[1])

    def test_init_creates_a_chained_ledger(self):
        base = ["--ledger", self.path, "--calendar", fixture("calendar-test.json"),
                "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]
        self.assertEqual(cli.main(["init", "--cash", "1000"] + base, out=io.StringIO()), 0)
        led = self.load()
        self.assertEqual(led.generation, 1)
        buf = io.StringIO()
        self.assertEqual(cli.main(["verify"] + base, out=buf), 0)
        self.assertIn("ledger OK: chained", buf.getvalue())
        self.assertIn(led.head, buf.getvalue())


# ---------------------------------------------------------------------------------------------------------------
class JournalTampering(JBase):
    def test_every_byte_changed_in_every_line_is_refused(self):
        self.multi()
        original = self.jbytes()
        lines = original.split(b"\n")[:-1]
        offset = 0
        for i, line in enumerate(lines):
            for pos in range(0, len(line), 7):                                 # a spread of positions in every line
                damaged = bytearray(original)
                damaged[offset + pos] = (damaged[offset + pos] + 1) % 256
                self.put(journal_bytes=bytes(damaged))
                self.refused_both_ways("line %d byte %d" % (i, pos))
            offset += len(line) + 1
        self.put(journal_bytes=original)
        self.assertTrue(self.load().verify())

    def test_removed_duplicated_swapped_or_inserted_lines_are_refused(self):
        self.multi()
        lines = self.jlines()
        cases = {}
        for i in range(len(lines)):
            cases["drop %d" % i] = lines[:i] + lines[i + 1:]
            cases["twice %d" % i] = lines[:i + 1] + [lines[i]] + lines[i + 1:]
            if i + 1 < len(lines):
                cases["swap %d" % i] = lines[:i] + [lines[i + 1], lines[i]] + lines[i + 2:]
        cases["garbage line"] = lines[:4] + [b"{}"] + lines[4:]
        cases["blank line"] = lines[:4] + [b""] + lines[4:]
        cases["first line moved to the end"] = lines[1:] + lines[:1]
        for name, kept in cases.items():
            self.put(journal_bytes=b"".join(l + b"\n" for l in kept))
            self.refused_both_ways(name)

    def test_whole_transactions_removed_from_the_end_or_the_start_are_refused(self):
        self.multi()
        lines = [json.loads(l) for l in self.jlines()]
        end_of_tx0 = next(i for i, l in enumerate(lines) if l["kind"] == "commit") + 1
        end_of_tx1 = [i for i, l in enumerate(lines) if l["kind"] == "commit"][1] + 1
        raw = self.jlines()
        for name, kept in (("last transaction removed", raw[:end_of_tx1]), ("only the first", raw[:end_of_tx0]),
                           ("first transaction removed", raw[end_of_tx0:]), ("empty", [])):
            self.put(journal_bytes=b"".join(l + b"\n" for l in kept))
            self.refused_both_ways(name)                                       # the snapshot is AHEAD of the journal

    def test_missing_replaced_or_odd_journal_files_are_refused(self):
        self.multi()
        keep = self.jbytes()
        os.remove(self.jpath())
        self.refused_both_ways("missing")
        os.mkdir(self.jpath())
        self.refused_both_ways("a directory")
        os.rmdir(self.jpath())
        other = os.path.join(self.dir, "elsewhere")
        self.put(journal_bytes=keep.replace(b"a", b"b", 1))
        os.rename(self.jpath(), other)
        os.symlink(other, self.jpath())
        self.refused_both_ways("a symbolic link")
        os.remove(self.jpath())
        os.remove(other)
        self.put(journal_bytes=keep)
        self.assertTrue(self.load().verify())

    def test_strict_json_and_exact_types_in_the_journal(self):
        self.multi()
        lines = self.jlines()
        text = self.jbytes().decode()
        bad = {
            "not utf-8": self.jbytes().replace(b"TCS", b"T\xffS", 1),
            "repeated field": text.replace('"kind":', '"kind":"x","kind":', 1).encode(),
            "NaN": text.replace('"events":2', '"events":NaN', 1).encode(),
            "a float": text.replace('"events":2', '"events":2.0', 1).encode(),
            "version as float": text.replace('"v":1', '"v":1.0', 1).encode(),
            "version as bool": text.replace('"v":1', '"v":true', 1).encode(),
            "a huge line": b"x" * (journal.MAX_LINE + 10) + b"\n" + b"".join(l + b"\n" for l in lines),
        }
        for name, data in bad.items():
            self.assertNotEqual(data, self.jbytes(), name)
            self.put(journal_bytes=data)
            self.refused_both_ways(name)

    def _rewrite(self, mutate):
        """Re-chain the journal COHERENTLY (valid hashes everywhere) after `mutate(list of events)`. Mutating while
        keeping every hash valid is what a careful editor of the journal alone would do."""
        events = [json.loads(l) for l in self.jlines()]
        mutate(events)
        prev, out = "0" * 64, []
        for i, ev in enumerate(events):
            ev.update(seq=i, prev=prev)
            ev.pop("hash", None)
            ev["hash"] = journal.event_hash(ev)
            prev = ev["hash"]
            out.append(ev)
        # keep each commit digest valid too
        start = 0
        for i, ev in enumerate(out):
            if ev["kind"] == "begin":
                start = i
            if ev["kind"] == "commit":
                ev["data"]["digest"] = journal.tx_digest([e["hash"] for e in out[start:i]])
        # (a second pass re-hashes after the digests changed)
        prev = "0" * 64
        for i, ev in enumerate(out):
            ev["prev"] = prev
            ev.pop("hash")
            ev["hash"] = journal.event_hash(ev)
            prev = ev["hash"]
            if ev["kind"] == "begin":
                start = i
        return b"".join(journal.canonical(e) + b"\n" for e in out)

    def test_a_commit_marker_whose_digest_or_count_is_wrong_is_refused_even_with_valid_hashes(self):
        """Every hash is recomputed, so the CHAIN is fine; the commit marker itself disagrees with its transaction."""
        self.multi()
        original = self.jbytes()

        def rechain(mutate):
            events = [json.loads(l) for l in self.jlines()]
            mutate(events)
            prev, out = "0" * 64, []
            for i, ev in enumerate(events):
                ev.update(seq=i, prev=prev)
                ev.pop("hash", None)
                ev["hash"] = journal.event_hash(ev)
                prev = ev["hash"]
                out.append(ev)
            return b"".join(journal.canonical(e) + b"\n" for e in out)

        def wrong_digest(events):
            next(e for e in events if e["kind"] == "commit")["data"]["digest"] = "0" * 64

        def wrong_count(events):
            next(e for e in events if e["kind"] == "commit")["data"]["events"] += 1

        def wrong_tx(events):
            next(e for e in events if e["kind"] == "commit")["data"]["tx"] = 9
        for fn in (wrong_digest, wrong_count, wrong_tx):
            data = rechain(fn)
            with self.assertRaises(JournalCorruptError, msg=fn.__name__):      # the journal alone is already refused
                journal.parse(data)
            self.put(journal_bytes=data)
            self.refused_both_ways(fn.__name__)
        self.put(journal_bytes=original)

    def test_a_journal_edited_coherently_but_not_the_snapshot_is_refused(self):
        """Hashes all valid, so the chain itself is fine: the SNAPSHOT is what disagrees with the new history."""
        self.multi()

        def flip_provenance(events):
            next(e for e in events if e["kind"] == "trade")["data"]["gated"] = False

        def change_a_price(events):
            trade = [e for e in events if e["kind"] == "trade"][-1]
            trade["data"]["trade"]["note"] = "edited"

        def drop_a_refusal(events):
            events[:] = [e for e in events if e["kind"] != "rejection"]
            for e in events:
                if e["kind"] == "begin" and e["data"]["tx"] == 2:
                    e["data"]["events"] -= 1
                if e["kind"] == "commit" and e["data"]["tx"] == 2:
                    e["data"]["events"] -= 1
        original = self.jbytes()
        for fn in (flip_provenance, change_a_price, drop_a_refusal):
            self.put(journal_bytes=self._rewrite(fn))
            self.assertNotEqual(self.jbytes(), original)
            with self.assertRaises(LedgerError, msg=fn.__name__):
                self.load()
            self.put(journal_bytes=original)

    def test_a_snapshot_edited_but_not_the_journal_is_refused(self):
        self.multi()
        for name, fn in (("a trade note", lambda r: r["trades"][0].update(note="edited")),
                         ("a stop on a gated entry", lambda r: r["trades"][0]["plan"].update(stop="1.00")),
                         ("provenance", lambda r: r["integrity"].update(ungated_trades=["T0001"])),
                         ("the head", lambda r: r["journal"].update(head="1" * 64)),
                         ("the generation", lambda r: r["journal"].update(generation=2)),
                         ("the events", lambda r: r["journal"].update(events=r["journal"]["events"] - 1)),
                         ("an unknown block field", lambda r: r["journal"].update(extra=1)),
                         ("the block version as float", lambda r: r["journal"].update(version=1.0)),
                         ("the generation as bool", lambda r: r["journal"].update(generation=True)),
                         ("created_at", lambda r: r.update(created_at="2030-03-04T09:00:00+05:30")),
                         ("the whole block", lambda r: r.pop("journal"))):
            self.multi()
            self.edit(fn)
            self.refused_both_ways(name)

    def test_a_journal_beside_the_wrong_kind_of_snapshot_is_refused(self):
        self.multi()
        self.edit(lambda r: (r.pop("journal"), r.pop("integrity")))             # looks like a legacy v1 snapshot
        self.refused_both_ways("legacy snapshot with a journal")
        self.multi()
        self.edit(lambda r: r.pop("journal"))                                   # looks like a Phase A snapshot
        self.refused_both_ways("chainless snapshot with a journal")
        self.multi()
        os.remove(self.path)
        self.refused_both_ways("a journal and no snapshot")

    def test_the_snapshot_restored_from_an_earlier_moment_is_detected(self):
        s0, j0, s1, j1, led = self.two_steps()
        self.put(snapshot=s0)
        with self.assertRaises(RecoveryRequiredError):
            self.load()
        self.assertEqual(len(self.load(read_only=True).trades()), len(led.trades()))

    def test_the_journal_restored_from_an_earlier_moment_is_detected(self):
        s0, j0, s1, j1, led = self.two_steps()
        self.put(journal_bytes=j0)
        self.refused_both_ways()

    def test_a_coherent_rewrite_of_both_files_is_not_detectable(self):
        """STATED LIMIT, as a test: no secret is involved, so whoever can rewrite both files and recompute every
        hash produces a ledger that verifies. So does restoring both files from the same earlier moment."""
        s0, j0, s1, j1, led = self.two_steps()
        self.put(snapshot=s0, journal_bytes=j0)
        self.assertEqual(len(self.load().trades()), len(led.trades()) - 1)


# ---------------------------------------------------------------------------------------------------------------
def coherent(events):
    """Serialise journal events with EVERY hash and EVERY transaction digest recomputed, so that the chain and the
    commit markers are valid and only the timestamps / ordering / content are what the test changed."""
    prev, start, out = "0" * 64, 0, []
    for i, ev in enumerate(events):
        ev = copy.deepcopy(ev)
        ev["seq"], ev["prev"] = i, prev
        if ev["kind"] == "begin":
            start = i
        if ev["kind"] == "commit":
            ev["data"]["digest"] = journal.tx_digest([e["hash"] for e in out[start:i]])
        ev.pop("hash", None)
        ev["hash"] = journal.event_hash(ev)
        prev = ev["hash"]
        out.append(ev)
    return b"".join(journal.canonical(e) + b"\n" for e in out)


class JournalTimestamps(JBase):
    """Event times are one non-decreasing ledger clock through the whole journal, across transactions. Each
    adversarial case below re-computes every hash and digest, so only the time rule can refuse it."""

    def events(self):
        return [json.loads(l) for l in self.jlines()]

    def index(self, events, tx, kind, nth=0):
        """Position of the nth `kind` line of transaction `tx`."""
        out, current = [], -1
        for i, e in enumerate(events):
            if e["kind"] == "begin":
                current = e["data"]["tx"]
            if current == tx and e["kind"] == kind:
                out.append(i)
        return out[nth]

    def refused(self, mutate, msg):
        self.multi()
        events = self.events()
        mutate(events)
        data = coherent(events)
        with self.assertRaises(JournalCorruptError, msg=msg):            # the journal alone is refused ...
            journal.parse(data)
        self.put(journal_bytes=data)
        self.refused_both_ways(msg)                                        # ... and so is the ledger that uses it

    def test_the_helper_itself_is_faithful(self):
        """Control: re-chaining the untouched events gives exactly the original bytes and parses cleanly."""
        self.multi()
        self.assertEqual(coherent(self.events()), self.jbytes())
        self.assertEqual(journal.parse(self.jbytes()).generation, 3)

    def test_the_times_of_a_real_journal_never_go_backwards(self):
        self.multi()
        stamps = [dt_parse(e["time"]) for e in self.events()]
        self.assertEqual(stamps, sorted(stamps))

    def test_backdating_a_line_is_refused(self):
        def trade(events):
            i = self.index(events, 1, "trade")
            events[i]["time"] = "2030-03-05T09:00:00+05:30"
        self.refused(trade, "a trade line backdated")

        def begin(events):
            events[self.index(events, 2, "begin")]["time"] = "2030-03-05T10:00:00+05:30"
        self.refused(begin, "a begin marker backdated")

        def commit(events):
            events[self.index(events, 1, "commit")]["time"] = "2030-03-05T10:30:00+05:30"
        self.refused(commit, "a commit marker backdated")

    def test_backdating_a_whole_transaction_is_refused(self):
        def whole(events):
            for i, e in enumerate(events):
                if self.in_tx(events, i, 2):
                    e["time"] = "2030-03-05T10:59:00+05:30"              # before transaction 1 committed (11:00)
        self.refused(whole, "transaction 2 backdated as a block")

    def in_tx(self, events, i, tx):
        current = -1
        for j, e in enumerate(events[:i + 1]):
            if e["kind"] == "begin":
                current = e["data"]["tx"]
        return current == tx

    def test_pushing_a_time_forward_is_refused_too(self):
        def trade(events):
            events[self.index(events, 1, "trade")]["time"] = "2030-03-05T12:00:00+05:30"
        self.refused(trade, "a trade line moved later than its own time and the ledger clock")

    def test_backdating_or_pushing_forward_a_LATER_event_inside_a_transaction_is_refused(self):
        """The second event of a transaction: only the per-event clock rule can see it (the markers still agree)."""
        for stamp in ("2030-03-05T10:50:00+05:30", "2030-03-05T11:04:00+05:30", "2030-03-05T13:00:00+05:30"):
            def later(events, stamp=stamp):
                events[self.index(events, 2, "trade")]["time"] = stamp         # markers untouched and still agree
            self.refused(later, "transaction 2's second event stamped %s" % stamp)

    def test_a_begin_marker_with_a_backdated_or_odd_time_is_refused_even_before_its_events_exist(self):
        """A crash can leave a begin marker alone at the end. Even there it must be on the ledger clock."""
        s0, j0, s1, j1, led = self.two_steps()
        view = journal.parse(j0)
        lines = journal.build_transaction(view.head, len(view.committed), 1, "save",
                                          [("rejection", {"rejection": {"time": "None"}})], view.last_time)
        for stamp in ("2030-03-05T09:00:00+05:30", "2030-03-05 11:00:00+05:30", "2030-03-05T11:00:00", "later"):
            begin = copy.deepcopy(lines[0])
            begin["time"] = stamp
            begin.pop("hash")
            begin["hash"] = journal.event_hash(begin)
            data = j0 + journal.canonical(begin) + b"\n"
            with self.assertRaises(JournalCorruptError, msg=stamp):
                journal.parse(data)
        good = journal.parse(j0 + journal.canonical(lines[0]) + b"\n")           # control: the honest begin is a tail
        self.assertEqual(len(good.tail_events), 1)

    def test_reordering_events_inside_a_transaction_is_refused(self):
        def swap(events):
            r, t = self.index(events, 2, "rejection"), self.index(events, 2, "trade")
            events[r], events[t] = events[t], events[r]
        self.refused(swap, "refusal and trade swapped")

    def test_reordering_whole_transactions_is_refused(self):
        def swap(events):
            b1, c1 = self.index(events, 1, "begin"), self.index(events, 1, "commit")
            b2, c2 = self.index(events, 2, "begin"), self.index(events, 2, "commit")
            first, second = events[b1:c1 + 1], events[b2:c2 + 1]
            first[0]["data"]["tx"] = first[-1]["data"]["tx"] = 2
            second[0]["data"]["tx"] = second[-1]["data"]["tx"] = 1
            events[b1:c2 + 1] = second + first
        self.refused(swap, "transactions 1 and 2 exchanged")

    def test_a_genesis_or_migration_line_whose_time_is_not_the_ledgers_start_is_refused(self):
        def genesis(events):
            events[1]["time"] = "2030-03-05T09:30:00+05:30"
        self.refused(genesis, "genesis time edited")

    def test_markers_must_carry_the_time_of_their_first_and_last_event(self):
        def begin(events):
            i = self.index(events, 0, "begin")
            events[i]["time"] = "2030-03-05T09:59:00+05:30"
        self.refused(begin, "begin time differs from the first event")

    def test_only_the_canonical_ist_form_is_accepted_for_a_line_time(self):
        for bad in ("2030-03-05 11:00:00+05:30", "2030-03-05T05:30:00+00:00", "2030-03-05T11:00:00",
                    "2030-03-05T11:00:00Z", "yesterday", "", 20300305, None, True):
            def mutate(events, bad=bad):
                events[self.index(events, 1, "trade")]["time"] = bad
            self.refused(mutate, "time %r" % (bad,))

    def test_an_event_whose_own_time_is_earlier_than_the_trade_before_it_is_refused_when_replayed(self):
        """Journal-level valid (its LINE time stays on the ledger clock), but the TRADE inside claims an earlier
        time than the previous trade: the snapshot rebuild's replay refuses it. No hash or digest is wrong."""
        s0, j0, s1, j1, led = self.two_steps()

        def backdate(events):
            i = self.index(events, 1, "trade")
            events[i]["data"]["trade"]["time"] = "2030-03-05T09:00:00+05:30"
            last = events[self.index(events, 0, "commit")]["time"]          # the LINE times stay on the ledger clock
            for j in range(self.index(events, 1, "begin"), self.index(events, 1, "commit") + 1):
                events[j]["time"] = last
        events = [json.loads(l) for l in j1.split(b"\n")[:-1]]
        backdate(events)
        data = coherent(events)
        self.assertEqual(journal.parse(data).generation, 2)                    # the journal alone cannot tell ...
        self.put(snapshot=s0, journal_bytes=data)
        with self.assertRaises(LedgerError):                                   # ... the ledger replay can
            self.load(read_only=True)
        with self.assertRaises(LedgerError):
            self.load()

    def test_a_refusal_for_an_earlier_time_is_journaled_on_the_ledger_clock_and_loads(self):
        led = self.gated()
        led.clock.set("2030-03-05 11:00")
        led.sell("RELIANCE", 1, "100", led.clock.now())
        led.save()
        led.clock.set("2030-03-05 10:05")
        with self.assertRaises(OrderRejected):
            led.sell("RELIANCE", 1, "100", led.clock.now())                    # earlier than the last trade
        led.save()
        events = [json.loads(l) for l in self.jlines()]
        rej = next(e for e in events if e["kind"] == "rejection")
        self.assertEqual(rej["time"], "2030-03-05T11:00:00+05:30")             # the ledger clock did not go back
        self.assertTrue(rej["data"]["rejection"]["time"].startswith("2030-03-05 10:05"))   # its own time is kept
        stamps = [dt_parse(e["time"]) for e in events]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(len(self.load().rejections()), 1)

    def test_a_later_session_cannot_start_a_transaction_before_the_last_committed_time(self):
        led = self.gated()
        led.clock.set("2030-03-05 11:00")
        led.sell("RELIANCE", 1, "100", led.clock.now())
        led.save()
        again = self.load()
        with self.assertRaises(OrderRejected):
            again.sell("RELIANCE", 1, "100", T("2030-03-05 09:30"))
        again.save()
        stamps = [dt_parse(json.loads(l)["time"]) for l in self.jlines()]
        self.assertEqual(stamps, sorted(stamps))

    def test_building_a_transaction_carries_the_previous_time_forward(self):
        data = {"rejection": {"time": "2030-03-05 09:00:00+05:30"}}
        before = dt_parse("2030-03-05T11:00:00+05:30")
        lines = journal.build_transaction("0" * 64, 0, 1, "save", [("rejection", data)], before)
        self.assertEqual({l["time"] for l in lines}, {"2030-03-05T11:00:00+05:30"})
        with self.assertRaises(ValueError):
            journal.build_transaction("0" * 64, 0, 0, "genesis", [("rejection", {"rejection": {"time": "None"}})],
                                      None)                                       # nothing to anchor to
        self.assertIsNone(journal.own_time("rejection", {"rejection": {"time": "None"}}))


def dt_parse(text):
    import datetime
    return datetime.datetime.fromisoformat(text)


# ---------------------------------------------------------------------------------------------------------------
class PartialTransactions(JBase):
    """A crash can cut the append anywhere. Only a complete, verified commit marker makes a transaction real."""

    def crashed_at(self, cut, snapshot_new=False):
        s0, j0, s1, j1, led = self.two_steps()
        tail = j1[len(j0):]
        self.put(snapshot=s1 if snapshot_new else s0, journal_bytes=j0 + tail[:cut])
        return s0, j0, s1, j1, tail, led

    def test_no_prefix_of_a_transaction_is_ever_replayed(self):
        s0, j0, s1, j1, led = self.two_steps()
        tail = j1[len(j0):]
        self.assertGreater(len(tail), 500)
        committed = self.load(read_only=True).state
        for cut in range(0, len(tail)):
            self.put(snapshot=s0, journal_bytes=j0 + tail[:cut])
            view = journal.read_journal(self.jpath())
            self.assertEqual((view.generation, view.committed_end), (1, len(j0)), "cut %d" % cut)
            ro = self.load(read_only=True) if cut else self.load()
            self.assertEqual(len(ro.trades()), len(led.trades()) - 1, "cut %d" % cut)       # the new trade is NOT there
            if cut:
                self.assertTrue(ro.recovery, cut)
                with self.assertRaises(RecoveryRequiredError, msg="cut %d" % cut):
                    self.load()
                with self.assertRaises(ReadOnlyLedgerError):
                    ro.save()

    def test_the_boundaries_between_lines_are_incomplete_transactions_too(self):
        s0, j0, s1, j1, led = self.two_steps()
        tail = j1[len(j0):]
        ends = [i + 1 for i, b in enumerate(tail) if b == 10]                   # after each newline
        self.assertGreaterEqual(len(ends), 3)
        for k, cut in enumerate(ends[:-1]):                                     # all but the commit's own newline
            self.put(snapshot=s0, journal_bytes=j0 + tail[:cut])
            view = journal.read_journal(self.jpath())
            self.assertEqual(len(view.tail_events), k + 1)
            self.assertEqual(view.fragment, b"")
            self.assertEqual(len(self.load(read_only=True).trades()), len(led.trades()) - 1)
        # the commit line complete but WITHOUT its newline is still not a commit
        self.put(snapshot=s0, journal_bytes=j0 + tail[:-1])
        view = journal.read_journal(self.jpath())
        self.assertEqual((view.generation, len(view.fragment) > 0), (1, True))

    def test_a_complete_committed_transaction_the_snapshot_never_got_is_rolled_forward_only_on_request(self):
        s0, j0, s1, j1, tail, led = self.crashed_at(None)
        ro = self.load(read_only=True)
        self.assertEqual(ro.state["trades"], led.state["trades"])                # a reader sees the committed state
        self.assertIn("behind the journal", ro.recovery["summary"])
        with self.assertRaises(RecoveryRequiredError):
            self.load()
        dry = PaperLedger.recover(self.path, CAL, MASTER, CHARGES)
        self.assertEqual((dry["needed"], dry["applied"]), (True, False))
        self.assertEqual((self.file_bytes(), self.jbytes()), (s0, j1))           # a dry run changed nothing
        done = PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertTrue(done["applied"])
        self.assertIsNone(done["quarantine_file"])
        self.assertEqual(self.jbytes(), j1)                                      # the journal is untouched
        self.assertEqual(self.load().state, led.state)                           # and the snapshot caught up

    def test_recover_quarantines_every_kind_of_incomplete_tail_untouched(self):
        s0, j0, s1, j1, led = self.two_steps()
        tail = j1[len(j0):]
        ends = [i + 1 for i, b in enumerate(tail) if b == 10]
        for cut in sorted(set([1, 17, ends[0], ends[0] + 5, ends[1], ends[-2], len(tail) - 1])):
            self.put(snapshot=s0, journal_bytes=j0 + tail[:cut])
            for name in os.listdir(self.dir):
                if ".quarantine" in name:
                    os.remove(os.path.join(self.dir, name))
            before = self.tree()
            dry = PaperLedger.recover(self.path, CAL, MASTER, CHARGES)
            self.assertEqual((dry["needed"], dry["applied"]), (True, False), cut)
            self.assertEqual((self.tree(), self.jbytes()), (before, j0 + tail[:cut]), cut)   # nothing at all changed
            done = PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
            self.assertEqual(open_bytes(done["quarantine_file"]), tail[:cut], cut)           # the bytes, exactly
            self.assertEqual(self.jbytes(), j0, cut)                                         # back to the last commit
            self.assertEqual(self.file_bytes(), s0, cut)
            self.assertEqual(self.load().state, self.load(read_only=True).state)             # a writer opens it again
            self.assertIsNone(self.load().recovery)

    def test_a_committed_transaction_followed_by_an_incomplete_one_does_both(self):
        led = self.gated()
        s0, j0 = self.file_bytes(), self.jbytes()
        led.clock.set("2030-03-05 11:00")
        led.sell("RELIANCE", 2, "101", led.clock.now())
        led.save()
        j1 = self.jbytes()
        led.sell("RELIANCE", 1, "99", led.clock.now())
        led.save()
        j2 = self.jbytes()
        junk = j2[len(j1):][:-30]                                                # the third transaction, cut
        self.put(snapshot=s0, journal_bytes=j1 + junk)
        rep = PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual(rep["roll_forward_trades"], ["T0004"])
        self.assertEqual(open_bytes(rep["quarantine_file"]), junk)
        self.assertEqual(self.jbytes(), j1)
        self.assertEqual(len(self.load().trades()), 4)

    def test_a_second_recovery_never_overwrites_an_earlier_quarantine(self):
        s0, j0, s1, j1, led = self.two_steps()
        tail = j1[len(j0):]
        seen = []
        for _ in range(3):
            self.put(snapshot=s0, journal_bytes=j0 + tail[:40])
            seen.append(PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)["quarantine_file"])
        self.assertEqual(len(set(seen)), 3)
        for p in seen:
            self.assertEqual(open_bytes(p), tail[:40])

    def test_recovery_refuses_everything_that_is_not_one_of_the_two_documented_cases(self):
        s0, j0, s1, j1, led = self.two_steps()
        tail = j1[len(j0):]
        broken = {
            "a corrupt complete line in the tail": j0 + b'{"not":"a journal line"}\n',
            "a tail whose commit lies about its count": j0 + tail.replace(b'"events":1', b'"events":2'),
            "an edited line inside the committed part": j0.replace(b"RELIANCE", b"RELIANCF", 1) + tail,
            "a corrupt line after good lines": j0 + tail[:tail.index(b"\n") + 1] + b"junk\n",
        }
        for name, data in broken.items():
            self.put(snapshot=s0, journal_bytes=data)
            before = (self.file_bytes(), self.jbytes(), self.tree())
            with self.assertRaises(LedgerError, msg=name):
                PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
            self.assertEqual((self.file_bytes(), self.jbytes(), self.tree()), before, name)
        # snapshot AHEAD of the journal, and a snapshot of a different ledger, are not recoverable either
        self.put(snapshot=s1, journal_bytes=j0)
        with self.assertRaises(LedgerError):
            PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual((self.file_bytes(), self.jbytes()), (s1, j0))

    def test_nothing_to_recover_is_reported_and_changes_nothing(self):
        self.multi()
        before = (self.file_bytes(), self.jbytes(), self.tree())
        rep = PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual((rep["needed"], rep["applied"]), (False, False))
        self.assertEqual((self.file_bytes(), self.jbytes(), self.tree()), before)

    def test_a_tail_that_would_be_valid_if_it_were_committed_is_still_not_replayed(self):
        """Valid-looking, correctly chained trade lines with no commit are exactly what a crash leaves."""
        s0, j0, s1, j1, led = self.two_steps()
        tail = j1[len(j0):]
        no_commit = tail[:tail.rindex(b"\n", 0, len(tail) - 1) + 1]               # begin + events, no commit line
        self.put(snapshot=s0, journal_bytes=j0 + no_commit)
        ro = self.load(read_only=True)
        self.assertEqual(len(ro.trades()), len(led.trades()) - 1)
        self.assertEqual(ro.recovery["uncommitted_lines"], 2)
        self.assertEqual(ro.recovery["ahead"], 0)


# ---------------------------------------------------------------------------------------------------------------
class CrashInjection(JBase):
    """Faults injected into a real save at every step of the commit protocol."""

    def stage(self):
        led = self.gated()
        led.clock.set("2030-03-05 11:00")
        led.sell("RELIANCE", 2, "101", led.clock.now())
        return led, (self.file_bytes(), self.jbytes())

    def test_a_failed_journal_write_rolls_back_and_leaves_both_files_identical(self):
        real_write = os.write
        for torn in (0, 1, 50, 400):
            led, before = self.stage()
            n0 = len(led.trades())

            def half(fd, data, torn=torn):
                if torn:
                    real_write(fd, bytes(data[:torn]))
                raise OSError(28, "No space left on device")
            with mock.patch("india_market.journal.os.write", side_effect=half):
                with self.assertRaises(LedgerCommitError):
                    led.save()
            self.assertEqual((self.file_bytes(), self.jbytes()), before, torn)
            self.assertEqual(len(led.trades()), n0 - 1, torn)                     # memory forgot the unsaved trade
            self.assertEqual(len(self.load().trades()), n0 - 1)
            self.assertEqual([n for n in self.tree() if n.endswith(".tmp")], [])
            self.put(*before)
            led.save()                                                            # and the ledger still works
            self.assertEqual(len(self.load().trades()), n0 - 1)                   # (nothing to save: it was rolled back)

    def test_a_failed_fsync_of_the_journal_rolls_back_too(self):
        led, before = self.stage()
        with mock.patch("india_market.journal.sync", side_effect=[OSError(5, "I/O error"), None, None]):   # fails once
            with self.assertRaises(LedgerCommitError) as ctx:
                led.save()
        self.assertIn("rolled back", str(ctx.exception))
        self.assertEqual((self.file_bytes(), self.jbytes()), before)
        self.assertEqual(len(self.load().trades()), 3)

    def test_an_interrupt_during_the_append_is_rolled_back_and_not_swallowed(self):
        led, before = self.stage()
        with mock.patch("india_market.journal.sync", side_effect=[KeyboardInterrupt(), None, None]):
            with self.assertRaises(KeyboardInterrupt):
                led.save()
        self.assertEqual((self.file_bytes(), self.jbytes()), before)

    def test_if_the_partial_bytes_cannot_be_removed_the_error_says_so_and_the_next_load_fails_closed(self):
        led, before = self.stage()
        real_write = os.write

        def half(fd, data):
            real_write(fd, bytes(data[:60]))
            raise OSError(5, "I/O error")
        with mock.patch("india_market.journal.os.write", side_effect=half), \
                mock.patch("india_market.journal.os.ftruncate", side_effect=OSError(5, "cannot truncate")):
            with self.assertRaises(LedgerCommitError) as ctx:
                led.save()
        self.assertIn("recover", str(ctx.exception))
        self.assertEqual(self.file_bytes(), before[0])
        self.assertEqual(len(self.jbytes()), len(before[1]) + 60)
        with self.assertRaises(RecoveryRequiredError):
            self.load()
        self.assertEqual(len(self.load(read_only=True).trades()), 3)
        rep = PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual(len(open_bytes(rep["quarantine_file"])), 60)
        self.assertEqual((self.file_bytes(), self.jbytes()), before)

    def test_a_failed_snapshot_write_after_the_journal_commit_is_reported_as_committed_and_blocks_new_orders(self):
        led, (s0, j0) = self.stage()
        for target in ("os.replace", "os.fsync", "json.dump"):
            with mock.patch("india_market.ledger." + target, side_effect=OSError(5, "I/O error")):
                with self.assertRaises(LedgerCommitError) as ctx:
                    led.save()
            self.assertIn("COMMITTED" if target == "os.replace" else "", str(ctx.exception))
            self.assertEqual(self.file_bytes(), s0, target)                        # the snapshot is the old one
            self.assertGreater(len(self.jbytes()), len(j0))                        # the journal holds the commit
            self.assertEqual([n for n in self.tree() if n.endswith(".tmp")], [])
            led.clock.set("2030-03-05 11:10")
            with self.assertRaises(LedgerCommitError):                             # no new orders until it is written
                led.sell("RELIANCE", 1, "99", led.clock.now())
        with self.assertRaises(RecoveryRequiredError):
            self.load()
        led.save()                                                                  # a retry writes the snapshot
        self.assertEqual(self.load().state, led.state)
        led.sell("RELIANCE", 1, "99", led.clock.now())                              # orders work again
        led.save()
        self.assertEqual(len(self.load().trades()), 5)

    def test_a_retry_of_the_snapshot_write_refuses_if_the_journal_moved_meanwhile(self):
        led, (s0, j0) = self.stage()
        with mock.patch("india_market.ledger.os.replace", side_effect=OSError(5, "I/O error")):
            with self.assertRaises(LedgerCommitError):
                led.save()
        with open(self.jpath(), "ab") as fh:
            fh.write(b"x")                                                          # something else touched the journal
        with self.assertRaises(LedgerError):
            led.save()
        self.assertEqual(self.file_bytes(), s0)

    def test_a_real_process_killed_in_the_middle_of_the_append_leaves_a_recoverable_state(self):
        for torn in (1, 120, 700):
            led, (s0, j0) = self.stage()
            code = textwrap.dedent("""
                import os, sys
                sys.path.insert(0, %r); sys.path.insert(0, %r)
                import india_support
                from india_market.ledger import PaperLedger
                from india_market.clock import parse_ist
                import india_market.journal as j
                real = os.write
                def die(fd, data):
                    real(fd, bytes(data[:%d]))
                    os._exit(9)
                j.os.write = die
                led = PaperLedger.load(%r, india_support.test_calendar(), india_support.test_master(),
                                       india_support.test_charges(), max_price_age_seconds=10**9)
                led.sell("RELIANCE", 2, "101", parse_ist("2030-03-05 11:00"))
                led.save()
            """) % (ROOT, os.path.join(ROOT, "tests"), torn, self.path)
            self.put(*(s0, j0))
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
            self.assertEqual(r.returncode, 9, r.stderr)
            self.assertGreaterEqual(len(self.jbytes()), len(j0) + 1)
            self.assertEqual(self.file_bytes(), s0)
            with self.assertRaises(RecoveryRequiredError):
                self.load()
            rep = PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
            self.assertEqual(self.jbytes(), j0)
            self.assertEqual(len(self.load().trades()), 3)
            self.assertTrue(os.path.exists(rep["quarantine_file"]))
            for name in os.listdir(self.dir):
                if ".quarantine" in name:
                    os.remove(os.path.join(self.dir, name))

    def test_a_real_process_killed_after_the_journal_commit_leaves_a_snapshot_to_roll_forward(self):
        led, (s0, j0) = self.stage()
        code = textwrap.dedent("""
            import os, sys
            sys.path.insert(0, %r); sys.path.insert(0, %r)
            import india_support
            from india_market.ledger import PaperLedger
            from india_market.clock import parse_ist
            def die(*a, **k):
                os._exit(9)
            PaperLedger._write_snapshot = die
            led = PaperLedger.load(%r, india_support.test_calendar(), india_support.test_master(),
                                   india_support.test_charges(), max_price_age_seconds=10**9)
            led.sell("RELIANCE", 2, "101", parse_ist("2030-03-05 11:00"))
            led.save()
        """) % (ROOT, os.path.join(ROOT, "tests"), self.path)
        self.put(s0, j0)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(r.returncode, 9, r.stderr)
        self.assertEqual(self.file_bytes(), s0)
        self.assertGreater(len(self.jbytes()), len(j0))
        with self.assertRaises(RecoveryRequiredError):
            self.load()
        rep = PaperLedger.recover(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual(rep["roll_forward_trades"], ["T0004"])
        self.assertEqual(len(self.load().trades()), 4)

    def test_an_interrupted_snapshot_temp_file_does_not_affect_loading(self):
        self.multi()
        with open(os.path.join(self.dir, ".ledger-abc.tmp"), "w") as fh:
            fh.write("{partial")
        self.assertTrue(self.load().verify())
        rep = PaperLedger.inspect(self.path, CAL, MASTER, CHARGES)
        self.assertEqual(rep["stray_temp_files"], [".ledger-abc.tmp"])            # reported, not deleted
        self.assertTrue(os.path.exists(os.path.join(self.dir, ".ledger-abc.tmp")))


# ---------------------------------------------------------------------------------------------------------------
class LegacyAndPhaseAFiles(JBase):
    def phase_a(self, build=None):
        """A file as Phase A wrote it: integrity block, no journal block, no journal file."""
        (build or self.gated)()
        self.edit(lambda r: r.pop("journal"))
        os.remove(self.jpath())
        os.remove(self.lpath())
        shutil.rmtree(self.lpath() + ".queue")                       # no writer queue before Phase B

    def v1(self, build=None):
        (build or self.bare)()
        self.edit(lambda r: (r.pop("journal"), r.pop("integrity")))
        os.remove(self.jpath())
        os.remove(self.lpath())
        shutil.rmtree(self.lpath() + ".queue")                       # no writer queue before Phase B

    def test_a_phase_a_file_reads_but_never_writes_until_migrated(self):
        self.phase_a()
        led = self.load()
        self.assertEqual(len(led.trades()), 3)
        before = (self.file_bytes(), self.tree())
        for fn in (lambda: led.buy("TCS", 1, "100", TUE_10), lambda: led.sell("TCS", 1, "100", TUE_10),
                   lambda: led.squareoff_intraday({}, TUE_10), led.save):
            with self.assertRaises(ChainlessLedgerError):
                fn()
        self.assertIsInstance(ChainlessLedgerError("x"), LegacyLedgerError)
        self.assertEqual((self.file_bytes(), self.tree()), before)

    def test_migrating_a_gated_phase_a_file_keeps_its_history_and_provenance(self):
        self.phase_a()
        original = self.file_bytes()
        dry = PaperLedger.migrate(self.path, CAL, MASTER, CHARGES)
        self.assertFalse(dry["applied"])
        self.assertEqual((self.file_bytes(), self.tree()), (original, ["config.json", "ledger.json"]))
        rep = PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertTrue(rep["applied"])
        self.assertEqual(open_bytes(self.path + ".pre-migration"), original)       # the original is kept, untouched
        led = self.load()
        self.assertEqual((led.generation, len(led.trades()), led.ungated_trades()), (1, 3, []))
        first = json.loads(self.jlines()[1])
        self.assertEqual(first["kind"], "migration")
        self.assertEqual(first["data"]["source_sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(first["data"]["source_trades"], 3)
        writable = self.load()                                                      # and it is writable now
        writable.sell("RELIANCE", 1, "99", T("2030-03-05 11:00"))
        writable.save()
        self.assertEqual(len(self.load().trades()), 4)
        with self.assertRaises(LedgerError):                                         # nothing left to migrate
            PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)

    def test_a_migrated_ungated_history_is_still_refused_by_the_sanctioned_loader(self):
        from india_market.errors import UngatedHistoryError
        self.phase_a(self.bare)
        PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual(len(self.load().ungated_trades()), 3)
        with self.assertRaises(UngatedHistoryError):
            self.env(now="2030-03-05 10:00").open_ledger()

    def test_a_legacy_v1_file_with_history_cannot_be_migrated(self):
        self.v1()
        before = (self.file_bytes(), self.tree())
        with self.assertRaises(LedgerError):
            PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        # (a refused --apply may leave the coordination files ledger.lock[.queue]; no ledger data is touched)
        self.assertEqual((self.file_bytes(), [n for n in self.tree() if not n.endswith((".lock", ".lock.queue"))]),
                         (before[0], before[1]))
        self.assertEqual(os.listdir(self.lpath() + ".queue"), ["mutex"])
        led = self.load()                                                           # it still reads
        self.assertTrue(led.legacy)
        with self.assertRaises(LegacyLedgerError):
            led.save()

    def test_an_empty_legacy_file_can_be_migrated(self):
        PaperLedger.create("1000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path).save()
        self.edit(lambda r: (r.pop("journal"), r.pop("integrity")))
        os.remove(self.jpath())
        os.remove(self.lpath())
        PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual(self.load().generation, 1)

    def test_an_interrupted_migration_can_be_resumed_but_a_foreign_journal_cannot(self):
        self.phase_a()
        original = self.file_bytes()
        PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        journal_bytes = self.jbytes()
        self.put(snapshot=original)                                                 # crash: journal written, snapshot not
        with self.assertRaises(LedgerError):
            self.load()
        rep = PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertTrue(rep["resume"])
        self.assertEqual(self.jbytes(), journal_bytes)
        self.assertEqual(len(self.load().trades()), 3)
        self.put(snapshot=original, journal_bytes=journal_bytes.replace(b"RELIANCE", b"RELIANCF", 1))
        before = (self.file_bytes(), self.jbytes())
        with self.assertRaises(LedgerError):
            PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual((self.file_bytes(), self.jbytes()), before)

    def test_a_failed_migration_changes_nothing_but_the_backup_name(self):
        self.phase_a()
        original = self.file_bytes()
        real_link = os.link

        def no_journal_link(src, dst):
            if dst == self.jpath():
                raise OSError(1, "no")
            return real_link(src, dst)
        with mock.patch("india_market.ledger.os.link", side_effect=no_journal_link):
            with self.assertRaises(OSError):
                PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)
        self.assertEqual(open_bytes(self.path + ".pre-migration"), original)
        self.assertEqual(self.file_bytes(), original)
        self.assertFalse(os.path.exists(self.jpath()))
        self.assertEqual([n for n in self.tree() if n.endswith(".tmp")], [])
        PaperLedger.migrate(self.path, CAL, MASTER, CHARGES, apply=True)            # and it can simply be run again
        self.assertEqual(self.load().generation, 1)


# ---------------------------------------------------------------------------------------------------------------
class ReadOnlySessionsTouchNothing(JBase):
    """--now sessions and the recovery commands: no journal, no lock file, no temp file, no quarantine."""

    def flags(self, now=None):
        out = ["--ledger", self.path, "--calendar", fixture("calendar-test.json"),
               "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]
        return out + (["--now", now] if now else [])

    def snapshot_of_folder(self):
        return dict((n, open_bytes(os.path.join(self.dir, n))) for n in sorted(os.listdir(self.dir))
                    if os.path.isfile(os.path.join(self.dir, n)))

    def run_cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(list(argv), out=buf)
        return code, buf.getvalue()

    def test_reading_never_creates_a_lock_file_or_anything_else(self):
        self.multi()
        os.remove(self.lpath())                                                     # as if no writer ever committed
        before = self.snapshot_of_folder()
        self.load(read_only=True)
        self.load()
        self.env(now="2030-03-05 10:00").open_ledger()
        self.assertEqual(self.snapshot_of_folder(), before)
        self.assertFalse(os.path.exists(self.lpath()))

    def test_every_command_under_now_leaves_the_folder_byte_identical(self):
        self.multi()
        before = self.snapshot_of_folder()
        for cmd in (["portfolio", "--price", "RELIANCE=100"], ["history"], ["verify"], ["recover"], ["migrate"]):
            code, text = self.run_cli(*(cmd + self.flags("2030-03-05 10:00")))
            self.assertIn(code, (0, 1), (cmd, text))
            self.assertEqual(self.snapshot_of_folder(), before, cmd)

    def test_the_two_writing_maintenance_commands_are_refused_under_now_before_anything_happens(self):
        s0, j0, s1, j1, led = self.two_steps()
        self.put(snapshot=s0)                                                       # a state recover could fix
        before = self.snapshot_of_folder()
        for cmd in ("recover", "migrate"):
            code, text = self.run_cli(cmd, "--apply", *self.flags("2030-03-05 10:00"))
            self.assertEqual(code, 1, cmd)
            self.assertIn("not allowed with --now", text)
            self.assertEqual(self.snapshot_of_folder(), before, cmd)
        # and without --now the same recover works
        code, text = self.run_cli("recover", "--apply", *self.flags())
        self.assertEqual(code, 0, text)
        self.assertEqual(self.load().state, led.state)

    def test_init_under_now_still_creates_nothing(self):
        code, text = self.run_cli("init", "--cash", "1000", *self.flags("2030-03-05 10:00"))
        self.assertEqual(code, 1)
        self.assertEqual(self.tree(), ["config.json"])

    def test_a_read_only_ledger_refuses_every_write_including_save_with_nothing_changed(self):
        self.multi()
        led = self.load(read_only=True)
        before = self.snapshot_of_folder()
        for fn in (lambda: led.buy("TCS", 1, "100", TUE_10), lambda: led.sell("TCS", 1, "100", TUE_10),
                   lambda: led.squareoff_intraday({}, TUE_10), led.save):
            with self.assertRaises(ReadOnlyLedgerError):
                fn()
        self.assertEqual(self.snapshot_of_folder(), before)

    def test_verify_reports_the_files_in_a_crash_state_without_touching_them(self):
        s0, j0, s1, j1, led = self.two_steps()
        self.put(snapshot=s0)
        before = self.snapshot_of_folder()
        code, text = self.run_cli("verify", *self.flags())
        self.assertEqual(code, 0)
        self.assertIn("WARNING", text)
        self.assertIn("behind the journal", text)
        code, text = self.run_cli("portfolio", "--price", "RELIANCE=100", "--price", "TCS=100", *self.flags())
        self.assertIn("WARNING", text)
        self.assertEqual(self.snapshot_of_folder(), before)


class TheSanctionedLoaderStillEnforces(JBase):
    """Env.open_ledger() is where the gate is enforced by structure: Phase B must not loosen it."""

    def test_open_ledger_refuses_ungated_history_even_in_a_chained_ledger(self):
        from india_market.errors import UngatedHistoryError
        self.bare()
        for now in (None, "2030-03-05 10:00"):
            with self.assertRaises(UngatedHistoryError, msg=str(now)):
                self.env(now=now, clock=None if now else india_support_clock()).open_ledger()

    def test_open_ledger_opens_a_clean_gated_ledger_and_refuses_a_crash_state_for_writing_only(self):
        s0, j0, s1, j1, led = self.two_steps()
        self.put(snapshot=s0)
        with self.assertRaises(RecoveryRequiredError):
            self.env(clock=india_support_clock()).open_ledger()
        ro = self.env(now="2030-03-05 10:00").open_ledger()                          # a reader still sees it
        self.assertTrue(ro.recovery)
        self.put(snapshot=s1)
        ok = self.env(clock=india_support_clock()).open_ledger()
        self.assertEqual(ok.ungated_trades(), [])
        self.assertIsNone(ok.recovery)

    def test_a_phase_a_file_opens_through_env_but_stays_unwritable(self):
        self.gated()
        self.edit(lambda r: r.pop("journal"))
        os.remove(self.jpath())
        os.remove(self.lpath())
        led = self.env(clock=india_support_clock()).open_ledger()
        with self.assertRaises(ChainlessLedgerError):
            led.save()
        with self.assertRaises(ChainlessLedgerError):
            led.buy("TCS", 1, "100", TUE_10)


def india_support_clock():
    from india_market.clock import FixedClock
    return FixedClock(TUE_10)


class SourceGuards(unittest.TestCase):
    def sources(self):
        for name in ("ledger.py", "journal.py", "filelock.py", "cli.py", "runtime.py", "integrity.py"):
            with open(os.path.join(ROOT, "india_market", name), encoding="utf-8") as fh:
                yield name, fh.read()

    def test_the_journal_and_the_lock_are_only_written_by_the_ledger_module(self):
        import ast
        callers = {"journal_append", "build_transaction", "FileLock"}
        for name, src in self.sources():
            if name in ("ledger.py", "journal.py", "filelock.py"):
                continue
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    f = node.func
                    called = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                    self.assertNotIn(called, callers, name)

    def test_the_writing_maintenance_methods_are_reached_only_from_the_cli_and_only_behind_the_now_check(self):
        import ast
        for name, src in self.sources():
            if name in ("ledger.py", "cli.py"):
                continue
            for needle in (".recover(", ".migrate("):
                self.assertNotIn(needle, src, name)
        cli_src = dict(self.sources())["cli.py"]
        self.assertLess(cli_src.index("is not allowed with --now"), cli_src.index("PaperLedger.recover("))
        self.assertLess(cli_src.index("is not allowed with --now"), cli_src.index("PaperLedger.migrate("))

    def test_the_hash_is_sha256_and_there_is_no_secret_key_anywhere(self):
        for name, src in self.sources():
            self.assertNotIn("import hmac", src.lower(), name)
            self.assertNotIn("hmac.", src.lower().replace("no hmac", ""), name)
        with open(os.path.join(ROOT, "india_market", "journal.py"), encoding="utf-8") as fh:
            self.assertIn("hashlib.sha256", fh.read())

    def test_open_ledger_still_refuses_ungated_history_and_save_still_verifies_first(self):
        runtime = dict(self.sources())["runtime.py"]
        self.assertIn("UngatedHistoryError", runtime)
        self.assertIn("ungated_trades()", runtime)


if __name__ == "__main__":
    unittest.main()
