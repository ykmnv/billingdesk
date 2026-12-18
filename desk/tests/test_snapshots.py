"""Snapshot commits, month rollover, corrections, history and concurrency."""
import threading
from decimal import Decimal

from django.db import connection
from django.test import TestCase, TransactionTestCase

from desk.models import Finding, ReviewActivity, ReviewThread, Snapshot
from desk.services import ImportBlocked, commit_snapshot, record_action
from recon import review
from recon.pipeline import parse_bytes

from .helpers import NOV, OCT, TODAY, fixture, import_fixture, make_world

D = Decimal


def parse(changes: str, billing: str, cutoff, contract="E-17"):
    p = parse_bytes(changes.encode(), billing.encode(), contract_id=contract, cutoff=cutoff, today=TODAY)
    assert p.ok, p.errors
    return p


class MonthRolloverTests(TestCase):
    def setUp(self):
        self.w = make_world()
        self.oct = import_fixture(self.w.e17, "linden-e17", OCT, self.w.reviewer.user).snapshot

    def test_october_totals_stored_separately(self):
        s = self.oct
        self.assertEqual((s.positive_balance, s.above_approval, s.unmatched_billing), (D("7300"), D("200"), D("650")))
        f007 = s.findings.get(reference="007")
        self.assertEqual(f007.question, "Is the remaining $4,500 scheduled for a later application?")
        self.assertEqual([e["row"] for e in f007.evidence if e["file_type"] == "billing"], [2, 5])

    def test_november_rollover_preserves_note_and_resolves_008(self):
        f007_oct = self.oct.findings.get(reference="007")
        record_action(finding=f007_oct, member=self.w.reviewer, action="comment",
                      data={"text": "Dana: remaining 007 is scheduled for a later application."})
        record_action(finding=f007_oct, member=self.w.reviewer, action="assign", data={"assignee": self.w.reviewer})
        nov = import_fixture(self.w.e17, "linden-e17", NOV, self.w.reviewer.user).snapshot
        self.assertEqual(nov.positive_balance, D("4500.00"))
        self.assertEqual(nov.compared_to, self.oct)
        f007 = nov.findings.get(reference="007")
        self.assertEqual(f007.comparison, "carried")
        self.assertEqual(f007.thread, f007_oct.thread)  # same thread → history and assignment preserved
        self.assertEqual(f007.thread.assignee, self.w.reviewer)
        self.assertTrue(f007.thread.activity.filter(kind="comment", cutoff=OCT).exists())
        f008 = nov.findings.get(reference="008")
        self.assertEqual((f008.kind, f008.comparison), ("balanced", "resolved"))
        self.assertIn("new issued billing", f008.change_summary)
        self.assertTrue(f008.thread.activity.filter(kind="system", text__contains="Resolved by new issued billing").exists())
        # October is untouched
        self.oct.refresh_from_db()
        self.assertEqual(self.oct.positive_balance, D("7300.00"))
        self.assertEqual(self.oct.status, Snapshot.CONFIRMED)

    def test_reviewed_item_stays_reviewed_if_unchanged_and_reopens_if_changed(self):
        f007 = self.oct.findings.get(reference="007")
        f009 = self.oct.findings.get(reference="009")
        for f in (f007, f009):
            record_action(finding=f, member=self.w.reviewer, action="review", data={"reason": "explained", "text": ""})
        changes = fixture("linden-e17-changes-2026-11-30.csv").decode()
        billing = fixture("linden-e17-billing-2026-11-30.csv").decode() + "E-17,APP-09,L2,009,2026-11-30,issued,100.00\n"
        p = parse(changes, billing, NOV)
        nov = commit_snapshot(contract=self.w.e17, cutoff=NOV, changes=p.changes, lines=p.lines, changes_label="c",
                              billing_label="b", user=self.w.reviewer.user).snapshot
        t007 = nov.findings.get(reference="007").thread
        t009 = nov.findings.get(reference="009").thread
        self.assertEqual(t007.state, review.REVIEWED)
        self.assertEqual(t009.state, review.OPEN)
        self.assertTrue(t009.reopened)
        self.assertEqual(nov.findings.get(reference="009").amount_under_review, D("300.00"))
        self.assertTrue(t009.activity.filter(kind="system", text__startswith="Reopened automatically").exists())

    def test_deferral_never_removes_dollars(self):
        f = self.oct.findings.get(reference="008")
        import datetime as dt
        record_action(finding=f, member=self.w.reviewer, action="defer", data={"until": dt.date(2027, 1, 15), "text": ""})
        nov = import_fixture(self.w.e17, "linden-e17", NOV, self.w.reviewer.user).snapshot
        self.assertEqual(nov.positive_balance, D("4500.00"))  # 008 balanced by billing, not by deferral
        self.oct.refresh_from_db()
        self.assertEqual(self.oct.positive_balance, D("7300.00"))

    def test_identical_replay_is_idempotent(self):
        again = import_fixture(self.w.e17, "linden-e17", OCT, self.w.reviewer.user)
        self.assertTrue(again.replay)
        self.assertEqual(again.snapshot, self.oct)
        self.assertEqual(Snapshot.objects.filter(contract=self.w.e17).count(), 1)
        self.assertEqual(Finding.objects.filter(snapshot__contract=self.w.e17).count(), self.oct.findings.count())

    def test_correction_requires_reason_and_keeps_prior_version(self):
        changes = fixture("linden-e17-changes-2026-10-31.csv").decode().replace("12000.00", "12500.00")
        p = parse(changes, fixture("linden-e17-billing-2026-10-31.csv").decode(), OCT)
        with self.assertRaises(ImportBlocked):
            commit_snapshot(contract=self.w.e17, cutoff=OCT, changes=p.changes, lines=p.lines, changes_label="c",
                            billing_label="b", user=self.w.reviewer.user)
        out = commit_snapshot(contract=self.w.e17, cutoff=OCT, changes=p.changes, lines=p.lines, changes_label="c",
                              billing_label="b", user=self.w.reviewer.user, supersede_reason="CO 007 revised by GC")
        self.assertEqual(out.snapshot.version, 2)
        self.assertEqual(out.superseded, self.oct)
        self.oct.refresh_from_db()
        self.assertEqual(self.oct.status, Snapshot.SUPERSEDED)
        self.assertEqual(self.oct.positive_balance, D("7300.00"))  # immutable
        self.assertEqual(self.oct.changes.get(change_id="007").amount, D("12000.00"))
        self.assertEqual(out.snapshot.positive_balance, D("7800.00"))
        self.assertTrue(ReviewActivity.objects.filter(text__contains="CO 007 revised by GC").exists())

    def test_earlier_cutoff_locked_after_later_confirmed(self):
        import_fixture(self.w.e17, "linden-e17", NOV, self.w.reviewer.user)
        changes = fixture("linden-e17-changes-2026-10-31.csv").decode().replace("2800.00", "2900.00")
        p = parse(changes, fixture("linden-e17-billing-2026-10-31.csv").decode(), OCT)
        with self.assertRaisesRegex(ImportBlocked, "later cutoff"):
            commit_snapshot(contract=self.w.e17, cutoff=OCT, changes=p.changes, lines=p.lines, changes_label="c",
                            billing_label="b", user=self.w.reviewer.user, supersede_reason="x")

    def test_header_only_billing_requires_confirmation(self):
        p = parse("contract_id,change_id,status,amount,approved_on,description\nE-17,1,approved,10,2026-01-01,x\n",
                  "contract_id,application_id,line_id,change_id,period_end,status,period_gross\n", NOV)
        with self.assertRaises(ImportBlocked):
            commit_snapshot(contract=self.w.e17, cutoff=NOV, changes=p.changes, lines=[], changes_label="c",
                            billing_label="b", user=self.w.owner.user)
        snap = commit_snapshot(contract=self.w.e17, cutoff=NOV, changes=p.changes, lines=[], changes_label="c",
                               billing_label="b", user=self.w.owner.user, zero_billing_confirmed=True).snapshot
        self.assertTrue(snap.zero_billing_confirmed)


class HistoryDiscrepancyTests(TestCase):
    def setUp(self):
        self.w = make_world()
        import_fixture(self.w.e17, "linden-e17", OCT, self.w.reviewer.user)

    def test_missing_prior_line_and_change_flagged_not_silently_resolved(self):
        changes = "\n".join(l for l in fixture("linden-e17-changes-2026-11-30.csv").decode().splitlines()
                            if not l.startswith("E-17,010,")) + "\n"
        billing = "\n".join(l for l in fixture("linden-e17-billing-2026-11-30.csv").decode().splitlines()
                            if "APP-06,L3" not in l) + "\n"
        p = parse(changes, billing, NOV)
        nov = commit_snapshot(contract=self.w.e17, cutoff=NOV, changes=p.changes, lines=p.lines, changes_label="c",
                              billing_label="b", user=self.w.reviewer.user).snapshot
        keys = set(nov.findings.filter(kind="history").values_list("key", flat=True))
        self.assertEqual(keys, {"history:change:010", "history:line:APP-06/L3"})
        self.assertEqual(nov.history_count, 2)
        # 010 billing now unmatched (its change disappeared); flagged separately, not merged
        self.assertEqual(nov.findings.get(key="ref:010").kind, "unmatched")
        # Next month: the history item is carried forward until a person reviews it
        dec = __import__("datetime").date(2026, 12, 15)
        p2 = parse(changes, billing, dec)
        decs = commit_snapshot(contract=self.w.e17, cutoff=dec, changes=p2.changes, lines=p2.lines, changes_label="c",
                               billing_label="b", user=self.w.reviewer.user).snapshot
        self.assertTrue(decs.findings.filter(key="history:change:010").exists())


class IsolationTests(TestCase):
    def test_same_change_id_on_another_client_is_isolated(self):
        w = make_world()
        linden = import_fixture(w.e17, "linden-e17", OCT, w.reviewer.user).snapshot
        cedar = import_fixture(w.rc2, "cedar-rc2", OCT, w.owner.user).snapshot
        self.assertEqual(linden.positive_balance, D("7300.00"))
        self.assertEqual(cedar.positive_balance, D("3750.00"))
        self.assertNotEqual(linden.findings.get(reference="007").thread, cedar.findings.get(reference="007").thread)
        self.assertEqual(ReviewThread.objects.filter(key="ref:007").count(), 2)


class ConcurrentReplayTests(TransactionTestCase):
    def test_concurrent_identical_submissions_create_one_snapshot(self):
        w = make_world()
        p = parse(fixture("linden-e17-changes-2026-10-31.csv").decode(),
                  fixture("linden-e17-billing-2026-10-31.csv").decode(), OCT)
        results, errors = [], []

        def submit():
            try:
                results.append(commit_snapshot(contract=w.e17, cutoff=OCT, changes=p.changes, lines=p.lines,
                                               changes_label="c", billing_label="b", user=w.reviewer.user))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=submit) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(Snapshot.objects.filter(contract=w.e17).count(), 1)
        self.assertEqual(sum(1 for r in results if not r.replay), 1)
        self.assertEqual(len({r.snapshot.pk for r in results}), 1)
