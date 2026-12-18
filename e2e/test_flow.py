"""Browser tests against a running server (desktop and mobile widths).

    E2E_BASE_URL=http://127.0.0.1:8000 E2E_MANAGE="python manage.py" pytest e2e -q

E2E_MANAGE is the command used to run ``bootstrap_firm`` (e.g. through
``docker compose exec -T web python manage.py``). Screenshots are written to
e2e/artifacts/ for manual inspection.
"""
import os
import re
import shlex
import subprocess
import uuid
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("E2E_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
MANAGE = shlex.split(os.environ.get("E2E_MANAGE", "python manage.py"))
FIX = Path(__file__).resolve().parents[1] / "fixtures" / "demo"
ART = Path(__file__).resolve().parent / "artifacts"
ART.mkdir(exist_ok=True)
PASSWORD = "e2e-long-passphrase-" + uuid.uuid4().hex[:8]
VIEWPORTS = {"desktop": {"width": 1366, "height": 900}, "mobile": {"width": 390, "height": 844}}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def no_overflow(page, name):
    page.screenshot(path=str(ART / f"{name}.png"), full_page=True)
    width = page.evaluate("document.documentElement.scrollWidth")
    vw = page.viewport_size["width"]
    assert width <= vw, f"{name}: horizontal overflow {width}px > {vw}px"


def watch_errors(page):
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    return errors


@pytest.mark.parametrize("vp", list(VIEWPORTS))
def test_public_demo(browser, vp):
    ctx = browser.new_context(viewport=VIEWPORTS[vp])
    page = ctx.new_page()
    errors = watch_errors(page)
    page.goto(BASE + "/")
    expect(page.get_by_role("heading", level=1)).to_contain_text("Which approved changes are missing")
    expect(page.locator(".example")).to_contain_text("$7,300.00")
    no_overflow(page, f"home-{vp}")
    page.get_by_role("link", name="Review a sample job").first.click()
    expect(page.locator(".figures")).to_contain_text("$7,300.00")
    expect(page.locator(".figures")).to_contain_text("$200.00")
    expect(page.locator(".figures")).to_contain_text("$650.00")
    no_overflow(page, f"demo-oct-{vp}")
    page.locator("a.rowlink", has_text="007").click()
    panel = page.locator("#panel")
    expect(panel).to_contain_text("Is the remaining $4,500 scheduled for a later application?")
    expect(panel).to_contain_text("Row 5")
    no_overflow(page, f"demo-007-{vp}")
    panel.locator("textarea[name=text]").fill("E2E sample note")
    panel.get_by_role("button", name="Save note").click()
    expect(page.locator("#panel")).to_contain_text("E2E sample note")
    page.wait_for_load_state("load")
    page.get_by_role("link", name="Close").click() if vp == "mobile" else page.keyboard.press("Escape")
    expect(page.locator("#panel")).to_be_hidden()
    page.select_option("#cutoff-select", "2026-11-30")
    expect(page.locator(".figures")).to_contain_text("$4,500.00")
    page.locator("a.rowlink", has_text="007").click()
    expect(page.locator("#panel")).to_contain_text("E2E sample note")
    expect(page.locator("#panel")).to_contain_text("Called Dana")
    page.locator("#panel [data-panel-close]").click()
    page.get_by_role("button", name="Reset sample").click()
    expect(page.locator(".messages")).to_contain_text("reset")
    assert errors == [], errors
    ctx.close()


def test_pilot_form(browser):
    page = browser.new_page(viewport=VIEWPORTS["desktop"])
    page.goto(BASE + "/pilot/")
    page.get_by_role("button", name="Send request").click()
    expect(page.locator(".error-summary")).to_be_visible()
    page.get_by_label("Email").fill(f"e2e-{uuid.uuid4().hex[:6]}@example.com")
    page.get_by_label("Firm name").fill("E2E Books")
    page.get_by_label("Active progress-billing clients").fill("4")
    page.get_by_label("Current process").select_option("excel")
    page.get_by_role("button", name="Send request").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("request received")
    page.close()


def bootstrap_owner():
    email = f"owner-{uuid.uuid4().hex[:8]}@e2e.example"
    out = subprocess.run(MANAGE + ["bootstrap_firm", "--firm", f"E2E Firm {uuid.uuid4().hex[:6]}", "--email", email,
                                   "--base-url", BASE], capture_output=True, text=True, check=True).stdout
    link = re.search(r"(https?://\S+/invite/\S+/)", out).group(1)
    return email, link


@pytest.mark.parametrize("vp", list(VIEWPORTS))
def test_workspace_two_month_flow(browser, vp):
    email, link = bootstrap_owner()
    ctx = browser.new_context(viewport=VIEWPORTS[vp], accept_downloads=True)
    page = ctx.new_page()
    errors = watch_errors(page)
    page.goto(link)
    page.get_by_label("Your name").fill("Erin Owner")
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_label("Confirm password").fill(PASSWORD)
    page.get_by_role("button", name="Create account").click()
    expect(page.get_by_role("heading", name="Portfolio")).to_be_visible()
    expect(page.locator(".empty")).to_contain_text("No clients yet")
    no_overflow(page, f"ws-empty-{vp}")
    # one-use invitation
    page2 = browser.new_page()
    page2.goto(link)
    expect(page2.locator("[role=alert]")).to_contain_text("accepted")
    page2.close()

    page.locator(".empty").get_by_role("link", name="Add a client").click()
    page.get_by_label("Client name").fill("Linden Electric")
    page.get_by_label("Project", exact=True).fill("West Annex")
    page.get_by_label("Project manager", exact=True).fill("Dana Whitfield")
    page.get_by_label("Contract ID").fill("E-17")
    page.get_by_label("Next billing cutoff").fill("2026-12-31")
    page.get_by_role("button", name="Create client").click()
    expect(page.locator(".messages")).to_contain_text("created")
    page.get_by_role("link", name="E-17").first.click()
    expect(page.locator(".empty")).to_contain_text("No confirmed import yet")

    def do_import(cutoff, first):
        page.get_by_role("link", name=re.compile("Import")).first.click()
        page.get_by_label("Billing cutoff").fill(cutoff)
        page.get_by_label("Approved changes export (CSV)").set_input_files(str(FIX / f"linden-e17-changes-{cutoff}.csv"))
        page.get_by_label("Billing lines export (CSV)").set_input_files(str(FIX / f"linden-e17-billing-{cutoff}.csv"))
        page.get_by_role("button", name="Upload and map columns").click()
        if first:
            expect(page.get_by_role("heading", name="Map columns")).to_be_visible()
            no_overflow(page, f"ws-map-{vp}")
            page.get_by_role("button", name="Preview parsed values").click()
        expect(page.get_by_role("heading", level=1)).to_contain_text("Preview")
        no_overflow(page, f"ws-preview-{cutoff}-{vp}")
        page.get_by_role("button", name="Confirm import").click()
        expect(page.locator(".error-summary, .errorlist").first).to_be_visible()  # confirmations required
        page.locator("#id_same_contract").check()
        page.locator("#id_complete_history").check()
        page.get_by_role("button", name="Confirm import").click()
        expect(page.locator(".messages")).to_contain_text("Import confirmed")

    do_import("2026-10-31", True)
    figures = page.locator(".figures")
    expect(figures).to_contain_text("$7,300.00")
    expect(figures).to_contain_text("$200.00")
    expect(figures).to_contain_text("$650.00")
    no_overflow(page, f"ws-review-oct-{vp}")
    page.locator("a.rowlink", has_text="007").click()
    panel = page.locator("#panel")
    expect(panel).to_contain_text("Is the remaining $4,500 scheduled for a later application?")
    expect(panel).to_contain_text("Dana Whitfield")
    no_overflow(page, f"ws-007-{vp}")
    panel.locator("textarea[name=text]").fill("Dana: 007 remainder goes on the December application.")
    panel.get_by_role("button", name="Save note").click()
    expect(page.locator(".messages")).to_contain_text("Note added")
    page.locator("#panel summary", has_text="Assign").click()
    page.locator("#assign-select").select_option(label="Erin Owner")
    page.get_by_role("button", name="Save owner").click()
    expect(page.locator(".messages")).to_contain_text("Assignment saved")
    page.locator("#panel [data-panel-close]").click()

    do_import("2026-11-30", False)  # saved mapping skips the mapping step
    expect(figures).to_contain_text("$4,500.00")
    page.select_option("#flt-reason", "balanced")
    page.get_by_role("button", name="Apply filters").click()
    expect(page.locator("#findings-table")).to_contain_text("Resolved")
    page.goto(page.url.split("?")[0])
    page.locator("a.rowlink", has_text="007").click()
    expect(page.locator("#panel")).to_contain_text("December application")
    expect(page.locator("#panel")).to_contain_text("Earlier cutoff")
    expect(page.locator("#panel")).to_contain_text("Erin Owner")
    page.locator("#panel [data-panel-close]").click()

    # outputs
    with page.expect_download() as dl:
        page.get_by_role("button", name="Export CSV").click()
    content = Path(dl.value.path()).read_text(encoding="utf-8-sig")
    assert "2026-11-30" in content and "4500.00" in content and "December application" not in content
    page.get_by_role("button", name="Meeting sheet").click()
    expect(page.locator(".sheet")).to_contain_text("November 30, 2026")
    no_overflow(page, f"ws-sheet-{vp}")
    page.go_back()
    page.get_by_role("button", name="Email draft").click()
    expect(page.locator("#email-body")).to_contain_text("Hi Dana")
    no_overflow(page, f"ws-email-{vp}")
    page.get_by_role("link", name="Portfolio").click()
    expect(page.locator("table")).to_contain_text("Linden Electric")
    no_overflow(page, f"ws-portfolio-{vp}")
    assert errors == [], errors
    ctx.close()
