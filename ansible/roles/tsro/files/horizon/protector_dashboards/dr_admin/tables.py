
"""
================================================================================
FILE: horizon-plugin/dashboards/dr_admin/tables.py
================================================================================
Admin panel table definitions.
"""

# --- dashboards/dr_admin/tables.py ---
import logging
from django.utils.translation import gettext_lazy as _
from horizon import messages
from horizon import tables
from protector_dashboards import protectormgr

LOG = logging.getLogger(__name__)


# ─── Sites Table ─────────────────────────────────────────────────────────

class RegisterSite(tables.LinkAction):
    name = "register_site"
    verbose_name = _("Register Site")
    url = "horizon:admin:dr_admin:register_site"
    classes = ("ajax-modal", "btn-primary")
    icon = "plus"


class SiteFailover(tables.LinkAction):
    """Site-level failover action - fails over all PGs at a specific site."""
    name = "site_failover"
    verbose_name = _("Failover This Site")
    url = "horizon:admin:dr_admin:site_failover"
    classes = ("ajax-modal", "btn-warning")
    icon = "exclamation-triangle"

    def get_link_url(self, datum):
        from django.urls import reverse
        return reverse(self.url, args=[datum.id])


class FailoverToThisSite(tables.LinkAction):
    """Simplified 'Failover to This Site' - the Big Red Button.

    Brings ALL protection groups from remote sites TO this site.
    This is the simplest failover UX for disaster recovery.
    """
    name = "failover_to_this_site"
    verbose_name = _("Failover to This Site")
    url = "horizon:admin:dr_admin:failover_to_this_site"
    classes = ("ajax-modal", "btn-danger")
    icon = "bolt"


class EditSite(tables.LinkAction):
    name = "edit_site"
    verbose_name = _("Edit")
    url = "horizon:admin:dr_admin:edit_site"
    classes = ("ajax-modal",)
    icon = "pencil"

    def get_link_url(self, datum):
        from django.urls import reverse
        return reverse(self.url, args=[datum.id])


class DeleteSite(tables.DeleteAction):
    data_type_singular = _("Site")

    @staticmethod
    def action_present(count):
        return _("Delete Site")

    @staticmethod
    def action_past(count):
        return _("Deleted")

    def delete(self, request, site_id):
        # No try/except, deliberately. Horizon's DeleteAction treats a
        # clean return as success and reports "Deleted Site", so catching
        # the error here puts that banner beside the error message and the
        # row disappears until the next refresh.
        #
        # Site delete refuses with a 409 while a protection group or
        # tenant mapping still references the site, which makes a refusal
        # an ordinary answer rather than a rare fault. Letting it
        # propagate puts the site in Horizon's failed list, which is what
        # the operator needs to see. Every other handler in this file
        # catches; this one must not.
        protectormgr.site_delete(request, site_id)


class SitesTable(tables.DataTable):
    name = tables.Column("name", verbose_name=_("Site Name"))
    auth_url = tables.Column("auth_url", verbose_name=_("Keystone URL"))
    status = tables.Column("status", verbose_name=_("Status"))

    class Meta:
        name = "sites"
        verbose_name = _("DR Sites")
        table_actions = (FailoverToThisSite, RegisterSite,)
        row_actions = (EditSite, DeleteSite,)


# ─── Tenant Mappings Table ───────────────────────────────────────────────

class CreateTenantMapping(tables.LinkAction):
    name = "create_tenant_mapping"
    verbose_name = _("Create Tenant Mapping")
    url = "horizon:admin:dr_admin:create_tenant_mapping"
    classes = ("ajax-modal", "btn-primary")
    icon = "plus"


class DeleteTenantMapping(tables.DeleteAction):
    data_type_singular = _("Tenant Mapping")

    @staticmethod
    def action_present(count):
        return _("Delete Mapping")

    @staticmethod
    def action_past(count):
        return _("Deleted")

    def delete(self, request, mapping_id):
        try:
            protectormgr.tenant_mapping_delete(request, mapping_id)
        except Exception as ex:
            messages.error(request, protectormgr.api_error_message(
                ex, _("Unable to delete tenant mapping.")))


class ValidateTenantMapping(tables.BatchAction):
    name = "validate"
    verbose_name = _("Validate")
    data_type_singular = _("Mapping")
    icon = "check"

    @staticmethod
    def action_present(count):
        return _("Validate Mapping")

    @staticmethod
    def action_past(count):
        return _("Validated")

    def action(self, request, mapping_id):
        try:
            protectormgr.tenant_mapping_validate(request, mapping_id)
        except Exception as ex:
            messages.error(request, protectormgr.api_error_message(
                ex, _("Unable to validate tenant mapping.")))


class TenantMappingsTable(tables.DataTable):
    local_tenant_name = tables.Column(
        "local_tenant_name", verbose_name=_("Local Tenant"))
    local_site_name = tables.Column(
        "local_site_name", verbose_name=_("Local Site"))
    remote_tenant_name = tables.Column(
        "remote_tenant_name", verbose_name=_("Remote Tenant"))
    remote_site_name = tables.Column(
        "remote_site_name", verbose_name=_("Remote Site"))
    status = tables.Column("status", verbose_name=_("Status"))
    description = tables.Column("description", verbose_name=_("Description"))

    class Meta:
        name = "tenant_mappings"
        verbose_name = _("Tenant Mappings (Cloud1 ↔ Cloud2)")
        table_actions = (CreateTenantMapping, DeleteTenantMapping)
        row_actions = (ValidateTenantMapping, DeleteTenantMapping)


# ─── All Protection Groups Table (admin cross-tenant view) ───────────────

def get_array_pair_display(pg):
    """Format storage_array_pair as 'name → name' for display."""
    pair = getattr(pg, 'storage_array_pair', None)
    if not pair or not isinstance(pair, dict):
        return "-"
    primary = pair.get('primary_name') or pair.get('primary', '')
    secondary = pair.get('secondary_name') or pair.get('secondary', '')
    if primary and secondary:
        return f"{primary} → {secondary}"
    return primary or secondary or "-"


class AllProtectionGroupsTable(tables.DataTable):
    name = tables.Column("name", verbose_name=_("Name"))
    tenant_id = tables.Column("tenant_id", verbose_name=_("Tenant"))
    status = tables.Column("status", verbose_name=_("Status"))
    replication_type = tables.Column(
        "replication_type", verbose_name=_("Replication"))
    primary_site_name = tables.Column(
        "primary_site_name", verbose_name=_("Primary Site"))
    secondary_site_name = tables.Column(
        "secondary_site_name", verbose_name=_("Secondary Site"))
    current_primary_site_name = tables.Column(
        "current_primary_site_name", verbose_name=_("Current Primary"))
    array_pair = tables.Column(
        get_array_pair_display,
        verbose_name=_("Array Pair"))

    class Meta:
        name = "all_protection_groups"
        verbose_name = _("All Protection Groups (All Tenants)")
        table_actions = ()
        row_actions = ()


# ─── Site Operations Table ────────────────────────────────────────────────

def get_status_class(op):
    """Return CSS class based on operation status."""
    status = getattr(op, 'status', '')
    if status == 'completed':
        return 'success'
    elif status == 'failed':
        return 'danger'
    elif status == 'partial_success':
        return 'warning'
    elif status == 'running':
        return 'info'
    return ''


class ViewSiteOperation(tables.LinkAction):
    name = "view_site_operation"
    verbose_name = _("View Details")
    url = "horizon:admin:dr_admin:site_operation_detail"
    classes = ("btn-default",)
    icon = "eye"

    def get_link_url(self, datum):
        from django.urls import reverse
        return reverse(self.url, args=[datum.id])


class SiteOperationsTable(tables.DataTable):
    operation_type = tables.Column(
        "operation_type", verbose_name=_("Type"))
    site_name = tables.Column(
        "site_name", verbose_name=_("Site"),
        filters=(lambda x: x or "N/A",))
    status = tables.Column(
        "status", verbose_name=_("Status"),
        status=True,
        status_choices=[
            ('completed', True),
            ('failed', False),
            ('partial_success', None),
            ('running', None),
            ('pending', None),
        ])
    progress = tables.Column(
        "progress", verbose_name=_("Progress"),
        filters=(lambda x: f"{x}%" if x is not None else "0%",))
    total_protection_groups = tables.Column(
        "total_protection_groups", verbose_name=_("Total PGs"))
    completed_count = tables.Column(
        "completed_count", verbose_name=_("Completed"))
    failed_count = tables.Column(
        "failed_count", verbose_name=_("Failed"))
    started_at = tables.Column(
        "started_at", verbose_name=_("Started At"))

    class Meta:
        name = "site_operations"
        verbose_name = _("Site Operations (Site-Level DR Actions)")
        table_actions = ()
        row_actions = (ViewSiteOperation,)
        status_columns = ['status']


# ─── Recent Operations Table (per-PG failover/failback/test) ────────────

class RecentOperationsTable(tables.DataTable):
    operation_type = tables.Column(
        "operation_type", verbose_name=_("Type"))
    pg_name = tables.Column(
        "pg_name", verbose_name=_("Protection Group"))
    status = tables.Column(
        "status", verbose_name=_("Status"),
        status=True,
        status_choices=[
            ('completed', True),
            ('failed', False),
            ('running', None),
            ('pending', None),
        ])
    progress = tables.Column(
        "progress", verbose_name=_("Progress"),
        filters=(lambda x: f"{x}%" if x is not None else "0%",))
    started_at = tables.Column(
        "started_at", verbose_name=_("Started"))
    completed_at = tables.Column(
        "completed_at", verbose_name=_("Completed"))

    class Meta:
        name = "recent_operations"
        verbose_name = _("Recent DR Operations")
        table_actions = ()
        row_actions = ()
        status_columns = ['status']


# ─── Usage Summary Table ────────────────────────────────────────────────

class UsageSummaryTable(tables.DataTable):
    tenant_name = tables.Column(
        "tenant_name", verbose_name=_("Tenant"))
    protected_vm_count = tables.Column(
        "protected_vm_count", verbose_name=_("Protected VMs"))
    protection_group_count = tables.Column(
        "protection_group_count", verbose_name=_("Protection Groups"))
    total_capacity_gb = tables.Column(
        "total_capacity_gb", verbose_name=_("Volume Capacity (GB)"))

    class Meta:
        name = "usage_summary"
        verbose_name = _("Usage Summary (Per Tenant)")
        table_actions = ()
        row_actions = ()



# ─── Storage Groups Table (protection groups and pods on the arrays) ─────

STORAGE_PAGE_SIZE = 20
STORAGE_SCOPE_PARAM = "sg_all"


class StorageGroupsFilter(tables.FilterAction):
    """Search across every page, not just the one shown."""
    name = "storage_groups_filter"
    filter_type = "server"
    filter_choices = (
        ("name", _("Name ="), True),
        ("owner", _("Protection Group ="), True),
        ("array", _("Array ="), True),
        ("kind", _("Kind ="), True),
    )


class ToggleStorageScope(tables.LinkAction):
    """Site Recovery's storage only (the default), or everything."""
    name = "toggle_storage_scope"
    verbose_name = _("Show All Storage")
    icon = "filter"

    def allowed(self, request, datum=None):
        self.verbose_name = (_("Show Site Recovery Storage Only")
                             if request.GET.get(STORAGE_SCOPE_PARAM)
                             else _("Show All Storage"))
        return True

    def get_link_url(self, datum=None):
        if self.table.request.GET.get(STORAGE_SCOPE_PARAM):
            return "?"
        return "?%s=1" % STORAGE_SCOPE_PARAM


def get_storage_owner(sg):
    if sg.ownership == 'protector':
        return sg.owner_pg_name or sg.owner_pg_id
    if sg.ownership == 'orphan':
        return _("none -- orphaned")
    return "-"


def get_storage_kind(sg):
    return {"pod": _("ActiveDR pod"),
            "protection group": _("Protection group")}.get(sg.kind, sg.kind)


def get_storage_state(sg):
    if sg.destroyed:
        return _("Destroyed (eradicates within 24 h)")
    if sg.ownership == 'orphan':
        return _("Orphaned")
    return _("OK")


STORAGE_STATE_CHOICES = (
    ("OK", True),
    ("Orphaned", False),
    ("Destroyed (eradicates within 24 h)", None),
)


class StorageGroupsTable(tables.DataTable):
    name = tables.Column("name", verbose_name=_("Name"))
    kind = tables.Column(get_storage_kind, verbose_name=_("Kind"))
    array = tables.Column("array", verbose_name=_("Array"))
    owner = tables.Column(get_storage_owner,
                          verbose_name=_("Protection Group"))
    replication = tables.Column("replication",
                                verbose_name=_("Replication"))
    volume_count = tables.Column("volume_count", verbose_name=_("Volumes"))
    snapshot_count = tables.Column("snapshot_count",
                                   verbose_name=_("Snapshots"))
    state = tables.Column(get_storage_state, verbose_name=_("State"),
                          status=True,
                          status_choices=STORAGE_STATE_CHOICES)

    def get_object_id(self, datum):
        return datum.id

    def get_object_display(self, datum):
        return datum.name

    # The pager links are "?<marker>"; keep the scope across pages.
    def _with_scope(self, query):
        if self.request.GET.get(STORAGE_SCOPE_PARAM):
            return "%s&%s=1" % (query, STORAGE_SCOPE_PARAM)
        return query

    def get_pagination_string(self):
        return self._with_scope(super().get_pagination_string())

    def get_prev_pagination_string(self):
        return self._with_scope(super().get_prev_pagination_string())

    class Meta:
        name = "storage_groups"
        verbose_name = _("Storage")
        hidden_title = False
        table_actions = (StorageGroupsFilter, ToggleStorageScope)
        pagination_param = "sg_marker"
        prev_pagination_param = "sg_prev_marker"
        multi_select = False
