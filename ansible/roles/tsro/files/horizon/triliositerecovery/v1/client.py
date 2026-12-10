"""Protector v1 Client"""

import requests
from keystoneauth1 import session as ks_session


class Client(object):
    """Client for the Protector v1 API.

    :param session: keystoneauth session
    :type session: :py:class:`keystoneauth.adapter.Adapter`
    :param endpoint: Protector API endpoint URL
    :type endpoint: string
    :param region_name: Region name
    :type region_name: string
    """

    def __init__(self, session=None, endpoint=None, region_name=None, **kwargs):
        """Initialize a new client for the Protector v1 API."""
        self.session = session
        self.endpoint = endpoint
        self.region_name = region_name

        # Initialize resource managers
        self.sites = SiteManager(self)
        self.protection_groups = ProtectionGroupManager(self)
        self.operations = OperationManager(self)
        self.tenant_mappings = TenantMappingManager(self)
        self.mappings = ResourceMappingManager(self)
        self.site_operations = SiteOperationManager(self)
        self.usage = UsageManager(self)

    def request(self, url, method='GET', **kwargs):
        """Make an HTTP request to the API."""
        full_url = f"{self.endpoint}/{url}"
        return self.session.request(full_url, method, **kwargs)


class ResourceManager(object):
    """Base class for resource managers."""

    def __init__(self, client):
        self.client = client


class SiteManager(ResourceManager):
    """Manager for Site resources."""

    def list(self, **kwargs):
        """List all sites."""
        response = self.client.request('sites', 'GET')
        return response.json().get('sites', [])

    def replication_audit(self):
        """What the arrays replicate that no protection group accounts for.

        Read-only. A volume it reports is NOT protected -- it has no
        managed recovery points and no failover -- it is simply still
        being replicated, consuming capacity, and listed nowhere else.
        """
        response = self.client.request('replication-audit', 'GET')
        return response.json().get('replication_audit', {})

    def local(self):
        """Get the local site (the site this protector instance is running on)."""
        response = self.client.request('sites/local', 'GET')
        return response.json().get('local_site')

    def get(self, site_id):
        """Get a specific site."""
        response = self.client.request(f'sites/{site_id}', 'GET')
        return response.json().get('site', {})

    def create(self, **kwargs):
        """Create a new site."""
        response = self.client.request('sites', 'POST', json={'site': kwargs})
        return response.json().get('site', {})

    def update(self, site_id, **kwargs):
        """Update a site."""
        response = self.client.request(f'sites/{site_id}', 'PUT', json={'site': kwargs})
        return response.json().get('site', {})

    def delete(self, site_id, **kwargs):
        """Delete a site.

        Refused with 409 while a protection group, tenant mapping or
        operation still references the site. force=True proceeds anyway,
        which leaves those rows pointing at a site that no longer resolves.
        """
        params = '?force=true' if kwargs.get('force') else ''
        self.client.request(f'sites/{site_id}{params}', 'DELETE')

    def list_resources(self, site_id, resource_type, tenant_id=None):
        """List resources from a site.

        Fetches resources (networks, flavors, etc.) from the specified site
        using the site's stored service credentials.

        :param site_id: Site ID
        :param resource_type: Type of resource (networks, flavors, security_groups,
                             availability_zones, floating_ip_pools)
        :param tenant_id: Optional tenant ID for project-scoped resources
        :returns: List of resources with id, name, and display fields
        """
        params = {}
        if tenant_id:
            params['tenant_id'] = tenant_id
        response = self.client.request(
            f'sites/{site_id}/resources/{resource_type}',
            'GET',
            params=params
        )
        return response.json().get('resources', [])

    def failover(self, site_id, **kwargs):
        """Execute site-level failover of all protection groups at a site.

        This is the "big red button" that fails over ALL PGs at a site
        simultaneously. Requires dr_site_admin role.

        :param site_id: Site ID to fail over
        :param failover_type: 'planned' or 'unplanned' (default: planned)
        :param force: Force failover even if some PGs have issues
        :returns: SiteOperation record
        """
        response = self.client.request(
            f'sites/{site_id}/action',
            'POST',
            json={'failover': kwargs}
        )
        return response.json().get('site_operation', {})

    def failover_to_local(self, **kwargs):
        """Simplified 'Failover to This Site' - Big Red Button.

        Fails over ALL protection groups that are NOT on this site TO this site.
        PGs already on this site are unaffected.

        This is the simplest failover operation - just "bring everything here".
        Requires dr_site_admin role.

        :param failover_type: 'planned' or 'unplanned' (default: planned)
        :param force: Force failover even if some PGs have issues
        :returns: SiteOperation record
        """
        response = self.client.request(
            'site-failover',
            'POST',
            json=kwargs
        )
        return response.json().get('site_operation', {})


class SiteOperationManager(ResourceManager):
    """Manager for Site Operation resources."""

    def list(self, **kwargs):
        """List site operations.

        :param site_id: Filter by site ID
        :param status: Filter by status (pending, running, completed, partial_success, failed)
        :param limit: Max results (default 50)
        """
        params = {}
        if kwargs.get('site_id'):
            params['site_id'] = kwargs['site_id']
        if kwargs.get('status'):
            params['status'] = kwargs['status']
        if kwargs.get('limit'):
            params['limit'] = str(kwargs['limit'])
        response = self.client.request('site-operations', 'GET', params=params)
        return response.json().get('site_operations', [])

    def get(self, operation_id):
        """Get a specific site operation with child operations.

        :param operation_id: Site operation ID
        :returns: SiteOperation with child_operations list
        """
        response = self.client.request(f'site-operations/{operation_id}', 'GET')
        return response.json().get('site_operation', {})


class ProtectionGroupManager(ResourceManager):
    """Manager for Protection Group resources."""

    def list(self, **kwargs):
        """List all protection groups.

        :param all_projects: If True, list protection groups from all projects (admin only)
        """
        params = {}
        if kwargs.get('all_projects'):
            params['all_projects'] = 'true'
        response = self.client.request('protection-groups', 'GET', params=params)
        return response.json().get('protection_groups', [])

    def get(self, pg_id, **kwargs):
        """Get a specific protection group.

        :param all_projects: If True, access PG from any project (admin only)
        """
        params = {}
        if kwargs.get('all_projects'):
            params['all_projects'] = 'true'
        response = self.client.request(f'protection-groups/{pg_id}', 'GET', params=params)
        return response.json().get('protection_group', {})

    def create(self, **kwargs):
        """Create a new protection group."""
        response = self.client.request('protection-groups', 'POST',
                                       json={'protection_group': kwargs})
        return response.json().get('protection_group', {})

    def update(self, pg_id, **kwargs):
        """Update a protection group."""
        response = self.client.request(f'protection-groups/{pg_id}', 'PUT',
                                       json={'protection_group': kwargs})
        return response.json().get('protection_group', {})

    def delete(self, pg_id, **kwargs):
        """Delete a protection group.

        Returns the response body, which is empty on a clean delete (204)
        and carries a 'leftovers' list when the delete left something
        behind -- a --force that could not reach the peer, most often.
        """
        params = ''
        if kwargs.get('force'):
            params = '?force=true'
        response = self.client.request(
            f'protection-groups/{pg_id}{params}', 'DELETE')
        if response is None or getattr(response, 'status_code', 204) == 204:
            return {}
        try:
            return response.json() or {}
        except ValueError:
            return {}

    def add_member(self, pg_id, instance_id, boot_order=0):
        """Add a member to protection group."""
        body = {'member': {'instance_id': instance_id}}
        if boot_order != 0:
            body['member']['boot_order'] = boot_order
        response = self.client.request(f'protection-groups/{pg_id}/members', 'POST',
                                       json=body)
        return response.json().get('member', {})

    def validate_member(self, pg_id, instance_id):
        """Validate if an instance can be added to protection group.

        This performs all validation checks without actually adding the instance.
        Returns detailed validation results including errors and warnings.

        :param pg_id: Protection group ID or name
        :param instance_id: Instance UUID to validate
        :returns: Validation result with valid, errors, warnings, info, details
        """
        response = self.client.request(f'protection-groups/{pg_id}/members/validate', 'POST',
                                       json={'member': {'instance_id': instance_id}})
        return response.json().get('validation', {})

    def update_member(self, pg_id, member_id, **kwargs):
        """Update a member of a protection group."""
        response = self.client.request(
            f'protection-groups/{pg_id}/members/{member_id}', 'PUT',
            json={'member': kwargs})
        return response.json().get('member', {})

    def remove_member(self, pg_id, member_id):
        """Remove a member from protection group."""
        self.client.request(f'protection-groups/{pg_id}/members/{member_id}', 'DELETE')

    def list_members(self, pg_id):
        """List members of a protection group."""
        response = self.client.request(f'protection-groups/{pg_id}/members', 'GET')
        return response.json().get('members', [])

    def sync(self, pg_id, dry_run=False, volumes=True, security_groups=True, networks=True):
        """Sync protection group with current VM state.

        Detects and syncs changes to member VMs including volumes,
        security groups, and networks.

        :param pg_id: Protection group ID or name
        :param dry_run: If True, only report changes without applying them
        :param volumes: Sync volume changes
        :param security_groups: Sync security group changes
        :param networks: Sync network changes
        :returns: Sync result with list of changes
        """
        params = {
            'dry_run': str(dry_run).lower(),
            'volumes': str(volumes).lower(),
            'security_groups': str(security_groups).lower(),
            'networks': str(networks).lower(),
        }
        response = self.client.request(
            f'protection-groups/{pg_id}/sync',
            'POST',
            params=params
        )
        return response.json().get('sync_result', {})

    def replication_health(self, pg_id, probe=False):
        """Get replication health metrics for a protection group.

        Returns comprehensive health report including:
        - Link status (connected, mediator status for sync)
        - Sync status (in_sync, progress percentage)
        - Replication lag (seconds, bytes, RPO compliance)
        - Recovery points summary
        - Transfer performance
        - Failover readiness assessment

        :param pg_id: Protection group ID or name
        :param probe: also ask the target site, live, whether the networks,
            security groups and flavors a recovery needs resolve there --
            as the project this group recovers into, so one that belongs to
            another project counts as missing. Off by default because it
            talks to the peer.
        :returns: Replication health report with failover validation
        """
        path = f'protection-groups/{pg_id}/replication-health'
        if probe:
            path += '?probe=true'
        response = self.client.request(path, 'GET')
        return response.json().get('replication_health', {})

    def recovery_points(self, pg_id, limit=20):
        """Get recovery points for a protection group.

        Lists available recovery points (snapshots) for async replication.

        :param pg_id: Protection group ID or name
        :param limit: Maximum number of recovery points to return (default: 20)
        :returns: Recovery points summary with list of available points
        """
        params = {'limit': str(limit)}
        response = self.client.request(
            f'protection-groups/{pg_id}/recovery-points',
            'GET',
            params=params
        )
        return response.json()

    def create_recovery_point(self, pg_id, suffix=None):
        """Create an on-demand recovery point for a protection group.

        :param pg_id: Protection group ID or name
        :param suffix: Optional snapshot suffix
        :returns: Recovery point creation result
        """
        body = {}
        if suffix:
            body['suffix'] = suffix
        response = self.client.request(
            f'protection-groups/{pg_id}/recovery-points',
            'POST',
            json=body if body else None
        )
        return response.json()


class OperationManager(ResourceManager):
    """Manager for DR Operation resources."""

    def list(self, **kwargs):
        """List all operations."""
        response = self.client.request('operations', 'GET', params=kwargs)
        return response.json().get('operations', [])

    def get(self, operation_id):
        """Get a specific operation."""
        response = self.client.request(f'operations/{operation_id}', 'GET')
        return response.json().get('operation', {})

    def failover(self, pg_id, **kwargs):
        """Execute failover.

        :param all_projects: If True, access PG from any project (admin only)
        """
        params = {}
        if kwargs.pop('all_projects', False):
            params['all_projects'] = 'true'
        response = self.client.request(f'protection-groups/{pg_id}/action', 'POST',
                                       json={'failover': kwargs}, params=params)
        return response.json().get('operation', {})

    def failback(self, pg_id, **kwargs):
        """Execute failback.

        :param all_projects: If True, access PG from any project (admin only)
        """
        params = {}
        if kwargs.pop('all_projects', False):
            params['all_projects'] = 'true'
        response = self.client.request(f'protection-groups/{pg_id}/action', 'POST',
                                       json={'failback': kwargs}, params=params)
        return response.json().get('operation', {})

    def plan_failback(self, pg_id, **kwargs):
        """What a failback would do, changing nothing.

        Returns the plan; when it says requires_confirmation, pass its
        confirm_token to failback() to run exactly that plan.
        """
        params = {}
        if kwargs.pop('all_projects', False):
            params['all_projects'] = 'true'
        response = self.client.request(f'protection-groups/{pg_id}/action', 'POST',
                                       json={'failback_plan': kwargs}, params=params)
        return response.json().get('failback_plan', {})

    def reconcile(self, pg_id):
        """Reconcile PG state by inspecting live infrastructure."""
        response = self.client.request(f'protection-groups/{pg_id}/action', 'POST',
                                       json={'reconcile': {}})
        return response.json().get('reconcile', {})

    def test_failover(self, pg_id, **kwargs):
        """Execute test failover."""
        response = self.client.request(f'protection-groups/{pg_id}/action', 'POST',
                                       json={'test_failover': kwargs})
        return response.json().get('operation', {})

    def cleanup_test_failover(self, pg_id, **kwargs):
        """Cleanup test failover.

        Args:
            pg_id: Protection group ID
            **kwargs: Optional parameters:
                - operation_id: Specific test failover operation to clean up
                - force: Continue cleanup even if some resources fail to delete
        """
        response = self.client.request(f'protection-groups/{pg_id}/action', 'POST',
                                       json={'test_cleanup': kwargs})
        return response.json().get('operation', {})

    def cancel(self, operation_id, **kwargs):
        """Cancel an operation."""
        self.client.request(f'operations/{operation_id}/cancel', 'POST', json=kwargs)

    def sync_metadata(self, pg_id, direction='primary_to_secondary',
                      skip_local_sync=False):
        """Sync metadata between sites.

        direction and skip_local_sync go in the QUERY STRING, because that
        is where the handler reads them:

            direction = req.params.get('direction', 'primary_to_secondary')

        req.params is the query string plus form-encoded POST fields. A
        JSON body is in neither, so the direction this used to send in the
        body was silently dropped and every sync ran primary_to_secondary
        whatever the caller asked for -- including the Horizon plugin,
        which passes one.
        """
        params = {'direction': direction}
        if skip_local_sync:
            params['skip_local_sync'] = 'true'
        response = self.client.request(
            f'protection-groups/{pg_id}/sync-metadata', 'POST',
            json={'direction': direction}, params=params)
        return response.json()


class ResourceMappingManager(ResourceManager):
    """Manager for Resource Mapping resources (network, flavor, security group mappings)."""

    def list(self, pg_id, **kwargs):
        """List resource mappings for a protection group."""
        response = self.client.request(f'protection-groups/{pg_id}/mappings', 'GET')
        return response.json().get('mappings', [])

    def get(self, pg_id, mapping_id):
        """Get a specific resource mapping."""
        response = self.client.request(f'protection-groups/{pg_id}/mappings/{mapping_id}', 'GET')
        return response.json().get('mapping', {})

    def create(self, pg_id, **kwargs):
        """Create a resource mapping.

        :param pg_id: Protection group ID
        :param resource_type: Type of resource (network, flavor, security_group, availability_zone)
        :param primary_resource_id: Resource ID on primary site
        :param secondary_resource_id: Resource ID on secondary site
        """
        response = self.client.request(f'protection-groups/{pg_id}/mappings', 'POST',
                                       json={'mapping': kwargs})
        body = response.json()
        mapping = body.get('mapping', {})
        # Whether the API got the mapping to the DR site ({} from an older
        # API, which did not push it).
        mapping['dr_site'] = body.get('dr_site') or {}
        return mapping

    def prepare_floating_ips(self, pg_id, dr_network=None, dry_run=False):
        """Allocate a DR floating IP for every unmapped floating IP of a
        group and map the two one to one. Returns the pairs."""
        body = {'dry_run': dry_run}
        if dr_network:
            body['dr_network'] = dr_network
        response = self.client.request(
            f'protection-groups/{pg_id}/mappings/floating-ips/prepare',
            'POST', json=body)
        return response.json()

    def delete(self, pg_id, mapping_id):
        """Delete a resource mapping; return whether the DR site got it.

        {} from an older API, which answered 204 and did not push.
        """
        response = self.client.request(
            f'protection-groups/{pg_id}/mappings/{mapping_id}', 'DELETE')
        if response.status_code == 204 or not response.content:
            return {}
        return response.json().get('dr_site') or {}


class TenantMappingManager(ResourceManager):
    """Manager for Tenant Mapping resources."""

    def list(self, **kwargs):
        """List all tenant mappings.

        :param all_tenants: If True, list mappings from all tenants (admin only)
        :param remote_site_id: Filter by remote site ID
        :param status: Filter by status
        """
        params = {}
        if kwargs.get('all_tenants'):
            params['all_tenants'] = 'true'
        if kwargs.get('remote_site_id'):
            params['remote_site_id'] = kwargs['remote_site_id']
        if kwargs.get('status'):
            params['status'] = kwargs['status']
        response = self.client.request('tenant-mappings', 'GET', params=params)
        return response.json().get('tenant_mappings', [])

    def get(self, mapping_id):
        """Get a specific tenant mapping."""
        response = self.client.request(f'tenant-mappings/{mapping_id}', 'GET')
        return response.json().get('tenant_mapping', {})

    def create(self, local_tenant_id, remote_site_id, remote_tenant_id, **kwargs):
        """Create a new tenant mapping.

        :param local_tenant_id: Tenant ID on local site
        :param remote_site_id: Remote site ID
        :param remote_tenant_id: Tenant ID on remote site
        :param description: Optional description
        :param skip_validation: Skip tenant validation (admin only)
        """
        data = {
            'local_tenant_id': local_tenant_id,
            'remote_site_id': remote_site_id,
            'remote_tenant_id': remote_tenant_id,
        }
        if kwargs.get('description'):
            data['description'] = kwargs['description']
        if kwargs.get('skip_validation'):
            data['skip_validation'] = kwargs['skip_validation']

        response = self.client.request('tenant-mappings', 'POST',
                                       json={'tenant_mapping': data})
        return response.json().get('tenant_mapping', {})

    def delete(self, mapping_id, sync_remote=True):
        """Delete a tenant mapping.

        :param mapping_id: Mapping ID to delete
        :param sync_remote: Also delete on remote site (default True)
        """
        params = {'sync_remote': str(sync_remote).lower()}
        self.client.request(f'tenant-mappings/{mapping_id}', 'DELETE', params=params)

    def validate(self, mapping_id):
        """Re-validate a tenant mapping.

        :param mapping_id: Mapping ID to validate
        """
        response = self.client.request(f'tenant-mappings/{mapping_id}/validate', 'POST')
        return response.json()


class UsageManager(ResourceManager):
    """Manager for Usage / Billing reports (admin-only)."""

    def summary(self):
        """Get current usage summary per tenant."""
        response = self.client.request('usage/summary', 'GET')
        return response.json().get('usage_summary', {})

    def report(self, period='monthly', start_date=None, end_date=None,
               fmt='json'):
        """Get usage report.

        :param period: monthly, quarterly, or annual
        :param start_date: Explicit start date YYYY-MM-DD
        :param end_date: Explicit end date YYYY-MM-DD
        :param fmt: 'json' or 'pdf'
        :returns: dict for json, raw bytes for pdf
        """
        params = {'period': period, 'format': fmt}
        if start_date:
            params['start_date'] = start_date
        if end_date:
            params['end_date'] = end_date
        response = self.client.request('usage/report', 'GET', params=params)
        if fmt == 'pdf':
            return response.content
        return response.json().get('usage_report', {})


