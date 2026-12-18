from django.contrib import admin

from .models import PilotRequest


@admin.register(PilotRequest)
class PilotRequestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "firm", "email", "active_clients", "current_process", "handled")
    list_filter = ("handled", "current_process")
    search_fields = ("firm", "email")
    readonly_fields = ("email", "firm", "active_clients", "current_process", "process_notes", "created_at")

    def has_add_permission(self, request):
        return False
