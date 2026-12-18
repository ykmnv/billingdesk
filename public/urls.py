from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("demo/", views.demo_view, name="demo"),
    path("demo/samples/", views.demo_samples, name="demo_samples"),
    path("demo/reset/", views.demo_reset, name="demo_reset"),
    path("demo/sheet/", views.demo_sheet, name="demo_sheet"),
    path("demo/email/", views.demo_email, name="demo_email"),
    path("demo/export.csv", views.demo_csv, name="demo_csv"),
    path("demo/<slug:slug>/<str:month>/<str:ref>/", views.demo_finding, name="demo_finding"),
    path("demo/<slug:slug>/<str:month>/<str:ref>/act/<str:action>/", views.demo_action, name="demo_action"),
    path("samples/<str:name>", views.sample_csv, name="sample_csv"),
    path("pilot/", views.pilot, name="pilot"),
    path("pilot/thanks/", views.pilot_thanks, name="pilot_thanks"),
    path("staff/pilot-requests/", views.staff_pilots, name="staff_pilots"),
]
