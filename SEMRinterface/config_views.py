"""Admin configuration pages. Django /admin/ is not this UI.

The screens talk about studies, users, cases, and steps. Saving a step
writes the range, kind, opening zoom, and hour band. The next chart page
load is what Highcharts reads.
"""

import re

from django.contrib.auth import authenticate, login, logout
from django.db.models import Max
from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template import loader
from django.views.decorators.csrf import ensure_csrf_cookie

from SEMRinterface.access import admin_required
from SEMRinterface.models import (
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
from SEMRinterface.services import export_selections_jsonl, reset_case


def _render(template_name, context, request):
    template = loader.get_template(template_name)
    return HttpResponse(template.render(context, request))


def _study_or_404(study_id):
    try:
        return Study.objects.get(study_id=study_id)
    except Study.DoesNotExist:
        raise Http404('Study not found')


def _participant_or_404(study, user_id):
    try:
        return User.objects.get(study=study, user_id=user_id)
    except User.DoesNotExist:
        raise Http404('User not found')


def _case_or_404(study, case_id):
    try:
        return Case.objects.get(study=study, case_id=case_id)
    except Case.DoesNotExist:
        raise Http404('Case not found')


def _parse_step(post):
    errors = []
    kind = (post.get('kind') or '').strip()
    if kind not in (FAMILIAR, SELECT):
        errors.append('Each step is familiar or select.')
    try:
        min_t = int(str(post.get('min_t', '')).strip())
        max_t = int(str(post.get('max_t', '')).strip())
        opening = str(post.get('opening_zoom_ms', '')).strip()
        band = str(post.get('hour_band_ms', '')).strip()
        opening_zoom_ms = int(opening) if opening else DEFAULT_OPENING_ZOOM_MS
        hour_band_ms = int(band) if band else DEFAULT_HOUR_BAND_MS
    except ValueError:
        errors.append('Times and durations are whole milliseconds.')
        return None, errors
    if min_t >= max_t:
        errors.append('min_t has to be earlier than max_t.')
    if opening_zoom_ms <= 0 or hour_band_ms <= 0:
        errors.append('Opening zoom and the hour band have to be positive.')
    if errors:
        return None, errors
    return {
        'kind': kind,
        'min_t': min_t,
        'max_t': max_t,
        'opening_zoom_ms': opening_zoom_ms,
        'hour_band_ms': hour_band_ms,
    }, []


@ensure_csrf_cookie
def admin_login(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect('config_home')
    error = ''
    if request.method == 'POST':
        username = (request.POST.get('username') or '').strip()
        password = request.POST.get('password') or ''
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_staff and user.is_active:
            login(request, user)
            return redirect('config_home')
        error = 'Unknown admin username or password.'
    return _render('SEMRinterface/config/login.html', {'error': error}, request)


def admin_logout(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    logout(request)
    return redirect('admin_login')


@admin_required
def config_home(request):
    return _render('SEMRinterface/config/home.html', {
        'studies': Study.objects.order_by('study_id'),
    }, request)


@admin_required
def config_study(request, study_id):
    study = _study_or_404(study_id)
    return _render('SEMRinterface/config/study.html', {'study': study}, request)


@admin_required
@ensure_csrf_cookie
def config_users(request, study_id):
    study = _study_or_404(study_id)
    error = ''
    if request.method == 'POST':
        user_id = (request.POST.get('user_id') or '').strip()
        password = request.POST.get('password') or ''
        if not re.fullmatch(r'\w+', user_id or ''):
            error = 'User id must be letters, digits, or underscore.'
        elif User.objects.filter(study=study, user_id=user_id).exists():
            error = 'That user id already exists in this study.'
        elif not password:
            error = 'Set a password.'
        else:
            user = User(
                study=study,
                user_id=user_id,
                username=participant_username(study.study_id, user_id),
            )
            user.set_password(password)
            user.save()
            return redirect('config_user', study_id=study.study_id, user_id=user_id)
    participants = User.objects.filter(study=study).exclude(user_id='').order_by('user_id')
    return _render('SEMRinterface/config/users.html', {
        'study': study,
        'participants': participants,
        'error': error,
    }, request)


@admin_required
@ensure_csrf_cookie
def config_user(request, study_id, user_id):
    study = _study_or_404(study_id)
    participant = _participant_or_404(study, user_id)
    assignments = (
        Assignment.objects.filter(user=participant)
        .select_related('case')
        .order_by('id')
    )
    assigned_ids = {row.case.case_id for row in assignments}
    assignable = [
        case for case in study.cases.order_by('case_id')
        if case.case_id not in assigned_ids and case.steps.exists()
    ]
    return _render('SEMRinterface/config/user_detail.html', {
        'study': study,
        'participant': participant,
        'assignments': assignments,
        'assignable': assignable,
        'error': request.GET.get('error', ''),
    }, request)


@admin_required
def config_user_password(request, study_id, user_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    participant = _participant_or_404(study, user_id)
    password = request.POST.get('password') or ''
    confirm = request.POST.get('confirm') or ''
    if not password or password != confirm:
        return redirect(
            f"{_user_url(study, participant)}?error=Enter+the+same+password+twice."
        )
    participant.set_password(password)
    participant.save(update_fields=['password'])
    return redirect('config_user', study_id=study.study_id, user_id=participant.user_id)


def _user_url(study, participant):
    from django.urls import reverse
    return reverse('config_user', args=[study.study_id, participant.user_id])


@admin_required
def config_user_active(request, study_id, user_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    participant = _participant_or_404(study, user_id)
    participant.is_active = request.POST.get('active') == '1'
    participant.save(update_fields=['is_active'])
    return redirect('config_user', study_id=study.study_id, user_id=participant.user_id)


@admin_required
def config_user_assign(request, study_id, user_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    participant = _participant_or_404(study, user_id)
    case = _case_or_404(study, request.POST.get('case_id', ''))
    if not case.steps.exists():
        return redirect(
            f"{_user_url(study, participant)}?error=Add+a+step+list+before+assigning+this+case."
        )
    Assignment.objects.get_or_create(user=participant, case=case)
    return redirect('config_user', study_id=study.study_id, user_id=participant.user_id)


@admin_required
def config_user_unassign(request, study_id, user_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    participant = _participant_or_404(study, user_id)
    Assignment.objects.filter(
        user=participant,
        case__case_id=request.POST.get('case_id', ''),
    ).delete()
    return redirect('config_user', study_id=study.study_id, user_id=participant.user_id)


@admin_required
def config_user_reset(request, study_id, user_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    participant = _participant_or_404(study, user_id)
    reset_case(participant, request.POST.get('case_id', ''))
    return redirect('config_user', study_id=study.study_id, user_id=participant.user_id)


@admin_required
def config_cases(request, study_id):
    study = _study_or_404(study_id)
    cases = []
    for case in study.cases.order_by('case_id'):
        cases.append({
            'case': case,
            'step_count': case.steps.count(),
            'assignable': case.steps.exists(),
        })
    return _render('SEMRinterface/config/cases.html', {
        'study': study,
        'cases': cases,
    }, request)


@admin_required
@ensure_csrf_cookie
def config_steps(request, study_id, case_id):
    study = _study_or_404(study_id)
    case = _case_or_404(study, case_id)
    return _render('SEMRinterface/config/steps.html', {
        'study': study,
        'case': case,
        'steps': case.steps.all(),
        'error': '',
        'default_zoom': DEFAULT_OPENING_ZOOM_MS,
        'default_band': DEFAULT_HOUR_BAND_MS,
    }, request)


@admin_required
def config_step_add(request, study_id, case_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    case = _case_or_404(study, case_id)
    parsed, errors = _parse_step(request.POST)
    if errors:
        return _render('SEMRinterface/config/steps.html', {
            'study': study,
            'case': case,
            'steps': case.steps.all(),
            'error': ' '.join(errors),
            'default_zoom': DEFAULT_OPENING_ZOOM_MS,
            'default_band': DEFAULT_HOUR_BAND_MS,
        }, request)
    current = case.steps.aggregate(max_step=Max('time_step'))['max_step']
    time_step = 0 if current is None else current + 1
    CaseStep.objects.create(case=case, time_step=time_step, **parsed)
    return redirect('config_steps', study_id=study.study_id, case_id=case.case_id)


@admin_required
def config_step_edit(request, study_id, case_id, time_step):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    case = _case_or_404(study, case_id)
    try:
        step = case.steps.get(time_step=int(time_step))
    except (CaseStep.DoesNotExist, ValueError):
        raise Http404('Step not found')
    parsed, errors = _parse_step(request.POST)
    if errors:
        return _render('SEMRinterface/config/steps.html', {
            'study': study,
            'case': case,
            'steps': case.steps.all(),
            'error': ' '.join(errors),
            'default_zoom': DEFAULT_OPENING_ZOOM_MS,
            'default_band': DEFAULT_HOUR_BAND_MS,
        }, request)
    for key, value in parsed.items():
        setattr(step, key, value)
    step.save()
    return redirect('config_steps', study_id=study.study_id, case_id=case.case_id)


@admin_required
def config_step_delete(request, study_id, case_id, time_step):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    study = _study_or_404(study_id)
    case = _case_or_404(study, case_id)
    case.steps.filter(time_step=int(time_step)).delete()
    for index, step in enumerate(case.steps.order_by('time_step')):
        if step.time_step != index:
            step.time_step = index
            step.save(update_fields=['time_step'])
    return redirect('config_steps', study_id=study.study_id, case_id=case.case_id)


@admin_required
def config_results(request, study_id):
    study = _study_or_404(study_id)
    rows = Selection.objects.filter(study=study).order_by('submitted_at', 'id')
    return _render('SEMRinterface/config/results.html', {
        'study': study,
        'rows': rows,
    }, request)


@admin_required
def config_results_export(request, study_id):
    study = _study_or_404(study_id)
    body = export_selections_jsonl(study)
    response = HttpResponse(body, content_type='text/plain; charset=utf-8')
    response['Content-Disposition'] = (
        f'attachment; filename="{study.study_id}-selections.jsonl"'
    )
    return response
