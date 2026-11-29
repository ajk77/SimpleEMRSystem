"""Login checks for participant chart pages and admin configuration pages."""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponseForbidden
from django.urls import reverse


def participant_required(view):
    """The signed-in participant must match the study and user in the request."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(
                request.get_full_path(),
                login_url=reverse('participant_login'),
            )
        if not getattr(user, 'is_participant', False):
            return HttpResponseForbidden('Sign in with a participant account.')
        study_id = kwargs.get('study_id') or request.POST.get('study_id') or request.GET.get('study_id')
        user_id = kwargs.get('user_id') or request.POST.get('user_id') or request.GET.get('user_id')
        if study_id and user.study.study_id != study_id:
            raise Http404('Study not found')
        if user_id and user.user_id != user_id:
            raise Http404('User not found')
        return view(request, *args, **kwargs)

    return wrapped


def admin_required(view):
    """Staff accounts only. Participants are not sent into configuration."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(
                request.get_full_path(),
                login_url=reverse('admin_login'),
            )
        if not user.is_staff:
            return HttpResponseForbidden('Configuration is for admin accounts.')
        return view(request, *args, **kwargs)

    return wrapped
