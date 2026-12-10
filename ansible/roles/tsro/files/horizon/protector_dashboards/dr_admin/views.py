"""
================================================================================
FILE: horizon-plugin/dashboards/dr_admin/views.py
================================================================================
"""

# --- dashboards/dr_admin/views.py ---
import logging

try:
    from django.core.urlresolvers import reverse, reverse_lazy
except ImportError:
    from django.urls import reverse, reverse_lazy

from django.utils.translation import gettext_lazy as _

from horizon import exceptions
from horizon import tables
from horizon import views as horizon_views
from horizon import workflows

from protector_dashboards import protectormgr
from django import shortcuts
from django.http import HttpResponse

from .tables import (SitesTable, TenantMappingsTable, AllProtectionGroupsTable,
                     SiteOperationsTable, RecentOperationsTable,
                     UsageSummaryTable, StorageGroupsTable,
                     STORAGE_PAGE_SIZE, STORAGE_SCOPE_PARAM)
from .workflows import (RegisterSiteWorkflow, EditSiteWorkflow,
                        CreateTenantMappingWorkflow,
                        SiteFailoverWorkflow, FailoverToThisSiteWorkflow)

LOG = logging.getLogger(__name__)


class DictObject:
    """Wrapper to allow dict access as attributes for Horizon tables."""
    def __init__(self, d):
        self.__dict__.update(d)

    def get(self, key, default=None):
        return getattr(self, key, default)


class IndexView(tables.MultiTableView):
    """Admin overview: Sites + Tenant Mappings + All PGs + Site Operations."""
    table_classes = (SitesTable, TenantMappingsTable, AllProtectionGroupsTable,
                     SiteOperationsTable, RecentOperationsTable,
                     UsageSummaryTable, StorageGroupsTable)
    template_name = 'dr_admin/index.html'
    page_title = _("Site Recovery Administration")

    def post(self, request, *args, **kwargs):
        # A changed storage search goes back to its first page, keeping
        # the scope (ours / all) it was made in.
        table = self.get_tables().get('storage_groups')
        if table is not None and self.handle_server_filter(request, table):
            query = ("?%s=1" % STORAGE_SCOPE_PARAM
                     if request.GET.get(STORAGE_SCOPE_PARAM) else "")
            return shortcuts.redirect(request.path + query)
        return super().post(request, *args, **kwargs)

    # ── Storage: protection groups and pods on the arrays ─────────────

    @staticmethod
    def _storage_matches(sg, field, value):
        value = value.lower()
        if field == 'owner':
            hay = sg.get('owner_pg_name') or sg.get('owner_pg_id') or ''
        elif field in ('array', 'kind'):
            hay = sg.get(field) or ''
        else:
            hay = sg.get('name') or ''
        return value in str(hay).lower()

    def get_storage_groups_data(self):
        """One page of the arrays' storage, searched and scoped.

        The API returns everything on every array; Site Recovery's own
        (owned by a protection group, or orphaned) is shown unless the
        operator asks for all of it. Search and paging run here, over the
        whole list, so a search finds rows on any page.
        """
        table = self.get_tables()['storage_groups']
        self.update_server_filter_action(self.request, table)
        rows = self._get_storage_data().get('storage_groups') or []
        if not self.request.GET.get(STORAGE_SCOPE_PARAM):
            rows = [r for r in rows if r.get('ownership') != 'other']
        info = self.get_server_filter_info(self.request, table) or {}
        value = (info.get('value') or '').strip()
        if value:
            field = info.get('field') or 'name'
            rows = [r for r in rows
                    if self._storage_matches(r, field, value)]
        # Orphans first: they are what an administrator is looking for.
        order = {'orphan': 0, 'protector': 1, 'other': 2}
        rows.sort(key=lambda r: (order.get(r.get('ownership'), 3),
                                 r.get('owner_pg_name') or '',
                                 r.get('name') or '', r.get('array') or ''))
        ids = [r['id'] for r in rows]

        marker = self.request.GET.get(table._meta.pagination_param)
        prev = self.request.GET.get(table._meta.prev_pagination_param)
        if marker in ids:
            start = ids.index(marker) + 1
        elif prev in ids:
            start = max(0, ids.index(prev) - STORAGE_PAGE_SIZE)
        else:
            start = 0
        page = rows[start:start + STORAGE_PAGE_SIZE]
        self._storage_more = start + STORAGE_PAGE_SIZE < len(rows)
        self._storage_prev = start > 0
        return [DictObject(r) for r in page]

    def has_more_data(self, table):
        if table.name == 'storage_groups':
            return getattr(self, '_storage_more', False)
        return super().has_more_data(table)

    def has_prev_data(self, table):
        if table.name == 'storage_groups':
            return getattr(self, '_storage_prev', False)
        return super().has_prev_data(table)

    def _get_storage_data(self):
        if not hasattr(self, '_storage_data_cache'):
            try:
                self._storage_data_cache = protectormgr.storage_arrays(
                    self.request)
            except Exception:
                self._storage_data_cache = {}
        return self._storage_data_cache

    def _get_array_name_map(self):
        """Build IP → array name mapping from storage arrays data."""
        arrays = self._get_storage_data().get('arrays', [])
        return {a.get('management_ip', ''): a.get('name', '')
                for a in arrays if a.get('management_ip')}

    def _get_sites(self):
        if not hasattr(self, '_sites_cache'):
            try:
                self._sites_cache = protectormgr.site_list(self.request)
            except Exception:
                self._sites_cache = []
        return self._sites_cache

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        storage_data = self._get_storage_data()
        ctx['storage_arrays'] = storage_data.get('arrays', [])
        ctx['storage_connections'] = storage_data.get('connections', [])

        site_alerts = []
        sites = self._get_sites()
        if len(sites) < 2:
            site_alerts.append({
                'level': 'warning',
                'message': ('DR requires two registered sites (primary and '
                            'secondary). Register both sites to enable '
                            'failover operations.'),
            })
        local_site = protectormgr.site_local(self.request)
        if not local_site:
            site_alerts.append({
                'level': 'danger',
                'message': ('No local site detected. The local_site setting '
                            'in protector.conf must match the name of one of '
                            'the registered sites.'),
            })
        ctx['site_alerts'] = site_alerts
        return ctx

    def get_sites_data(self):
        return [DictObject(s) for s in self._get_sites()]

    def get_tenant_mappings_data(self):
        try:
            mappings = protectormgr.tenant_mapping_list(
                self.request, all_tenants=True)
            return [DictObject(m) for m in mappings]
        except Exception:
            return []

    def get_all_protection_groups_data(self):
        try:
            pgs = protectormgr.protection_group_list(
                self.request, all_projects=True)
            name_map = self._get_array_name_map()
            for pg in pgs:
                pair = pg.get('storage_array_pair')
                if pair and isinstance(pair, dict):
                    p_ip = pair.get('primary', '')
                    s_ip = pair.get('secondary', '')
                    pair['primary_name'] = name_map.get(p_ip, p_ip)
                    pair['secondary_name'] = name_map.get(s_ip, s_ip)
            return [DictObject(pg) for pg in pgs]
        except Exception:
            return []

    def get_site_operations_data(self):
        try:
            ops = protectormgr.site_operation_list(self.request, limit=20)
            return [DictObject(op) for op in ops]
        except Exception:
            return []

    def _get_pg_name_map(self):
        if not hasattr(self, '_pg_name_map_cache'):
            try:
                pgs = protectormgr.protection_group_list(
                    self.request, all_projects=True)
                self._pg_name_map_cache = {
                    pg['id']: pg.get('name', pg['id'][:8]) for pg in pgs}
            except Exception:
                self._pg_name_map_cache = {}
        return self._pg_name_map_cache

    def get_recent_operations_data(self):
        try:
            ops = protectormgr.operation_list(self.request)
            pg_names = self._get_pg_name_map()
            for op in ops:
                pg_id = op.get('protection_group_id', '')
                op['pg_name'] = pg_names.get(pg_id, pg_id[:8] if pg_id else '-')
            ops.sort(key=lambda o: o.get('started_at') or '', reverse=True)
            return [DictObject(op) for op in ops[:25]]
        except Exception:
            return []

    def get_usage_summary_data(self):
        try:
            data = protectormgr.usage_summary(self.request)
            tenants = data.get('usage_summary', {}).get('tenants', [])
            for i, t in enumerate(tenants):
                t.setdefault('id', t.get('tenant_id', str(i)))
                t.setdefault('tenant_name', t.get('tenant_id', ''))
            return [DictObject(t) for t in tenants]
        except Exception:
            return []


class RegisterSiteView(workflows.WorkflowView):
    workflow_class = RegisterSiteWorkflow
    template_name = 'dr_admin/sites.html'


class EditSiteView(workflows.WorkflowView):
    workflow_class = EditSiteWorkflow
    template_name = 'dr_admin/sites.html'

    def get_initial(self):
        site_id = self.kwargs.get('site_id')
        initial = {'site_id': site_id}
        try:
            site = protectormgr.site_get(self.request, site_id)
            for field in ('name', 'auth_url', 'description', 'status',
                          'service_username', 'service_user_id',
                          'service_project_name', 'service_user_domain_name',
                          'service_project_domain_name'):
                initial[field] = site.get(field, '')
        except Exception:
            pass
        return initial


class CreateTenantMappingView(workflows.WorkflowView):
    workflow_class = CreateTenantMappingWorkflow
    template_name = 'dr_admin/tenant_mappings.html'


class SiteFailoverView(workflows.WorkflowView):
    """Site-level failover workflow view."""
    workflow_class = SiteFailoverWorkflow
    template_name = 'dr_admin/site_failover.html'

    def get_initial(self):
        site_id = self.kwargs.get('site_id')
        initial = {'site_id': site_id}

        # Get site name for display
        try:
            site = protectormgr.site_get(self.request, site_id)
            initial['site_name'] = site.get('name', site_id)
        except Exception:
            initial['site_name'] = site_id

        return initial


class FailoverToThisSiteView(workflows.WorkflowView):
    """Simplified 'Failover to This Site' workflow view."""
    workflow_class = FailoverToThisSiteWorkflow
    template_name = 'dr_admin/failover_to_this_site.html'


class ReplicationAuditView(horizon_views.HorizonTemplateView):
    """Volumes the arrays replicate that no protection group accounts for.

    Its own page rather than a table on the index. The index is a
    MultiTableView that renders on every visit, and this probes the
    arrays live -- putting it there would talk to both FlashArrays every
    time an operator opened the DR Admin page.
    """
    template_name = 'dr_admin/replication_audit.html'
    page_title = _("Replication Audit")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            report = protectormgr.replication_audit(self.request)
        except Exception as ex:
            # No report at all. The template shows the error and no table,
            # because an empty table here would read as "nothing found".
            exceptions.handle(
                self.request,
                protectormgr.api_error_message(
                    ex, _("Could not run the replication audit.")))
            context['report'] = None
            return context

        context['report'] = report
        context['findings'] = report.get('findings') or []
        context['by_group'] = sorted(
            (report.get('by_storage_group') or {}).items())
        return context


class SiteOperationDetailView(horizon_views.HorizonTemplateView):
    """View details of a site operation including child operations."""
    template_name = 'dr_admin/site_operation_detail.html'
    page_title = _("Site Operation Details")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        operation_id = self.kwargs.get('operation_id')

        try:
            operation = protectormgr.site_operation_get(self.request, operation_id)
            context['operation'] = operation
            context['child_operations'] = operation.get('child_operations', [])
            context['error_summary'] = operation.get('error_summary', [])
        except Exception as ex:
            LOG.exception("Failed to get site operation: %s", ex)
            context['operation'] = None
            context['error'] = protectormgr.api_error_message(
                ex, _("Unable to load operation details."))

        return context


class DownloadUsageReportView(horizon_views.HorizonTemplateView):
    """Download usage report as PDF."""
    template_name = 'dr_admin/index.html'

    def get(self, request, *args, **kwargs):
        period = request.GET.get('period', 'monthly')
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')

        try:
            pdf_bytes = protectormgr.usage_report_download(
                request,
                period=period,
                start_date=start_date,
                end_date=end_date,
            )
            response = HttpResponse(pdf_bytes, content_type='application/pdf')
            response['Content-Disposition'] = (
                f'attachment; filename="trilio-usage-report-{period}.pdf"')
            return response
        except Exception as ex:
            LOG.exception("Failed to download usage report: %s", ex)
            from horizon import messages
            messages.error(request, protectormgr.api_error_message(
                ex, _("Unable to download usage report.")))
            return super().get(request, *args, **kwargs)
