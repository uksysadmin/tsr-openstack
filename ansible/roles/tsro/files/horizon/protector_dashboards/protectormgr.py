
"""
================================================================================
FILE: horizon-plugin/dashboards/protectormgr.py
================================================================================
API wrapper — the bridge between Horizon views and the protector-api.
Equivalent to Trilio's workloadmgr.py.

This module uses the triliositerecovery client (from client/)
to communicate with the Protector REST API on port 8788.

All functions follow the same pattern:
  1. Create client from user's Keystone token
  2. Call the appropriate client manager method
  3. Return result or raise exception
"""

import logging
import json

from keystoneauth1 import exceptions as ks_exceptions

from django.conf import settings
from horizon import exceptions
from openstack_dashboard.api.base import url_for

from keystoneauth1 import session as ks_session
from keystoneauth1 import token_endpoint

# triliositerecovery is the packaged, standalone client
# (python3-triliositerecovery), deliberately rather than anything in the
# service tree: depending on the service would drag it onto the dashboard
# node. An in-tree copy called protectorclient used to exist alongside it
# and was removed -- nothing imported it, and every CLI change had to be
# made twice.
from triliositerecovery.v1 import client as protectorclient

LOG = logging.getLogger(__name__)


def api_error_message(ex, fallback):
    """What to show a user for `ex` -- the API's own words when it has them.

    The API's fault middleware emits a documented envelope,
    {"error": {"code", "message", "type"}}, and its message is curated at
    every status: a ProtectorException's own text, a static string for
    integrity and connection failures, and for anything unanticipated the
    exception TYPE -- never str() -- because SQLAlchemy puts the statement
    and every bound parameter in there, service credentials included. That
    middleware exists to make this message safe to show.

    keystoneauth rebuilds its HttpError from that envelope, so for those
    the message IS the API's, and it is usually the only thing telling the
    operator what to fix:

        auth_url is keystone.example:5000/v3, which is not an http(s) URL.
        Give the site's Keystone endpoint, e.g. ...

    Replacing that with the class name leaves "BadRequest" on screen and
    sends the operator to the logs for something we already worded for
    them.

    Anything else reaching here never went through the API -- a connection
    failure, a bug in this plugin -- and carries no such guarantee, so it
    is logged and replaced.
    """
    if isinstance(ex, ks_exceptions.HttpError):
        return str(ex)
    LOG.exception("Unexpected error in the DR dashboard")
    return fallback


# ---------------------------------------------------------------------------
# Client factory
# ---------------------------------------------------------------------------

class SiteRecoveryNotRegistered(Exception):
    """Site Recovery is absent from this user's Keystone catalogue.

    Raised instead of returning None. Every caller in this module already
    runs behind a view-level try/except that turns an exception into a
    message, so raising surfaces the real cause; returning None turned each
    of them into `AttributeError: 'NoneType' object has no attribute ...`,
    which the views reported as "Unable to retrieve sites." and similar --
    pointing the operator at the data rather than at the catalogue.
    """


def protector_api(request):
    """
    Create a protectorclient using the user's Keystone token.

    Needs Site Recovery in the Keystone catalogue. The charm registers it
    under service type 'disaster-recovery' with 'protector' as an extra
    type; older deployments registered 'protector' alone. Accept either,
    so clearing keystone-extra-service-types cannot silently break the
    dashboard while the catalogue still looks healthy.

    The protectorclient.Client class is the same one used by the CLI
    (client/triliositerecovery/v1/client.py). It exposes:
      .sites, .protection_groups, .members, .operations,
      .mappings, .tenant_mappings, .policies
    """
    protector_url = None
    for service_type in ('protector', 'disaster-recovery'):
        try:
            protector_url = url_for(request, service_type)
            break
        except exceptions.ServiceCatalogException:
            continue
    if protector_url is None:
        LOG.warning('Site Recovery not found in the Keystone service '
                    'catalog under type "protector" or "disaster-recovery"')
        raise SiteRecoveryNotRegistered(
            "Site Recovery is not registered in the Keystone catalogue. "
            "On a charm deployment, run: "
            "juju run trilio-site-recovery/leader register-service")

    # One client per request: a page makes 10-20 calls, and each used to
    # build its own session.
    cached = getattr(request, '_protector_client', None)
    if cached is not None and cached.endpoint == protector_url:
        return cached

    insecure = getattr(settings, 'OPENSTACK_SSL_NO_VERIFY', False)
    cacert = getattr(settings, 'OPENSTACK_SSL_CACERT', None)

    # Create a keystoneauth session from the user's token
    verify = not insecure
    if cacert:
        verify = cacert

    # Send the user's own (already project-scoped) token as is. The
    # identity Token plugin this replaces re-authenticated with it on every
    # call, minting a new token each time -- which the API then had to
    # validate against Keystone, missing its token cache every time: two
    # Keystone round trips per call, 9 to 17 calls a page.
    auth = token_endpoint.Token(protector_url, request.user.token.id)
    sess = ks_session.Session(auth=auth, verify=verify)

    c = protectorclient.Client(
        session=sess,
        endpoint=protector_url,
    )
    request._protector_client = c
    return c


# ---------------------------------------------------------------------------
# Sites
# ---------------------------------------------------------------------------

def site_list(request):
    """List all registered DR sites."""
    try:
        return protector_api(request).sites.list()
    except Exception as ex:
        LOG.exception("Failed to list sites: %s", ex)
        raise


def replication_audit(request):
    """What the arrays replicate that no protection group accounts for.

    Returns the report, or raises. Deliberately does NOT swallow into an
    empty dict the way storage_arrays does: an empty report reads as
    "nothing unaccounted for", which is the one answer this must never
    give by accident.
    """
    client = protector_api(request)
    url = client.endpoint + '/replication-audit'
    resp = client.session.get(url)
    if resp.status_code != 200:
        raise Exception(api_error_message(
            resp, 'The replication audit could not be run (HTTP %s)'
            % resp.status_code))
    return resp.json().get('replication_audit', {})


def storage_arrays(request):
    """Get storage array overview (admin only)."""
    try:
        client = protector_api(request)
        url = client.endpoint + '/storage-arrays'
        resp = client.session.get(url)
        if resp.status_code == 200:
            return resp.json().get('storage_arrays', {})
        return {}
    except Exception as ex:
        LOG.exception("Failed to get storage arrays: %s", ex)
        return {}


def site_local(request):
    """Get the local site (the site this protector instance is running on).

    Asked once per request: every row's actions ask it, and it cannot
    change mid-request. Without the service user's live role check, which
    only "site show" needs: it cost ~0.6 s a call, 11 calls on the list.
    Called through the API directly so it does not depend on the client
    copy installed beside Horizon knowing the parameter.
    """
    if hasattr(request, '_protector_local_site'):
        return request._protector_local_site
    try:
        local = protector_api(request).request(
            'sites/local?service_roles=false', 'GET').json().get('local_site')
    except Exception as ex:
        LOG.exception("Failed to get local site: %s", ex)
        local = None
    request._protector_local_site = local
    return local


def site_get(request, site_id):
    """Get a single site by ID or name."""
    try:
        return protector_api(request).sites.get(site_id)
    except Exception as ex:
        LOG.exception("Failed to get site %s: %s", site_id, ex)
        raise


def site_create(request, name, description='', auth_url='',
                region_name='RegionOne', **kwargs):
    """Register a new DR site (admin only)."""
    try:
        return protector_api(request).sites.create(
            name=name, description=description,
            auth_url=auth_url, region_name=region_name,
            **kwargs,
        )
    except Exception as ex:
        LOG.exception("Failed to create site: %s", ex)
        raise


def site_update(request, site_id, **kwargs):
    """Update a DR site."""
    try:
        return protector_api(request).sites.update(site_id, **kwargs)
    except Exception as ex:
        LOG.exception("Failed to update site %s: %s", site_id, ex)
        raise


def site_delete(request, site_id, force=False):
    """Delete a DR site."""
    try:
        return protector_api(request).sites.delete(site_id, force=force)
    except Exception as ex:
        LOG.exception("Failed to delete site %s: %s", site_id, ex)
        raise


def site_failover(request, site_id, failover_type='planned', force=False):
    """Execute site-level failover of ALL protection groups at a site.

    This is the "big red button" that fails over all PGs at a site
    simultaneously. Requires dr_site_admin role.

    Args:
        request: HTTP request
        site_id: Site ID to fail over
        failover_type: 'planned' or 'unplanned'
        force: Force failover even if validation fails

    Returns:
        SiteOperation record
    """
    try:
        return protector_api(request).sites.failover(
            site_id,
            failover_type=failover_type,
            force=force,
        )
    except Exception as ex:
        LOG.exception("Failed to execute site failover for %s: %s", site_id, ex)
        raise


def failover_to_this_site(request, failover_type='planned', force=False):
    """Simplified 'Failover to This Site' - Big Red Button.

    Fails over ALL protection groups that are NOT on this site TO this site.
    PGs already on this site are unaffected.

    This is the simplest failover UX - just "bring everything here".
    Requires dr_site_admin role.

    Args:
        request: HTTP request
        failover_type: 'planned' or 'unplanned'
        force: Force failover even if validation fails

    Returns:
        SiteOperation record
    """
    try:
        return protector_api(request).sites.failover_to_local(
            failover_type=failover_type,
            force=force,
        )
    except Exception as ex:
        LOG.exception("Failed to execute failover to this site: %s", ex)
        raise


# ---------------------------------------------------------------------------
# Site Operations (Site-Level DR Operations)
# ---------------------------------------------------------------------------

def site_operation_list(request, site_id=None, status=None, limit=50):
    """List site-level DR operations.

    Args:
        request: HTTP request
        site_id: Optional filter by site
        status: Optional filter by status
        limit: Maximum results (default 50)

    Returns:
        List of site operations
    """
    try:
        kwargs = {}
        if site_id:
            kwargs['site_id'] = site_id
        if status:
            kwargs['status'] = status
        if limit:
            kwargs['limit'] = limit
        return protector_api(request).site_operations.list(**kwargs)
    except Exception as ex:
        LOG.exception("Failed to list site operations: %s", ex)
        raise


def site_operation_get(request, operation_id):
    """Get a site operation with child operations.

    Args:
        request: HTTP request
        operation_id: Site operation ID

    Returns:
        SiteOperation with child_operations list
    """
    try:
        return protector_api(request).site_operations.get(operation_id)
    except Exception as ex:
        LOG.exception("Failed to get site operation %s: %s", operation_id, ex)
        raise


# ---------------------------------------------------------------------------
# Protection Groups
# ---------------------------------------------------------------------------

def protection_group_list(request, all_projects=False):
    """List protection groups for the current tenant (or all if admin)."""
    try:
        return protector_api(request).protection_groups.list(
            all_projects=all_projects)
    except Exception as ex:
        LOG.exception("Failed to list protection groups: %s", ex)
        raise


def protection_group_get(request, pg_id, all_projects=False):
    """Get protection group details."""
    try:
        return protector_api(request).protection_groups.get(
            pg_id, all_projects=all_projects)
    except Exception as ex:
        LOG.exception("Failed to get PG %s: %s", pg_id, ex)
        raise


def protection_group_create(request, name, description, primary_site_id,
                             secondary_site_id, replication_type='async',
                             volume_type_id=None):
    """Create a new protection group."""
    try:
        return protector_api(request).protection_groups.create(
            name=name, description=description,
            primary_site_id=primary_site_id,
            secondary_site_id=secondary_site_id,
            replication_type=replication_type,
            volume_type_id=volume_type_id,
        )
    except Exception as ex:
        LOG.exception("Failed to create protection group: %s", ex)
        raise


def protection_group_delete(request, pg_id):
    """Delete a protection group."""
    try:
        protector_api(request).protection_groups.delete(pg_id)
    except Exception as ex:
        LOG.exception("Failed to delete PG %s: %s", pg_id, ex)
        raise


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------

def member_list(request, pg_id):
    """List members (VMs) of a protection group."""
    try:
        return protector_api(request).protection_groups.list_members(pg_id)
    except Exception as ex:
        LOG.exception("Failed to list members for PG %s: %s", pg_id, ex)
        raise


def member_add(request, pg_id, instance_id, boot_order=0):
    """Add a VM instance to a protection group."""
    try:
        return protector_api(request).protection_groups.add_member(
            pg_id, instance_id, boot_order=boot_order)
    except Exception as ex:
        LOG.exception("Failed to add member to PG %s: %s", pg_id, ex)
        raise


def member_update(request, pg_id, member_id, **kwargs):
    """Update a member of a protection group."""
    try:
        return protector_api(request).protection_groups.update_member(
            pg_id, member_id, **kwargs)
    except Exception as ex:
        LOG.exception("Failed to update member %s: %s", member_id, ex)
        raise


def member_remove(request, pg_id, member_id):
    """Remove a member from a protection group."""
    try:
        protector_api(request).protection_groups.remove_member(pg_id, member_id)
    except Exception as ex:
        LOG.exception("Failed to remove member %s: %s", member_id, ex)
        raise


def member_validate(request, pg_id, instance_id):
    """Validate a VM for protection (pre-add check)."""
    try:
        return protector_api(request).protection_groups.validate_member(pg_id, instance_id)
    except Exception as ex:
        LOG.exception("Failed to validate member: %s", ex)
        raise


# ---------------------------------------------------------------------------
# DR Operations
# ---------------------------------------------------------------------------

def operation_list(request, pg_id=None):
    """List DR operations, optionally filtered by PG."""
    try:
        return protector_api(request).operations.list(pg_id=pg_id)
    except Exception as ex:
        LOG.exception("Failed to list operations: %s", ex)
        raise


def operation_get(request, operation_id):
    """Get a single operation."""
    try:
        return protector_api(request).operations.get(operation_id)
    except Exception as ex:
        LOG.exception("Failed to get operation %s: %s", operation_id, ex)
        raise


def failover(request, pg_id, failover_type='planned', **kwargs):
    """Initiate a failover."""
    try:
        return protector_api(request).operations.failover(
            pg_id, failover_type=failover_type, **kwargs)
    except Exception as ex:
        LOG.exception("Failed to initiate failover: %s", ex)
        raise


def failback(request, pg_id, **kwargs):
    """Initiate a failback."""
    try:
        return protector_api(request).operations.failback(pg_id, **kwargs)
    except Exception as ex:
        LOG.exception("Failed to initiate failback: %s", ex)
        raise


def failback_plan(request, pg_id, **kwargs):
    """What a failback would do, changing nothing.

    The engine's plan: strategy, the data production resumes on, what
    happens to the DR copy, instances to recreate, and -- when the failback
    cannot be taken back -- requires_confirmation with the confirm_token
    failback() must carry. Calls the API directly rather than through a
    client method, so it does not depend on the client copy installed
    beside Horizon being current.
    """
    try:
        return protector_api(request).request(
            f'protection-groups/{pg_id}/action', 'POST',
            json={'failback_plan': kwargs}).json().get('failback_plan') or {}
    except Exception as ex:
        LOG.exception("Failed to plan failback: %s", ex)
        raise


def test_failover(request, pg_id, **kwargs):
    """Initiate a test failover (non-disruptive)."""
    try:
        return protector_api(request).operations.test_failover(pg_id, **kwargs)
    except Exception as ex:
        LOG.exception("Failed to initiate test failover: %s", ex)
        raise


def cleanup_test_failover(request, pg_id, **kwargs):
    """Cleanup test failover resources."""
    try:
        return protector_api(request).operations.cleanup_test_failover(pg_id, **kwargs)
    except Exception as ex:
        LOG.exception("Failed to cleanup test failover: %s", ex)
        raise


def has_active_test_failover(request, pg_id):
    """Check if there's an uncleaned test failover for this PG.

    Logic: if the most recent test_failover is newer than the most recent
    test_cleanup, there are uncleaned test resources.
    """
    try:
        ops = protector_api(request).operations.list(pg_id)
        latest_test = None
        latest_cleanup = None
        for op in ops:
            op_type = op.get('operation_type', '').lower()
            op_status = op.get('status', '').lower()
            if op_type == 'test_failover' and op_status in ('completed', 'partial_success'):
                if latest_test is None:
                    latest_test = op
            elif op_type == 'test_cleanup' and op_status == 'completed':
                if latest_cleanup is None:
                    latest_cleanup = op

        if latest_test is None:
            return False
        if latest_cleanup is None:
            return True  # Test exists but no cleanup ever ran

        # Compare timestamps — test newer than cleanup means uncleaned
        test_time = latest_test.get('started_at', '')
        cleanup_time = latest_cleanup.get('started_at', '')
        return test_time > cleanup_time
    except Exception:
        pass
    return False


def sync_metadata(request, pg_id, direction='primary_to_secondary'):
    """Trigger metadata sync between sites."""
    try:
        return protector_api(request).operations.sync_metadata(pg_id, direction)
    except Exception as ex:
        LOG.exception("Failed to sync metadata: %s", ex)
        raise


def reconcile(request, pg_id):
    """Reconcile a protection group's state against live infrastructure.

    Returns the engine's reconcile result: status, current_primary,
    changes (list), warnings (list), and per-site VM counts.
    """
    try:
        return protector_api(request).operations.reconcile(pg_id)
    except Exception as ex:
        LOG.exception("Failed to reconcile PG %s: %s", pg_id, ex)
        raise


# ---------------------------------------------------------------------------
# Resource Mappings
# ---------------------------------------------------------------------------

def mapping_list(request, pg_id):
    """List resource mappings for a protection group."""
    try:
        return protector_api(request).mappings.list(pg_id)
    except Exception as ex:
        LOG.exception("Failed to list mappings: %s", ex)
        raise


def mapping_create(request, pg_id, resource_type, primary_id, secondary_id):
    """Create a resource mapping.

    Returns the API's whole reply: the mapping, and under 'dr_site'
    whether the DR site got it (the API pushes it there at once). Called
    directly so it does not depend on the client copy beside Horizon.
    """
    try:
        return protector_api(request).request(
            f'protection-groups/{pg_id}/mappings', 'POST',
            json={'mapping': {'resource_type': resource_type,
                              'primary_resource_id': primary_id,
                              'secondary_resource_id': secondary_id}}).json()
    except Exception as ex:
        LOG.exception("Failed to create mapping: %s", ex)
        raise


def mapping_prepare_floating_ips(request, pg_id, dr_network=None,
                                 dry_run=False):
    """Allocate and map a DR floating IP for every unmapped address.

    Calls the API directly rather than through a client method, so it does
    not depend on the client copy installed beside Horizon being current.
    """
    body = {'dry_run': dry_run}
    if dr_network:
        body['dr_network'] = dr_network
    try:
        return protector_api(request).request(
            f'protection-groups/{pg_id}/mappings/floating-ips/prepare',
            'POST', json=body).json()
    except Exception as ex:
        LOG.exception("Failed to prepare floating IP mappings: %s", ex)
        raise


def mapping_delete(request, pg_id, mapping_id):
    """Delete a resource mapping; return whether the DR site got it.

    The 'dr_site' part of the reply ({} from an older API, which answered
    204 and did not push).
    """
    try:
        resp = protector_api(request).request(
            f'protection-groups/{pg_id}/mappings/{mapping_id}', 'DELETE')
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json().get('dr_site') or {}
    except Exception as ex:
        LOG.exception("Failed to delete mapping %s: %s", mapping_id, ex)
        raise


# ---------------------------------------------------------------------------
# Tenant Mappings (Admin)
# ---------------------------------------------------------------------------

def tenant_mapping_list(request, all_tenants=False, remote_site_id=None):
    """List tenant mappings."""
    try:
        return protector_api(request).tenant_mappings.list(
            all_tenants=all_tenants, remote_site_id=remote_site_id)
    except Exception as ex:
        LOG.exception("Failed to list tenant mappings: %s", ex)
        raise


def tenant_mapping_get(request, mapping_id):
    """Get a tenant mapping."""
    try:
        return protector_api(request).tenant_mappings.get(mapping_id)
    except Exception as ex:
        LOG.exception("Failed to get tenant mapping: %s", ex)
        raise


def tenant_mapping_create(request, local_tenant_id, remote_site_id,
                           remote_tenant_id, description=None):
    """Create a tenant mapping between two sites."""
    try:
        return protector_api(request).tenant_mappings.create(
            local_tenant_id=local_tenant_id,
            remote_site_id=remote_site_id,
            remote_tenant_id=remote_tenant_id,
            description=description,
        )
    except Exception as ex:
        LOG.exception("Failed to create tenant mapping: %s", ex)
        raise


def tenant_mapping_delete(request, mapping_id):
    """Delete a tenant mapping."""
    try:
        protector_api(request).tenant_mappings.delete(mapping_id)
    except Exception as ex:
        LOG.exception("Failed to delete tenant mapping: %s", ex)
        raise


def tenant_mapping_validate(request, mapping_id):
    """Re-validate a tenant mapping."""
    try:
        return protector_api(request).tenant_mappings.validate(mapping_id)
    except Exception as ex:
        LOG.exception("Failed to validate tenant mapping: %s", ex)
        raise


# ---------------------------------------------------------------------------
# Replication Health
# ---------------------------------------------------------------------------

def replication_health(request, pg_id, probe=False):
    """Get replication health metrics for a protection group.

    Returns comprehensive health report including link status,
    sync status, replication lag, recovery points, and failover
    readiness assessment. probe=True also asks the DR site, live, what a
    failover would find there (resources, floating IPs) -- one group at a
    time, never from a list view.
    """
    try:
        return protector_api(request).protection_groups.replication_health(
            pg_id, probe=probe)
    except Exception as ex:
        LOG.exception("Failed to get replication health for PG %s: %s", pg_id, ex)
        raise


def recovery_points(request, pg_id, limit=20):
    """Get recovery points for a protection group.

    Lists available recovery points (snapshots) for async replication.
    """
    try:
        return protector_api(request).protection_groups.recovery_points(pg_id, limit=limit)
    except Exception as ex:
        LOG.exception("Failed to get recovery points for PG %s: %s", pg_id, ex)
        raise


def create_recovery_point(request, pg_id, suffix=None):
    """Create an on-demand recovery point for a protection group."""
    try:
        return protector_api(request).protection_groups.create_recovery_point(
            pg_id, suffix=suffix)
    except Exception as ex:
        LOG.exception("Failed to create recovery point for PG %s: %s", pg_id, ex)
        raise


# ---------------------------------------------------------------------------
# Site Resources (for resource mapping dropdowns)
# ---------------------------------------------------------------------------

def site_list_resources(request, site_id, resource_type, tenant_id=None):
    """List resources from a site.

    Fetches resources (networks, flavors, etc.) from the specified site
    as the caller's project, through a trust (as the engine does).

    Args:
        request: HTTP request
        site_id: Site ID to fetch resources from
        resource_type: Type of resource (networks, flavors, security_groups,
                      availability_zones, floating_ip_pools)
        tenant_id: Optional tenant ID for project-scoped resources

    Returns:
        List of resources with id, name, and display fields
    """
    try:
        return protector_api(request).sites.list_resources(
            site_id, resource_type, tenant_id=tenant_id
        )
    except Exception as ex:
        LOG.exception("Failed to list %s from site %s: %s", resource_type, site_id, ex)
        raise


def get_local_networks(request):
    """Get networks from local site using user's credentials."""
    try:
        from openstack_dashboard.api import neutron
        networks = neutron.network_list(request)
        return [
            {
                'id': net.id,
                'name': net.name,
                'display': f"{net.name} ({net.id[:8]}...)"
            }
            for net in networks
        ]
    except Exception as ex:
        LOG.exception("Failed to list local networks: %s", ex)
        return []


def get_local_flavors(request):
    """Get flavors from local site using user's credentials."""
    try:
        from openstack_dashboard.api import nova
        flavors = nova.flavor_list(request)
        return [
            {
                'id': f.id,
                'name': f.name,
                'display': f"{f.name} ({f.vcpus} vCPU, {f.ram}MB RAM)"
            }
            for f in flavors
        ]
    except Exception as ex:
        LOG.exception("Failed to list local flavors: %s", ex)
        return []


def get_local_security_groups(request):
    """Get security groups from local site using user's credentials."""
    try:
        from openstack_dashboard.api import neutron
        sgs = neutron.security_group_list(request)
        return [
            {
                'id': sg.id,
                'name': sg.name,
                'display': f"{sg.name} ({sg.id[:8]}...)"
            }
            for sg in sgs
        ]
    except Exception as ex:
        LOG.exception("Failed to list local security groups: %s", ex)
        return []


def get_local_availability_zones(request):
    """Get availability zones from local site using user's credentials."""
    try:
        from openstack_dashboard.api import nova
        azs = nova.availability_zone_list(request)
        return [
            {
                'id': az.zoneName,
                'name': az.zoneName,
                'display': az.zoneName
            }
            for az in azs if az.zoneState.get('available', True)
        ]
    except Exception as ex:
        LOG.exception("Failed to list local availability zones: %s", ex)
        return []


def get_local_floating_ips(request, instances=None):
    """The project's floating IPs on the local site.

    ``instances`` ({instance id: name}) keeps only the floating IPs on
    those VMs, named by VM: a group's mapping can only be for an address
    its own members have -- listing the whole project offered addresses
    of VMs in other groups.
    """
    try:
        from openstack_dashboard.api import neutron
        fips = neutron.tenant_floating_ip_list(request)
        if instances is not None:
            fips = [f for f in fips
                    if getattr(f, 'instance_id', None) in instances]
        return [
            {
                'id': f.id,
                'name': f.ip,
                'display': (
                    f"{f.ip} ({instances[f.instance_id]})"
                    if instances is not None else
                    f"{f.ip} (attached to {f.fixed_ip})"
                    if getattr(f, 'port_id', None) else f"{f.ip} (free)"),
            }
            for f in sorted(fips, key=lambda f: f.ip)
        ]
    except Exception as ex:
        LOG.exception("Failed to list local floating IPs: %s", ex)
        return []


def local_floating_ips_by_instance(request):
    """{instance id: [floating IP address, ...]} on this site, live.

    One Neutron call for the page. None when it cannot be read, so the
    caller can fall back to what was captured instead of showing "-".
    """
    try:
        from openstack_dashboard.api import neutron
        found = {}
        for f in neutron.tenant_floating_ip_list(request):
            if getattr(f, 'instance_id', None):
                found.setdefault(f.instance_id, []).append(f.ip)
        return found
    except Exception as ex:
        LOG.warning("Could not list this site's floating IPs: %s", ex)
        return None


def get_local_floating_ip_pools(request):
    """Get floating IP pools (external networks) from local site."""
    try:
        from openstack_dashboard.api import neutron
        networks = neutron.network_list(request, **{'router:external': True})
        return [
            {
                'id': net.id,
                'name': net.name,
                'display': f"{net.name} ({net.id[:8]}...)"
            }
            for net in networks
        ]
    except Exception as ex:
        LOG.exception("Failed to list local floating IP pools: %s", ex)
        return []


# ---------------------------------------------------------------------------
# Usage / Billing Reports (Admin)
# ---------------------------------------------------------------------------

def usage_summary(request):
    """Get per-tenant usage summary (admin only)."""
    try:
        return protector_api(request).usage.summary()
    except Exception as ex:
        LOG.exception("Failed to get usage summary: %s", ex)
        raise


def usage_report_download(request, period='monthly', start_date=None,
                           end_date=None):
    """Download usage report as PDF bytes (admin only)."""
    try:
        return protector_api(request).usage.report(
            period=period,
            start_date=start_date,
            end_date=end_date,
            fmt='pdf',
        )
    except Exception as ex:
        LOG.exception("Failed to download usage report: %s", ex)
        raise
