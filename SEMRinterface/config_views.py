"""Admin configuration pages. Django /admin/ is not this UI."""

from django.contrib.auth import authenticate, login, logout
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template import loader
from django.http import HttpResponse
from django.views.decorators.csrf import ensure_csrf_cookie

from SEMRinterface.access import admin_required
from SEMRinterface.models import Study


def _render(template_name, context, request):
    template = loader.get_template(template_name)
    return HttpResponse(template.render(context, request))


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
    try:
        study = Study.objects.get(study_id=study_id)
    except Study.DoesNotExist:
        raise Http404('Study not found')
    return _render('SEMRinterface/config/study.html', {
        'study': study,
    }, request)
