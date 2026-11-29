"""
Participant chart views.

Steps, assignments, completions, and selections come from SQLite.
Chart JSON is read from disk under BASE_DIR/resources.
"""
import json
import os.path

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template import loader
from django.views.decorators.csrf import ensure_csrf_cookie

from SEMRinterface.access import participant_required
from SEMRinterface.lab_settings import get_eye_tracking_mode, save_lab_settings
from SEMRinterface.models import Study, User, participant_username
from SEMRinterface.services import (
    INSTRUCTIONS,
    assignments_for,
    get_assignment,
    mark_case_complete,
    read_chart_bundle,
    reset_case,
    save_selection,
    step_windows,
)

# Patched by tests. Resolved from the project directory, not the process cwd.
dir_resources = os.path.join(settings.BASE_DIR, "resources")


def _participant_or_404(study_id, user_id):
    try:
        return User.objects.select_related('study').get(
            study__study_id=study_id,
            user_id=user_id,
        )
    except User.DoesNotExist:
        raise Http404("User not found")


def _require_assignment(user, case_id):
    assignment = get_assignment(user, case_id)
    if assignment is None:
        raise Http404("Case not found")
    return assignment


def _case_lists(user):
    rows = list(assignments_for(user))
    assigned = [row.case.case_id for row in rows]
    completed = [row.case.case_id for row in rows if row.completed]
    return assigned, completed


def _render(template_name, context, request):
    template = loader.get_template(template_name)
    return HttpResponse(template.render(context, request))


def home(request):
    """Authenticated landing. The open study/user picker is not served."""
    user = request.user
    if not user.is_authenticated:
        return redirect('participant_login')
    if user.is_staff and not user.is_participant:
        return redirect('config_home')
    if user.is_participant:
        return redirect(
            'select_case',
            study_id=user.study.study_id,
            user_id=user.user_id,
        )
    return redirect('participant_login')


@ensure_csrf_cookie
def participant_login(request):
    if request.user.is_authenticated and getattr(request.user, 'is_participant', False):
        return redirect(
            'select_case',
            study_id=request.user.study.study_id,
            user_id=request.user.user_id,
        )
    error = ''
    studies = Study.objects.order_by('study_id')
    if request.method == 'POST':
        study_id = (request.POST.get('study_id') or '').strip()
        user_id = (request.POST.get('user_id') or '').strip()
        password = request.POST.get('password') or ''
        user = None
        try:
            username = participant_username(study_id, user_id)
        except ValueError:
            username = ''
        if username:
            user = authenticate(request, username=username, password=password)
        if user is not None and user.is_participant and user.is_active:
            login(request, user)
            return redirect('select_case', study_id=study_id, user_id=user_id)
        error = 'Unknown study, user, or password.'
    return _render('SEMRinterface/participant_login.html', {
        'studies': studies,
        'error': error,
    }, request)


def participant_logout(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    logout(request)
    return redirect('participant_login')


def select_user(request, study_id):
    """Old user-picker URL. Participants go to their own case list."""
    if not request.user.is_authenticated:
        return redirect('participant_login')
    user = request.user
    if user.is_participant and user.study.study_id == study_id:
        return redirect('select_case', study_id=study_id, user_id=user.user_id)
    if user.is_staff and not user.is_participant:
        return redirect('config_study', study_id=study_id)
    raise Http404('Study not found')


@participant_required
@ensure_csrf_cookie
def select_case(request, study_id, user_id):
    participant = _participant_or_404(study_id, user_id)
    if request.method == 'POST':
        save_lab_settings(request, {
            'SEMR_EYE_TRACKING_MODE': request.POST.get('eye_tracking_mode') == '1',
        })
        return redirect('select_case', study_id=study_id, user_id=user_id)

    assigned, completed = _case_lists(participant)
    return _render('SEMRinterface/case_selection_screen.html', {
        'list_cases_assigned': assigned,
        'list_cases_completed': completed,
        'user_id': user_id,
        'study_id': study_id,
        'eye_tracking_mode': get_eye_tracking_mode(request),
    }, request)


@participant_required
def case_reset(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study_id = request.POST['study_id']
    user_id = request.POST['user_id']
    case_id = request.POST['case_id']
    participant = _participant_or_404(study_id, user_id)
    _require_assignment(participant, case_id)
    reset_case(participant, case_id)
    return redirect('select_case', study_id=study_id, user_id=user_id)


@participant_required
def mark_complete(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study_id = request.POST['study_id']
    user_id = request.POST['user_id']
    case_id = request.POST['case_id']
    participant = _participant_or_404(study_id, user_id)
    _require_assignment(participant, case_id)
    mark_case_complete(participant, case_id)
    return redirect('select_case', study_id=study_id, user_id=user_id)


@participant_required
def mark_complete_url(request, study_id, user_id, case_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    participant = _participant_or_404(study_id, user_id)
    _require_assignment(participant, case_id)
    mark_case_complete(participant, case_id)
    return redirect('select_case', study_id=study_id, user_id=user_id)


@participant_required
def save_selected_items(request, study_id, user_id, case_id):
    if request.META.get('HTTP_X_REQUESTED_WITH') != 'XMLHttpRequest':
        return HttpResponse("Not Ajax")
    if request.method != 'POST':
        return HttpResponse("not a POST. No action performed.")

    participant = _participant_or_404(study_id, user_id)
    _require_assignment(participant, case_id)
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

    save_selection(participant.study, user_id, case_id, time_step, selected_ids)
    return HttpResponse("Yes, AJAX!")


@participant_required
@ensure_csrf_cookie
def case_viewer(request, study_id, user_id, case_id, time_step=0):
    time_step = int(time_step)
    participant = _participant_or_404(study_id, user_id)
    _require_assignment(participant, case_id)
    windows = step_windows(study_id, case_id)
    if not windows or time_step < 0 or time_step >= len(windows):
        raise Http404("Step not found")
    try:
        bundle = read_chart_bundle(study_id, case_id, root=dir_resources)
    except (OSError, json.JSONDecodeError):
        raise Http404("Case not found")

    step = windows[time_step]
    return _render('SEMRinterface/case_viewer.html', {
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
    }, request)
