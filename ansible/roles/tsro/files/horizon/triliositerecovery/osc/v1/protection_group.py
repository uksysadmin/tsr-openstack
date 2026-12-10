"""Protection group commands"""

import shlex
import sys

from osc_lib.command import command
from osc_lib import utils
from triliositerecovery.osc.v1 import args
from triliositerecovery.v1.member_removal import removal_warning


class ListProtectionGroup(command.Lister):
    """List protection groups"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ListProtectionGroup, self).get_parser(prog_name))
        parser.add_argument(
            '--all-projects',
            action='store_true',
            help='Show protection groups from all projects (admin only)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        columns = (
            'ID',
            'Name',
            'Status',
            'Primary Site',
            'Secondary Site',
            'Members',
            'Created At',
        )

        kwargs = {}
        if parsed_args.all_projects:
            kwargs['all_projects'] = True

        data = client.protection_groups.list(**kwargs)

        return (columns, (
            (
                pg.get('id', ''),
                pg.get('name', ''),
                pg.get('status', ''),
                # Use site name if available, fall back to ID
                pg.get('primary_site_name') or pg.get('primary_site_id', ''),
                pg.get('secondary_site_name') or pg.get('secondary_site_id', ''),
                str(len(pg.get('members', []))),
                pg.get('created_at', '')
            )
            for pg in data
        ))


class ShowProtectionGroup(command.ShowOne):
    """Show protection group details"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ShowProtectionGroup, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--all-projects',
            action='store_true',
            help='Access protection group from any project (admin only)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        kwargs = {}
        if parsed_args.all_projects:
            kwargs['all_projects'] = True
        pg = client.protection_groups.get(parsed_args.protection_group, **kwargs)

        columns = (
            'id',
            'name',
            'description',
            'status',
            'replication_type',
            'primary_site_id',
            'primary_site_name',
            'secondary_site_id',
            'secondary_site_name',
            'current_primary_site_id',
            'current_primary_site_name',
            'consistency_group_id',
            'members',
            'resource_mappings',
            'replication_coverage',
            'next_step',
            'created_at',
            'updated_at',
        )

        data = (
            pg.get('id', ''),
            pg.get('name', ''),
            pg.get('description', ''),
            pg.get('status', ''),
            pg.get('replication_type', ''),
            pg.get('primary_site_id', ''),
            pg.get('primary_site_name', ''),
            pg.get('secondary_site_id', ''),
            pg.get('secondary_site_name', ''),
            pg.get('current_primary_site_id', ''),
            pg.get('current_primary_site_name', ''),
            pg.get('consistency_group_id', ''),
            str(pg.get('members', [])),
            _mapping_summary(pg),
            _coverage_summary(pg),
            _next_step(pg),
            pg.get('created_at', ''),
            pg.get('updated_at', ''),
        )

        return (columns, data)


def _next_step(pg):
    """What to run for a group a failover or failback left unfinished.

    A group in 'error' says nothing about why; the API names the
    operation that stopped part-way and where to run it again.
    """
    op = pg.get('interrupted_operation')
    if not op or op.get('operation_type') not in ('failover', 'failback'):
        return ''
    # Quoted: a group name is free text, and this is meant to be pasted.
    cmd = 'openstack dr %s %s' % (
        op['operation_type'], shlex.quote(pg.get('name') or pg.get('id', '')))
    if op.get('failover_type') in ('planned', 'unplanned'):
        cmd += ' --%s-type %s' % (op['operation_type'], op['failover_type'])
    where = (' On %s run: ' % op['resume_site_name']
             if op.get('resume_site_name') else ' Run: ')
    return '%s%s%s' % (op.get('message') or '', where, cmd)

class CreateProtectionGroup(command.ShowOne):
    """Create a new protection group"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(CreateProtectionGroup, self).get_parser(prog_name))
        parser.add_argument(
            'name',
            metavar='<name>',
            help='Protection group name',
        )
        parser.add_argument(
            '--description',
            metavar='<description>',
            help='Protection group description',
        )
        parser.add_argument(
            '--primary-site',
            metavar='<primary-site>',
            required=True,
            help='Primary site ID or name',
        )
        parser.add_argument(
            '--secondary-site',
            metavar='<secondary-site>',
            required=True,
            help='Secondary site ID or name',
        )
        parser.add_argument(
            '--replication-type',
            metavar='<replication-type>',
            choices=['async', 'active_dr'],
            default='async',
            help='Replication type (async or active_dr, default: async)',
        )
        parser.add_argument(
            '--volume-type',
            metavar='<volume-type>',
            help='Volume type ID or name for replication (required for async)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        if parsed_args.replication_type != 'active_dr' and not parsed_args.volume_type:
            raise SystemExit(
                "error: --volume-type is required for %s replication"
                % parsed_args.replication_type)

        kwargs = {
            'name': parsed_args.name,
            'primary_site_id': parsed_args.primary_site,
            'secondary_site_id': parsed_args.secondary_site,
            'replication_type': parsed_args.replication_type,
        }
        if parsed_args.volume_type:
            kwargs['volume_type_id'] = parsed_args.volume_type

        if parsed_args.description:
            kwargs['description'] = parsed_args.description

        pg = client.protection_groups.create(**kwargs)

        columns = (
            'id',
            'name',
            'description',
            'status',
            'primary_site_id',
            'secondary_site_id',
            'replication_type',
            'created_at',
        )

        data = (
            pg.get('id', ''),
            pg.get('name', ''),
            pg.get('description', ''),
            pg.get('status', ''),
            pg.get('primary_site_id', ''),
            pg.get('secondary_site_id', ''),
            pg.get('replication_type', ''),
            pg.get('created_at', ''),
        )

        # What this deployment does with networking, said once, here.
        # Nobody should learn that networks are never created by hitting a
        # blocked failover months later.
        networking = pg.get('networking')
        if networking:
            columns = columns + ('Networking',)
            data = data + (networking,)

        return (columns, data)

class DeleteProtectionGroup(command.Command):
    """Delete a protection group"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(DeleteProtectionGroup, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            nargs='+',
            help='Protection group(s) to delete (ID or name)',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force delete even if PG is in a transitional state',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        for pg in parsed_args.protection_group:
            kwargs = {}
            if parsed_args.force:
                kwargs['force'] = True
            result = client.protection_groups.delete(pg, **kwargs) or {}
            leftovers = result.get('leftovers') or []
            print(f"Protection group {pg} deleted")
            if leftovers:
                # The delete succeeded here and left something elsewhere.
                # Once the local record is gone nothing else knows these
                # exist, so this message is the only notice anyone gets.
                print(f"\n{len(leftovers)} resource(s) could not be removed "
                      f"and are left behind:")
                for item in leftovers:
                    print(f"  - {item}")


class UpdateProtectionGroup(command.ShowOne):
    """Update protection group

    Can also be used to reset status after manual recovery:
      openstack dr protection group set <pg> --status active --reset-to-primary
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(UpdateProtectionGroup, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--name',
            metavar='<name>',
            help='New name',
        )
        parser.add_argument(
            '--description',
            metavar='<description>',
            help='New description',
        )
        parser.add_argument(
            '--status',
            metavar='<status>',
            choices=['active', 'failed_over', 'error'],
            help='Set protection group status (admin only). '
                 'Use with caution - only for recovery from inconsistent state.',
        )
        parser.add_argument(
            '--reset-to-primary',
            action='store_true',
            help='Reset current_primary_site to original primary site. '
                 'Use after manual failback to sync state.',
        )
        parser.add_argument(
            '--reset-to-secondary',
            action='store_true',
            help='Set current_primary_site to secondary site. '
                 'Use after manual failover to sync state.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {}
        if parsed_args.name:
            kwargs['name'] = parsed_args.name
        if parsed_args.description:
            kwargs['description'] = parsed_args.description
        if parsed_args.status:
            kwargs['status'] = parsed_args.status
        if parsed_args.reset_to_primary:
            kwargs['reset_to_primary'] = True
        if parsed_args.reset_to_secondary:
            kwargs['reset_to_secondary'] = True

        pg = client.protection_groups.update(
            parsed_args.protection_group,
            **kwargs
        )

        columns = (
            'id',
            'name',
            'description',
            'status',
            'primary_site_id',
            'secondary_site_id',
            'current_primary_site_id',
            'updated_at',
        )

        data = (
            pg.get('id', ''),
            pg.get('name', ''),
            pg.get('description', ''),
            pg.get('status', ''),
            pg.get('primary_site_id', ''),
            pg.get('secondary_site_id', ''),
            pg.get('current_primary_site_id', ''),
            pg.get('updated_at', ''),
        )

        return (columns, data)


class AddMember(command.ShowOne):
    """Add instance to protection group.

    The instance must boot from a Cinder volume, and every volume attached
    to it must use a volume type carrying replication_enabled='<is> True'.

    boot_order is an integer, lowest first; VMs sharing a value start in
    parallel. Write it as a number, not a placeholder -- documentation
    generated with "--boot-order <n>" fails validation against this
    parser, which declares type=int.

    Example::

        openstack dr protection group member add web-tier-pg \\
            --instance 8abe6b31-d704-4728-931d-4d6ab25540ce \\
            --boot-order 1
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(AddMember, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--instance',
            metavar='<instance>',
            required=True,
            help='Instance ID to add',
        )
        parser.add_argument(
            '--boot-order',
            metavar='<boot-order>',
            type=int,
            default=0,
            help='Boot order priority (default: 0). Lower numbers start first. '
                 'VMs with the same boot order are started in parallel.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        member = client.protection_groups.add_member(
            parsed_args.protection_group,
            instance_id=parsed_args.instance,
            boot_order=parsed_args.boot_order
        )

        columns = (
            'id',
            'protection_group_id',
            'instance_id',
            'boot_order',
            'status',
            'added_at',
            'peer_site',
        )

        data = (
            member.get('id', ''),
            member.get('protection_group_id', ''),
            member.get('instance_id', ''),
            member.get('boot_order', 0),
            member.get('status', ''),
            member.get('added_at', ''),
            _peer_site(member),
        )

        return (columns, data)


class ValidateMember(command.ShowOne):
    """Validate if an instance can be added to a protection group

    This performs all validation checks without actually adding the instance.
    Use this to get detailed feedback about why an instance may not be
    eligible for protection.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ValidateMember, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--instance',
            metavar='<instance>',
            required=True,
            help='Instance ID to validate',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        result = client.protection_groups.validate_member(
            parsed_args.protection_group,
            instance_id=parsed_args.instance
        )

        # Format errors and warnings for display
        errors_str = ''
        if result.get('errors'):
            error_lines = []
            for err in result['errors']:
                error_lines.append(f"  [{err.get('code', 'ERROR')}] {err.get('message', '')}")
            errors_str = '\n'.join(error_lines)

        warnings_str = ''
        if result.get('warnings'):
            warning_lines = []
            for warn in result['warnings']:
                warning_lines.append(f"  [{warn.get('code', 'WARNING')}] {warn.get('message', '')}")
            warnings_str = '\n'.join(warning_lines)

        info_str = '\n'.join(f"  {i}" for i in result.get('info', []))

        columns = (
            'valid',
            'instance_id',
            'instance_name',
            'protection_group_id',
            'protection_group_name',
            'errors',
            'warnings',
            'info',
        )

        data = (
            'Yes' if result.get('valid') else 'No',
            result.get('instance_id', ''),
            result.get('instance_name', ''),
            result.get('protection_group_id', ''),
            result.get('protection_group_name', ''),
            errors_str or 'None',
            warnings_str or 'None',
            info_str or 'None',
        )

        return (columns, data)


class SetMember(command.ShowOne):
    """Update protection group member properties.

    boot_order is an integer, lowest first; VMs sharing a value start in
    parallel. Write it as a number, not a placeholder -- documentation
    generated with "--boot-order <n>" fails validation against this
    parser, which declares type=int.

    Example::

        openstack dr protection group member set web-tier-pg \\
            --member 123a372c-beff-46cb-9f09-6a206c5d2cc4 \\
            --boot-order 2
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(SetMember, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--member',
            metavar='<member>',
            required=True,
            help='Member ID to update',
        )
        parser.add_argument(
            '--boot-order',
            metavar='<boot-order>',
            type=int,
            required=True,
            help='Boot order priority. Lower numbers start first. '
                 'VMs with the same boot order are started in parallel.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        member = client.protection_groups.update_member(
            parsed_args.protection_group,
            parsed_args.member,
            boot_order=parsed_args.boot_order
        )

        columns = (
            'id',
            'instance_id',
            'instance_name',
            'boot_order',
            'status',
            'peer_site',
        )

        data = (
            member.get('id', ''),
            member.get('instance_id', ''),
            member.get('instance_name', ''),
            member.get('boot_order', 0),
            member.get('status', ''),
            _peer_site(member),
        )

        return (columns, data)


class RemoveMember(command.Command):
    """Remove instance from protection group"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(RemoveMember, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--member',
            metavar='<member>',
            required=True,
            help='Member ID to remove',
        )
        parser.add_argument(
            '--yes',
            action='store_true',
            help='Remove without prompting. What the removal does is '
                 'still printed.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        # Removal takes the instance's DR copy away, so say so and ask
        # first. stderr: stdout is for the command's own output.
        pg = client.protection_groups.get(parsed_args.protection_group)
        self.app.stderr.write(removal_warning(pg) + '\n')
        if not parsed_args.yes:
            if not sys.stdin.isatty():
                raise Exception(
                    "Removing a member needs confirmation and there is no "
                    "terminal to ask on. Read the above, then re-run with "
                    "--yes.")
            answer = input("Type 'yes' to remove it: ")
            if answer.strip().lower() != 'yes':
                raise Exception("Member not removed")

        client.protection_groups.remove_member(
            parsed_args.protection_group,
            parsed_args.member
        )
        # The API answers 202 and the engine does the array work after
        # this returns, so "removed" is something this command cannot
        # know. It can be refused -- a volume that will not leave the
        # storage group keeps the member, which is the safe outcome and
        # the one that used to look identical to success.
        print(f"Removal of member {parsed_args.member} requested.")
        print("The array work happens after this returns; the member shows "
              "status REMOVING until it is done. Follow it with:")
        print(f"  openstack dr protection group member list "
              f"{parsed_args.protection_group}")
        print("It leaves the list when removed. A member that turns ERROR "
              "was kept on purpose; its Reason column says why.")


class ListMember(command.Lister):
    """List protection group members"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ListMember, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        columns = (
            'ID',
            'Instance ID',
            'Instance Name',
            'Boot Order',
            'Status',
            'Added At',
            'Secondary Site Instance ID',
        )

        data = client.protection_groups.list_members(
            parsed_args.protection_group
        )

        def row(m):
            return (
                m.get('id', ''),
                m.get('instance_id', ''),
                m.get('instance_name', ''),
                m.get('boot_order', 0),
                m.get('status', ''),
                m.get('added_at', ''),
                m.get('secondary_site_instance_id', ''),
            )

        extra = []
        # The floating IPs captured for each VM: what a failover will look
        # up in the floating_ip mappings. Shown only when some VM has one.
        if any(m.get('floating_ips') for m in data):
            extra.append(('Floating IPs', lambda m: ', '.join(
                f.get('address', '') for f in m.get('floating_ips') or []
                if isinstance(f, dict))))
        # Removal is asynchronous -- the API answers 202 before the engine
        # tries anything -- so a refusal cannot come back as an error on
        # the command that asked for it. The reason lives on the member,
        # and this is where an operator looks next. The column appears
        # only when something has a reason, so a healthy listing is not
        # widened by an empty column.
        if any((m.get('status_reason') or '').strip() for m in data):
            extra.append(('Reason', lambda m: m.get('status_reason', '') or ''))

        columns = columns + tuple(name for name, _ in extra)
        return (columns, (row(m) + tuple(get(m) for _, get in extra)
                          for m in data))


class ShowReplicationHealth(command.ShowOne):
    """Show replication health metrics for a protection group

    Displays comprehensive health information including:
    - Link status (connected, mediator status for sync)
    - Sync status (in_sync, progress percentage)
    - Replication lag (seconds, bytes, RPO compliance)
    - Recovery points summary
    - Transfer performance
    - Failover readiness assessment
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ShowReplicationHealth, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--probe',
            action='store_true',
            default=False,
            help=('Also ask the recovery site, right now, whether the '
                  'networks, security groups and flavors this group needs '
                  'resolve there. Asked as the project this group recovers '
                  'into, so a network that exists but belongs to another '
                  'project is reported missing -- which is what a failover '
                  'would hit. Slower: it talks to the other site.'),
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        health = client.protection_groups.replication_health(
            parsed_args.protection_group,
            probe=parsed_args.probe,
        )

        # Format the output for display
        # Health report is nested under 'health_report' key
        health_report = health.get('health_report', {})
        link = health_report.get('link', {})
        sync = health_report.get('sync_status', {})
        lag = health_report.get('lag', {})
        recovery = health_report.get('recovery_points', {})
        transfer = health_report.get('transfer', {})
        failover = health.get('failover_validation', {})

        # Build link status string
        link_status = link.get('status', 'unknown')
        if link.get('connected'):
            link_str = f"{link_status} (connected)"
        else:
            link_str = f"{link_status} (disconnected)"
        if link.get('mediator_connected') is not None:
            mediator = 'connected' if link['mediator_connected'] else 'disconnected'
            link_str += f", mediator: {mediator}"

        # Build sync status string
        if sync.get('in_sync'):
            sync_str = "In Sync"
        else:
            progress = sync.get('sync_progress_pct', 0)
            sync_str = f"Syncing ({progress:.1f}%)"
        if sync.get('last_consistent_point'):
            sync_str += f", last consistent: {sync['last_consistent_point']}"

        # Build lag string
        lag_seconds = lag.get('lag_seconds') or 0
        lag_bytes = lag.get('lag_bytes') or 0
        rpo_compliant = lag.get('rpo_compliant', True)
        trend = lag.get('trend', 'stable')
        lag_str = f"{lag_seconds}s"
        if lag_bytes > 0:
            if lag_bytes > 1024 * 1024 * 1024:
                lag_str += f" ({lag_bytes / (1024*1024*1024):.2f} GB)"
            elif lag_bytes > 1024 * 1024:
                lag_str += f" ({lag_bytes / (1024*1024):.2f} MB)"
            else:
                lag_str += f" ({lag_bytes / 1024:.2f} KB)"
        lag_str += f" [RPO: {'compliant' if rpo_compliant else 'VIOLATION'}] [{trend}]"

        # Build recovery points string
        rp_total = recovery.get('total_count', 0)
        rp_replicated = recovery.get('replicated_count', 0)
        newest = recovery.get('newest_replicated', {})
        oldest = recovery.get('oldest_replicated', {})
        missed = recovery.get('missed_last_24h') or 0
        rp_str = f"{rp_replicated}/{rp_total} replicated"
        if newest:
            rp_str += f", newest: {newest.get('age_seconds', 0)}s ago"
        if missed > 0:
            rp_str += f", MISSED: {missed} in 24h"

        # Build transfer performance string
        throughput = transfer.get('throughput_bytes_per_sec') or 0
        if throughput > 1024 * 1024:
            throughput_str = f"{throughput / (1024*1024):.2f} MB/s"
        elif throughput > 1024:
            throughput_str = f"{throughput / 1024:.2f} KB/s"
        else:
            throughput_str = f"{throughput:.0f} B/s"
        keeping_up = transfer.get('keeping_up', True)
        throughput_str += f" [{'keeping up' if keeping_up else 'falling behind'}]"

        # Build failover readiness string
        can_failover = failover.get('can_failover', False)
        failover_msg = failover.get('message', '')
        blockers = failover.get('blockers', [])
        if can_failover:
            failover_str = f"READY - {failover_msg}"
        else:
            failover_str = f"NOT READY - {failover_msg}"
            if blockers:
                failover_str += f"\n  Blockers: {', '.join(blockers)}"

        # Data at risk
        data_risk_seconds = health.get('data_at_risk_seconds') or 0
        data_risk_bytes = health.get('data_at_risk_bytes') or 0
        if data_risk_bytes > 1024 * 1024 * 1024:
            data_risk_str = f"{data_risk_seconds}s ({data_risk_bytes / (1024*1024*1024):.2f} GB)"
        elif data_risk_bytes > 1024 * 1024:
            data_risk_str = f"{data_risk_seconds}s ({data_risk_bytes / (1024*1024):.2f} MB)"
        else:
            data_risk_str = f"{data_risk_seconds}s"

        columns = (
            'protection_group_id',
            'protection_group_name',
            'replication_type',
            'link_status',
            'sync_status',
            'replication_lag',
            'recovery_points',
            'transfer_performance',
            'data_at_risk',
            'failover_readiness',
            'network_readiness',
        )

        network_str = _network_readiness(health.get('network_health'))

        # Only present when --probe was asked for, so the row only appears
        # when it has been measured. An empty row would read as "nothing
        # wrong" for a check that never ran.
        target = health.get('target_resources')
        if target is not None:
            columns = columns + ('target_resources',)

        data = (
            health.get('protection_group_id', ''),
            health.get('protection_group_name', ''),
            health_report.get('replication_type', ''),
            link_str,
            sync_str,
            lag_str,
            rp_str,
            throughput_str,
            data_risk_str,
            failover_str,
        )

        data = data + (network_str,)

        if target is not None:
            status = (target.get('status') or 'unknown').upper()
            target_str = "%s - %s" % (status, target.get('message') or '')
            for problem in target.get('problems') or []:
                target_str += "\n  - %s" % problem
            # Warnings are things the operation will try to handle itself.
            # Shown because clearing them first is cheaper than finding out
            # mid-failover that it could not.
            for warning in target.get('warnings') or []:
                target_str += "\n  ~ %s" % warning
            checked = target.get('checked_at')
            if checked:
                target_str += "\n  checked %s" % checked
            data = data + (target_str,)

        # Also --probe only: each floating IP and what a failover would do
        # with it -- the DR address it gets, or why it cannot.
        fips = health.get('floating_ip_readiness')
        if fips is not None:
            fip_str = "%s - %s" % ((fips.get('status') or 'unknown').upper(),
                                   fips.get('message') or '')
            for f in fips.get('findings') or []:
                fip_str += "\n  %s %s -> %s [%s]" % (
                    f.get('member', ''), f.get('source') or '',
                    f.get('target') or '-', f.get('state', ''))
                if f.get('reason'):
                    fip_str += " %s" % f['reason']
            columns = columns + ('floating_ip_readiness',)
            data = data + (fip_str,)

        return (columns, data)


class ListRecoveryPoints(command.Lister):
    """List recovery points for a protection group

    Shows available recovery points (snapshots) for async replication.
    Recovery points can be used to select a specific point-in-time
    for failover operations.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ListRecoveryPoints, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--limit',
            metavar='<limit>',
            type=int,
            default=20,
            help='Maximum number of recovery points to return (default: 20)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        result = client.protection_groups.recovery_points(
            parsed_args.protection_group,
            limit=parsed_args.limit
        )

        columns = (
            'Name',
            'Created At',
            'Age',
            'Replicated',
            'Source',
        )

        points = result.get('recovery_points', [])

        def format_age(seconds):
            if seconds < 60:
                return f"{seconds}s"
            elif seconds < 3600:
                return f"{seconds // 60}m"
            elif seconds < 86400:
                return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
            else:
                return f"{seconds // 86400}d {(seconds % 86400) // 3600}h"

        return (columns, (
            (
                rp.get('name', ''),
                rp.get('created_at', ''),
                format_age(rp.get('age_seconds', 0)),
                'Yes' if rp.get('is_replicated') else 'No',
                rp.get('source', ''),
            )
            for rp in points
        ))


class CreateRecoveryPoint(command.ShowOne):
    """Create an on-demand recovery point for a protection group

    Creates a point-in-time snapshot that can be used for failover.
    For async replication, creates a protection group snapshot.
    For ActiveDR, creates volume snapshots of all volumes in the pod.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(CreateRecoveryPoint, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--suffix',
            metavar='<suffix>',
            help='Optional snapshot suffix (auto-generated if omitted)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        result = client.protection_groups.create_recovery_point(
            parsed_args.protection_group,
            suffix=parsed_args.suffix,
        )

        rp = result.get('recovery_point', result)
        columns = ('Name', 'Suffix', 'Created At', 'Type', 'Volumes')
        data = (
            rp.get('name', ''),
            rp.get('suffix', ''),
            rp.get('created_at', ''),
            rp.get('replication_type', ''),
            ', '.join(rp.get('volumes', [])) or 'N/A',
        )
        return columns, data


class SyncProtectionGroup(command.ShowOne):
    """Sync protection group with current VM state

    Detects and syncs changes to member VMs including:
    - Volume changes (added/removed disks)
    - Security group changes
    - Network changes
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(SyncProtectionGroup, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Only report changes without applying them',
        )
        parser.add_argument(
            '--volumes',
            action='store_true',
            default=None,
            help='Sync volume changes (default: all)',
        )
        parser.add_argument(
            '--security-groups',
            action='store_true',
            default=None,
            help='Sync security group changes (default: all)',
        )
        parser.add_argument(
            '--networks',
            action='store_true',
            default=None,
            help='Sync network changes (default: all)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        # Build sync options
        sync_options = {
            'dry_run': parsed_args.dry_run,
        }

        # If any specific option is set, only sync those
        # Otherwise, sync all by default
        any_specific = (parsed_args.volumes is not None or
                       parsed_args.security_groups is not None or
                       parsed_args.networks is not None)

        if any_specific:
            sync_options['volumes'] = parsed_args.volumes or False
            sync_options['security_groups'] = parsed_args.security_groups or False
            sync_options['networks'] = parsed_args.networks or False
        else:
            sync_options['volumes'] = True
            sync_options['security_groups'] = True
            sync_options['networks'] = True

        result = client.protection_groups.sync(
            parsed_args.protection_group,
            **sync_options
        )

        # Format output
        columns = (
            'protection_group_id',
            'protection_group_name',
            'dry_run',
            'total_members',
            'members_synced',
            'changes',
            'dr_site',
        )

        # Format changes for display
        # Each item in changes is a member result with nested changes
        member_results = result.get('changes', [])
        change_lines = []
        for member in member_results:
            member_name = member.get('instance_name') or member.get('member_id', 'unknown')
            member_changes = member.get('changes', [])
            status = member.get('status', '')
            if member_changes:
                for change in member_changes:
                    change_type = change.get('type', 'unknown')
                    details = []
                    if change.get('volume_id'):
                        details.append(f"volume: {change['volume_id']}")
                    if change.get('security_group'):
                        details.append(f"sg: {change['security_group']}")
                    if change.get('network'):
                        details.append(f"net: {change['network']}")
                    detail_str = ', '.join(details) if details else ''
                    applied = 'applied' if change.get('applied') else 'detected'
                    change_lines.append(f"  {member_name}: {change_type} ({detail_str}) [{applied}]")
            else:
                change_lines.append(f"  {member_name}: no changes [{status}]")
        changes_str = '\n'.join(change_lines) if change_lines else 'No members to sync'

        data = (
            result.get('protection_group_id', ''),
            result.get('protection_group_name', ''),
            str(result.get('dry_run', False)),
            str(result.get('total_members', 0)),
            str(result.get('members_synced', 0)),
            changes_str,
            # Whether the peer got it: the push is non-fatal, so a clean
            # exit alone does not say the DR site has the change.
            ('not pushed (dry run)' if result.get('dry_run')
             else f"NOT updated -- {result['sync_warning']}"
             if result.get('sync_warning') else 'updated'),
        )

        return (columns, data)


def _peer_site(member):
    """Whether the peer site got a member change.

    The push is non-fatal, so a clean exit alone does not say the DR site
    -- whose boot order a failover uses -- has it.
    """
    if member.get('sync_warning'):
        return f"NOT updated -- {member['sync_warning']}"
    return 'updated'


def _mapping_summary(pg):
    """One line saying whether anything was left unmapped, and where to look.

    Unmapped resources are the ones that bite at failover, and an operator
    should not have to know that a separate command exists to find out they
    are there. The reasons stay one command away so this line cannot crowd
    out the fields people opened `show` for.
    """
    summary = pg.get('resource_mappings')
    if not summary:
        return 'not available'

    mapped = summary.get('mapped', 0)
    unmapped = summary.get('unmapped', 0)
    differing = summary.get('differing', 0)

    if not mapped and not unmapped and not differing:
        # Nothing has been recorded, which is not the same as everything
        # being fine. Mappings are written during metadata sync and when a
        # member is added or removed, so a group that has never synced, or
        # has no members yet, has no rows at all -- and "0 mapped" reads as
        # though the question was asked and the answer was good. The
        # network readiness line on this same output already says this
        # properly; saying something different one line above it was the
        # confusing part.
        return ('none recorded yet -- add members, then '
                '"openstack dr metadata sync"')

    if not unmapped and not differing:
        return f"{mapped} mapped"

    if not unmapped:
        # Mapped but not equivalent: the right resource, permitting the
        # wrong thing. Worth its own wording -- "mapped" would read as fine.
        names = ', '.join(
            f"{r.get('resource_type')} {r.get('name')}"
            for r in (summary.get('differing_resources') or [])[:3]
        )
        return (f"{mapped} mapped, {differing} DIFFER from source"
                + (f" ({names})" if names else "")
                + " -- see 'dr protection group mapping list'")

    names = ', '.join(
        f"{r.get('resource_type')} {r.get('name')}"
        for r in (summary.get('unmapped_resources') or [])[:3]
    )
    more = len(summary.get('unmapped_resources') or []) - 3
    if more > 0:
        names += f", +{more} more"
    tail = f", {differing} differ" if differing else ""
    return (f"{mapped} mapped, {unmapped} UNMAPPED{tail}"
            + (f" ({names})" if names else "")
            + " -- see 'dr protection group mapping list --unmapped'")


def _coverage_summary(pg):
    """One line on whether the members' volumes are actually replicating.

    A volume can be tracked by the group and still not be in the replicated
    pod/pgroup on the array -- in which case a failover recovers the VM without
    it (data loss). That makes this the more serious sibling of the mapping
    summary. Coverage is "as of the last sync/reconcile", never the live
    instant; checked_at says when, so a stale 'ok' reads as stale.
    """
    summary = pg.get('replication_coverage')
    if not summary:
        return 'not available'

    status = summary.get('status')
    covered = summary.get('covered', 0)
    uncovered = summary.get('uncovered', 0)
    unverified = summary.get('unverified', 0)
    total = summary.get('total', 0)
    at = summary.get('checked_at')
    as_of = f" (as of {at})" if at else ""

    if status == 'empty' or total == 0:
        return 'no volumes tracked yet'

    if status == 'uncovered':
        names = ', '.join(
            str(v.get('name'))
            for v in (summary.get('uncovered_volumes') or [])[:3])
        more = len(summary.get('uncovered_volumes') or []) - 3
        if more > 0:
            names += f", +{more} more"
        return (f"{uncovered} of {total} NOT replicating -- data loss at "
                f"failover" + (f" ({names})" if names else "")
                + " -- run 'openstack dr protection group sync'")

    if status == 'unverified':
        return (f"{unverified} of {total} not checked yet{as_of} -- run "
                "'openstack dr protection group sync'")

    return f"{covered}/{total} replicating{as_of}"


def _network_readiness(nh):
    """Network readiness beside the storage figures, in the same register.

    Reports what the last metadata sync recorded, and says so. A network
    reported missing may have been created since; implying this was just
    measured would be the more useful-sounding lie.
    """
    if not nh:
        return 'not available'

    status = nh.get('status', 'unknown')
    if status == 'unknown':
        return f"unknown -- {nh.get('message', 'not collected')}"

    counts = f"{nh.get('mapped', 0)} mapped"
    if nh.get('unmapped'):
        counts += f", {nh['unmapped']} unmapped"
    if nh.get('differing'):
        counts += f", {nh['differing']} differ"

    out = f"{status.upper()} ({counts})"

    findings = nh.get('findings') or []
    if findings:
        blocking = [f for f in findings if f.get('severity') == 'blocking']
        shown = (blocking or findings)[:2]
        out += "; " + "; ".join(
            f"{f.get('resource_type')} {f.get('name')}" for f in shown)
        if len(findings) > len(shown):
            out += f", +{len(findings) - len(shown)} more"

    if nh.get('checked_at'):
        out += f" [as of last sync {nh['checked_at']}]"
    return out
