
"""
================================================================================
FILE: horizon-plugin/dashboards/protection_groups/urls.py
================================================================================
"""

# --- dashboards/protection_groups/urls.py ---
try:
    from django.conf.urls import url
except ImportError:
    from django.urls import re_path as url

from . import views

urlpatterns = [
    url(r'^$', views.IndexView.as_view(), name='index'),
    url(r'^create/$', views.CreateView.as_view(), name='create'),
    # JSON endpoint for progress banner polling
    url(r'^operation-status/$',
        views.OperationStatusJsonView.as_view(), name='operation_status_json'),
    # Operation detail - must be before pg_id pattern to avoid conflict
    url(r'^operation/(?P<operation_id>[^/]+)/$',
        views.OperationDetailView.as_view(), name='operation_detail'),
    # Project-wide actions - before the pg_id pattern, which would
    # take their names for a group id
    url(r'^tenant_failover/$', views.TenantFailoverView.as_view(),
        name='tenant_failover'),
    url(r'^tenant_failback/$', views.TenantFailbackView.as_view(),
        name='tenant_failback'),
    url(r'^(?P<pg_id>[^/]+)/$', views.DetailView.as_view(), name='detail'),
    url(r'^(?P<pg_id>[^/]+)/health/$', views.HealthView.as_view(),
        name='health'),
    url(r'^(?P<pg_id>[^/]+)/failover/$',
        views.FailoverView.as_view(), name='failover'),
    url(r'^(?P<pg_id>[^/]+)/failback/$',
        views.FailbackView.as_view(), name='failback'),
    url(r'^(?P<pg_id>[^/]+)/add_member/$',
        views.AddMemberView.as_view(), name='add_member'),
    url(r'^(?P<pg_id>[^/]+)/edit_member/(?P<member_id>[^/]+)/$',
        views.EditMemberView.as_view(), name='edit_member'),
    url(r'^(?P<pg_id>[^/]+)/add_mapping/$',
        views.AddMappingView.as_view(), name='add_mapping'),
    url(r'^(?P<pg_id>[^/]+)/prepare_floating_ips/$',
        views.PrepareFloatingIPsView.as_view(), name='prepare_floating_ips'),
    url(r'^(?P<pg_id>[^/]+)/test_failover/$',
        views.TestFailoverView.as_view(), name='test_failover'),
    url(r'^(?P<pg_id>[^/]+)/test_cleanup/$',
        views.TestCleanupView.as_view(), name='test_cleanup'),
    url(r'^(?P<pg_id>[^/]+)/reconcile/$',
        views.ReconcileView.as_view(), name='reconcile'),
]

