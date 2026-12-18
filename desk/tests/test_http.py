"""HTTP workflows: import wizard, review actions, exports and access boundaries."""
import csv
import datetime as dt
import io
from decimal import Decimal

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from desk.exporting import safe_cell
from desk.models import ColumnMapping, ImportDraft, Invitation, Membership, ReviewThread, Snapshot
from desk.services import record_action
from public.models import PilotRequest

from .helpers import NOV, OCT, PASSWORD, fixture, import_fixture, make_world

D = Decimal


def upload(name, data):
    return SimpleUploadedFile(name, data, content_type="text/csv")


class ImportWizardTests(TestCase):
    def setUp(self):
        self.w = make_world()
        self.client.force_login(self.w.reviewer.user)

    def start(self, cutoff, cfile, bfile, cdata=None, bdata=None):
        return self.client.post(reverse("desk:import_start", args=[self.w.e17.pk]), {
            "cutoff": cutoff.isoformat(),
            "changes_file": upload(cfile, cdata if cdata is not None else fixture(cfile)),
            "billing_file": upload(bfile, bdata if bdata is not None else fixture(bfile)),
        })

    def test_full_import_flow_and_saved_mapping(self):
        r = self.start(OCT, "linden-e17-changes-2026-10-31.csv", "linden-e17-billing-2026-10-31.csv")
        draft = ImportDraft.objects.get()
        self.assertRedirects(r, reverse("desk:import_map", args=[draft.pk]))
        page = self.client.get(r["Location"])
        self.assertContains(page, "Map columns")
        self.assertContains(page, "E-17")  # contract always visible
        data = {f"changes__{k}": k for k in ["contract_id", "change_id", "status", "amount", "approved_on", "description"]}
        data |= {f"billing__{k}": k for k in ["contract_id", "application_id", "line_id", "change_id", "period_end", "status", "period_gross"]}
        data["save_mapping"] = "on"
        r = self.client.post(reverse("desk:import_map", args=[draft.pk]), data)
        self.assertRedirects(r, reverse("desk:import_preview", args=[draft.pk]))
        self.assertEqual(ColumnMapping.objects.filter(client=self.w.linden).count(), 2)
        preview = self.client.get(r["Location"])
        self.assertContains(preview, "$7,300.00")
        self.assertEqual(Snapshot.objects.count(), 0)  # nothing committed before confirmation
        # confirmation checkboxes are required
        r = self.client.post(reverse("desk:import_preview", args=[draft.pk]), {})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Snapshot.objects.count(), 0)
        r = self.client.post(reverse("desk:import_preview", args=[draft.pk]), {"same_contract": "on", "complete_history": "on"})
        self.assertEqual(r.status_code, 302)
        snap = Snapshot.objects.get()
        self.assertEqual(snap.positive_balance, D("7300.00"))
        self.assertFalse(ImportDraft.objects.exists())  # preview discarded after commit
        # second month: saved mapping is applied automatically
        r = self.start(NOV, "linden-e17-changes-2026-11-30.csv", "linden-e17-billing-2026-11-30.csv")
        draft = ImportDraft.objects.get()
        self.assertRedirects(r, reverse("desk:import_preview", args=[draft.pk]), fetch_redirect_response=False)
        self.client.post(reverse("desk:import_preview", args=[draft.pk]), {"same_contract": "on", "complete_history": "on"})
        self.assertEqual(Snapshot.objects.get(cutoff=NOV).positive_balance, D("4500.00"))

    def test_changed_headers_detected(self):
        ColumnMapping.objects.create(client=self.w.linden, file_type="billing",
                                     headers=["contract_id", "application_id", "line_id", "change_id", "period_end", "status", "period_gross"],
                                     mapping={k: k for k in ["contract_id", "application_id", "line_id", "change_id", "period_end", "status", "period_gross"]})
        bdata = fixture("linden-e17-billing-2026-10-31.csv").replace(b"period_gross", b"Work This Period")
        self.start(OCT, "linden-e17-changes-2026-10-31.csv", "b.csv", bdata=bdata)
        draft = ImportDraft.objects.get()
        page = self.client.get(reverse("desk:import_map", args=[draft.pk]))
        self.assertContains(page, "Headers changed since the saved mapping")
        self.assertContains(page, "Work This Period")

    def test_cumulative_column_rejected_with_explanation(self):
        bdata = fixture("linden-e17-billing-2026-10-31.csv").replace(b"period_gross", b"total_completed_to_date")
        self.start(OCT, "linden-e17-changes-2026-10-31.csv", "b.csv", bdata=bdata)
        draft = ImportDraft.objects.get()
        data = {f"changes__{k}": k for k in ["contract_id", "change_id", "status", "amount", "approved_on", "description"]}
        data |= {f"billing__{k}": k for k in ["contract_id", "application_id", "line_id", "change_id", "period_end", "status"]}
        data["billing__period_gross"] = "total_completed_to_date"
        r = self.client.post(reverse("desk:import_map", args=[draft.pk]), data)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "cumulative")

    def test_broken_files_show_row_errors_and_cannot_commit(self):
        self.start(OCT, "broken-changes.csv", "broken-billing.csv")
        draft = ImportDraft.objects.get()
        draft.mapping_confirmed = True
        draft.save()
        page = self.client.get(reverse("desk:import_preview", args=[draft.pk]))
        self.assertContains(page, "row errors")
        self.assertContains(page, "ambiguous")
        self.assertContains(page, "already appears on row 2")
        self.assertContains(page, "Only USD")
        self.client.post(reverse("desk:import_preview", args=[draft.pk]), {"same_contract": "on", "complete_history": "on"})
        self.assertEqual(Snapshot.objects.count(), 0)

    def test_cancel_keeps_last_successful_run(self):
        import_fixture(self.w.e17, "linden-e17", OCT, self.w.reviewer.user)
        self.start(NOV, "linden-e17-changes-2026-11-30.csv", "linden-e17-billing-2026-11-30.csv")
        draft = ImportDraft.objects.get()
        r = self.client.post(reverse("desk:import_cancel", args=[draft.pk]))
        self.assertRedirects(r, reverse("desk:contract", args=[self.w.e17.pk]), fetch_redirect_response=False)
        self.assertFalse(ImportDraft.objects.exists())
        self.assertEqual(list(Snapshot.objects.values_list("cutoff", flat=True)), [OCT])

    def test_expired_preview_discarded(self):
        self.start(OCT, "linden-e17-changes-2026-10-31.csv", "linden-e17-billing-2026-10-31.csv")
        draft = ImportDraft.objects.get()
        ImportDraft.objects.filter(pk=draft.pk).update(expires_at=timezone.now() - dt.timedelta(minutes=1))
        r = self.client.get(reverse("desk:import_preview", args=[draft.pk]))
        self.assertRedirects(r, reverse("desk:import_start", args=[self.w.e17.pk]))
        self.assertFalse(ImportDraft.objects.exists())

    def test_non_utf8_and_oversized_files_rejected(self):
        bdata = fixture("linden-e17-billing-2026-10-31.csv")
        r = self.start(OCT, "c.csv", "b.csv", cdata="contract_id,x\n\xe9\n".encode("latin-1"), bdata=bdata)
        self.assertContains(r, "UTF-8")
        r = self.start(OCT, "c.csv", "b.csv", cdata=b"a,b\n" + b"1,2\n" * 600_000, bdata=bdata)
        self.assertContains(r, "larger than 2 MB")
        self.assertFalse(ImportDraft.objects.exists())

    def test_future_cutoff_rejected(self):
        r = self.start(timezone.localdate() + dt.timedelta(days=3), "linden-e17-changes-2026-10-31.csv",
                       "linden-e17-billing-2026-10-31.csv")
        self.assertContains(r, "cannot be in the future")


class ReviewAndExportTests(TestCase):
    def setUp(self):
        self.w = make_world()
        self.oct = import_fixture(self.w.e17, "linden-e17", OCT, self.w.reviewer.user).snapshot
        self.client.force_login(self.w.reviewer.user)
        self.f007 = self.oct.findings.get(reference="007")

    def act(self, finding, action, data):
        return self.client.post(reverse("desk:finding_action", args=[finding.pk, action]), data)

    def test_review_page_and_detail_panel(self):
        r = self.client.get(reverse("desk:contract", args=[self.w.e17.pk]))
        self.assertContains(r, "$7,300.00")
        self.assertContains(r, "$650.00")
        r = self.client.get(reverse("desk:finding", args=[self.f007.pk]) + "?partial=1")
        self.assertContains(r, "Is the remaining $4,500 scheduled for a later application?")
        self.assertContains(r, "Row 2")
        self.assertContains(r, "Row 5")
        self.assertContains(r, "Dana Whitfield")
        self.assertEqual(r["Cache-Control"].count("no-store"), 1)
        self.assertIn("private", r["Cache-Control"])

    def test_filters(self):
        url = reverse("desk:contract", args=[self.w.e17.pk])
        r = self.client.get(url + "?reason=above")
        self.assertContains(r, ">009<")
        self.assertNotContains(r, ">007<")
        r = self.client.get(url + "?reason=balanced")
        self.assertContains(r, ">010<")

    def test_actions_record_activity_without_changing_amounts(self):
        self.act(self.f007, "comment", {"text": "Asked Dana"})
        self.act(self.f007, "assign", {"assignee": self.w.reviewer.pk})
        self.act(self.f007, "due", {"due_on": "2026-12-24"})
        self.act(self.f007, "defer", {"until": "2027-01-10"})
        t = ReviewThread.objects.get(pk=self.f007.thread_id)
        self.assertEqual((t.state, t.assignee, str(t.due_on)), ("deferred", self.w.reviewer, "2026-12-24"))
        self.act(self.f007, "reopen", {})
        self.act(self.f007, "review", {"reason": "other", "text": ""})  # needs explanation
        t.refresh_from_db()
        self.assertEqual(t.state, "open")
        self.act(self.f007, "review", {"reason": "scheduled"})
        t.refresh_from_db()
        self.assertEqual((t.state, t.reviewed_amount), ("reviewed", D("4500.00")))
        self.oct.refresh_from_db()
        self.assertEqual(self.oct.positive_balance, D("7300.00"))
        self.assertEqual(t.activity.count(), 6)

    def test_assign_choices_scoped_to_client(self):
        r = self.act(self.f007, "assign", {"assignee": self.w.cedar_reviewer.pk})
        t = ReviewThread.objects.get(pk=self.f007.thread_id)
        self.assertIsNone(t.assignee)
        r = self.act(self.f007, "assign", {"assignee": self.w.outsider.pk})
        t.refresh_from_db()
        self.assertIsNone(t.assignee)

    def test_csv_export_totals_and_notes_excluded_by_default(self):
        record_action(finding=self.f007, member=self.w.reviewer, action="comment", data={"text": "SECRET internal note"})
        r = self.client.get(reverse("desk:export_csv", args=[self.w.e17.pk]) + f"?cutoff={OCT}")
        body = r.content.decode("utf-8-sig")
        self.assertNotIn("SECRET", body)
        rows = list(csv.DictReader(io.StringIO(body)))
        positive = sum(D(r["amount_under_review"]) for r in rows if r["reason"] in ("Partially billed", "No billing found"))
        self.assertEqual(positive, self.oct.positive_balance)
        self.assertEqual({r["as_of"] for r in rows}, {"2026-10-31"})
        r = self.client.get(reverse("desk:export_csv", args=[self.w.e17.pk]) + f"?cutoff={OCT}&notes=1")
        self.assertIn("SECRET", r.content.decode("utf-8-sig"))
        r = self.client.get(reverse("desk:export_csv", args=[self.w.e17.pk]) + f"?f={self.f007.pk}")
        rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual([x["reference"] for x in rows], ["007"])

    def test_meeting_sheet_and_email_draft(self):
        r = self.client.get(reverse("desk:meeting_sheet", args=[self.w.e17.pk]))
        self.assertContains(r, "October 31, 2026")
        self.assertContains(r, "Is the remaining $4,500 scheduled for a later application?")
        r = self.client.get(reverse("desk:email_draft", args=[self.w.e17.pk]) + f"?f={self.f007.pk}")
        self.assertContains(r, "Hi Dana")
        self.assertContains(r, "Copy email")
        self.assertEqual(len(mail.outbox), 0)  # never sends

    def test_csv_injection_neutralized(self):
        self.assertEqual(safe_cell("=HYPERLINK(\"x\")"), "'=HYPERLINK(\"x\")")
        self.assertEqual(safe_cell("+1"), "'+1")
        self.assertEqual(safe_cell("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(safe_cell(" =1"), "' =1")
        self.assertEqual(safe_cell("007"), "007")
        from recon.pipeline import parse_bytes
        from desk.services import commit_snapshot
        p = parse_bytes(b"contract_id,change_id,status,amount,approved_on,description\nE-17,=1+1,approved,10,2026-01-01,x\n",
                        b"contract_id,application_id,line_id,change_id,period_end,status,period_gross\n",
                        contract_id="E-17", cutoff=NOV, today=dt.date(2026, 12, 19))
        commit_snapshot(contract=self.w.e17, cutoff=NOV, changes=p.changes, lines=[], changes_label="c",
                        billing_label="b", user=self.w.owner.user, zero_billing_confirmed=True)
        r = self.client.get(reverse("desk:export_csv", args=[self.w.e17.pk]) + f"?cutoff={NOV}")
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(rows[1][4], "'=1+1")

    def test_html_escaped(self):
        from recon.pipeline import parse_bytes
        from desk.services import commit_snapshot
        p = parse_bytes(b"contract_id,change_id,status,amount,approved_on,description\nE-17,<b>x</b>,approved,10,2026-01-01,<script>alert(1)</script>\n",
                        b"contract_id,application_id,line_id,change_id,period_end,status,period_gross\n",
                        contract_id="E-17", cutoff=NOV, today=dt.date(2026, 12, 19))
        snap = commit_snapshot(contract=self.w.e17, cutoff=NOV, changes=p.changes, lines=[], changes_label="c",
                               billing_label="b", user=self.w.owner.user, zero_billing_confirmed=True).snapshot
        r = self.client.get(reverse("desk:finding", args=[snap.findings.get(reference="<b>x</b>").pk]))
        self.assertNotContains(r, "<script>alert(1)</script>")
        self.assertContains(r, "&lt;script&gt;")


class AccessBoundaryTests(TestCase):
    def setUp(self):
        self.w = make_world()
        self.linden_oct = import_fixture(self.w.e17, "linden-e17", OCT, self.w.owner.user).snapshot
        self.cedar_oct = import_fixture(self.w.rc2, "cedar-rc2", OCT, self.w.owner.user).snapshot
        self.f_linden = self.linden_oct.findings.get(reference="007")
        self.f_cedar = self.cedar_oct.findings.get(reference="007")

    def urls_for(self, contract, finding):
        return [reverse("desk:contract", args=[contract.pk]), reverse("desk:finding", args=[finding.pk]),
                reverse("desk:meeting_sheet", args=[contract.pk]), reverse("desk:email_draft", args=[contract.pk]),
                reverse("desk:history", args=[contract.pk]), reverse("desk:export_csv", args=[contract.pk])]

    def test_anonymous_redirected_to_login(self):
        for url in self.urls_for(self.w.e17, self.f_linden) + [reverse("desk:portfolio")]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn("/accounts/login/", r["Location"])

    def test_reviewer_cannot_see_other_client(self):
        self.client.force_login(self.w.reviewer.user)
        for url in self.urls_for(self.w.rc2, self.f_cedar):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        r = self.client.post(reverse("desk:finding_action", args=[self.f_cedar.pk, "comment"]), {"text": "x"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.client.get(reverse("desk:import_start", args=[self.w.rc2.pk])).status_code, 404)
        r = self.client.get(reverse("desk:portfolio"))
        self.assertContains(r, "Linden Electric")
        self.assertNotContains(r, "Cedar Grove Electric")

    def test_forged_finding_ids_in_exports(self):
        self.client.force_login(self.w.reviewer.user)
        url = reverse("desk:export_csv", args=[self.w.e17.pk]) + f"?f={self.f_cedar.pk}"
        self.assertEqual(self.client.get(url).status_code, 404)
        url = reverse("desk:meeting_sheet", args=[self.w.e17.pk]) + f"?f={self.f_cedar.pk}"
        self.assertEqual(self.client.get(url).status_code, 404)
        url = reverse("desk:meeting_sheet", args=[self.w.e17.pk]) + "?f=abc"
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_other_firm_sees_nothing(self):
        self.client.force_login(self.w.outsider.user)
        for url in self.urls_for(self.w.e17, self.f_linden):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.get(reverse("desk:client_edit", args=[self.w.linden.pk])).status_code, 404)

    def test_viewer_is_read_only(self):
        self.client.force_login(self.w.viewer.user)
        self.assertEqual(self.client.get(reverse("desk:contract", args=[self.w.e17.pk])).status_code, 200)
        r = self.client.post(reverse("desk:finding_action", args=[self.f_linden.pk, "comment"]), {"text": "x"})
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "read-only", status_code=403)
        self.assertEqual(self.client.get(reverse("desk:import_start", args=[self.w.e17.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("desk:export_csv", args=[self.w.e17.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("desk:team")).status_code, 403)
        self.assertEqual(self.client.get(reverse("desk:client_new")).status_code, 403)
        self.assertEqual(self.client.get(reverse("desk:contract", args=[self.w.rc2.pk])).status_code, 404)

    def test_reviewer_cannot_manage(self):
        self.client.force_login(self.w.reviewer.user)
        self.assertEqual(self.client.get(reverse("desk:team")).status_code, 403)
        self.assertEqual(self.client.post(reverse("desk:client_delete", args=[self.w.linden.pk]), {"confirm_name": "Linden Electric"}).status_code, 403)

    def test_owner_sees_everything_in_firm_only(self):
        self.client.force_login(self.w.owner.user)
        r = self.client.get(reverse("desk:portfolio"))
        self.assertContains(r, "Linden Electric")
        self.assertContains(r, "Cedar Grove Electric")
        self.assertNotContains(r, "Other Co")

    def test_admin_and_staff_pages_require_staff(self):
        self.client.force_login(self.w.owner.user)
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        self.assertEqual(self.client.get(reverse("staff_pilots")).status_code, 302)

    def test_inactive_member_blocked(self):
        Membership.objects.filter(pk=self.w.reviewer.pk).update(is_active=False)
        self.client.force_login(self.w.reviewer.user)
        self.assertEqual(self.client.get(reverse("desk:portfolio")).status_code, 403)

    def test_client_deletion_removes_records(self):
        self.client.force_login(self.w.owner.user)
        r = self.client.post(reverse("desk:client_delete", args=[self.w.linden.pk]), {"confirm_name": "wrong"})
        self.assertEqual(r.status_code, 200)
        self.client.post(reverse("desk:client_delete", args=[self.w.linden.pk]), {"confirm_name": "Linden Electric"})
        self.assertFalse(Snapshot.objects.filter(contract__project__client_id=self.w.linden.pk).exists())
        self.assertTrue(Snapshot.objects.filter(pk=self.cedar_oct.pk).exists())


class PortfolioTests(TestCase):
    def test_urgent_first_and_stale_flags(self):
        w = make_world()
        import_fixture(w.e17, "linden-e17", OCT, w.owner.user)
        import_fixture(w.e17, "linden-e17", NOV, w.owner.user)
        import_fixture(w.rc2, "cedar-rc2", OCT, w.owner.user)  # next cutoff Nov 30 already passed → overdue
        self.client.force_login(w.owner.user)
        r = self.client.get(reverse("desk:portfolio"))
        rows = r.context["rows"]
        self.assertEqual(rows[0]["client"].name, "Cedar Grove Electric")
        self.assertEqual(rows[0]["status"], "overdue")
        self.assertEqual(rows[1]["status"], "current")
        self.assertContains(r, "$4,500.00")  # Linden scoped to its own Nov cutoff
        self.assertNotContains(r, "$8,250.00")  # never blended across clients


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AuthTests(TestCase):
    def setUp(self):
        cache.clear()
        self.w = make_world()

    def test_invitation_single_use_and_expiry(self):
        self.client.force_login(self.w.owner.user)
        r = self.client.post(reverse("desk:team"), {"email": "new@a.example", "role": "reviewer", "clients": [self.w.cedar.pk]})
        self.assertEqual(r.status_code, 200)
        link = r.context["invite_link"]
        self.assertEqual(len(mail.outbox), 1)
        token = link.rstrip("/").rsplit("/", 1)[-1]
        self.assertFalse(Invitation.objects.filter(token_hash=token).exists())  # only the hash is stored
        self.client.logout()
        r = self.client.post(f"/invite/{token}/", {"display_name": "New Person", "password1": PASSWORD, "password2": PASSWORD})
        self.assertRedirects(r, reverse("desk:portfolio"), fetch_redirect_response=False)
        m = Membership.objects.get(user__username="new@a.example")
        self.assertEqual((m.role, list(m.client_access.values_list("client__name", flat=True))), ("reviewer", ["Cedar Grove Electric"]))
        self.client.logout()
        r = self.client.get(f"/invite/{token}/")
        self.assertEqual(r.status_code, 410)
        tok2, digest = Invitation.new_token()
        Invitation.objects.create(firm=self.w.firm, email="late@a.example", role="viewer", token_hash=digest,
                                  expires_at=timezone.now() - dt.timedelta(seconds=1))
        self.assertEqual(self.client.get(f"/invite/{tok2}/").status_code, 410)
        self.assertEqual(self.client.get("/invite/not-a-token/").status_code, 404)

    def test_login_throttled(self):
        url = reverse("login")
        for _ in range(5):
            self.client.post(url, {"username": "rev@a.example", "password": "wrong"})
        r = self.client.post(url, {"username": "rev@a.example", "password": PASSWORD})
        self.assertEqual(r.status_code, 429)
        self.assertContains(r, "Too many failed sign-in attempts", status_code=429)

    def test_login_logout_and_password_reset(self):
        r = self.client.post(reverse("login"), {"username": "rev@a.example", "password": PASSWORD})
        self.assertRedirects(r, reverse("desk:portfolio"), fetch_redirect_response=False)
        self.client.post(reverse("logout"))
        self.assertEqual(self.client.get(reverse("desk:portfolio")).status_code, 302)
        self.client.post(reverse("password_reset"), {"email": "rev@a.example"})
        self.assertEqual(len(mail.outbox), 1)
        import re
        link = re.search(r"http://testserver(/accounts/reset/\S+)", mail.outbox[0].body).group(1)
        r = self.client.get(link, follow=True)
        r = self.client.post(r.redirect_chain[-1][0], {"new_password1": "another-long-passphrase-99", "new_password2": "another-long-passphrase-99"})
        self.assertRedirects(r, reverse("password_reset_complete"))
        self.assertTrue(self.client.login(username="rev@a.example", password="another-long-passphrase-99"))

    def test_last_owner_cannot_be_demoted(self):
        self.client.force_login(self.w.owner.user)
        self.client.post(reverse("desk:member_update", args=[self.w.owner.pk]), {"role": "viewer"})
        self.w.owner.refresh_from_db()
        self.assertEqual(self.w.owner.role, "owner")


class PilotAndPublicTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_home_shows_working_example(self):
        r = self.client.get("/")
        self.assertContains(r, "Which approved changes are missing from this month’s billing?")
        self.assertContains(r, "Review a sample job")
        self.assertContains(r, "Request a pilot")
        self.assertContains(r, "$7,300.00")
        r = self.client.get("/?month=2026-11-30")
        self.assertContains(r, "$4,500.00")

    def test_pilot_request_saved_validated_and_rate_limited(self):
        ok = {"email": "Pat@Firm.example", "firm": "Pat Books", "active_clients": "6", "current_process": "excel",
              "process_notes": "Two spreadsheets side by side"}
        self.assertRedirects(self.client.post("/pilot/", ok), "/pilot/thanks/")
        self.assertEqual(PilotRequest.objects.get().email, "pat@firm.example")
        r = self.client.post("/pilot/", ok | {"active_clients": "0"})
        self.assertContains(r, "greater than or equal to 1")
        self.client.post("/pilot/", ok | {"website": "spam"})
        self.assertEqual(PilotRequest.objects.count(), 1)  # honeypot dropped
        for _ in range(5):
            r = self.client.post("/pilot/", ok)
        self.assertEqual(r.status_code, 429)

    def test_public_demo_state_isolated_and_resets(self):
        r = self.client.get("/demo/?client=linden&month=2026-10-31")
        self.assertContains(r, "$7,300.00")
        self.assertNotContains(r, 'type="file"')  # uploads disabled in the public demo
        r = self.client.post("/demo/linden/2026-10-31/008/act/comment/", {"text": "My sample note"})
        self.assertEqual(r.status_code, 302)
        r = self.client.get("/demo/linden/2026-10-31/008/?partial=1")
        self.assertContains(r, "My sample note")
        other = self.client_class()
        self.assertNotContains(other.get("/demo/linden/2026-10-31/008/?partial=1"), "My sample note")
        r = self.client.get("/demo/linden/2026-11-30/007/?partial=1")
        self.assertContains(r, "Called Dana")  # October note preserved in November
        self.assertContains(r, "Earlier cutoff")
        self.client.post("/demo/reset/")
        self.assertNotContains(self.client.get("/demo/linden/2026-10-31/008/?partial=1"), "My sample note")
        r = self.client.get("/demo/?client=cedar")
        self.assertContains(r, "$3,750.00")

    def test_demo_reviewed_resurfaces_on_change(self):
        self.client.post("/demo/linden/2026-10-31/008/act/review/", {"reason": "scheduled"})
        r = self.client.get("/demo/linden/2026-10-31/008/?partial=1")
        self.assertContains(r, "Marked reviewed")
        r = self.client.get("/demo/?client=linden&month=2026-11-30&reason=balanced")
        self.assertContains(r, "Resolved")
