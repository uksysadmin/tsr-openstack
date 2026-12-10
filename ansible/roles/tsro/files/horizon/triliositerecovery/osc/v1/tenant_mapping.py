"""Tenant mapping management commands"""

from osc_lib.command import command
from osc_lib import utils
from triliositerecovery.osc.v1 import args


class ListTenantMapping(command.Lister):
    """List tenant mappings"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ListTenantMapping, self).get_parser(prog_name))
        parser.add_argument(
            # --all-projects is what every other dr command calls this
            # (protection group list/show, failover, failback, test
            # failover). This one shipped as --all-tenants, so a user who
            # learned the flag anywhere else gets "unrecognized arguments"
            # here -- which is how it was found. Both spellings work now;
            # --all-projects is the one to document.
            '--all-projects', '--all-tenants',
            dest='all_tenants',
            action='store_true',
            default=False,
            help='List mappings from all projects (admin only). '
                 '--all-tenants is accepted as an alias.',
        )
        parser.add_argument(
            '--remote-site',
            metavar='<remote-site>',
            help='Filter by remote site ID',
        )
        parser.add_argument(
            '--status',
            metavar='<status>',
            choices=['active', 'pending_validation', 'validation_failed', 'disabled'],
            help='Filter by status',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {}
        if parsed_args.all_tenants:
            kwargs['all_tenants'] = True
        if parsed_args.remote_site:
            kwargs['remote_site_id'] = parsed_args.remote_site
        if parsed_args.status:
            kwargs['status'] = parsed_args.status

        # Domain columns: a project name is not unique across domains, so the
        # name alone cannot identify the project a pairing points at.
        columns = ('ID', 'Local Tenant', 'Local Domain', 'Remote Site',
                   'Remote Tenant', 'Remote Domain', 'Status')

        data = client.tenant_mappings.list(**kwargs)

        return (columns, (
            (
                m.get('id', ''),
                m.get('local_tenant_name') or m.get('local_tenant_id', ''),
                m.get('local_tenant_domain', ''),
                m.get('remote_site_name') or m.get('remote_site_id', ''),
                m.get('remote_tenant_name') or m.get('remote_tenant_id', ''),
                m.get('remote_tenant_domain', ''),
                m.get('status', ''),
            )
            for m in data
        ))


class ShowTenantMapping(command.ShowOne):
    """Show tenant mapping details"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ShowTenantMapping, self).get_parser(prog_name))
        parser.add_argument(
            'mapping',
            metavar='<mapping>',
            help='Tenant mapping ID',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        mapping = client.tenant_mappings.get(parsed_args.mapping)

        columns = (
            'id',
            'local_site_id',
            'local_site_name',
            'local_tenant_id',
            'local_tenant_name',
            'local_tenant_domain',
            'remote_site_id',
            'remote_site_name',
            'remote_tenant_id',
            'remote_tenant_name',
            'remote_tenant_domain',
            'description',
            'status',
            'validated_at',
            'validation_error',
            'created_at',
            'created_by',
        )

        data = tuple(mapping.get(c, '') for c in columns)
        return (columns, data)


class CreateTenantMapping(command.ShowOne):
    """Create a new tenant mapping"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(CreateTenantMapping, self).get_parser(prog_name))
        parser.add_argument(
            '--local-tenant',
            metavar='<local-tenant>',
            required=True,
            help='Local tenant ID',
        )
        parser.add_argument(
            '--remote-site',
            metavar='<remote-site>',
            required=True,
            help='Remote site ID',
        )
        parser.add_argument(
            '--remote-tenant',
            metavar='<remote-tenant>',
            required=True,
            help='Remote tenant ID',
        )
        parser.add_argument(
            '--description',
            metavar='<description>',
            help='Description for the mapping',
        )
        parser.add_argument(
            '--skip-validation',
            action='store_true',
            default=False,
            help='Skip tenant validation (admin only)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {}
        if parsed_args.description:
            kwargs['description'] = parsed_args.description
        if parsed_args.skip_validation:
            kwargs['skip_validation'] = True

        mapping = client.tenant_mappings.create(
            local_tenant_id=parsed_args.local_tenant,
            remote_site_id=parsed_args.remote_site,
            remote_tenant_id=parsed_args.remote_tenant,
            **kwargs
        )

        columns = (
            'id',
            'local_site_name',
            'local_tenant_id',
            'local_tenant_name',
            'local_tenant_domain',
            'remote_site_name',
            'remote_tenant_id',
            'remote_tenant_name',
            'remote_tenant_domain',
            'status',
            'created_at',
        )

        data = tuple(mapping.get(c, '') for c in columns)
        return (columns, data)


class DeleteTenantMapping(command.Command):
    """Delete a tenant mapping"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(DeleteTenantMapping, self).get_parser(prog_name))
        parser.add_argument(
            'mapping',
            metavar='<mapping>',
            nargs='+',
            help='Tenant mapping(s) to delete (ID)',
        )
        parser.add_argument(
            '--no-sync-remote',
            action='store_true',
            default=False,
            help='Do not delete mapping on remote site',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        sync_remote = not parsed_args.no_sync_remote

        for mapping_id in parsed_args.mapping:
            client.tenant_mappings.delete(mapping_id, sync_remote=sync_remote)
            print(f"Tenant mapping {mapping_id} deleted")


class ValidateTenantMapping(command.ShowOne):
    """Re-validate a tenant mapping"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ValidateTenantMapping, self).get_parser(prog_name))
        parser.add_argument(
            'mapping',
            metavar='<mapping>',
            help='Tenant mapping ID to validate',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        result = client.tenant_mappings.validate(parsed_args.mapping)

        mapping = result.get('tenant_mapping', {})
        validation = result.get('validation_result', {})

        columns = (
            'id',
            'status',
            'validated_at',
            'validation_valid',
            'validation_errors',
        )

        data = (
            mapping.get('id', ''),
            mapping.get('status', ''),
            mapping.get('validated_at', ''),
            validation.get('valid', False),
            ', '.join(validation.get('errors', [])) or 'None',
        )

        return (columns, data)
