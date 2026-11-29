from django.db import models
from django.contrib.auth.models import AbstractUser
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

# Navigator snap and peach band. Current studies omit these keys and keep this paint.
DEFAULT_OPENING_ZOOM_MS = 216000000  # 2.5 days
DEFAULT_HOUR_BAND_MS = 86400000  # 24 hours

FAMILIAR = "familiar"
SELECT = "select"
STEP_KINDS = (
    (FAMILIAR, "familiar"),
    (SELECT, "select"),
)


class Study(models.Model):
    id = models.AutoField(primary_key=True)
    study_id = models.CharField(max_length=100, unique=True)
    data_layout = models.JSONField(default=dict, blank=True)
    variable_details = models.JSONField(blank=True, null=True)

    class Meta:
        indexes = [
            models.Index(fields=['study_id']),
        ]

    def __str__(self):
        return self.study_id


class User(AbstractUser):
    """Participant or admin account.

    A participant belongs to one study. ``user_id`` is unique inside that
    study. The Django username is ``study_id:user_id`` so two studies can
    reuse a participant id. An admin is staff, has no study, and is not a
    participant.
    """
    id = models.AutoField(primary_key=True)
    study = models.ForeignKey(Study, on_delete=models.CASCADE, null=True, blank=True)
    user_id = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text="Participant id unique inside the study. Empty for admin accounts.",
    )
    last_accessed = models.DateTimeField(blank=True, null=True)

    username = models.CharField(
        _('username'),
        max_length=150,
        unique=True,
        help_text=_('Required. 150 characters or fewer. Letters, digits and @/./+/-/_/: only.'),
        validators=[],
        error_messages={
            'unique': _("A user with that username already exists."),
        },
    )

    USERNAME_FIELD = 'username'
    REQUIRED_FIELDS = []

    class Meta:
        indexes = [
            models.Index(fields=['study', 'user_id']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['study', 'user_id'],
                condition=Q(study__isnull=False) & ~Q(user_id=''),
                name='unique_participant_id_per_study',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self.username and self.study_id and self.user_id:
            self.username = participant_username(self.study.study_id, self.user_id)
        super().save(*args, **kwargs)

    def __str__(self):
        if self.study_id:
            return f"{self.study.study_id}:{self.user_id}"
        return self.username

    def get_full_name(self):
        return super().get_full_name() or self.user_id or self.username

    def get_short_name(self):
        return super().get_short_name() or self.user_id or self.username

    @property
    def is_participant(self):
        return self.study_id is not None and bool(self.user_id) and not self.is_staff


def participant_username(study_id, user_id):
    username = f"{study_id}:{user_id}"
    if len(username) > 150:
        raise ValueError("study id and user id are too long for a login name")
    return username


class Case(models.Model):
    """One folder under cases_all/. Chart JSON stays on disk."""
    id = models.AutoField(primary_key=True)
    study = models.ForeignKey(Study, on_delete=models.CASCADE, related_name='cases')
    case_id = models.CharField(max_length=100)
    # Kept so older rows and model tests still have a place for chart JSON.
    # The viewer does not read these columns.
    demographics = models.JSONField(default=dict, blank=True)
    observations = models.JSONField(default=dict, blank=True)
    note_panel_data = models.JSONField(default=dict, blank=True)
    case_details = models.JSONField(default=list, blank=True)

    class Meta:
        unique_together = ('study', 'case_id')
        indexes = [
            models.Index(fields=['study', 'case_id']),
        ]

    def __str__(self):
        return f"{self.study.study_id}:{self.case_id}"

    @property
    def is_assignable(self):
        return self.steps.exists()


class CaseStep(models.Model):
    """One timed window: a range plus familiar or select."""
    id = models.AutoField(primary_key=True)
    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='steps')
    time_step = models.PositiveIntegerField()
    min_t = models.BigIntegerField()
    max_t = models.BigIntegerField()
    kind = models.CharField(max_length=16, choices=STEP_KINDS)
    opening_zoom_ms = models.BigIntegerField(default=DEFAULT_OPENING_ZOOM_MS)
    hour_band_ms = models.BigIntegerField(default=DEFAULT_HOUR_BAND_MS)

    class Meta:
        unique_together = ('case', 'time_step')
        ordering = ['time_step']
        indexes = [
            models.Index(fields=['case', 'time_step']),
        ]

    def __str__(self):
        return f"{self.case}:{self.time_step}:{self.kind}"

    def as_window(self):
        """Shape the chart page already embeds, plus the two durations."""
        return {
            'min_t': self.min_t,
            'max_t': self.max_t,
            'check_boxes': 1 if self.kind == SELECT else 0,
            'instruction_set': self.kind,
            'opening_zoom_ms': self.opening_zoom_ms,
            'hour_band_ms': self.hour_band_ms,
        }


class Assignment(models.Model):
    """One case assigned to one participant, with a single completion flag."""
    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='assignments')
    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='assignments')
    completed = models.BooleanField(default=False)

    class Meta:
        unique_together = ('user', 'case')
        indexes = [
            models.Index(fields=['user', 'case']),
        ]

    def __str__(self):
        return f"{self.user}:{self.case.case_id}"


class Selection(models.Model):
    """One submission of selected row ids. Many rows per case and step are allowed."""
    id = models.AutoField(primary_key=True)
    study = models.ForeignKey(Study, on_delete=models.CASCADE, related_name='selections')
    user_id = models.CharField(max_length=100)
    case_id = models.CharField(max_length=100)
    time_step = models.PositiveIntegerField()
    selected_ids = models.JSONField(default=list)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['study', 'user_id', 'case_id', 'time_step']),
        ]

    def __str__(self):
        return f"{self.study.study_id}:{self.user_id}:{self.case_id}:{self.time_step}"

    def as_export(self):
        return {
            'user_id': self.user_id,
            'case_id': self.case_id,
            'time_step': self.time_step,
            'selected_ids': self.selected_ids,
        }


class Medication(models.Model):
    id = models.AutoField(primary_key=True)
    study = models.ForeignKey(Study, on_delete=models.CASCADE)
    medidx = models.CharField(max_length=100)
    display_name = models.CharField(max_length=200)
    original_name = models.TextField()
    med_route = models.CharField(max_length=100)

    class Meta:
        unique_together = ('study', 'medidx')
        indexes = [
            models.Index(fields=['study', 'medidx']),
        ]

    def __str__(self):
        return f"{self.study.study_id}:{self.medidx}"


class CaseMedication(models.Model):
    id = models.AutoField(primary_key=True)
    case = models.ForeignKey(Case, on_delete=models.CASCADE)
    medication = models.ForeignKey(Medication, on_delete=models.CASCADE)
    med_data = models.JSONField()
    y_axis_ranges = models.JSONField()

    def __str__(self):
        return f"{self.case}:{self.medication.medidx}"
