from django.urls import path

from . import views_import as imp
from . import views_manage as manage
from . import views_review as rv

app_name = "desk"

urlpatterns = [
    path("", rv.portfolio, name="portfolio"),
    path("contracts/<int:pk>/", rv.contract_review, name="contract"),
    path("contracts/<int:pk>/history/", rv.contract_history, name="history"),
    path("contracts/<int:pk>/settings/", manage.contract_settings, name="contract_settings"),
    path("contracts/<int:pk>/meeting-sheet/", rv.meeting_sheet, name="meeting_sheet"),
    path("contracts/<int:pk>/export.csv", rv.export_csv, name="export_csv"),
    path("contracts/<int:pk>/email-draft/", rv.email_draft, name="email_draft"),
    path("contracts/<int:pk>/import/", imp.import_start, name="import_start"),
    path("imports/<uuid:pk>/map/", imp.import_map, name="import_map"),
    path("imports/<uuid:pk>/preview/", imp.import_preview, name="import_preview"),
    path("imports/<uuid:pk>/cancel/", imp.import_cancel, name="import_cancel"),
    path("findings/<int:pk>/", rv.finding_detail, name="finding"),
    path("findings/<int:pk>/act/<str:action>/", rv.finding_action, name="finding_action"),
    path("clients/", manage.clients, name="clients"),
    path("clients/new/", manage.client_new, name="client_new"),
    path("clients/<int:pk>/", manage.client_edit, name="client_edit"),
    path("clients/<int:pk>/delete/", manage.client_delete, name="client_delete"),
    path("projects/<int:pk>/", manage.project_edit, name="project_edit"),
    path("team/", manage.team, name="team"),
    path("team/invitations/<int:pk>/revoke/", manage.invite_revoke, name="invite_revoke"),
    path("team/members/<int:pk>/", manage.member_update, name="member_update"),
]
