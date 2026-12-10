"""
================================================================================
FILE: horizon-plugin/dashboards/protection_groups/views.py
================================================================================
"""

# --- dashboards/protection_groups/views.py ---
import json
import logging

try:
    from django.core.urlresolvers import reverse, reverse_lazy
except ImportError:
    from django.urls import reverse, reverse_lazy

from django.utils.translation import gettext_lazy as _

from django import shortcuts
from django.contrib import messages as django_messages
from django.views import generic
from django.http import JsonResponse

from horizon import exceptions
from horizon import messages
from horizon import tables
from horizon import workflows
from horizon.utils import http as http_utils

from protector_dashboards import protectormgr
from protector_dashboards.protection_groups import progress


class DictObject:
    """Wrapper to allow dict access as attributes for Horizon tables."""
    def __init__(self, d):
        self.__dict__.update(d)

    def get(self, key, default=None):
        return getattr(self, key, default)
from .tables import (
    ProtectionGroupsTable,
    MembersTable,
    ResourceMappingsTable,
    OperationsTable,
    RecoveryPointsTable,
)
from .workflows import (
    CreateProtectionGroup as CreatePGWorkflow,
    FailoverWorkflow,
    FailbackWorkflow,
    AddMemberWorkflow,
    EditMemberWorkflow,
    AddMappingWorkflow,
    PrepareFloatingIPsWorkflow,
    TenantFailbackWorkflow,
    TenantFailoverWorkflow,
    TestFailoverWorkflow,
    TestCleanupWorkflow,
    ReconcileWorkflow,
)

LOG = logging.getLogger(__name__)


def own_tenant_mappings(mappings, project_id):
    """The pairings that belong to *project_id*, newest first.

    The API already scopes a tenant's listing to its own project, so this
    normally changes nothing. It matters for the one token that sees more:
    a site admin browsing the project panel would otherwise be shown every
    tenant's pairing under a heading that says "this project".

    A mapping with no local_tenant_id is dropped rather than shown: an
    unattributable pairing is not this project's by default.
    """
    if not project_id:
        return []
    return [m for m in (mappings or [])
            if m.get('local_tenant_id') == project_id]


def _interrupted_context(request, pg):
    """What the detail page says about an interrupted failover/failback.

    The message, plus -- on the site it is resumed from -- the link that
    resumes it, so the page that explains the problem also solves it.
    """
    op = pg.get('interrupted_operation')
    if not isinstance(op, dict):
        return None
    ctx = {'message': op.get('message'),
           'operation_type': op.get('operation_type'),
           'error_message': op.get('error_message'),
           'resume_url': None}
    try:
        local = protectormgr.site_local(request) or {}
        if local.get('id') and local.get('id') == op.get('resume_site_id'):
            ctx['resume_url'] = reverse(
                'horizon:project:protection_groups:%s'
                % op.get('operation_type'), args=[pg.id])
    except Exception as ex:
        LOG.debug("Could not tell whether %s resumes here: %s", pg.id, ex)
    return ctx


class IndexView(tables.DataTableView):
    """Main listing of all protection groups for the tenant."""
    table_class = ProtectionGroupsTable
    template_name = 'protection_groups/index.html'
    page_title = _("Protection Groups")

    def get_data(self):
        try:
            pgs = protectormgr.protection_group_list(self.request)
            running = progress.running_operations(self.request)
            result = []
            for pg in pgs:
                pg['progress_cell'] = progress.progress_cell(
                    self.request, pg['id'], running.get(pg['id']),
                    None if pg['id'] in running
                    else progress.finished_for(self.request, pg['id']))
                pg['failover_readiness'] = ''
                pg['network_readiness'] = ''
                pg['volume_readiness'] = ''
                interrupted = pg.get('interrupted_operation')
                if interrupted:
                    # Said where the operator looks first, and in a
                    # sentence: an interrupted failover is a group in
                    # 'error' that nothing else on this page explains.
                    messages.warning(self.request, '%s: %s' % (
                        pg.get('name'), interrupted.get('message')))
                try:
                    health = protectormgr.replication_health(
                        self.request, pg['id'])
                    validation = health.get('failover_validation', {})
                    report = health.get('health_report', {})
                    if validation.get('can_failover'):
                        lag = report.get('lag', {})
                        lag_s = lag.get('lag_seconds', 0) or 0
                        pg['failover_readiness'] = 'Ready (%ds lag)' % lag_s
                    else:
                        pg['failover_readiness'] = 'Not Ready'
                    # Storage can be perfectly in sync while the target has
                    # no network to recover onto. Same call, separate answer.
                    pg['network_readiness'] = _network_cell(
                        health.get('network_health'))
                except Exception:
                    pg['failover_readiness'] = 'Unknown'
                    pg['network_readiness'] = 'Unknown'
                if interrupted:
                    pg['failover_readiness'] = _(
                        'Interrupted: resume the %(op)s on %(site)s') % {
                        'op': interrupted.get('operation_type'),
                        'site': interrupted.get('resume_site_name')}
                # Volume coverage lives on the group detail (pg show), a
                # separate call -- so a failure reading it does not blank the
                # readiness cells above, and vice versa. A volume attached to a
                # member but not replicating is lost on failover, so it earns
                # its own column beside the network one.
                try:
                    detail = protectormgr.protection_group_get(
                        self.request, pg['id'])
                    pg['volume_readiness'] = _coverage_cell(
                        detail.get('replication_coverage'))
                except Exception:
                    pg['volume_readiness'] = 'Unknown'
                result.append(DictObject(pg))
            return result
        except Exception:
            msg = _('Unable to retrieve protection groups.')
            exceptions.handle(self.request, msg)
            return []

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        # Inject pending-operation progress banner
        pending = self.request.session.get('dr_pending_operation')
        if pending:
            op_id = pending.get('operation_id') or pending.get('id')
            if not op_id:
                del self.request.session['dr_pending_operation']
                pending = None
            else:
                try:
                    operation = protectormgr.operation_get(self.request, op_id)
                    status = operation.get('status') if isinstance(operation, dict) \
                        else getattr(operation, 'status', None)

                    if status in ('completed', 'failed', 'cancelled'):
                        del self.request.session['dr_pending_operation']
                        pending = None
                    else:
                        pending['status'] = status
                        pending['operation_id'] = op_id
                        pending['progress'] = (
                            operation.get('progress')
                            if isinstance(operation, dict)
                            else getattr(operation, 'progress', None)
                        )
                except Exception as exc:
                    LOG.warning("Could not fetch pending operation %s: %s", op_id, exc)
                    del self.request.session['dr_pending_operation']
                    pending = None

        ctx['pending_operation'] = pending
        # After the table, which read the same record for its Progress
        # cells: banner() drops it once every operation has finished.
        ctx['tenant_banner'] = progress.banner(self.request)
        # The same sentence as the banner's, for its script to refill.
        ctx['tenant_counts_template'] = json.dumps(str(progress.COUNTS))
        ctx['tenant_mappings'] = self._tenant_mappings()
        return ctx

    def _tenant_mappings(self):
        """This project's recovery pairings, for the panel above the table.

        Read-only and advisory. A project cannot create its own pairing --
        that is reserved to dr_site_admin, because the mapping names a
        project on the peer site that the request cannot prove the caller
        owns -- but it needs to know whether one exists, since a protection
        group can only recover to a site this project is paired with.

        Returns None when the listing could not be fetched, which leaves
        the panel out entirely: this is a sidebar on someone else's page,
        and it should not raise a second error banner on a page whose own
        table has already failed.
        """
        try:
            mappings = protectormgr.tenant_mapping_list(self.request)
        except Exception as exc:
            LOG.warning("Could not list tenant mappings: %s", exc)
            return None
        return own_tenant_mappings(
            mappings, getattr(self.request.user, 'project_id', None))


def place_members_on_this_site(request, pg, members):
    """Which copy of each member VM this site has, and its floating IPs.

    A member record names both copies (primary_site_instance_id,
    secondary_site_instance_id) but instance_id is the primary's, so on
    the DR site after a failover the table showed -- and linked to -- a VM
    that is not on this site, with the primary's floating IP rather than
    the DR address the recovered VM actually has. Each member gains:

      here_instance_id   the copy on this site, or None
      here_floating_ips  that copy's floating IPs, live from this site;
                         with no copy here, the captured (primary)
                         addresses, saying which site they are on
      here_unplaced      set when this site could not be identified: the
                         primary's copy, named as such -- never presented
                         as if it were on this site
    """
    local = (protectormgr.site_local(request) or {}).get('id')
    if local and local == pg.get('secondary_site_id'):
        here, there = 'secondary', pg.get('primary_site_name')
    elif local and local == pg.get('primary_site_id'):
        here, there = 'primary', pg.get('secondary_site_name')
    else:
        # Unknown site: showing the primary's copy as this site's would put
        # the wrong VM -- and the wrong floating IP -- on the DR site's page.
        primary = pg.get('primary_site_name') or _("the primary site")
        for m in members:
            captured = ", ".join(f.get('address', '') for f in
                                 (m.get('floating_ips') or [])
                                 if isinstance(f, dict))
            m['here_instance_id'] = None
            m['here_elsewhere'] = None
            m['here_unplaced'] = {
                'id': (m.get('primary_site_instance_id')
                       or m.get('instance_id') or "-"),
                'site': primary}
            m['here_floating_ips'] = (
                _("%(fips)s (on %(site)s)") % {'fips': captured,
                                               'site': primary}
                if captured else "-")
        return
    # The DR copy is real only while the group runs here: after a failback
    # secondary_site_instance_id still names the deleted DR VMs.
    dr_copy_live = (here == 'secondary'
                    and pg.get('current_primary_site_id') == local)
    live = protectormgr.local_floating_ips_by_instance(request)
    for m in members:
        if here == 'secondary':
            here_id = (m.get('secondary_site_instance_id')
                       if dr_copy_live else None)
        else:
            here_id = m.get('primary_site_instance_id') or m.get('instance_id')
        captured = ", ".join(f.get('address', '') for f in
                             (m.get('floating_ips') or [])
                             if isinstance(f, dict))
        if here_id and live is not None:
            fips = ", ".join(sorted(live.get(here_id, [])))
        elif here_id:
            fips = captured  # could not ask Neutron; the captured ones
        else:
            fips = (_("%(fips)s (on %(site)s)") % {'fips': captured,
                                                    'site': there}
                    if captured else "")
        m['here_instance_id'] = here_id
        m['here_floating_ips'] = fips or "-"
        m['here_elsewhere'] = None if here_id else there


class DetailView(tables.MultiTableView):
    """
    PG detail page with three sub-tables:
    Members, Resource Mappings, Operations History.

    Mirrors Trilio's workload detail page which shows
    snapshots + restores in a MultiTableView.
    """
    table_classes = (MembersTable, RecoveryPointsTable, ResourceMappingsTable,
                      OperationsTable)
    template_name = 'protection_groups/detail.html'
    page_title = _("Protection Group Details")
    failure_url = reverse_lazy('horizon:project:protection_groups:index')

    def get_members_data(self):
        pg = self._get_data()
        try:
            members = protectormgr.member_list(self.request, pg.id)
        except Exception:
            return []
        place_members_on_this_site(self.request, pg, members)
        return [DictObject(m) for m in members]

    def get_resource_mappings_data(self):
        pg = self._get_data()
        try:
            mappings = protectormgr.mapping_list(self.request, pg.id)
            return [DictObject(m) for m in mappings]
        except Exception:
            return []

    def get_recovery_points_data(self):
        pg = self._get_data()
        try:
            result = protectormgr.recovery_points(self.request, pg.id)
            points = result.get('recovery_points', [])
            for rp in points:
                if not rp.get('id'):
                    rp['id'] = rp.get('name', '')
            return [DictObject(rp) for rp in points]
        except Exception:
            return []

    def get_operations_data(self):
        pg = self._get_data()
        try:
            ops = protectormgr.operation_list(self.request, pg_id=pg.id)
            # Limit to most recent 10 operations for the detail page
            return [DictObject(o) for o in ops[:10]]
        except Exception:
            return []

    def _get_data(self):
        if not hasattr(self, "_pg"):
            pg_id = self.kwargs['pg_id']
            try:
                pg = protectormgr.protection_group_get(self.request, pg_id)
                self._pg = DictObject(pg)
            except Exception:
                msg = _('Unable to retrieve protection group "%s".') % pg_id
                exceptions.handle(self.request, msg,
                                  redirect=self.failure_url)
        return self._pg

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pg = self._get_data()
        context["protection_group"] = pg
        context["interrupted"] = _interrupted_context(self.request, pg)
        # The health panel is loaded after the page (HealthView): its live
        # probe of the DR site takes seconds.
        context["health_url"] = reverse(
            'horizon:project:protection_groups:health', args=[pg.id])
        return context


class HealthView(generic.View):
    """The replication health panel of one group, as an HTML fragment.

    The detail page fetches it once it has rendered. With probe=true it
    asks the DR site, live, what a failover would find there -- seconds
    the rest of the page no longer waits for.
    """

    def get(self, request, pg_id):
        try:
            pg = DictObject(protectormgr.protection_group_get(request, pg_id))
        except Exception:
            LOG.exception("Health panel: cannot read protection group %s",
                          pg_id)
            return shortcuts.render(request,
                                    'protection_groups/_health.html',
                                    {'health_summary': None})
        try:
            # Live probe: this panel shows one group, and Failover
            # Validation should reflect what a failover would find on the
            # DR site now, floating IPs included.
            health = protectormgr.replication_health(request, pg.id,
                                                     probe=True)
        except Exception as ex:
            LOG.warning("Could not fetch replication health for PG %s: %s",
                        pg.id, ex)
            health = None
        context = health_context(pg, health) if health else {
            'health_summary': None}
        context['protection_group'] = pg
        return shortcuts.render(request, 'protection_groups/_health.html',
                                context)


def health_context(pg, health_data):
    """Template context for the replication health panel (_health.html).

    Shared by the panel's own view, which the detail page loads after it
    renders: the live probe of the DR site behind it takes seconds, and
    the page should not wait for it.
    """
    context = {}
    if health_data:
        context["replication_health"] = health_data
        # Extract key metrics for easy template access
        health_report = health_data.get('health_report', {})
        context["health_summary"] = {
            'failover_ready': health_report.get('failover_ready', False),
            'failover_ready_reason': health_report.get('failover_ready_reason', 'Unknown'),
            'data_at_risk_seconds': health_report.get('data_at_risk_seconds', 0),
            'replication_type': health_report.get('replication_type', pg.get('replication_type', 'unknown')),
        }
        # Link status
        link = health_report.get('link', {})
        context["link_status"] = {
            'connected': link.get('connected', False),
            'status': link.get('status', 'unknown'),
            'direction': link.get('direction', 'unknown'),
        }
        # Sync status (for sync replication)
        sync = health_report.get('sync_status', {})
        context["sync_status"] = {
            'in_sync': sync.get('in_sync', False),
            'progress_pct': sync.get('sync_progress_pct', 0),
        }
        # Lag metrics
        lag = health_report.get('lag', {})
        context["lag_metrics"] = {
            'lag_seconds': lag.get('lag_seconds', 0),
            'lag_bytes': lag.get('lag_bytes'),
            'rpo_compliant': lag.get('rpo_compliant', True),
            'rpo_target_seconds': lag.get('rpo_target_seconds', 0),
            'trend': lag.get('trend', 'stable'),
        }
        # Recovery points summary (for async replication)
        rp = health_report.get('recovery_points', {})
        context["recovery_points_summary"] = {
            'total_count': rp.get('total_count', 0),
            'replicated_count': rp.get('replicated_count', 0),
            'missed_in_24h': rp.get('snapshots_missed_24h', 0),
        }
        # Transfer performance
        transfer = health_report.get('transfer', {})
        throughput = transfer.get('throughput_bytes_per_sec') or 0
        context["transfer_metrics"] = {
            'throughput_mbps': round(throughput / 1024 / 1024, 2),
            'keeping_up': transfer.get('keeping_up', True),
        }
        # Failover validation
        context["failover_validation"] = health_data.get('failover_validation', {})
        context["floating_ip_readiness"] = health_data.get('floating_ip_readiness')

        # Storage configuration from Pure arrays
        storage_config = health_data.get('storage_config')
        if storage_config:
            if storage_config.get('type') == 'active_dr':
                context["storage_config"] = storage_config
                context["activedr_storage"] = {
                    'base_pod_name': storage_config.get('base_pod_name'),
                    'source_pod': storage_config.get('source_pod', {}),
                    'target_pod': storage_config.get('target_pod', {}),
                    'replica_link': storage_config.get('replica_link', {}),
                    'volume_count': storage_config.get('volume_count', 0),
                    'volumes': storage_config.get('volumes', []),
                }
            else:
                repl_sched = storage_config.get('replication_schedule', {})
                snap_sched = storage_config.get('snapshot_schedule', {})
                source_ret = storage_config.get('source_retention', {})
                target_ret = storage_config.get('target_retention', {})
                context["storage_config"] = {
                    'pure_pg_name': storage_config.get('pure_pg_name'),
                    'replication_enabled': repl_sched.get('enabled', False),
                    'replication_frequency': repl_sched.get('frequency_seconds', 0),
                    'snapshot_enabled': snap_sched.get('enabled', False),
                    'snapshot_frequency': snap_sched.get('frequency_seconds', 0),
                    'snapshot_count': storage_config.get('snapshot_count', 0),
                    'volume_count': storage_config.get('volume_count', 0),
                    'volumes': storage_config.get('volumes', []),
                    'source_retention_all_for': source_ret.get('all_for_seconds', 0),
                    'source_retention_days': source_ret.get('days', 0),
                    'source_retention_per_day': source_ret.get('per_day', 0),
                    'target_retention_all_for': target_ret.get('all_for_seconds', 0),
                    'target_retention_days': target_ret.get('days', 0),
                    'target_retention_per_day': target_ret.get('per_day', 0),
                }
                context["activedr_storage"] = None
        else:
            context["storage_config"] = None
            context["activedr_storage"] = None
    else:
        context["replication_health"] = None
        context["health_summary"] = None
        context["storage_config"] = None
        context["activedr_storage"] = None

    return context


class CreateView(workflows.WorkflowView):
    workflow_class = CreatePGWorkflow
    template_name = 'protection_groups/create.html'


class FailoverView(workflows.WorkflowView):
    workflow_class = FailoverWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        return {'pg_id': self.kwargs['pg_id']}


class FailbackView(workflows.WorkflowView):
    workflow_class = FailbackWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        return {'pg_id': self.kwargs['pg_id']}


class AddMemberView(workflows.WorkflowView):
    workflow_class = AddMemberWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        return {'pg_id': self.kwargs['pg_id']}


class EditMemberView(workflows.WorkflowView):
    workflow_class = EditMemberWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        pg_id = self.kwargs['pg_id']
        member_id = self.kwargs['member_id']
        initial = {'pg_id': pg_id, 'member_id': member_id}
        try:
            members = protectormgr.member_list(self.request, pg_id)
            for m in members:
                if m.get('id') == member_id:
                    initial['instance_name'] = m.get('instance_name', '')
                    initial['boot_order'] = m.get('boot_order', 0)
                    break
        except Exception:
            pass
        return initial


class AddMappingView(workflows.WorkflowView):
    workflow_class = AddMappingWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        return {'pg_id': self.kwargs['pg_id']}


class PrepareFloatingIPsView(workflows.WorkflowView):
    """Prepare DR floating IPs, then say what was done.

    In the dashboard (an AJAX modal) a submit that would redirect is
    answered with a result dialog instead -- the addresses allocated and
    mapped, those skipped and why, and whether the group was synced -- so
    the operator is not left to work out what changed. Closing it reloads
    the group page. Without JavaScript the usual redirect and messages
    apply.
    """
    workflow_class = PrepareFloatingIPsWorkflow
    template_name = 'protection_groups/prepare_floating_ips.html'
    ajax_template_name = 'protection_groups/_prepare_floating_ips.html'
    result_template_name = 'protection_groups/_prepare_floating_ips_result.html'

    def get_initial(self):
        return {'pg_id': self.kwargs['pg_id']}

    def get_workflow(self):
        self._workflow = super().get_workflow()
        return self._workflow

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        workflow = getattr(self, '_workflow', None)
        if (not http_utils.is_ajax(request) or workflow is None
                or response.status_code not in (301, 302)):
            # Validation errors re-render the form; leave those alone.
            return response
        # The dialog says it all; the same text as toasts would only
        # repeat it. An AJAX request queues them on request.horizon (sent
        # as a response header), anything else in the session.
        queued = getattr(request, 'horizon', {}).get('async_messages', [])
        notes = [msg for _tag, msg, _extra in queued]
        del queued[:]
        notes += [str(m) for m in django_messages.get_messages(request)]
        res = getattr(workflow, 'result', None)
        pg_id = self.kwargs['pg_id']
        context = {
            'hide': True,
            'modal_id': 'prepare_floating_ips_result',
            'group_url': reverse('horizon:project:protection_groups:detail',
                                 args=[pg_id]),
            'failed': res is None,
            # The generic failure banner adds nothing beside the error.
            'errors': ([n for n in notes
                        if n != str(workflow.failure_message)]
                       if res is None else []),
            'prepared': (res or {}).get('prepared') or [],
            'already_mapped': (res or {}).get('already_mapped') or [],
            'skipped': (res or {}).get('skipped') or [],
            'message': (res or {}).get('message'),
            'synced': getattr(workflow, 'synced', None),
            'sync_error': getattr(workflow, 'sync_error', None),
        }
        return shortcuts.render(request, self.result_template_name, context)


class _TenantOperationView(workflows.WorkflowView):
    """Project Failover / Failback, then what was started.

    In the dashboard (an AJAX modal) a submit that would redirect is
    answered with a result dialog -- each group started with its
    operation, each not started with why, and each skipped -- instead of a
    pile of toasts. Closing it reloads the group list, where every row
    follows its own operation. Without JavaScript the usual redirect and
    messages apply.
    """
    template_name = 'protection_groups/tenant_operation.html'
    ajax_template_name = 'protection_groups/_tenant_operation.html'
    result_template_name = 'protection_groups/_tenant_operation_result.html'

    def get_workflow(self):
        self._workflow = super().get_workflow()
        return self._workflow

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        workflow = getattr(self, '_workflow', None)
        if (not http_utils.is_ajax(request) or workflow is None
                or response.status_code not in (301, 302)):
            # Validation errors re-render the form; leave those alone.
            return response
        # The dialog says it all; drop the toasts that would repeat it.
        queued = getattr(request, 'horizon', {}).get('async_messages', [])
        notes = [msg for _tag, msg, _extra in queued]
        del queued[:]
        notes += [str(m) for m in django_messages.get_messages(request)]
        res = getattr(workflow, 'result', None) or {}
        started = []
        for s in res.get('started') or []:
            s = dict(s)
            if s.get('operation_id'):
                s['url'] = reverse(
                    'horizon:project:protection_groups:operation_detail',
                    args=[s['operation_id']])
            started.append(s)
        context = {
            'hide': True,
            'modal_id': f'tenant_{workflow.action}_result',
            'action': workflow.action,
            'index_url': reverse('horizon:project:protection_groups:index'),
            'started': started,
            'not_started': res.get('not_started') or [],
            'skipped': res.get('skipped') or [],
            # An error before anything was tried (no result at all).
            'errors': ([n for n in notes
                        if n != str(workflow.failure_message)]
                       if not res else []),
        }
        return shortcuts.render(request, self.result_template_name, context)


class TenantFailoverView(_TenantOperationView):
    workflow_class = TenantFailoverWorkflow


class TenantFailbackView(_TenantOperationView):
    workflow_class = TenantFailbackWorkflow


class TestFailoverView(workflows.WorkflowView):
    workflow_class = TestFailoverWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        return {'pg_id': self.kwargs['pg_id']}


class TestCleanupView(workflows.WorkflowView):
    workflow_class = TestCleanupWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        pg_id = self.kwargs['pg_id']
        initial = {'pg_id': pg_id}
        try:
            ops = protectormgr.operation_list(self.request, pg_id=pg_id)
            for op in ops:
                op_type = (op.get('operation_type') or '').lower()
                op_status = (op.get('status') or '').lower()
                if op_type == 'test_failover' and op_status in ('completed', 'partial_success', 'failed'):
                    op_detail = protectormgr.operation_get(self.request, op['id'])
                    result_data = op_detail.get('result_data', {})
                    if isinstance(result_data, str):
                        import json
                        result_data = json.loads(result_data)
                    if not result_data.get('cleanup_required', True):
                        continue
                    initial['test_resources'] = result_data
                    break
        except Exception:
            pass
        return initial


class ReconcileView(workflows.WorkflowView):
    workflow_class = ReconcileWorkflow
    template_name = 'protection_groups/create.html'

    def get_initial(self):
        return {'pg_id': self.kwargs['pg_id']}


class OperationDetailView(generic.TemplateView):
    """View details of a specific DR operation including error messages."""
    template_name = 'protection_groups/operation_detail.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        operation_id = self.kwargs['operation_id']

        try:
            op = protectormgr.operation_get(self.request, operation_id)
            context['operation'] = DictObject(op)

            # Format timestamps
            context['started_at'] = op.get('started_at', '-')
            context['completed_at'] = op.get('completed_at', '-')
            context['estimated_completion'] = op.get('estimated_completion', '-')

            # Operation details
            context['operation_type'] = op.get('operation_type', 'unknown').replace('_', ' ').title()
            context['status'] = op.get('status', 'unknown')
            context['progress'] = op.get('progress', '-')
            context['error_message'] = op.get('error_message', None)

            # Related IDs
            context['protection_group_id'] = op.get('protection_group_id')
            context['source_site'] = op.get('source_site_id', '-')
            context['target_site'] = op.get('target_site_id', '-')

            # Status styling
            status_class_map = {
                'completed': 'success',
                'in_progress': 'info',
                'failed': 'danger',
                'cancelled': 'warning',
            }
            context['status_class'] = status_class_map.get(op.get('status'), 'default')

            # Parse result_data once
            import json as json_mod
            result_data = op.get('result_data')
            if isinstance(result_data, str):
                try:
                    result_data = json_mod.loads(result_data)
                except Exception:
                    result_data = {}
            elif not isinstance(result_data, dict):
                result_data = {}

            op_type_upper = op.get('operation_type', '').upper()

            # Phase checkpoint
            phase = result_data.get('phase')
            if phase:
                context['current_phase'] = phase.replace('_', ' ').title()

            # Test failover resources
            if op_type_upper == 'TEST_FAILOVER' and result_data:
                context['test_resources'] = {
                    'recovery_point': result_data.get('recovery_point_used'),
                    'auto_network': result_data.get('auto_network'),
                    'test_instances': result_data.get('test_instances', []),
                    'test_volumes': result_data.get('test_volumes', []),
                    # A test failover assigns no floating IPs; this is what
                    # a real failover would attach, per address.
                    'floating_ip_plan': result_data.get('floating_ip_plan', []),
                }

            # Failover / failback resources
            if op_type_upper in ('FAILOVER', 'FAILBACK',
                                 'PLANNED_FAILOVER', 'UNPLANNED_FAILOVER') and result_data:
                storage = result_data.get('storage_activation', {})
                recreation = result_data.get('instance_recreation', {})
                shutdown = result_data.get('primary_shutdown', {})
                final_sync = result_data.get('final_sync', {})
                context['failover_resources'] = {
                    'failover_type': result_data.get('failover_type', ''),
                    'instances_created': result_data.get('instances_created', []),
                    'instances_shutdown': shutdown.get('instances_shutdown', []),
                    'volumes_activated': storage.get('volumes', []),
                    'snapshot_used': storage.get('snapshot_used', ''),
                    'sync_snapshot': final_sync.get('snapshot_name', ''),
                    'recreation_errors': recreation.get('errors', []),
                    'warnings': result_data.get('warnings', []),
                    'floating_ips': result_data.get('floating_ips_allocated', []),
                }

            # Cleanup results
            if op_type_upper == 'TEST_CLEANUP' and result_data:
                context['cleanup_results'] = {
                    'instances_deleted': result_data.get('instances_deleted', []),
                    'volumes_deleted': result_data.get('volumes_deleted', []),
                    'network_deleted': result_data.get('network_deleted'),
                    'errors': result_data.get('errors', []),
                }

        except Exception as ex:
            LOG.exception("Failed to get operation details: %s", ex)
            context['operation'] = None
            context['error'] = str(ex)

        return context


class OperationStatusJsonView(generic.View):
    """Return JSON status of a single operation - used by progress banner."""

    def get(self, request):
        operation_id = request.GET.get('operation_id')
        if not operation_id:
            return JsonResponse({'error': 'operation_id required'}, status=400)

        try:
            operation = protectormgr.operation_get(request, operation_id)
        except Exception as exc:
            LOG.warning("operation_status_json: could not fetch %s: %s",
                        operation_id, exc)
            return JsonResponse({'error': str(exc)}, status=500)

        if isinstance(operation, dict):
            status = operation.get('status')
            progress = operation.get('progress')
        else:
            status = getattr(operation, 'status', None)
            progress = getattr(operation, 'progress', None)

        return JsonResponse({
            'operation_id': operation_id,
            'status': status,
            'progress': progress,
        })


def _network_cell(nh):
    """Network readiness, short enough for a table cell.

    The reasons live in the protection group's Resource Mappings tab, which
    carries a Why column; this only has to say whether it is worth looking.

    Two things this must not drop, because Horizon is the screen an
    operator is most likely to act on:

    'unknown' is not a diagnosis. It usually means no metadata sync has run
    yet, and the engine says exactly that in the report's message -- so the
    message is shown rather than the bare word, which leaves a reader with
    nothing to do and no way to tell "never synced" from "could not read".

    The report is what the last sync recorded, not a live probe. A network
    reported missing may have been created since. Every rendering says as
    of when, because implying this was just measured is the more
    useful-sounding lie.
    """
    if not nh:
        return 'Unknown'

    status = nh.get('status', 'unknown')
    if status == 'unknown':
        message = nh.get('message')
        return 'Unknown -- %s' % message if message else 'Unknown'

    if status == 'ok':
        out = 'Ready (%d mapped)' % nh.get('mapped', 0)
    else:
        parts = []
        if nh.get('unmapped'):
            parts.append('%d unmapped' % nh['unmapped'])
        if nh.get('differing'):
            parts.append('%d differ' % nh['differing'])
        label = 'Blocked' if status == 'blocked' else 'Attention'
        out = '%s (%s)' % (label, ', '.join(parts)) if parts else label

    checked_at = nh.get('checked_at')
    if checked_at:
        out += ' [as of last sync %s]' % checked_at
    return out


def _coverage_cell(cov):
    """Volume replication coverage, short enough for a table cell.

    Says whether each member's volumes are actually in the replicated group:
    a volume attached to a protected VM but not replicating is not on the DR
    site after failover (silent data loss), so it earns a cell beside the
    network one. The per-volume detail is in `pg show`; this only says whether
    it is worth looking. Like the network cell, it reflects the last coverage
    check (sync/reconcile/periodic refresh), not a live probe, so it says as
    of when.
    """
    if not cov:
        return 'Unknown'

    status = cov.get('status', 'unknown')
    total = cov.get('total', 0)
    if status == 'empty' or total == 0:
        return 'No volumes'

    if status == 'ok':
        out = 'Ready (%d/%d replicating)' % (cov.get('covered', 0), total)
    elif status == 'uncovered':
        # The data-loss case: attached but not in the replicated group.
        out = '%d of %d NOT replicating' % (cov.get('uncovered', 0), total)
    elif status == 'unverified':
        out = '%d of %d unchecked' % (cov.get('unverified', 0), total)
    else:
        return 'Unknown'

    checked_at = cov.get('checked_at')
    if checked_at:
        out += ' [as of %s]' % checked_at
    return out
