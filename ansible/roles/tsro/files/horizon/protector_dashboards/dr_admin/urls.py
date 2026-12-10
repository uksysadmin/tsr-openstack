"""
================================================================================
FILE: horizon-plugin/dashboards/dr_admin/urls.py
================================================================================
"""

# --- dashboards/dr_admin/urls.py ---
try:
    from django.conf.urls import url
except ImportError:
    from django.urls import re_path as url

from . import views

urlpatterns = [
    url(r'^$', views.IndexView.as_view(), name='index'),
    url(r'^register-site/$',
        views.RegisterSiteView.as_view(), name='register_site'),
    url(r'^site/(?P<site_id>[^/]+)/edit/$',
        views.EditSiteView.as_view(), name='edit_site'),
    url(r'^create-tenant-mapping/$',
        views.CreateTenantMappingView.as_view(), name='create_tenant_mapping'),
    url(r'^site/(?P<site_id>[^/]+)/failover/$',
        views.SiteFailoverView.as_view(), name='site_failover'),
    url(r'^failover-to-this-site/$',
        views.FailoverToThisSiteView.as_view(), name='failover_to_this_site'),
    url(r'^site-operations/(?P<operation_id>[^/]+)/$',
        views.SiteOperationDetailView.as_view(), name='site_operation_detail'),
    url(r'^replication-audit/$',
        views.ReplicationAuditView.as_view(), name='replication_audit'),
    url(r'^usage-report/download/$',
        views.DownloadUsageReportView.as_view(), name='download_usage_report'),
]
