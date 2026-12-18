"""Admin intentionally exposes no client financial data.

Snapshots, findings, review notes and imported rows are reachable only
through the workspace views, which enforce firm and client permissions.
Admin is limited to staff and covers users (Django default) and pilot
requests.
"""
from django.contrib import admin

admin.site.site_header = "BillingDesk staff"
admin.site.site_title = "BillingDesk staff"
admin.site.index_title = "Staff administration"
