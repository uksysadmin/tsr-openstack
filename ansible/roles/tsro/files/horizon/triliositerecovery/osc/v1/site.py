"""Site management commands"""

from osc_lib.command import command
from triliositerecovery.osc.v1 import args


class ListSite(command.Lister):
    """List DR sites"""

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        columns = ('ID', 'Name', 'Status', 'Auth URL', 'Region')

        data = client.sites.list()

        # Convert list of dicts to list of tuples for display
        return (columns, (
            (
                s.get('id', ''),
                s.get('name', ''),
                s.get('status', ''),
                s.get('auth_url', ''),
                s.get('region_name', '')
            )
            for s in data
        ))


class ShowSite(command.ShowOne):
    """Show site details"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ShowSite, self).get_parser(prog_name))
        parser.add_argument(
            'site',
            metavar='<site>',
            help='Site ID or name',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        site = client.sites.get(parsed_args.site)

        columns = (
            'id',
            'name',
            'description',
            'status',
            'auth_url',
            'protector_api_url',
            'region_name',
            'service_username',
            'service_user_id',
            'service_project_name',
            'service_project_id',
            'service_user_domain_name',
            'service_user_domain_id',
            'service_project_domain_name',
            'service_project_domain_id',
            'service_user_roles',
            'capabilities',
            'created_at',
            'updated_at',
        )

        # Return data as a tuple matching the columns
        data = (
            site.get('id', ''),
            site.get('name', ''),
            site.get('description', ''),
            site.get('status', ''),
            site.get('auth_url', ''),
            site.get('protector_api_url', ''),
            site.get('region_name', ''),
            site.get('service_username', ''),
            site.get('service_user_id', ''),
            site.get('service_project_name', ''),
            site.get('service_project_id', ''),
            site.get('service_user_domain_name', ''),
            site.get('service_user_domain_id', ''),
            site.get('service_project_domain_name', ''),
            site.get('service_project_domain_id', ''),
            site.get('service_user_roles', ''),
            str(site.get('capabilities', {})),
            site.get('created_at', ''),
            site.get('updated_at', ''),
        )

        return (columns, data)


class CreateSite(command.ShowOne):
    """Register a new DR site.

    Argument contract, because three generated pages have got this wrong:
    the site NAME is positional, and ``--auth-url`` is the only flag argparse
    requires. There are no other mandatory flags. (There is deliberately no
    ``--site-type``: primary/secondary is a per-protection-group role, not a
    property of the site, so a site is registered by its real name alone.)

    The service-credential flags are optional to the parser and needed in
    practice. A site registered without ``--service-username`` and
    ``--service-password`` can only use the user-token trust path, so
    anything the engine does on its own -- scheduled recovery points,
    cross-site metadata sync, any work after the requesting user's token
    expires -- fails with "No service credentials configured and trust
    creation failed". Without ``--service-user-id`` the first tenant
    mapping fails with "Cannot resolve service user ID", because a service
    account that does not hold Keystone admin cannot read the user
    directory to resolve the name.

    Every value is per site. Each site runs its own Keystone, so the same
    ``protector`` user and ``service`` project have different UUIDs on each
    one; reusing a single set for both registrations points at a user that
    does not exist on the other side.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(CreateSite, self).get_parser(prog_name))
        parser.add_argument(
            'name',
            metavar='<name>',
            help='Site name',
        )
        parser.add_argument(
            '--description',
            metavar='<description>',
            help='Site description',
        )
        parser.add_argument(
            '--auth-url',
            metavar='<auth-url>',
            required=True,
            help='Keystone authentication URL for this site: the PUBLIC '
                 'endpoint, the one an operator uses. It is NOT compared to '
                 'keystone_authtoken.auth_url -- the engine learns which '
                 'site it runs on from local_site. What it must match is the '
                 'peer cluster\'s record of this same site, because that is '
                 'how the two recognise each other; register both sites on '
                 'both clusters with identical strings. Earlier releases did '
                 'compare it to keystone_authtoken.auth_url, and an operator '
                 'changing a site record to match that internal endpoint is '
                 'what broke cross-site tenant mapping for a customer.',
        )
        parser.add_argument(
            '--region',
            metavar='<region>',
            help='OpenStack region name',
        )
        parser.add_argument(
            '--service-username',
            metavar='<username>',
            help='Keystone username for cross-site validation',
        )
        parser.add_argument(
            '--service-password',
            metavar='<password>',
            help='Keystone password for cross-site validation',
        )
        parser.add_argument(
            '--service-project-name',
            metavar='<project>',
            help='Keystone project for cross-site validation (default: service)',
        )
        parser.add_argument(
            '--service-user-domain-name',
            metavar='<domain>',
            help='Keystone user domain (default: Default)',
        )
        parser.add_argument(
            '--service-project-domain-name',
            metavar='<domain>',
            help='Keystone project domain (default: Default)',
        )
        parser.add_argument(
            '--service-user-id',
            metavar='<user-id>',
            help='Keystone user ID of the service account on THIS site. Set it '
                 'in addition to --service-username, not instead of it: trust '
                 'creation resolves the service user by ID, and an account '
                 'without admin cannot read the Keystone user directory to look '
                 'the name up. Without it the first tenant mapping fails with '
                 '"Cannot resolve service user ID". Each site has its own '
                 'Keystone, so read the ID from the site you are registering: '
                 'openstack user show protector -f value -c id',
        )
        parser.add_argument(
            '--service-project-id',
            metavar='<project-id>',
            help='Keystone project ID (use instead of project name to avoid domain ambiguity)',
        )
        parser.add_argument(
            '--service-user-domain-id',
            metavar='<domain-id>',
            help='Keystone user domain ID (use instead of domain name)',
        )
        parser.add_argument(
            '--service-project-domain-id',
            metavar='<domain-id>',
            help='Keystone project domain ID (use instead of domain name)',
        )
        parser.add_argument(
            '--protector-api-url',
            metavar='<url>',
            help='Protector API URL on this site (e.g. https://protector.example.com:8788). '
                 'Set when the Protector API runs on a different host than Keystone.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {
            'name': parsed_args.name,
            'auth_url': parsed_args.auth_url,
        }

        if parsed_args.description:
            kwargs['description'] = parsed_args.description
        if parsed_args.region:
            kwargs['region_name'] = parsed_args.region
        for attr in ('service_username', 'service_password',
                     'service_project_name', 'service_user_domain_name',
                     'service_project_domain_name', 'service_user_id',
                     'service_project_id', 'service_user_domain_id',
                     'service_project_domain_id', 'protector_api_url'):
            val = getattr(parsed_args, attr, None)
            if val:
                kwargs[attr] = val

        site = client.sites.create(**kwargs)

        columns = (
            'id',
            'name',
            'description',
            'status',
            'auth_url',
            'protector_api_url',
            'region_name',
            'created_at',
        )

        # Return data as a tuple matching the columns
        data = (
            site.get('id', ''),
            site.get('name', ''),
            site.get('description', ''),
            site.get('status', ''),
            site.get('auth_url', ''),
            site.get('protector_api_url', ''),
            site.get('region_name', ''),
            site.get('created_at', ''),
        )

        return (columns, data)


class DeleteSite(command.Command):
    """Delete a DR site"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(DeleteSite, self).get_parser(prog_name))
        parser.add_argument(
            'site',
            metavar='<site>',
            nargs='+',
            help='Site(s) to delete (ID or name)',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Delete even if protection groups, tenant mappings or '
                 'operations still reference the site. Those rows are left '
                 'pointing at a site that no longer resolves, which breaks '
                 'failover for the groups involved.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        for site in parsed_args.site:
            client.sites.delete(site, force=parsed_args.force)
            print(f"Site {site} deleted")


class UpdateSite(command.ShowOne):
    """Update site information"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(UpdateSite, self).get_parser(prog_name))
        parser.add_argument(
            'site',
            metavar='<site>',
            help='Site ID or name',
        )
        parser.add_argument(
            '--name',
            metavar='<name>',
            help='New site name',
        )
        parser.add_argument(
            '--description',
            metavar='<description>',
            help='New description',
        )
        parser.add_argument(
            '--auth-url',
            metavar='<auth-url>',
            help='Keystone authentication URL. Must match '
                 'keystone_authtoken.auth_url in that site\'s protector.conf '
                 '-- see `site create --help`.',
        )
        parser.add_argument(
            '--region',
            metavar='<region>',
            help='OpenStack region name',
        )
        parser.add_argument(
            '--status',
            metavar='<status>',
            choices=['ACTIVE', 'MAINTENANCE', 'ERROR'],
            help='Site status',
        )
        parser.add_argument(
            '--service-username',
            metavar='<username>',
            help='Keystone username for cross-site validation',
        )
        parser.add_argument(
            '--service-password',
            metavar='<password>',
            help='Keystone password for cross-site validation',
        )
        parser.add_argument(
            '--service-project-name',
            metavar='<project>',
            help='Keystone project for cross-site validation (default: service)',
        )
        parser.add_argument(
            '--service-user-domain-name',
            metavar='<domain>',
            help='Keystone user domain (default: Default)',
        )
        parser.add_argument(
            '--service-project-domain-name',
            metavar='<domain>',
            help='Keystone project domain (default: Default)',
        )
        parser.add_argument(
            '--service-user-id',
            metavar='<user-id>',
            help='Keystone user ID of the service account on THIS site. Set it '
                 'in addition to --service-username, not instead of it: trust '
                 'creation resolves the service user by ID, and an account '
                 'without admin cannot read the Keystone user directory to look '
                 'the name up. Without it the first tenant mapping fails with '
                 '"Cannot resolve service user ID". Each site has its own '
                 'Keystone, so read the ID from the site you are registering: '
                 'openstack user show protector -f value -c id',
        )
        parser.add_argument(
            '--service-project-id',
            metavar='<project-id>',
            help='Keystone project ID (use instead of project name to avoid domain ambiguity)',
        )
        parser.add_argument(
            '--service-user-domain-id',
            metavar='<domain-id>',
            help='Keystone user domain ID (use instead of domain name)',
        )
        parser.add_argument(
            '--service-project-domain-id',
            metavar='<domain-id>',
            help='Keystone project domain ID (use instead of domain name)',
        )
        parser.add_argument(
            '--protector-api-url',
            metavar='<url>',
            help='Protector API URL on this site (e.g. https://protector.example.com:8788). '
                 'Set when the Protector API runs on a different host than Keystone.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {}
        if parsed_args.name:
            kwargs['name'] = parsed_args.name
        if parsed_args.description:
            kwargs['description'] = parsed_args.description
        if parsed_args.auth_url:
            kwargs['auth_url'] = parsed_args.auth_url
        if parsed_args.region:
            kwargs['region_name'] = parsed_args.region
        if parsed_args.status:
            kwargs['status'] = parsed_args.status
        for attr in ('service_username', 'service_password',
                     'service_project_name', 'service_user_domain_name',
                     'service_project_domain_name', 'service_user_id',
                     'service_project_id', 'service_user_domain_id',
                     'service_project_domain_id', 'protector_api_url'):
            val = getattr(parsed_args, attr, None)
            if val:
                kwargs[attr] = val

        site = client.sites.update(parsed_args.site, **kwargs)

        columns = (
            'id',
            'name',
            'description',
            'status',
            'auth_url',
            'protector_api_url',
            'region_name',
            'updated_at',
        )

        # Return data as a tuple matching the columns
        data = (
            site.get('id', ''),
            site.get('name', ''),
            site.get('description', ''),
            site.get('status', ''),
            site.get('auth_url', ''),
            site.get('protector_api_url', ''),
            site.get('region_name', ''),
            site.get('updated_at', ''),
        )

        return (columns, data)


class SiteFailover(command.ShowOne):
    """Execute site-level failover of ALL protection groups at a site.

    This is the "big red button" that fails over all PGs at a site
    simultaneously. Requires dr_site_admin role.

    The failover executes in parallel across all protection groups and
    continues even if some PGs fail (partial_success status).
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(SiteFailover, self).get_parser(prog_name))
        parser.add_argument(
            'site',
            metavar='<site>',
            help='Site ID or name to fail over',
        )
        parser.add_argument(
            '--failover-type',
            metavar='<type>',
            choices=['planned', 'unplanned'],
            default='planned',
            help='Failover type: planned (graceful) or unplanned (disaster)',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force failover even if validation fails for some PGs',
        )
        parser.add_argument(
            '--yes',
            '-y',
            action='store_true',
            help='Skip confirmation prompt',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        # Confirm unless --yes flag is provided
        if not parsed_args.yes:
            site = client.sites.get(parsed_args.site)
            site_name = site.get('name', parsed_args.site)
            confirm = input(
                f"\n*** WARNING: This will fail over ALL protection groups at site '{site_name}' ***\n"
                f"Type 'yes' to confirm: "
            )
            if confirm.lower() != 'yes':
                raise SystemExit("Aborted.")

        kwargs = {
            'failover_type': parsed_args.failover_type,
        }
        if parsed_args.force:
            kwargs['force'] = True

        result = client.sites.failover(parsed_args.site, **kwargs)

        columns = (
            'id',
            'site_id',
            'site_name',
            'operation_type',
            'status',
            'total_protection_groups',
            'completed_count',
            'failed_count',
            'progress',
            'started_at',
        )

        data = (
            result.get('id', ''),
            result.get('site_id', ''),
            result.get('site_name', ''),
            result.get('operation_type', ''),
            result.get('status', ''),
            result.get('total_protection_groups', 0),
            result.get('completed_count', 0),
            result.get('failed_count', 0),
            f"{result.get('progress', 0)}%",
            result.get('started_at', ''),
        )

        return (columns, data)


class FailoverToThisSite(command.ShowOne):
    """Simplified 'Failover to This Site' - Big Red Button.

    Fails over ALL protection groups that are NOT on this site TO this site.
    PGs already on this site are unaffected.

    This is the simplest failover operation - just "bring everything here".
    Requires dr_site_admin role.

    The failover executes in parallel and continues even if some PGs fail.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(FailoverToThisSite, self).get_parser(prog_name))
        parser.add_argument(
            '--failover-type',
            metavar='<type>',
            choices=['planned', 'unplanned'],
            default='planned',
            help='Failover type: planned (graceful) or unplanned (disaster)',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force failover even if validation fails for some PGs',
        )
        parser.add_argument(
            '--yes',
            '-y',
            action='store_true',
            help='Skip confirmation prompt',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        # Get the local site for confirmation message
        local_site = client.sites.local()
        local_site_name = local_site.get('name', 'this site') if local_site else 'this site'

        # Confirm unless --yes flag is provided
        if not parsed_args.yes:
            confirm = input(
                f"\n*** WARNING: This will fail over ALL protection groups to '{local_site_name}' ***\n"
                f"All PGs currently on remote sites will be brought to this site.\n"
                f"Type 'yes' to confirm: "
            )
            if confirm.lower() != 'yes':
                raise SystemExit("Aborted.")

        kwargs = {
            'failover_type': parsed_args.failover_type,
        }
        if parsed_args.force:
            kwargs['force'] = True

        result = client.sites.failover_to_local(**kwargs)

        columns = (
            'id',
            'site_id',
            'site_name',
            'operation_type',
            'status',
            'total_protection_groups',
            'completed_count',
            'failed_count',
            'progress',
            'started_at',
        )

        data = (
            result.get('id', ''),
            result.get('site_id', ''),
            result.get('site_name', ''),
            result.get('operation_type', ''),
            result.get('status', ''),
            result.get('total_protection_groups', 0),
            result.get('completed_count', 0),
            result.get('failed_count', 0),
            f"{result.get('progress', 0)}%",
            result.get('started_at', ''),
        )

        return (columns, data)


class ReplicationAudit(command.Lister):
    """Show volumes the arrays replicate that no protection group owns

    These are NOT protected. They have no managed recovery points and no
    failover; they are simply still being replicated, consuming capacity
    on the recovery array, and listed nowhere else in the product.

    They arrive three ways: a member removal whose storage half failed, a
    failover that stopped partway, or a Cinder volume force-deleted after
    its backend delete failed.

    Read-only. Removing any of them is the business of the cleanup tools,
    which refuse to disconnect a volume in order to delete it.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(
            super(ReplicationAudit, self).get_parser(prog_name))
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        report = client.sites.replication_audit()

        # Said before the rows, because an empty table from a partial read
        # is the one result that must not read as "nothing to see".
        self.app.stdout.write('%s\n' % report.get('message', ''))
        if not report.get('complete', True):
            self.app.stdout.write(
                'INCOMPLETE: %d array(s) could not be read (%s). Absence '
                'below does not mean absence on those arrays.\n'
                % (len(report.get('arrays_unreachable') or []),
                   ', '.join(report.get('arrays_unreachable') or [])))

        columns = ('Storage Group', 'Volume')
        return (columns, ((f.get('storage_group', ''), f.get('volume', ''))
                          for f in report.get('findings') or []))


class ListSiteOperation(command.Lister):
    """List site-level DR operations.

    Site operations track the progress of site-level failover/failback
    actions that affect multiple protection groups.

    Requires dr_site_admin role.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ListSiteOperation, self).get_parser(prog_name))
        parser.add_argument(
            '--site',
            metavar='<site>',
            help='Filter by site ID',
        )
        parser.add_argument(
            '--status',
            metavar='<status>',
            choices=['pending', 'running', 'completed', 'partial_success', 'failed'],
            help='Filter by status',
        )
        parser.add_argument(
            '--limit',
            metavar='<limit>',
            type=int,
            default=50,
            help='Maximum number of results (default: 50)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {}
        if parsed_args.site:
            kwargs['site_id'] = parsed_args.site
        if parsed_args.status:
            kwargs['status'] = parsed_args.status
        if parsed_args.limit:
            kwargs['limit'] = parsed_args.limit

        data = client.site_operations.list(**kwargs)

        columns = (
            'ID',
            'Site ID',
            'Type',
            'Status',
            'Total PGs',
            'Completed',
            'Failed',
            'Progress',
            'Started At',
        )

        return (columns, (
            (
                op.get('id', ''),
                op.get('site_id', ''),
                op.get('operation_type', ''),
                op.get('status', ''),
                op.get('total_protection_groups', 0),
                op.get('completed_count', 0),
                op.get('failed_count', 0),
                f"{op.get('progress', 0)}%",
                op.get('started_at', ''),
            )
            for op in data
        ))


class ShowSiteOperation(command.ShowOne):
    """Show details of a site-level DR operation.

    Includes the list of child operations (per-PG failovers) and
    any error summary for failed PGs.

    Requires dr_site_admin role.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ShowSiteOperation, self).get_parser(prog_name))
        parser.add_argument(
            'operation',
            metavar='<operation>',
            help='Site operation ID',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        op = client.site_operations.get(parsed_args.operation)

        # Format child operations for display
        child_ops = op.get('child_operations', [])
        child_summary = []
        for child in child_ops:
            status_emoji = '✓' if child.get('status') == 'completed' else '✗' if child.get('status') == 'failed' else '⋯'
            child_summary.append(f"{status_emoji} {child.get('protection_group_id', '')[:8]}... ({child.get('status', '')})")
        child_ops_str = '\n'.join(child_summary) if child_summary else 'None'

        # Format error summary
        error_summary = op.get('error_summary', [])
        if isinstance(error_summary, list) and error_summary:
            error_str = '\n'.join([
                f"- {e.get('pg_name', e.get('pg_id', 'Unknown'))}: {e.get('error', 'Unknown error')}"
                for e in error_summary
            ])
        else:
            error_str = 'None'

        columns = (
            'id',
            'site_id',
            'site_name',
            'operation_type',
            'status',
            'total_protection_groups',
            'completed_count',
            'failed_count',
            'progress',
            'started_at',
            'completed_at',
            'initiated_by',
            'child_operations',
            'error_summary',
        )

        data = (
            op.get('id', ''),
            op.get('site_id', ''),
            op.get('site_name', ''),
            op.get('operation_type', ''),
            op.get('status', ''),
            op.get('total_protection_groups', 0),
            op.get('completed_count', 0),
            op.get('failed_count', 0),
            f"{op.get('progress', 0)}%",
            op.get('started_at', ''),
            op.get('completed_at', ''),
            op.get('initiated_by', ''),
            child_ops_str,
            error_str,
        )

        return (columns, data)
