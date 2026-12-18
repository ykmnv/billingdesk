from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class PilotRequest(models.Model):
    PROCESS_CHOICES = [
        ("excel", "Excel or Google Sheets by hand"),
        ("pm_software", "Reports from project management software"),
        ("accounting", "Reports from accounting software"),
        ("none", "No regular check today"),
        ("other", "Something else"),
    ]
    email = models.EmailField()
    firm = models.CharField("Firm name", max_length=120)
    active_clients = models.PositiveIntegerField(
        "Active progress-billing clients", validators=[MinValueValidator(1), MaxValueValidator(1000)])
    current_process = models.CharField(max_length=20, choices=PROCESS_CHOICES)
    process_notes = models.TextField("How you check billing today", max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    handled = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(active_clients__gte=1) & models.Q(active_clients__lte=1000),
                                   name="pilot_active_clients_range"),
        ]

    def __str__(self):
        return f"{self.firm} <{self.email}>"
