"""
SEMRinterface/views.py

Participant and chart views. Steps, assignments, completions, and selections
come from SQLite. Chart JSON is read from disk under BASE_DIR/resources.
"""
import json
import os.path

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.template import loader
from django.views.decorators.csrf import ensure_csrf_cookie

from SEMRinterface.lab_settings import get_eye_tracking_mode, save_lab_settings
from SEMRinterface.models import Study, User
from SEMRinterface.services import (
    INSTRUCTIONS,
    assignments_for,
    get_assignment,
    get_participant,
    list_study_ids,
    mark_case_complete,
    read_chart_bundle,
    reset_case,
    save_selection,
    step_windows,
)

# Patched by tests. Resolved from the project directory, not the process cwd.
dir_resources = os.path.join(settings.BASE_DIR, "resources")


def _study_or_404(study_id):
    try:
        return Study.objects.get(study_id=study_id)
    except Study.DoesNotExist:
        raise Http404("Study not found")


def _participant_or_404(study_id, user_id):
    try:
        return get_participant(study_id, user_id)
    except User.DoesNotExist:
        raise Http404("User not found")


def _case_lists(user):
    rows = list(assignments_for(user))
    assigned = [row.case.case_id for row in rows]
    completed = [row.case.case_id for row in rows if row.completed]
    return assigned, completed


@ensure_csrf_cookie
def select_study(request):
    if request.method == 'POST':
        save_lab_settings(request, {
            'SEMR_EYE_TRACKING_MODE': request.POST.get('eye_tracking_mode') == '1',
        })
        return redirect('select_study')

    template = loader.get_template('SEMRinterface/study_selection_screen.html')
    context_dict = {
        'list_study_id': list_study_ids(dir_resources),
        'eye_tracking_mode': get_eye_tracking_mode(request),
    }
    return HttpResponse(template.render(context_dict, request))


def select_user(request, study_id):
    study = _study_or_404(study_id)
    participants = User.objects.filter(study=study).exclude(user_id='').order_by('user_id')
    details = {}
    for participant in participants:
        assigned, completed = _case_lists(participant)
        details[participant.user_id] = {
            'last_accessed': participant.last_accessed,
            'cases_assigned': assigned,
            'cases_completed': completed,
        }
    template = loader.get_template('SEMRinterface/user_selection_screen.html')
    context_dict = {
        'dict_user_2_details': details,
        'study_id': study_id,
    }
    return HttpResponse(template.render(context_dict, request))


def select_case(request, study_id, user_id):
    participant = _participant_or_404(study_id, user_id)
    if request.method == 'POST':
        save_lab_settings(request, {
            'SEMR_EYE_TRACKING_MODE': request.POST.get('eye_tracking_mode') == '1',
        })
        return redirect('select_case', study_id=study_id, user_id=user_id)

    assigned, completed = _case_lists(participant)
    template = loader.get_template('SEMRinterface/case_selection_screen.html')
    context_dict = {
        'list_cases_assigned': assigned,
        'list_cases_completed': completed,
        'user_id': user_id,
        'study_id': study_id,
        'eye_tracking_mode': get_eye_tracking_mode(request),
    }
    return HttpResponse(template.render(context_dict, request))


def case_reset(request):
    message = " in case_reset "
    if request.method == 'GET':
        study_id = request.GET['study_id']
        user_id = request.GET['user_id']
        case_id = request.GET['case_id']
        participant = _participant_or_404(study_id, user_id)
        reset_case(participant, case_id)
        message = "case_reset = SUCCESS"
    else:
        message = "not a GET. No action performed."
    return HttpResponse(message)


def mark_complete(request):
    message = " in mark_complete "
    if request.method == 'GET':
        study_id = request.GET['study_id']
        user_id = request.GET['user_id']
        case_id = request.GET['case_id']
        participant = _participant_or_404(study_id, user_id)
        if mark_case_complete(participant, case_id):
            message = "mark_complete = SUCCESS"
        else:
            message = "mark_complete = SUCCESS"
    else:
        message = "not a GET. No action performed."
    return HttpResponse(message)


def mark_complete_url(request, study_id, user_id, case_id):
    participant = _participant_or_404(study_id, user_id)
    mark_case_complete(participant, case_id)
    return select_case(request, study_id, user_id)


def save_selected_items(request, study_id, user_id, case_id):
    if request.META.get('HTTP_X_REQUESTED_WITH') != 'XMLHttpRequest':
        return HttpResponse("Not Ajax")
    if request.method != 'POST':
        return HttpResponse("not a POST. No action performed.")

    participant = _participant_or_404(study_id, user_id)
    windows = step_windows(study_id, case_id)
    if windows is None:
        raise Http404("Case not found")
    try:
        time_step = int(request.POST.get('time_step', '1'))
    except (TypeError, ValueError):
        return HttpResponse("time_step is not an integer", status=400)
    if time_step < 0 or time_step >= len(windows):
        raise Http404("Step not found")
    if windows[time_step]['instruction_set'] != 'select':
        return HttpResponse("familiar step does not store selections")

    try:
        selected_ids = json.loads(request.POST.get('selected_ids') or 'null')
    except json.JSONDecodeError:
        return HttpResponse("selected_ids is not JSON", status=400)
    if not isinstance(selected_ids, list):
        return HttpResponse("selected_ids must be a list", status=400)

    if get_assignment(participant, case_id) is None:
        raise Http404("Case not found")
    save_selection(participant.study, user_id, case_id, time_step, selected_ids)
    return HttpResponse("Yes, AJAX!")


@ensure_csrf_cookie
def case_viewer(request, study_id, user_id, case_id, time_step=0):
    time_step = int(time_step)
    _participant_or_404(study_id, user_id)
    windows = step_windows(study_id, case_id)
    if not windows or time_step < 0 or time_step >= len(windows):
        raise Http404("Step not found")
    try:
        bundle = read_chart_bundle(study_id, case_id, root=dir_resources)
    except (OSError, json.JSONDecodeError):
        raise Http404("Case not found")

    step = windows[time_step]
    template = loader.get_template('SEMRinterface/case_viewer.html')
    context_dict = {
        'case_id': case_id,
        'user_id': user_id,
        'study_id': study_id,
        'time_step': time_step,
        'show_checkboxes': step['check_boxes'],
        'instructions': INSTRUCTIONS[step['instruction_set']],
        'dict_case_details': windows,
        'dict_data_layout': bundle['data_layout'],
        'dict_med_2_details': bundle['med_details'],
        'dict_variable_2_details': bundle['variable_details'],
        'dict_demographics': bundle['demographics'],
        'dict_medications': bundle['medications'],
        'dict_notes': bundle['notes'],
        'dict_observations': bundle['observations'],
        'list_1_2': [1, 2],
        'list_3_4_5_6': [3, 4, 5, 6],
        'eye_tracking_mode': get_eye_tracking_mode(request),
    }
    return HttpResponse(template.render(context_dict, request))
