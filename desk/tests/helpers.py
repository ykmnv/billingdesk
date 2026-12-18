import datetime as dt
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model

from desk.models import Client, ClientAccess, Contract, Firm, Membership, Project
from desk.services import commit_snapshot
from recon.pipeline import parse_bytes

FIX = Path(settings.BASE_DIR) / "fixtures" / "demo"
OCT = dt.date(2026, 10, 31)
NOV = dt.date(2026, 11, 30)
TODAY = dt.date(2026, 12, 19)
PASSWORD = "correct-horse-battery-staple-42"


def fixture(name):
    return (FIX / name).read_bytes()


def make_user(firm, email, role, name=None, clients=()):
    user = get_user_model().objects.create_user(username=email, email=email, password=PASSWORD)
    m = Membership.objects.create(user=user, firm=firm, role=role, display_name=name or email.split("@")[0].title())
    for c in clients:
        ClientAccess.objects.create(client=c, membership=m)
    return m


def make_world():
    """Two firms; firm A has Linden (E-17) and Cedar (RC-2)."""
    w = type("World", (), {})()
    w.firm = Firm.objects.create(name="Firm A")
    w.other_firm = Firm.objects.create(name="Firm B")
    w.linden = Client.objects.create(firm=w.firm, name="Linden Electric")
    w.cedar = Client.objects.create(firm=w.firm, name="Cedar Grove Electric")
    w.p_linden = Project.objects.create(client=w.linden, name="West Annex", pm_name="Dana Whitfield", pm_email="dana@example.com")
    w.p_cedar = Project.objects.create(client=w.cedar, name="Riverside Clinic", pm_name="Marcus Ortega")
    w.e17 = Contract.objects.create(project=w.p_linden, contract_id="E-17", next_cutoff=dt.date(2026, 12, 31))
    w.rc2 = Contract.objects.create(project=w.p_cedar, contract_id="RC-2", next_cutoff=NOV)
    w.owner = make_user(w.firm, "owner@a.example", "owner", "Morgan Lee")
    w.reviewer = make_user(w.firm, "rev@a.example", "reviewer", "Avery Cole", clients=[w.linden])
    w.viewer = make_user(w.firm, "view@a.example", "viewer", "Sam Patel", clients=[w.linden])
    w.cedar_reviewer = make_user(w.firm, "cedar@a.example", "reviewer", "Cedar Only", clients=[w.cedar])
    w.outsider_client = Client.objects.create(firm=w.other_firm, name="Other Co")
    w.outsider = make_user(w.other_firm, "x@b.example", "owner", "Outsider")
    w.o_contract = Contract.objects.create(project=Project.objects.create(client=w.outsider_client, name="P", pm_name="Z"),
                                           contract_id="E-17")
    return w


def import_fixture(contract, prefix, cutoff, user, **kwargs):
    tag = cutoff.isoformat()
    parsed = parse_bytes(fixture(f"{prefix}-changes-{tag}.csv"), fixture(f"{prefix}-billing-{tag}.csv"),
                         contract_id=contract.contract_id, cutoff=cutoff, today=TODAY)
    assert parsed.ok, parsed.errors
    return commit_snapshot(contract=contract, cutoff=cutoff, changes=parsed.changes, lines=parsed.lines,
                           changes_label=f"{prefix}-changes-{tag}.csv", billing_label=f"{prefix}-billing-{tag}.csv",
                           user=user, **kwargs)
