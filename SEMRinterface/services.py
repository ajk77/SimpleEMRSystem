"""Data access for the Simple EMR System.

Chart JSON is read from disk. Users, assignments, steps, and selections
live in SQLite. This module does not write ``user_details.json``,
``case_details.json``, or ``stored_results.txt``.
"""

import json
import logging
import os
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import (
    DEFAULT_HOUR_BAND_MS,
    DEFAULT_OPENING_ZOOM_MS,
    FAMILIAR,
    SELECT,
    Assignment,
    Case,
    CaseStep,
    Selection,
    Study,
    User,
    participant_username,
)

logger = logging.getLogger(__name__)

RESOURCES_DIR = os.path.join(settings.BASE_DIR, "resources")

INSTRUCTIONS = {
    FAMILIAR: "Please use the available information to become familiar with this patient.",
    SELECT: "Please select the information you used when preparing to present this case.",
}


def resources_dir():
    return RESOURCES_DIR


def load_json(file_path):
    """Return parsed JSON, or None when the file is missing or invalid."""
    if not file_path or not os.path.exists(file_path):
        return None
    try:
        with open(file_path, 'r') as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        logger.warning("Failed to decode JSON at %s", file_path)
        return None


def list_study_ids(root=None):
    """Directory names under resources that contain ``_study``."""
    root = root or resources_dir()
    if not os.path.isdir(root):
        return []
    names = []
    for item in os.listdir(root):
        if '_study' in item and os.path.isdir(os.path.join(root, item)):
            names.append(item)
    names.sort()
    return names


def get_study_ids(resources_dir=None):
    """Compatibility name used by the importer and older tests."""
    return list_study_ids(resources_dir)


def _read_required(path):
    with open(path, 'r') as handle:
        return json.load(handle)


def read_chart_bundle(study_id, case_id, root=None):
    """Chart documents the viewer embeds. Files are the live source.

    Raises FileNotFoundError or json.JSONDecodeError when a document is missing.
    """
    root = root or resources_dir()
    study_dir = os.path.join(root, study_id)
    case_dir = os.path.join(study_dir, 'cases_all', case_id)
    return {
        'data_layout': _read_required(os.path.join(study_dir, 'data_layout.json')),
        'med_details': _read_required(os.path.join(study_dir, 'med_details.json')),
        'variable_details': _read_required(os.path.join(study_dir, 'variable_details.json')),
        'demographics': _read_required(os.path.join(case_dir, 'demographics.json')),
        'medications': _read_required(os.path.join(case_dir, 'medications.json')),
        'notes': _read_required(os.path.join(case_dir, 'note_panel_data.json')),
        'observations': _read_required(os.path.join(case_dir, 'observations.json')),
    }


def get_study(study_id):
    return Study.objects.get(study_id=study_id)


def get_participant(study_id, user_id):
    return User.objects.select_related('study').get(
        study__study_id=study_id,
        user_id=user_id,
    )


def step_windows(study_id, case_id):
    """Ordered windows for a case, or an empty list when the case has no steps."""
    try:
        case = Case.objects.get(study__study_id=study_id, case_id=case_id)
    except Case.DoesNotExist:
        return None
    return [step.as_window() for step in case.steps.all()]


def assignments_for(user):
    return (
        Assignment.objects.filter(user=user)
        .select_related('case')
        .order_by('id')
    )


def get_assignment(user, case_id):
    return (
        Assignment.objects.filter(user=user, case__case_id=case_id)
        .select_related('case')
        .first()
    )


def mark_case_complete(user, case_id):
    """Set the completion flag. A second call does not insert another row."""
    assignment = get_assignment(user, case_id)
    if assignment is None:
        return False
    if not assignment.completed:
        assignment.completed = True
        assignment.save(update_fields=['completed'])
    return True


def reset_case(user, case_id):
    """Clear the completion flag. Missing flags are a no-op, not an error."""
    assignment = get_assignment(user, case_id)
    if assignment is None or not assignment.completed:
        return False
    assignment.completed = False
    assignment.save(update_fields=['completed'])
    return True


def save_selection(study, user_id, case_id, time_step, selected_ids):
    return Selection.objects.create(
        study=study,
        user_id=user_id,
        case_id=case_id,
        time_step=time_step,
        selected_ids=selected_ids,
    )


def export_selections_jsonl(study):
    """One JSON object per line, in submission order.

    Keys match the historical ``stored_results.txt`` lines, with ``time_step``
    added. Imported lines keep the step index they were stored with.
    """
    lines = []
    rows = Selection.objects.filter(study=study).order_by('submitted_at', 'id')
    for row in rows:
        lines.append(json.dumps(row.as_export()))
    if not lines:
        return ''
    return '\n'.join(lines) + '\n'


def _as_ms(value, default):
    if value is None or value == '':
        return int(default)
    return int(value)


def _window_kind(window):
    kind = window.get('instruction_set')
    if kind in (FAMILIAR, SELECT):
        return kind
    return SELECT if window.get('check_boxes') else FAMILIAR


def _parse_last_accessed(value):
    if value is None:
        return None
    parsed = None
    if isinstance(value, str):
        parsed = parse_datetime(value)
    elif isinstance(value, (int, float)):
        parsed = datetime.fromtimestamp(value / 1000, tz=timezone.get_current_timezone())
    if parsed is not None and timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _import_steps(case, windows):
    if case.steps.exists():
        return
    if not windows:
        return
    for index, window in enumerate(windows):
        CaseStep.objects.create(
            case=case,
            time_step=index,
            min_t=_as_ms(window.get('min_t'), 0),
            max_t=_as_ms(window.get('max_t'), 0),
            kind=_window_kind(window),
            opening_zoom_ms=_as_ms(window.get('opening_zoom_ms'), DEFAULT_OPENING_ZOOM_MS),
            hour_band_ms=_as_ms(window.get('hour_band_ms'), DEFAULT_HOUR_BAND_MS),
        )


def _import_results(study, study_dir):
    if Selection.objects.filter(study=study).exists():
        return 0
    path = os.path.join(study_dir, 'stored_results.txt')
    if not os.path.isfile(path):
        return 0
    created = 0
    with open(path, 'r') as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("Skipping unreadable result line in %s", path)
                continue
            if not isinstance(obj, dict):
                continue
            time_step = obj.get('time_step', 1)
            if time_step is None:
                time_step = 1
            selected = obj.get('selected_ids', obj.get('selected_items', []))
            if not isinstance(selected, list):
                selected = []
            Selection.objects.create(
                study=study,
                user_id=str(obj.get('user_id', '')),
                case_id=str(obj.get('case_id', '')),
                time_step=int(time_step),
                selected_ids=selected,
            )
            created += 1
    return created


@transaction.atomic
def import_study(study_id, root=None, participant_password=None):
    """Import one study folder. Existing rows are left in place.

    A second run does not overwrite passwords, steps, assignments, or
    selections an admin has already changed. ``--reset`` on the management
    command deletes studies first when a clean copy is wanted.
    """
    root = root or resources_dir()
    study_dir = os.path.join(root, study_id)
    data_layout = load_json(os.path.join(study_dir, 'data_layout.json')) or {}
    variable_details = load_json(os.path.join(study_dir, 'variable_details.json')) or {}
    study, created = Study.objects.get_or_create(
        study_id=study_id,
        defaults={
            'data_layout': data_layout,
            'variable_details': variable_details,
        },
    )

    cases_dir = os.path.join(study_dir, 'cases_all')
    case_details = load_json(os.path.join(study_dir, 'case_details.json')) or {}
    if os.path.isdir(cases_dir):
        for case_id in sorted(os.listdir(cases_dir)):
            case_path = os.path.join(cases_dir, case_id)
            if not os.path.isdir(case_path):
                continue
            case, _case_created = Case.objects.get_or_create(study=study, case_id=case_id)
            windows = case_details.get(case_id, []) if isinstance(case_details, dict) else []
            if not isinstance(windows, list):
                windows = []
            _import_steps(case, windows)

    user_details = load_json(os.path.join(study_dir, 'user_details.json')) or {}
    if isinstance(user_details, dict):
        for user_id, payload in user_details.items():
            if not isinstance(payload, dict):
                payload = {}
            username = participant_username(study_id, user_id)
            user, user_created = User.objects.get_or_create(
                study=study,
                user_id=user_id,
                defaults={'username': username},
            )
            if user_created:
                if participant_password:
                    user.set_password(participant_password)
                else:
                    user.set_unusable_password()
                parsed = _parse_last_accessed(payload.get('last_accessed'))
                if parsed is not None:
                    user.last_accessed = parsed
                user.save()
                completed_ids = set(payload.get('cases_completed') or [])
                for case_id in payload.get('cases_assigned') or []:
                    case = Case.objects.filter(study=study, case_id=case_id).first()
                    if case is None:
                        logger.warning(
                            "Study %s user %s lists case %s, which has no folder",
                            study_id, user_id, case_id,
                        )
                        continue
                    Assignment.objects.get_or_create(
                        user=user,
                        case=case,
                        defaults={'completed': case_id in completed_ids},
                    )

    results = _import_results(study, study_dir)
    return {'study': study, 'created': created, 'results': results}


def import_resources(root=None, participant_password=None):
    """Import every ``*_study`` folder. Does not write the JSON files."""
    root = root or resources_dir()
    imported = []
    for study_id in list_study_ids(root):
        imported.append(import_study(
            study_id,
            root=root,
            participant_password=participant_password,
        ))
    return imported
