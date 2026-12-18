"""Arithmetic and parsing tests for the pure reconciliation core."""
import datetime as dt
import unittest
from decimal import Decimal
from pathlib import Path

from recon import engine
from recon.engine import ABOVE, BALANCED, MANUAL, NO_BILLING, PARTIAL, UNMATCHED
from recon.history import CARRIED, CHANGED, NEW, RESOLVED, PriorFinding, full_run
from recon.pipeline import content_hash, parse_bytes
from recon.records import BillingRecord, ChangeRecord
from recon.review import OPEN, REVIEWED, ThreadState, resurface
from recon.tables import BILLING, TableError, mapping_problems, read_table
from recon.values import near_key, parse_amount, parse_iso_date

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "demo"
TODAY = dt.date(2026, 12, 19)
OCT = dt.date(2026, 10, 31)
NOV = dt.date(2026, 11, 30)
D = Decimal


def load(name):
    return (FIX / name).read_bytes()


def run_month(cutoff, prior=None):
    tag = cutoff.isoformat()
    parsed = parse_bytes(load(f"linden-e17-changes-{tag}.csv"), load(f"linden-e17-billing-{tag}.csv"),
                         contract_id="E-17", cutoff=cutoff, today=TODAY)
    assert parsed.ok, parsed.errors
    kwargs = {}
    if prior:
        p_parsed, p_result, p_cutoff = prior
        kwargs = dict(prior_changes=p_parsed.changes, prior_lines=p_parsed.lines, prior_cutoff=p_cutoff,
                      prior_findings={f.key: PriorFinding.from_finding(f) for f in p_result.findings})
    return parsed, full_run(parsed.changes, parsed.lines, cutoff, **kwargs)


class ValueParsingTests(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(parse_amount("4500"), D("4500.00"))
        self.assertEqual(parse_amount(" $12,000.50 "), D("12000.50"))
        self.assertEqual(parse_amount("(200.00)"), D("-200.00"))
        self.assertEqual(parse_amount("-$200"), D("-200.00"))
        self.assertEqual(parse_amount("USD 10.10"), D("10.10"))

    def test_rejects_bad_amounts(self):
        for bad in ["1.005", "NaN", "inf", "-Infinity", "1e3", "€300", "300 EUR", "£5", "1,2.34", "12,00", "", "abc", "--5"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_amount(bad)

    def test_currency_message(self):
        with self.assertRaisesRegex(ValueError, "USD"):
            parse_amount("€300")

    def test_dates(self):
        self.assertEqual(parse_iso_date("2026-10-31"), OCT)
        for bad in ["10/31/2026", "31/10/2026", "2026-02-30", "2026-1-5", "Oct 31 2026"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_iso_date(bad)

    def test_near_key_flags_but_identifiers_preserved(self):
        self.assertEqual(near_key("CO-008"), near_key("008"))
        self.assertEqual(near_key("08"), near_key("008"))
        self.assertNotEqual(near_key("099"), near_key("009"))
        self.assertNotEqual(near_key("100"), near_key("10"))


class TableTests(unittest.TestCase):
    def test_bom_and_quoted_commas(self):
        data = "﻿contract_id,change_id,status,amount,approved_on,description\r\nE-17, 007 ,approved,\"1,000.00\",2026-01-01,\"a, b\"\r\n".encode()
        t = read_table(data)
        self.assertEqual(t.headers[0], "contract_id")
        self.assertEqual(t.rows[0], (2, ["E-17", " 007 ", "approved", "1,000.00", "2026-01-01", "a, b"]))

    def test_limits(self):
        with self.assertRaises(TableError):
            read_table(b"a,b\n" + b"1,2\n" * 10, max_rows=5)
        with self.assertRaises(TableError):
            read_table(b"a,b\n" + b"x" * 600 + b",1\n")
        with self.assertRaises(TableError):
            read_table(b"x" * 100, max_bytes=10)
        with self.assertRaises(TableError):
            read_table("a,b\n\xff\xfe".encode("latin-1"))
        with self.assertRaises(TableError):
            read_table(b"a,a\n1,2\n")

    def test_cumulative_and_net_columns_rejected(self):
        headers = ["contract_id", "application_id", "line_id", "change_id", "period_end", "status", "Total Completed To Date"]
        mapping = {f: f for f in headers[:6]} | {"period_gross": "Total Completed To Date"}
        problems = mapping_problems(BILLING, headers, mapping)
        self.assertTrue(any("cumulative" in p for p in problems))
        mapping["period_gross"] = "Net Amount Due"
        problems = mapping_problems(BILLING, headers + ["Net Amount Due"], mapping)
        self.assertTrue(any("net" in p for p in problems))


class OctoberDemoTests(unittest.TestCase):
    def setUp(self):
        self.parsed, self.result = run_month(OCT)
        self.by_ref = {f.reference: f for f in self.result.findings}

    def test_expected_totals_are_separate(self):
        t = self.result.totals
        self.assertEqual(t.positive_balance, D("7300.00"))
        self.assertEqual(t.above_approval, D("200.00"))
        self.assertEqual(t.unmatched_billing, D("650.00"))

    def test_each_change(self):
        self.assertEqual((self.by_ref["007"].kind, self.by_ref["007"].amount_under_review), (PARTIAL, D("4500.00")))
        self.assertEqual((self.by_ref["008"].kind, self.by_ref["008"].amount_under_review), (NO_BILLING, D("2800.00")))
        self.assertEqual((self.by_ref["009"].kind, self.by_ref["009"].amount_under_review), (ABOVE, D("200.00")))
        self.assertEqual(self.by_ref["010"].kind, BALANCED)
        self.assertEqual((self.by_ref["099"].kind, self.by_ref["099"].amount_under_review), (UNMATCHED, D("650.00")))

    def test_pending_change_never_treated_as_approved(self):
        self.assertNotIn("011", self.by_ref)
        self.assertTrue(any("011" in n and "pending" in n for n in self.result.not_evaluated))

    def test_draft_not_counted_but_shown(self):
        f = self.by_ref["008"]
        self.assertEqual(f.issued_total, D("0.00"))
        self.assertEqual(f.draft_total, D("900.00"))
        self.assertTrue(any(e.status == "draft" and not e.counted for e in f.evidence))

    def test_007_evidence_and_question(self):
        f = self.by_ref["007"]
        lines = [e for e in f.evidence if e.file_type == "billing"]
        self.assertEqual([(e.row, e.amount) for e in lines], [(2, D("3000.00")), (5, D("4500.00"))])
        self.assertEqual(f.question, "Is the remaining $4,500 scheduled for a later application?")
        self.assertIn("$12,000.00 − $7,500.00 = $4,500.00", " ".join(f.arithmetic))

    def test_everything_new_without_prior(self):
        self.assertEqual({f.comparison for f in self.result.findings if f.kind != BALANCED}, {NEW})


class NovemberDemoTests(unittest.TestCase):
    def setUp(self):
        oct_parsed, oct_result = run_month(OCT)
        self.parsed, self.result = run_month(NOV, prior=(oct_parsed, oct_result, OCT))
        self.by_ref = {f.reference: f for f in self.result.findings}

    def test_snapshot_totals_not_cumulative(self):
        t = self.result.totals
        self.assertEqual(t.positive_balance, D("4500.00"))
        self.assertEqual(t.above_approval, D("200.00"))
        self.assertEqual(t.unmatched_billing, D("650.00"))
        self.assertEqual(t.history_count, 0)

    def test_008_resolved_by_billing_line(self):
        f = self.by_ref["008"]
        self.assertEqual(f.kind, BALANCED)
        self.assertEqual(f.comparison, RESOLVED)
        self.assertIn("new issued billing", f.change_summary)
        self.assertIn("APP-09 / L1", f.change_summary)

    def test_007_carried(self):
        self.assertEqual(self.by_ref["007"].comparison, CARRIED)


class RuleTests(unittest.TestCase):
    def c(self, cid, amount, status="approved", approved=dt.date(2026, 1, 1), row=2):
        return ChangeRecord(cid, status, D(amount), approved if status == "approved" else None, "", row)

    def l(self, cid, amount, app="A1", line="1", status="issued", end=dt.date(2026, 2, 1), row=2):
        return BillingRecord(app, line, cid, end, status, D(amount), row)

    def test_credit_and_zero_changes_go_to_manual_and_are_excluded(self):
        r = engine.reconcile([self.c("1", "-500"), self.c("2", "0"), self.c("3", "100")], [], OCT)
        kinds = {f.reference: f.kind for f in r.findings}
        self.assertEqual(kinds, {"1": MANUAL, "2": MANUAL, "3": NO_BILLING})
        self.assertEqual(r.totals.positive_balance, D("100.00"))
        self.assertEqual(r.totals.manual_count, 2)

    def test_negative_billing_adjustment_manual(self):
        r = engine.reconcile([self.c("1", "500")], [self.l("1", "600"), self.l("1", "-100", line="2")], OCT)
        self.assertEqual(r.findings[0].kind, MANUAL)
        self.assertEqual(r.totals.positive_balance, D("0"))

    def test_near_match_routed_to_manual_and_excluded(self):
        r = engine.reconcile([self.c("008", "2800")], [self.l("CO-008", "2800")], OCT)
        self.assertEqual({f.kind for f in r.findings}, {MANUAL})
        self.assertEqual(len(r.findings), 2)
        self.assertEqual(r.totals.positive_balance + r.totals.unmatched_billing, D("0"))

    def test_identifiers_are_text(self):
        r = engine.reconcile([self.c("007", "100"), self.c("7A", "100")], [self.l("007", "100")], OCT)
        by = {f.reference: f.kind for f in r.findings}
        self.assertEqual(by["007"], BALANCED)

    def test_billing_against_pending_is_unmatched(self):
        r = engine.reconcile([self.c("5", "100", status="pending")], [self.l("5", "40")], OCT)
        self.assertEqual(r.findings[0].kind, UNMATCHED)
        self.assertIn("pending", r.findings[0].reason_detail)

    def test_amounts_never_netted(self):
        r = engine.reconcile([self.c("1", "100"), self.c("2", "100")], [self.l("2", "150")], OCT)
        self.assertEqual(r.totals.positive_balance, D("100.00"))
        self.assertEqual(r.totals.above_approval, D("50.00"))

    def test_history_missing_change_and_changed_line(self):
        prior_c = [self.c("1", "100"), self.c("2", "50")]
        prior_l = [self.l("1", "60", line="1"), self.l("1", "40", line="2")]
        cur_c = [self.c("1", "100")]
        cur_l = [self.l("1", "60", line="1"), self.l("1", "30", line="2")]
        prior = engine.reconcile(prior_c, prior_l, OCT)
        r = full_run(cur_c, cur_l, NOV, prior_changes=prior_c, prior_lines=prior_l, prior_cutoff=OCT,
                     prior_findings={f.key: PriorFinding.from_finding(f) for f in prior.findings})
        keys = {f.key for f in r.findings if f.kind == "history"}
        self.assertEqual(keys, {"history:change:2", "history:line:A1/2"})
        self.assertTrue(all(f.excluded for f in r.findings if f.kind == "history"))
        ref1 = next(f for f in r.findings if f.key == "ref:1")
        self.assertEqual((ref1.kind, ref1.comparison), (PARTIAL, CHANGED))

    def test_content_hash_ignores_row_order(self):
        a = [self.c("1", "100", row=2), self.c("2", "5", row=3)]
        b = [self.c("2", "5", row=2), self.c("1", "100", row=3)]
        self.assertEqual(content_hash("x", OCT, a, []), content_hash("x", OCT, b, []))
        self.assertNotEqual(content_hash("x", OCT, a, []), content_hash("x", NOV, a, []))


class BrokenFixtureTests(unittest.TestCase):
    def test_broken_files_report_row_errors(self):
        parsed = parse_bytes(load("broken-changes.csv"), load("broken-billing.csv"), contract_id="E-17",
                             cutoff=OCT, today=TODAY)
        self.assertFalse(parsed.ok)
        errs = {(e.file_type, e.row, e.column) for e in parsed.errors}
        expected = {
            ("changes", 3, "change_id"), ("changes", 4, "approved_on"), ("changes", 5, "status"),
            ("changes", 6, "amount"), ("changes", 7, "approved_on"), ("changes", 8, "approved_on"),
            ("billing", 3, "line_id"), ("billing", 4, "period_end"), ("billing", 5, "status"),
            ("billing", 6, "contract_id"), ("billing", 7, "period_end"), ("billing", 8, "change_id"),
            ("billing", 9, "period_gross"), ("billing", 10, "period_gross"), ("billing", 11, "period_gross"),
        }
        self.assertTrue(expected <= errs, expected - errs)


class ReviewStateTests(unittest.TestCase):
    def test_changed_balance_resurfaces(self):
        t = ThreadState(REVIEWED, PARTIAL, D("4500.00"))
        self.assertEqual(resurface(t, PARTIAL, D("4500.00")).state.state, REVIEWED)
        moved = resurface(t, PARTIAL, D("4000.00"))
        self.assertEqual(moved.state.state, OPEN)
        self.assertTrue(moved.state.reopened)
        self.assertEqual(resurface(t, ABOVE, D("4500.00")).state.state, OPEN)


if __name__ == "__main__":
    unittest.main()
