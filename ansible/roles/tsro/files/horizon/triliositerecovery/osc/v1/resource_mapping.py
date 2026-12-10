"""Resource mapping commands.

Auto-mapping runs during metadata sync, unattended. These commands are how
an operator finds out what it decided and why -- including the resources it
deliberately did not map, which are recorded with no target and a reason
rather than being left absent and unexplained.
"""
import re

from osc_lib.command import command
from triliositerecovery.osc.v1 import args


def _dr_site_text(dr_site, what):
    """Whether the DR site got a mapping change, for one line of output."""
    dr_site = dr_site or {}
    if dr_site.get('synced'):
        return 'synced to the DR site'
    if dr_site.get('synced') is False:
        return (f"NOT on the DR site yet -- {dr_site.get('warning')}")
    return (f'run "openstack dr protection group sync" so the DR site '
            f'has {what}')


def _api_message(exc):
    """The API's own error message, without keystoneauth's
    " (HTTP 503) (Request-ID: ...)" suffix."""
    text = getattr(exc, 'message', None) or str(exc)
    return re.sub(r'\s*\(HTTP \d+\).*$', '', str(text), flags=re.S)


class ListResourceMapping(command.Lister):
    """List resource mappings for a protection group, and why each reads as it does"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ListResourceMapping, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--type',
            metavar='<resource-type>',
            dest='resource_type',
            help='Only show one type: network, subnet, security_group, flavor',
        )
        parser.add_argument(
            '--unmapped',
            action='store_true',
            help='Only show resources that were considered but not mapped',
        )
        parser.add_argument(
            '--differing',
            action='store_true',
            help='Only show resources that are mapped but differ from the source',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        columns = (
            'ID',
            'Resource Type',
            'Source',
            'Target',
            'Status',
            'Set By',
            'Why',
        )

        data = client.mappings.list(parsed_args.protection_group)

        if parsed_args.resource_type:
            data = [m for m in data
                    if m.get('resource_type') == parsed_args.resource_type]
        if parsed_args.unmapped:
            data = [m for m in data if not m.get('secondary_resource_id')]
        if parsed_args.differing:
            data = [m for m in data
                    if m.get('secondary_resource_id')
                    and m.get('validated') is False]

        def target(m):
            # An empty target is a decision, not missing data: the resource
            # was considered and deliberately not mapped. Say so, rather
            # than printing a blank cell the reader has to interpret.
            return (m.get('secondary_resource_name')
                    or m.get('secondary_resource_id')
                    or 'not mapped')

        def status(m):
            # Three states, not two. A mapped resource can still be the
            # wrong shape, and that is the one an operator would otherwise
            # read as healthy.
            if not m.get('secondary_resource_id'):
                return 'not mapped'
            return 'ok' if m.get('validated') is not False else 'DIFFERS'

        def set_by(m):
            kind = m.get('mapping_type')
            if kind == 'explicit':
                return 'operator'
            if kind == 'auto_created':
                return 'created'
            if kind == 'auto':
                # 'auto' covers both a resource that was adopted and one
                # that was considered and not mapped. Calling the second
                # "adopted" beside a "not mapped" status contradicts itself.
                return 'adopted' if m.get('secondary_resource_id') else 'auto-map'
            return kind or ''

        return (columns, (
            (
                m.get('id', ''),
                m.get('resource_type', ''),
                m.get('primary_resource_name') or m.get('primary_resource_id', ''),
                target(m),
                status(m),
                set_by(m),
                m.get('decision_reason') or '',
            )
            for m in data
        ))


class CreateResourceMapping(command.ShowOne):
    """Map a source resource to a specific one on the target site

    An explicit mapping outranks anything auto-map derives, and auto-map
    will not overwrite it. Use this when the two sites name the same thing
    differently, or when adoption picked something you did not intend.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(CreateResourceMapping, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--resource-type',
            metavar='<type>',
            required=True,
            help='network, flavor, subnet, fixed_ip, floating_ip_pool or '
                 'floating_ip. subnet picks the DR subnet a source subnet\'s '
                 'NICs land on (ids or names; the DR subnet must be on the '
                 'network the source network maps to). fixed_ip gives one '
                 'NIC address a fixed DR address, inside the DR subnet '
                 'that NIC lands on; map the subnet first when the ranges '
                 'differ. A subnet or network mapping that fixed_ip '
                 'mappings use cannot be deleted until they are. To change '
                 'a mapping, delete it and create it again. floating_ip maps one primary floating IP to one DR '
                 'floating IP already allocated in this project on the DR '
                 'site; ids or addresses are accepted. floating_ip_pool '
                 'maps an external network to a DR one (ids or names): a '
                 'floating IP with no floating_ip mapping then gets a new '
                 'address from the DR pool at failover, released again at '
                 'failback. Run "protection group sync" afterwards so the '
                 'DR site has the mapping before it is needed',
        )
        parser.add_argument(
            '--primary-resource-id',
            metavar='<id>',
            required=True,
            help='Resource ID on the primary site (for floating_ip: the '
                 'floating IP address or id; for floating_ip_pool: the '
                 'external network id or name; for subnet: the subnet id '
                 'or name; for fixed_ip: the NIC\'s address)',
        )
        parser.add_argument(
            '--secondary-resource-id',
            metavar='<id>',
            required=True,
            help='Resource ID on the secondary site (for floating_ip: the '
                 'DR floating IP address or id; for floating_ip_pool: the '
                 'DR external network id or name; for subnet: the DR subnet '
                 'id or name; for fixed_ip: the DR address)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        mapping = client.mappings.create(
            parsed_args.protection_group,
            resource_type=parsed_args.resource_type,
            primary_resource_id=parsed_args.primary_resource_id,
            secondary_resource_id=parsed_args.secondary_resource_id,
        )

        # Names too: for a floating_ip mapping they are the two addresses,
        # where the target id alone is a UUID nobody recognises.
        columns = ('id', 'resource_type', 'primary_resource_id',
                   'primary_resource_name', 'secondary_resource_id',
                   'secondary_resource_name', 'mapping_type')
        return (columns + ('dr_site',),
                tuple(mapping.get(c, '') or '' for c in columns)
                + (_dr_site_text(mapping.get('dr_site'), 'it'),))


class DeleteResourceMapping(command.Command):
    """Remove a resource mapping, here and on the DR site

    The API sends the deletion to the DR site at once. An adopted mapping
    (network, flavor, ...) is re-derived by the next auto-map, so this is
    also how an explicit mapping is handed back to auto-map.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(DeleteResourceMapping, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            'mapping',
            metavar='<mapping-id>',
            help='Mapping ID (from "mapping list")',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        dr_site = client.mappings.delete(parsed_args.protection_group,
                                         parsed_args.mapping)
        self.app.stdout.write(
            f"Deleted; {_dr_site_text(dr_site, 'the deletion')}\n")


class PrepareFloatingIPs(command.ShowOne):
    """Give every unmapped floating IP of a group a DR address, one to one

    For each floating IP on the group's VMs that has no floating_ip mapping
    yet, allocates a floating IP in this project on the DR site and maps the
    two, then syncs the group so the DR site has the mappings. Prints the
    pairs, so DNS can be prepared before any failover. The DR addresses are
    the project's: failback never releases them. Run it again after adding
    VMs or floating IPs; mapped addresses are left alone.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(
            super(PrepareFloatingIPs, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--dr-network',
            metavar='<network>',
            help='DR external network to allocate from (id or name). '
                 'Default: the DR side of the address\'s floating_ip_pool '
                 'mapping, else the DR site\'s only external network',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be allocated and mapped; change nothing',
        )
        parser.add_argument(
            '--no-sync',
            action='store_true',
            help='Do not sync the group afterwards (run "protection group '
                 'sync" before a failover needs the mappings)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        result = client.mappings.prepare_floating_ips(
            parsed_args.protection_group,
            dr_network=parsed_args.dr_network,
            dry_run=parsed_args.dry_run)

        def lines(key, fmt):
            return '\n'.join(fmt(e) for e in result.get(key) or []) or '-'

        synced = 'no'
        message = result.get('message', '')
        if (result.get('prepared') and not parsed_args.dry_run
                and not parsed_args.no_sync):
            try:
                outcome = client.protection_groups.sync(
                    parsed_args.protection_group) or {}
                # A 200 can still mean the DR site missed it.
                problem = outcome.get('sync_warning')
            except Exception as e:
                # The mappings exist now; raising here would hide them.
                problem = _api_message(e)
            if problem:
                synced = f"no -- {problem}"
                message = message.replace(
                    ". Sync the group so the DR site has the mappings",
                    "; the DR site did not get them -- run \"openstack dr "
                    "protection group sync\" before a failover needs them")
            else:
                synced = 'yes'
                # The API asks for a sync it cannot run itself; this did.
                message = message.replace(
                    ". Sync the group so the DR site has the mappings",
                    "; group synced to the DR site")

        columns = ('message', 'prepared', 'already_mapped', 'skipped',
                   'synced')
        data = (
            message,
            lines('prepared', lambda e: (
                f"{e['member']}: {e['source']} -> "
                f"{e.get('target') or '(new address)'} "
                f"[{e.get('network', '')}]")),
            lines('already_mapped', lambda e: (
                f"{e['member']}: {e['source']} -> {e.get('target', '')}")),
            lines('skipped', lambda e: (
                f"{e['member']}: {e.get('source') or '-'}: "
                f"{e.get('reason', '')}")),
            synced,
        )
        return (columns, data)
