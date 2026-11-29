"""
SEMRinterface/urls.py

Participant login, assigned cases, and the chart. Admin configuration is
under config/ and is not Django's /admin/ site.
"""
from django.urls import path, re_path

from . import config_views, health_check, views

urlpatterns = [
    path('health/', health_check.health_check, name='health_check'),
    path('api/health/', health_check.health_check, name='api_health'),

    path('login/', views.participant_login, name='participant_login'),
    path('logout/', views.participant_logout, name='participant_logout'),

    path('config/login/', config_views.admin_login, name='admin_login'),
    path('config/logout/', config_views.admin_logout, name='admin_logout'),
    path('config/', config_views.config_home, name='config_home'),
    re_path(r'^config/(?P<study_id>\w+)/$', config_views.config_study, name='config_study'),
    re_path(r'^config/(?P<study_id>\w+)/users/$', config_views.config_users, name='config_users'),
    re_path(
        r'^config/(?P<study_id>\w+)/users/(?P<user_id>\w+)/$',
        config_views.config_user,
        name='config_user',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/users/(?P<user_id>\w+)/password/$',
        config_views.config_user_password,
        name='config_user_password',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/users/(?P<user_id>\w+)/active/$',
        config_views.config_user_active,
        name='config_user_active',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/users/(?P<user_id>\w+)/assign/$',
        config_views.config_user_assign,
        name='config_user_assign',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/users/(?P<user_id>\w+)/unassign/$',
        config_views.config_user_unassign,
        name='config_user_unassign',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/users/(?P<user_id>\w+)/reset/$',
        config_views.config_user_reset,
        name='config_user_reset',
    ),
    re_path(r'^config/(?P<study_id>\w+)/cases/$', config_views.config_cases, name='config_cases'),
    re_path(
        r'^config/(?P<study_id>\w+)/cases/(?P<case_id>[a-zA-Z0-9_\-]+)/steps/$',
        config_views.config_steps,
        name='config_steps',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/cases/(?P<case_id>[a-zA-Z0-9_\-]+)/steps/add/$',
        config_views.config_step_add,
        name='config_step_add',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/cases/(?P<case_id>[a-zA-Z0-9_\-]+)/steps/(?P<time_step>\d+)/$',
        config_views.config_step_edit,
        name='config_step_edit',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/cases/(?P<case_id>[a-zA-Z0-9_\-]+)/steps/(?P<time_step>\d+)/delete/$',
        config_views.config_step_delete,
        name='config_step_delete',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/results/export/$',
        config_views.config_results_export,
        name='config_results_export',
    ),
    re_path(
        r'^config/(?P<study_id>\w+)/results/$',
        config_views.config_results,
        name='config_results',
    ),

    re_path(r'^casereset/$', views.case_reset, name='case_reset'),
    re_path(r'^markcomplete/$', views.mark_complete, name='mark_complete'),
    re_path(
        r'^markcompleteurl/(?P<study_id>\w+)/(?P<user_id>\w+)/(?P<case_id>[a-zA-Z0-9_\-]+)/$',
        views.mark_complete_url,
        name='mark_complete_url',
    ),
    re_path(
        r'^selected_items/(?P<study_id>\w+)/(?P<user_id>\w+)/(?P<case_id>[a-zA-Z0-9_\-]+)/$',
        views.save_selected_items,
        name='selected_items',
    ),

    re_path(r'^$', views.home, name='select_study'),
    re_path(r'^(?P<study_id>\w+)/$', views.select_user, name='select_user'),
    re_path(
        r'^(?P<study_id>\w+)/(?P<user_id>\w+)/$',
        views.select_case,
        name='select_case',
    ),
    re_path(
        r'^(?P<study_id>\w+)/(?P<user_id>\w+)/(?P<case_id>[a-zA-Z0-9_\-]+)/$',
        views.case_viewer,
        name='case_viewer',
    ),
    re_path(
        r'^(?P<study_id>\w+)/(?P<user_id>\w+)/(?P<case_id>[a-zA-Z0-9_\-]+)/(?P<time_step>\d+)/$',
        views.case_viewer,
        name='case_viewer_step',
    ),
]
