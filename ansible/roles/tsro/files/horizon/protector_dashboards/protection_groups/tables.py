
"""
================================================================================
FILE: horizon-plugin/dashboards/protection_groups/tables.py
================================================================================
Horizon DataTable definitions for Protection Groups.
Mirrors: dashboards/workloads/tables.py from Trilio
"""

# --- dashboards/protection_groups/tables.py ---
import logging

try:
    from django.core.urlresolvers import reverse
except ImportError:
    from django.urls import reverse
from django.shortcuts import redirect
from django.utils.translation import gettext_lazy as _

from horizon import exceptions
from horizon import messages
from horizon import tables

from protector_dashboards import protectormgr
from protector_dashboards.protection_groups import progress
from triliositerecovery.v1.member_removal import removal_warning

LOG = logging.getLogger(__name__)


class _DictObject:
    """Wrap a dict so Horizon DataTable can access keys as attributes."""
    def __init__(self, d):
        self.__dict__.update(d)

    def get(self, key, default=None):
        return getattr(self, key, default)


def _pg_attr(pg, key):
    """Get attribute from a PG that may be a dict or an object."""
    if isinstance(pg, dict):
        return pg.get(key)
    return getattr(pg, key, None)


def _interrupted(pg, op_type):
    """The interrupted `op_type` this group waits to finish, or None.

    The API names it (interrupted_operation) for a group left in 'error'
    by a failover or failback that stopped part-way -- on both sites; the
    one it is resumed from is resume_site_id.
    """
    op = _pg_attr(pg, 'interrupted_operation')
    if isinstance(op, dict) and op.get('operation_type') == op_type:
        return op
    return None


def _is_primary_site(request, pg):
    """Check if the local site is the current primary for this PG.

    When a PG is active, the primary site owns it. After failover,
    current_primary_site_id flips to the secondary. Modifications
    should only be allowed on whichever site currently owns the PG.
    Returns True if local site is the current primary, False if not,
    or True if we can't determine (let the server validate).
    """
    try:
        local_site = protectormgr.site_local(request)
        if local_site and pg:
            current_primary = _pg_attr(pg, 'current_primary_site_id')
            if current_primary:
                return local_site.get('id') == current_primary
            primary = _pg_attr(pg, 'primary_site_id')
            if primary:
                return local_site.get('id') == primary
    except Exception:
        pass
    return True


def _is_primary_site_for_table(request, table):
    """Check if local site is the current primary, using pg_id from table kwargs.
    Caches the result on the request to avoid repeated API calls per row.
    """
    pg_id = table.kwargs.get('pg_id')
    if not pg_id:
        return True
    cache_key = '_protector_is_primary_%s' % pg_id
    cached = getattr(request, cache_key, None)
    if cached is not None:
        return cached
    try:
        pg = _pg_for_table(request, table)
        result = _is_primary_site(request, pg) if pg else True
    except Exception:
        result = True
    setattr(request, cache_key, result)
    return result


def _pg_for_table(request, table):
    """The table's protection group, fetched once per request."""
    pg_id = table.kwargs.get('pg_id')
    cache_key = '_protector_pg_%s' % pg_id
    if not hasattr(request, cache_key):
        setattr(request, cache_key,
                protectormgr.protection_group_get(request, pg_id))
    return getattr(request, cache_key)


STATUS_CHOICES = (
    ("active", True),
    ("failed_over", True),
    ("failing_over", None),
    ("failing_back", None),
    ("error", False),
    ("deleting", None),
)

STATUS_DISPLAY = {
    "active": _("Active"),
    "failed_over": _("Failed Over"),
    "failing_over": _("Failing Over..."),
    "failing_back": _("Failing Back..."),
    "error": _("Error"),
    "deleting": _("Deleting..."),
}


# ─── Table Actions ───────────────────────────────────────────────────────

class CreateProtectionGroup(tables.LinkAction):
    name = "create"
    verbose_name = _("Create Protection Group")
    url = "horizon:project:protection_groups:create"
    classes = ("ajax-modal", "btn-primary")
    icon = "plus"


class DeleteProtectionGroup(tables.DeleteAction):
    data_type_singular = _("Protection Group")
    data_type_plural = _("Protection Groups")

    @staticmethod
    def action_present(count):
        return _("Delete Protection Group")

    @staticmethod
    def action_past(count):
        return _("Deleted")

    def delete(self, request, pg_id):
        try:
            protectormgr.protection_group_delete(request, pg_id)
        except Exception as ex:
            messages.error(request, str(ex))

    def allowed(self, request, pg):
        if pg is not None:
            if getattr(pg, 'status', None) not in ('active', 'error'):
                return False
            # A failover or failback that stopped part-way may have moved
            # the workload; the group is what returns it. The API names
            # one on both sites, and the engine refuses the delete too.
            if _pg_attr(pg, 'interrupted_operation'):
                return False
            return _is_primary_site(request, pg)
        return False


class FailoverAction(tables.LinkAction):
    name = "failover"
    verbose_name = _("Failover")
    url = "horizon:project:protection_groups:failover"
    classes = ("ajax-modal", "btn-danger")
    icon = "arrow-right"

    def allowed(self, request, pg):
        """
        Failover is allowed when:
        1. PG status is 'active' (not already failed over or in transition),
           or 'error' left by a failover that stopped part-way -- running
           it again finishes it, and nothing else does
        2. User is on the secondary/DR site (where failover executes from)

        Note: We use 'status' as the authoritative signal, not current_primary_site_id,
        because cross-site sync of current_primary_site_id may be incomplete.
        """
        if pg is None:
            return False

        status = getattr(pg, 'status', None)

        if not (status == 'active'
                or (status == 'error' and _interrupted(pg, 'failover'))):
            return False

        # Only show failover on the secondary/DR site
        try:
            local_site = protectormgr.site_local(request)
            if local_site:
                secondary_site_id = getattr(pg, 'secondary_site_id', None)
                return local_site.get('id') == secondary_site_id
        except Exception as ex:
            LOG.warning("Could not determine local site for failover check: %s", ex)

        # If we can't determine local site, allow the action (server will validate)
        return True

    def update(self, request, datum):
        self.verbose_name = (_("Resume Failover")
                             if _interrupted(datum, 'failover')
                             else _("Failover"))

    def get_link_url(self, datum):
        return reverse(self.url, args=[datum.id])


class FailbackAction(tables.LinkAction):
    name = "failback"
    verbose_name = _("Failback")
    url = "horizon:project:protection_groups:failback"
    classes = ("ajax-modal",)
    icon = "arrow-left"

    def allowed(self, request, pg):
        """
        Failback is allowed when:
        1. PG status is 'failed_over' (failover has completed)
        2. User is on the original primary site (where failback executes from)

        Note: We use 'status' as the authoritative signal, not current_primary_site_id,
        because cross-site sync of current_primary_site_id may be incomplete due to
        FK constraints (the remote site ID may not exist in this site's sites table).
        """
        if pg is None:
            return False

        status = getattr(pg, 'status', None)

        # Primary signal: status tells us definitively that failover
        # happened -- or 'error' from a failback that stopped part-way,
        # which running it again finishes.
        if not (status == 'failed_over'
                or (status == 'error' and _interrupted(pg, 'failback'))):
            return False

        # Only show failback on the original primary site (where it must execute from)
        try:
            local_site = protectormgr.site_local(request)
            if local_site:
                primary_site_id = getattr(pg, 'primary_site_id', None)
                return local_site.get('id') == primary_site_id
        except Exception as ex:
            LOG.warning("Could not determine local site for failback check: %s", ex)

        # If we can't determine local site, allow the action (server will validate)
        return True

    def update(self, request, datum):
        self.verbose_name = (_("Resume Failback")
                             if _interrupted(datum, 'failback')
                             else _("Failback"))

    def get_link_url(self, datum):
        return reverse(self.url, args=[datum.id])


class _TenantAction(tables.LinkAction):
    """A project-wide action above the group list.

    Shown whenever the project has a protection group, even when none can
    start on this site: the dialog then lists each group with why (its DR
    site or primary is the other site, it is already moved, ...) and offers
    Close only. A button that came and went with the groups' state left
    operators looking for it on the wrong site.
    """
    action = None
    classes = ("ajax-modal",)

    def allowed(self, request, datum=None):
        return bool(getattr(self.table, 'data', None))


class TenantFailoverAction(_TenantAction):
    name = "tenant_failover"
    action = 'failover'
    verbose_name = _("Project Failover")
    url = "horizon:project:protection_groups:tenant_failover"
    classes = ("ajax-modal", "btn-danger")
    icon = "arrow-right"


class TenantFailbackAction(_TenantAction):
    name = "tenant_failback"
    action = 'failback'
    verbose_name = _("Project Failback")
    url = "horizon:project:protection_groups:tenant_failback"
    icon = "arrow-left"


class AddMemberFromList(tables.LinkAction):
    name = "add_member"
    verbose_name = _("Add VM")
    url = "horizon:project:protection_groups:add_member"
    classes = ("ajax-modal",)
    icon = "plus"

    def allowed(self, request, pg):
        if pg is None:
            return False
        if getattr(pg, 'status', None) != 'active':
            return False
        return _is_primary_site(request, pg)

    def get_link_url(self, datum):
        return reverse(self.url, args=[datum.id])


class SyncMetadataAction(tables.BatchAction):
    name = "sync_metadata"
    verbose_name = _("Sync")
    classes = ("btn-simple",)
    icon = "refresh"
    data_type_singular = _("Protection Group")
    help_text = _("Sync detects VM changes (new disks, networks) and replicates to peer site")

    @staticmethod
    def action_present(count):
        return _("Sync")

    @staticmethod
    def action_past(count):
        return _("Sync Initiated")

    def action(self, request, pg_id):
        try:
            protectormgr.sync_metadata(request, pg_id)
            messages.success(request, _("Sync initiated. VM changes detected and metadata sent to peer site."))
        except Exception as ex:
            messages.error(request, str(ex))

    def allowed(self, request, pg):
        if pg is not None:
            return getattr(pg, 'status', None) in ('active', 'failed_over')
        return False


class CreateRecoveryPointFromList(tables.BatchAction):
    name = "create_recovery_point"
    verbose_name = _("Recovery Point")
    classes = ("btn-simple",)
    icon = "camera"
    data_type_singular = _("Protection Group")
    help_text = _("Create an on-demand recovery point (volume snapshot) for this ActiveDR group")

    @staticmethod
    def action_present(count):
        return _("Create Recovery Point")

    @staticmethod
    def action_past(count):
        return _("Recovery Point Initiated")

    def action(self, request, pg_id):
        try:
            protectormgr.create_recovery_point(request, pg_id)
            messages.success(request, _("Recovery point creation initiated."))
        except Exception as ex:
            messages.error(request, str(ex))

    def allowed(self, request, pg):
        if pg is None:
            return False
        if getattr(pg, 'status', None) not in ('active', 'failed_over'):
            return False
        if getattr(pg, 'replication_type', None) != 'active_dr':
            return False
        return _is_primary_site(request, pg)


def _has_active_test_failover(request, pg_id):
    """Check if a PG has an outstanding test failover needing cleanup.

    Looks for a completed TEST_FAILOVER operation with cleanup_required=True
    and no subsequent successful TEST_CLEANUP. Caches per request.
    """
    cache_key = '_protector_has_test_%s' % pg_id
    cached = getattr(request, cache_key, None)
    if cached is not None:
        return cached
    result = False
    try:
        import json
        ops = protectormgr.operation_list(request, pg_id=pg_id)
        for op in (ops or []):
            op_type = (op.get('operation_type') or '').upper()
            op_status = (op.get('status') or '').upper()
            if op_type == 'TEST_CLEANUP' and op_status == 'COMPLETED':
                break
            if op_type == 'TEST_FAILOVER' and op_status in ('COMPLETED', 'PARTIAL_SUCCESS', 'FAILED'):
                rd = op.get('result_data', {})
                if isinstance(rd, str):
                    try:
                        rd = json.loads(rd)
                    except Exception:
                        rd = {}
                if rd.get('cleanup_required', True):
                    result = True
                    break
    except Exception:
        pass
    setattr(request, cache_key, result)
    return result


class TestFailoverAction(tables.LinkAction):
    name = "test_failover"
    verbose_name = _("Test Failover")
    url = "horizon:project:protection_groups:test_failover"
    classes = ("ajax-modal",)
    icon = "check"

    def allowed(self, request, pg):
        """
        Test failover is allowed when:
        1. PG status is 'active' or 'failed_over'
        2. User is on the secondary/DR site
        3. No outstanding test failover already active
        """
        try:
            if pg is None:
                return False
            status = getattr(pg, 'status', None)
            if status not in ('active', 'failed_over'):
                return False

            local_site = protectormgr.site_local(request)
            if local_site:
                secondary_site_id = getattr(pg, 'secondary_site_id', None)
                if local_site.get('id') != secondary_site_id:
                    return False

            if _has_active_test_failover(request, pg.id):
                return False

            return True
        except Exception:
            return False

    def get_link_url(self, datum):
        return reverse(self.url, args=[datum.id])


class TestFailoverCleanupAction(tables.LinkAction):
    name = "test_cleanup"
    verbose_name = _("Clear Test Failover")
    url = "horizon:project:protection_groups:test_cleanup"
    classes = ("ajax-modal",)
    icon = "trash"

    def allowed(self, request, pg):
        """Cleanup shown only when there's an outstanding test failover."""
        try:
            if pg is None:
                return False
            if getattr(pg, 'status', None) not in ('active', 'failed_over'):
                return False

            local_site = protectormgr.site_local(request)
            if local_site:
                secondary_site_id = getattr(pg, 'secondary_site_id', None)
                if local_site.get('id') != secondary_site_id:
                    return False

            return _has_active_test_failover(request, pg.id)
        except Exception:
            return False

    def get_link_url(self, datum):
        return reverse(self.url, args=[datum.id])


class ReconcileAction(tables.LinkAction):
    # A LinkAction + ajax-modal, like FailoverAction/FailbackAction, rather
    # than a synchronous BatchAction: clicking opens a confirmation modal
    # whose submit spinner is the in-progress feedback, and the result lands
    # in the group's Operations history the same way failover/failback do.
    name = "reconcile"
    verbose_name = _("Reconcile")
    url = "horizon:project:protection_groups:reconcile"
    classes = ("ajax-modal",)
    icon = "wrench"
    help_text = _(
        "Inspect storage, VMs, and operation history to repair a protection "
        "group left inconsistent by an interrupted failover or failback. "
        "Safe to run from either site, including when the primary is "
        "unreachable.")

    def allowed(self, request, pg):
        # Deliberately NOT site-gated and NOT restricted to broken states the
        # way failover/failback are. Reconcile determines the true state
        # itself and is designed to run when the primary site is unreachable,
        # so it must be reachable from whichever site is still standing. On a
        # healthy group it simply reports "no changes needed". The only state
        # with nothing coherent to reconcile toward is mid-delete.
        if pg is None:
            return False
        return getattr(pg, 'status', None) != 'deleting'

    def get_link_url(self, datum):
        return reverse(self.url, args=[datum.id])


class UpdateRow(tables.Row):
    """AJAX auto-update for status polling."""
    ajax = True

    def get_data(self, request, pg_id):
        pg = protectormgr.protection_group_get(request, pg_id)
        if isinstance(pg, dict):
            # The row is refreshed while the group moves: keep its
            # Progress cell current too.
            running = progress.running_operations(request, pg_id)
            pg['progress_cell'] = progress.progress_cell(
                request, pg_id, running.get(pg_id),
                None if pg_id in running
                else progress.finished_for(request, pg_id))
            return _DictObject(pg)
        return pg


# ─── Main Protection Groups Table ────────────────────────────────────────

class ProtectionGroupsTable(tables.DataTable):
    name = tables.Column(
        "name",
        verbose_name=_("Name"),
        link="horizon:project:protection_groups:detail",
    )
    member_count = tables.Column(
        lambda pg: len(_pg_attr(pg, 'members') or []),
        verbose_name=_("VMs"),
    )
    status = tables.Column(
        "status",
        verbose_name=_("Status"),
        status=True,
        status_choices=STATUS_CHOICES,
    )
    replication_type = tables.Column(
        "replication_type",
        verbose_name=_("Replication"),
        filters=(lambda v: {'async': 'Periodic Async', 'active_dr': 'ActiveDR'}.get(v, v),),
    )
    primary_site_name = tables.Column(
        "primary_site_name",
        verbose_name=_("Primary Site"),
    )
    storage_pool = tables.Column(
        "storage_pool",
        verbose_name=_("Storage Pool"),
        filters=(lambda v: v or "-",),
    )
    progress = tables.Column(
        lambda pg: _pg_attr(pg, 'progress_cell') or '',
        verbose_name=_("Progress"),
    )
    failover_readiness = tables.Column(
        "failover_readiness",
        verbose_name=_("Failover Status"),
    )
    network_readiness = tables.Column(
        "network_readiness",
        verbose_name=_("Network Status"),
    )
    volume_readiness = tables.Column(
        "volume_readiness",
        verbose_name=_("Volume Status"),
    )

    class Meta:
        name = "protection_groups"
        verbose_name = _("Protection Groups")
        status_columns = ["status"]
        row_class = UpdateRow
        table_actions = (CreateProtectionGroup, TenantFailoverAction,
                         TenantFailbackAction, DeleteProtectionGroup)
        row_actions = (
            AddMemberFromList,
            CreateRecoveryPointFromList,
            FailoverAction,
            FailbackAction,
            TestFailoverAction,
            TestFailoverCleanupAction,
            ReconcileAction,
            SyncMetadataAction,
            DeleteProtectionGroup,
        )


# ─── Members Sub-Table (detail page) ────────────────────────────────────

class AddMember(tables.LinkAction):
    name = "add_member"
    verbose_name = _("Add VM")
    icon = "plus"
    classes = ("ajax-modal", "btn-primary")

    def allowed(self, request, datum):
        pg_id = self.table.kwargs.get('pg_id')
        if pg_id:
            cache_key = '_protector_pg_%s' % pg_id
            pg = getattr(request, cache_key, None)
            if pg is None:
                try:
                    pg = protectormgr.protection_group_get(request, pg_id)
                    setattr(request, cache_key, pg)
                except Exception:
                    return True
            if pg and pg.get('status') != 'active':
                return False
        return _is_primary_site_for_table(request, self.table)

    def get_link_url(self, datum=None):
        pg_id = self.table.kwargs.get('pg_id')
        return reverse("horizon:project:protection_groups:add_member",
                       args=[pg_id])


class EditMemberBootOrder(tables.LinkAction):
    name = "edit_boot_order"
    verbose_name = _("Edit Boot Order")
    icon = "pencil"
    classes = ("ajax-modal",)

    def allowed(self, request, datum):
        return _is_primary_site_for_table(request, self.table)

    def get_link_url(self, datum):
        pg_id = self.table.kwargs.get('pg_id')
        return reverse("horizon:project:protection_groups:edit_member",
                       args=[pg_id, datum.id])


class RemoveMember(tables.DeleteAction):
    data_type_singular = _("Member")
    data_type_plural = _("Members")

    @staticmethod
    def action_present(count):
        return _("Remove VM")

    @staticmethod
    def action_past(count):
        # Removal is asynchronous: the member shows "Removing" and leaves
        # the table when the engine is done.
        return _("Started removing")

    def allowed(self, request, datum):
        # The confirmation says what removal takes away -- the DR copy and
        # the ability to fail over -- instead of Horizon's generic "This
        # action cannot be undone."
        try:
            pg = _pg_for_table(request, self.table)
            if pg:
                self.help_text = removal_warning(pg)
        except Exception:
            LOG.warning("Could not describe member removal", exc_info=True)
        return _is_primary_site_for_table(request, self.table)

    def delete(self, request, member_id):
        pg_id = self.table.kwargs.get('pg_id')
        try:
            protectormgr.member_remove(request, pg_id, member_id)
        except Exception as ex:
            messages.error(request, str(ex))


MEMBER_STATUS_CHOICES = (
    ("protected", True),
    ("standby", None),
    ("failed_over", True),
    ("replicating", True),
    ("error", False),
    ("unprotected", False),
    ("removing", None),
)

MEMBER_STATUS_DISPLAY = {
    "protected": _("Protected"),
    "standby": _("On Primary Site"),
    "failed_over": _("Failed Over"),
    "replicating": _("Replicating"),
    "error": _("Error"),
    "unprotected": _("Unprotected"),
    "removing": _("Removing"),
}


def get_member_status_display(member):
    """Get human-readable status for member."""
    status = getattr(member, 'status', 'unknown')
    return MEMBER_STATUS_DISPLAY.get(status, status)


def get_instance_link(datum):
    # The copy on THIS site: the primary's id does not exist on the DR
    # site, so linking it there led to "instance not found". No copy here,
    # no link.
    try:
        if (getattr(datum, 'here_elsewhere', None)
                or getattr(datum, 'here_unplaced', None)):
            return None
        instance_id = (getattr(datum, 'here_instance_id', None)
                       or getattr(datum, 'instance_id', None))
        if instance_id:
            return reverse("horizon:project:instances:detail", args=[instance_id])
    except Exception:
        pass
    return None


def get_member_floating_ips(member):
    """The floating IPs of the member's copy on this site (live), as
    placed by views.place_members_on_this_site: after a failover the DR
    site shows the DR address its recovered VM has, not the primary's."""
    placed = getattr(member, 'here_floating_ips', None)
    if placed is not None:
        return placed
    fips = getattr(member, 'floating_ips', None) or []
    return ", ".join(f.get('address', '') for f in fips
                     if isinstance(f, dict)) or "-"


def get_member_instance_id(member):
    """The id of the member's copy on this site, or where it runs."""
    if getattr(member, 'here_elsewhere', None):
        return _("not on this site (runs on %s)") % member.here_elsewhere
    unplaced = getattr(member, 'here_unplaced', None)
    if unplaced:
        return _("%(id)s (on %(site)s; could not tell which site this "
                 "is)") % unplaced
    return (getattr(member, 'here_instance_id', None)
            or getattr(member, 'instance_id', None) or "-")


class UpdateMemberRow(tables.Row):
    """Polls a member while its status is in progress ("Removing").

    A removed member comes back 404, which drops its row from the table.
    """
    ajax = True

    def get_data(self, request, member_id):
        pg_id = self.table.kwargs.get('pg_id')
        for member in protectormgr.member_list(request, pg_id) or []:
            if member.get('id') == member_id:
                from protector_dashboards.protection_groups import views
                pg = protectormgr.protection_group_get(request, pg_id)
                views.place_members_on_this_site(request, pg, [member])
                return _DictObject(member)
        raise exceptions.NotFound()


class MembersTable(tables.DataTable):
    instance_name = tables.Column("instance_name", verbose_name=_("Instance"),
                                  link=get_instance_link)
    instance_id = tables.Column(get_member_instance_id,
                                verbose_name=_("Instance ID"))
    boot_order = tables.Column("boot_order", verbose_name=_("Boot Order"))
    floating_ips = tables.Column(get_member_floating_ips,
                                 verbose_name=_("Floating IPs"))
    status = tables.Column(
        get_member_status_display,
        verbose_name=_("Status"),
        status=True,
        status_choices=MEMBER_STATUS_CHOICES,
    )

    class Meta:
        name = "members"
        verbose_name = _("Protected Instances")
        hidden_title = False
        status_columns = ["status"]
        row_class = UpdateMemberRow
        table_actions = (AddMember, RemoveMember)
        row_actions = (EditMemberBootOrder, RemoveMember,)


# ─── Resource Mappings Sub-Table (detail page) ──────────────────────────

class AddMapping(tables.LinkAction):
    name = "add_mapping"
    verbose_name = _("Add Mapping")
    icon = "plus"
    classes = ("ajax-modal", "btn-primary")

    def allowed(self, request, datum):
        return _is_primary_site_for_table(request, self.table)

    def get_link_url(self, datum=None):
        pg_id = self.table.kwargs.get('pg_id')
        return reverse("horizon:project:protection_groups:add_mapping",
                       args=[pg_id])


class PrepareFloatingIPs(tables.LinkAction):
    """Allocate and map a DR address for every unmapped floating IP."""
    name = "prepare_floating_ips"
    verbose_name = _("Prepare DR Floating IPs")
    icon = "globe"
    classes = ("ajax-modal",)

    def allowed(self, request, datum):
        return _is_primary_site_for_table(request, self.table)

    def get_link_url(self, datum=None):
        pg_id = self.table.kwargs.get('pg_id')
        return reverse("horizon:project:protection_groups:prepare_floating_ips",
                       args=[pg_id])


class DeleteMapping(tables.DeleteAction):
    data_type_singular = _("Mapping")

    @staticmethod
    def action_present(count):
        return _("Delete Mapping")

    @staticmethod
    def action_past(count):
        return _("Deleted")

    def allowed(self, request, datum):
        return _is_primary_site_for_table(request, self.table)

    def delete(self, request, mapping_id):
        # Raise on failure: DeleteAction then reports it. Catching it here
        # reported the error AND "Deleted".
        pg_id = self.table.kwargs.get('pg_id')
        dr_site = protectormgr.mapping_delete(request, pg_id, mapping_id)
        # The API sent the deletion to the DR site at once; say if it did
        # not, since a failover there would still use the mapping.
        if dr_site.get('synced'):
            messages.info(request, _("Removed on the DR site too."))
        elif dr_site.get('synced') is False:
            messages.warning(request, _(
                "Deleted here, but the DR site still has the mapping: %s")
                % dr_site.get('warning'))


def _mapping_target(mapping):
    """The target, or the fact that there deliberately isn't one.

    An empty target is a decision, not missing data: the resource was
    considered and not mapped. A blank cell reads as broken data, which is
    the opposite of what happened.
    """
    return (getattr(mapping, "secondary_resource_name", None)
            or getattr(mapping, "secondary_resource_id", None)
            or _("not mapped"))


def _mapping_status(mapping):
    """Three states, not two.

    A mapped resource can still be the wrong shape -- the right security
    group permitting the wrong traffic -- and that is the one an operator
    would otherwise read as healthy.
    """
    if not getattr(mapping, "secondary_resource_id", None):
        return _("not mapped")
    return _("ok") if getattr(mapping, "validated", None) is not False \
        else _("DIFFERS")


def _mapping_set_by(mapping):
    """Who decided this: the operator, adoption, or creation.

    Same vocabulary as `openstack dr protection group mapping list`. Two
    renderings of one decision would eventually disagree.
    """
    kind = getattr(mapping, "mapping_type", None)
    if kind == "explicit":
        return _("operator")
    if kind == "auto_created":
        return _("created")
    if kind == "auto":
        # 'auto' covers both a resource that was adopted and one that was
        # considered and not mapped. Calling the second "adopted" beside a
        # "not mapped" status contradicts itself.
        return _("adopted") if getattr(mapping, "secondary_resource_id", None) \
            else _("auto-map")
    return kind or ""


class ResourceMappingsTable(tables.DataTable):
    resource_type = tables.Column("resource_type", verbose_name=_("Type"))
    primary_resource_name = tables.Column(
        "primary_resource_name", verbose_name=_("Source"))
    target = tables.Column(_mapping_target, verbose_name=_("Target"))
    status = tables.Column(_mapping_status, verbose_name=_("Status"))
    set_by = tables.Column(_mapping_set_by, verbose_name=_("Set By"))
    # The reason is the whole point of recording a decision: auto-map runs
    # unattended during metadata sync, so by the time anyone asks why a
    # network was not mapped, the log has rolled. Every reason carries its
    # remedy, so this column is what an operator acts on.
    decision_reason = tables.Column(
        "decision_reason", verbose_name=_("Why"), truncate=140)

    def get_object_display(self, datum):
        """Name a mapping by what it maps, not its row id, in messages
        such as "Deleted: floating_ip 198.18.1.171 -> 198.18.2.11"."""
        return "%s %s -> %s" % (
            getattr(datum, 'resource_type', ''),
            getattr(datum, 'primary_resource_name', None)
            or getattr(datum, 'primary_resource_id', ''),
            _mapping_target(datum))

    class Meta:
        name = "resource_mappings"
        verbose_name = _("Resource Mappings")
        hidden_title = False
        table_actions = (AddMapping, PrepareFloatingIPs, DeleteMapping)
        row_actions = (DeleteMapping,)


# ─── Operations History Sub-Table (detail page) ─────────────────────────

class UpdateOperationRow(tables.Row):
    """AJAX auto-update for operation status polling."""
    ajax = True

    def get_data(self, request, operation_id):
        try:
            op = protectormgr.operation_get(request, operation_id)
            # Convert dict to object for table compatibility
            class DictObj:
                def __init__(self, d):
                    self.__dict__.update(d)
            return DictObj(op)
        except Exception:
            return None


def get_operation_type_display(operation):
    """Get human-readable operation type."""
    op_type = getattr(operation, 'operation_type', 'unknown')
    type_map = {
        'failover': 'Failover',
        'failback': 'Failback',
        'test_failover': 'Test Failover',
        'test_cleanup': 'Cleanup Test',
        'sync': 'Sync',
        'reconcile': 'Reconcile',
    }
    return type_map.get(op_type, op_type.replace('_', ' ').title())


def get_progress_display(operation):
    """Get progress display string."""
    status = getattr(operation, 'status', 'unknown')
    progress = getattr(operation, 'progress', None)

    if status == 'completed':
        return '100%'
    elif status == 'failed':
        return progress or 'Failed'
    elif status == 'in_progress':
        return progress or 'Running...'
    elif status == 'cancelled':
        return 'Cancelled'
    return progress or '-'


def get_error_summary(operation):
    """Get truncated error message for table display."""
    error_msg = getattr(operation, 'error_message', None)
    if not error_msg:
        return '-'
    # Truncate long messages for table display
    if len(error_msg) > 60:
        return error_msg[:57] + '...'
    return error_msg


class ViewOperationDetails(tables.LinkAction):
    name = "view_details"
    verbose_name = _("View Details")
    icon = "eye"

    def get_link_url(self, datum):
        return reverse("horizon:project:protection_groups:operation_detail",
                       args=[datum.id])


class OperationsTable(tables.DataTable):
    OP_STATUS_CHOICES = (
        ("completed", True),
        ("in_progress", None),
        ("failed", False),
        ("cancelled", False),
    )

    operation_type = tables.Column(
        get_operation_type_display,
        verbose_name=_("Type"))
    status = tables.Column(
        "status", verbose_name=_("Status"),
        status=True, status_choices=OP_STATUS_CHOICES)
    progress = tables.Column(
        get_progress_display,
        verbose_name=_("Progress"))
    started_at = tables.Column("started_at", verbose_name=_("Started"))
    completed_at = tables.Column("completed_at", verbose_name=_("Completed"))
    error_summary = tables.Column(
        get_error_summary,
        verbose_name=_("Error"),
        truncate=60)

    class Meta:
        name = "operations"
        verbose_name = _("Operations")
        hidden_title = False
        status_columns = ["status"]
        row_class = UpdateOperationRow
        table_actions = ()
        row_actions = (ViewOperationDetails,)
        pagination_param = "op_marker"
        page_size = 10


# ─── Recovery Points Sub-Table (detail page) ─────────────────────────────

class CreateRecoveryPointAction(tables.Action):
    name = "create_recovery_point"
    verbose_name = _("Create Recovery Point")
    icon = "camera"
    classes = ("btn-primary",)
    requires_input = False

    def single(self, data_table, request, obj_id):
        pg_id = data_table.kwargs.get('pg_id', '')
        try:
            protectormgr.create_recovery_point(request, pg_id)
            messages.success(request,
                             _("Recovery point creation initiated."))
        except Exception:
            exceptions.handle(request,
                              _("Unable to create recovery point."))
        return redirect("horizon:project:protection_groups:detail",
                        pg_id)

    def handle(self, data_table, request, obj_ids):
        return self.single(data_table, request, None)


def format_rp_age(datum):
    seconds = getattr(datum, 'age_seconds', 0) or 0
    if seconds < 60:
        return "%ds" % seconds
    elif seconds < 3600:
        return "%dm" % (seconds // 60)
    elif seconds < 86400:
        return "%dh %dm" % (seconds // 3600, (seconds % 3600) // 60)
    return "%dd %dh" % (seconds // 86400, (seconds % 86400) // 3600)


def format_rp_replicated(datum):
    return _("Yes") if getattr(datum, 'is_replicated', False) else _("No")


def format_rp_consistent(datum):
    return _("Yes") if getattr(datum, 'is_consistent', False) else _("No")


class RecoveryPointsTable(tables.DataTable):
    name = tables.Column("name", verbose_name=_("Name"))
    created_at = tables.Column("created_at", verbose_name=_("Created At"))
    age = tables.Column(format_rp_age, verbose_name=_("Age"))
    replicated = tables.Column(format_rp_replicated,
                               verbose_name=_("Replicated"))
    consistent = tables.Column(format_rp_consistent,
                               verbose_name=_("Consistent"))

    class Meta:
        name = "recovery_points"
        verbose_name = _("Recovery Points")
        hidden_title = False
        table_actions = (CreateRecoveryPointAction,)
        row_actions = ()
        page_size = 10


