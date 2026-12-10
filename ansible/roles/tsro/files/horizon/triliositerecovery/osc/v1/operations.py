"""DR operation commands"""

import json
import sys
import time

from osc_lib.command import command
from osc_lib import utils
from triliositerecovery.osc.v1 import args

# Terminal states an operation can settle in. Anything else means still
# running, so the poller keeps going until one of these or the deadline.
#
# These mirror OperationStatus and SiteOperationStatus in the server's
# models.py. They are duplicated rather than imported because this client
# ships as its own package and must not depend on the service -- so
# scripts/test_cli_wait.py cross-checks the two, and fails if the server
# grows a status that is in neither list here.
#
# partial_success is the one that bit us: site failover sets it when some
# protection groups succeed and others fail, and leaving it out meant
# --wait polled a finished operation until its 1800s timeout.
_TERMINAL = ('completed', 'failed', 'cancelled', 'error', 'partial_success')

# Still working -- keep polling. rolling_back belongs here and not above:
# the operation is undoing itself and has not settled yet.
_KNOWN_NON_TERMINAL = ('pending', 'running', 'rolling_back')

_POLL_SECONDS = 5


def _wait_for_operation(client, operation_id, timeout):
    """Block until `operation_id` settles, and return the final record.

    --wait used to be a lie. The flag existed on failover only, set a
    'wait' key in the request body, and nothing read it -- the action
    endpoint answers 202 the moment the operation is dispatched. There
    was no polling anywhere in this client, so the command returned
    immediately with status 'pending' while telling
    the operator it would "wait for failover to complete". Docs, the test
    suite and the release announcement all used it.

    Waiting is a client-side concern, so it is done here rather than asked
    of the API: the operation record is already pollable by design, and
    holding an HTTP request open for the length of a failover would be a
    worse answer.

    Raises RuntimeError on timeout -- deliberately not returning the
    half-finished record, because a caller that asked to wait should not
    silently receive an unfinished operation.
    """
    deadline = time.time() + timeout
    while True:
        operation = client.operations.get(operation_id)
        status = str(operation.get('status') or '').lower()
        if status in _TERMINAL:
            return operation
        if time.time() >= deadline:
            progress = operation.get('progress')
            raise RuntimeError(
                "Timed out after %ds waiting for operation %s; it is still "
                "%s%s and is still running on the server. Track it with: "
                "openstack dr operation show %s"
                % (timeout, operation_id, status or 'unknown',
                   '' if progress is None else ' at %s%%' % progress,
                   operation_id))
        time.sleep(min(_POLL_SECONDS, max(0, deadline - time.time())))


def _pool_note(fip):
    """' (new address, pool <name>)' for a floating IP failover allocated
    from a pool, whose address therefore changed; '' for a mapped one."""
    if isinstance(fip, dict) and fip.get('kind') == 'pool':
        return f" (new address, pool {fip.get('pool') or '-'})"
    return ''


def _identity_lines(plan):
    """A failover's per-NIC identity plan, one line per NIC:
    "<vm>: <MAC> <source IP> -> <DR address> [<state>] <reason>"."""
    return '\n'.join(
        f"{f.get('member', '')}: {f.get('mac') or '-'} "
        f"{f.get('source_ip') or '-'} -> {f.get('dr_ip') or '-'} "
        f"[{f.get('state', '')}]"
        + (f" {f['reason']}" if f.get('reason') else '')
        for f in plan or [] if isinstance(f, dict))


class ListOperation(command.Lister):
    """List DR operations"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ListOperation, self).get_parser(prog_name))
        parser.add_argument(
            '--protection-group',
            metavar='<protection-group>',
            help='Filter by protection group ID',
        )
        parser.add_argument(
            '--status',
            metavar='<status>',
            help='Filter by status',
        )
        parser.add_argument(
            '--operation-type',
            metavar='<operation-type>',
            help='Filter by operation type',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        columns = (
            'ID',
            'Protection Group',
            'Operation Type',
            'Status',
            'Progress',
            'Started At',
        )

        kwargs = {}
        if parsed_args.protection_group:
            kwargs['pg_id'] = parsed_args.protection_group
        if parsed_args.status:
            kwargs['status'] = parsed_args.status
        if parsed_args.operation_type:
            kwargs['operation_type'] = parsed_args.operation_type

        data = client.operations.list(**kwargs)

        return (columns, (
            (
                op.get('id', ''),
                op.get('protection_group_id', ''),
                op.get('operation_type', ''),
                op.get('status', ''),
                str(op.get('progress', 0)) + '%',
                op.get('started_at', '')
            )
            for op in data
        ))


class ShowOperation(command.ShowOne):
    """Show operation details"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(ShowOperation, self).get_parser(prog_name))
        parser.add_argument(
            'operation',
            metavar='<operation>',
            help='Operation ID',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        operation = client.operations.get(parsed_args.operation)

        columns = (
            'id',
            'protection_group_id',
            'operation_type',
            'status',
            'progress',
            'source_site',
            'target_site',
            'started_at',
            'completed_at',
            'error_message',
        )

        data = (
            operation.get('id', ''),
            operation.get('protection_group_id', ''),
            operation.get('operation_type', ''),
            operation.get('status', ''),
            str(operation.get('progress', 0)) + '%',
            operation.get('source_site', ''),
            operation.get('target_site', ''),
            operation.get('started_at', ''),
            operation.get('completed_at', ''),
            operation.get('error_message', ''),
        )

        # What an operation decided and left behind lives in result_data,
        # which this used to drop: a failback's warnings, the restore point
        # it resumed on, and a copy it kept because it was newer. Shown
        # when present, so the record can be found again later.
        result_data = operation.get('result_data') or {}
        extra = (
            ('warnings', '\n'.join(
                f"[{w.get('severity', '')}] "
                f"{w.get('message') or w.get('warning', '')}"
                for w in operation.get('warnings') or []
                if isinstance(w, dict))),
            ('floating_ips', '\n'.join(
                f"{f.get('instance', '')}: {f.get('source', '')} -> "
                f"{f.get('address', '')}" + _pool_note(f)
                for f in result_data.get('floating_ips_allocated') or []
                if isinstance(f, dict))),
            ('floating_ip_plan', '\n'.join(
                f"{f.get('member', '')}: {f.get('source', '')} -> "
                f"{f.get('target') or '-'} [{f.get('state', '')}]"
                + (f" {f['reason']}" if f.get('reason') else '')
                for f in result_data.get('floating_ip_plan') or []
                if isinstance(f, dict))),
            ('identity_plan', _identity_lines(
                result_data.get('identity_plan'))),
            ('restore_point', result_data.get('restore_point')),
            ('diverged_copy', result_data.get('diverged_copy')),
        )
        for name, value in extra:
            if value:
                columns += (name,)
                data += (value if isinstance(value, str)
                         else json.dumps(value, indent=1),)

        return (columns, data)


class Failover(command.ShowOne):
    """Execute failover operation

    Failover types:
    - planned: Orderly failover with graceful VM shutdown and final sync.
               On partial failure, ALL changes are rolled back.
    - unplanned: Emergency failover when primary site is down.
                 On partial failure, continues with successfully migrated VMs.

    Use --force to skip validation checks (use with caution).
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(Failover, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--failover-type',
            metavar='<failover-type>',
            choices=['planned', 'unplanned'],
            default='planned',
            help='Failover type (planned or unplanned, default: planned)',
        )
        parser.add_argument(
            '--recovery-point',
            metavar='<recovery-point>',
            help='Specific recovery point (snapshot) to failover to. '
                 'Use "openstack dr recovery point list" to see available points. '
                 'Accepts full name or suffix. If not specified, creates a new '
                 'snapshot (latest data). Use for ransomware/corruption recovery.',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force failover: skip validation and primary site operations',
        )
        parser.add_argument(
            '--timeout',
            metavar='<seconds>',
            type=int,
            default=30,
            help='Timeout for primary site connectivity check (default: 30)',
        )
        parser.add_argument(
            '--wait',
            action='store_true',
            help='Block until the operation finishes, polling its status. '
                 'Without this the command returns as soon as the operation '
                 'is accepted, with status "pending".',
        )
        parser.add_argument(
            '--wait-timeout',
            metavar='<seconds>',
            type=int,
            default=1800,
            help='How long --wait polls before giving up (default: 1800). '
                 'Giving up does not cancel anything -- the operation keeps '
                 'running on the server.',
        )
        parser.add_argument(
            '--network-mapping',
            metavar='<src-net-name>=<dst-net>',
            action='append',
            dest='network_mappings',
            help='Map a source network to a different network on the target site. '
                 'Format: source-network-name=target-network-id. The left side is the '
                 'source network NAME as it appears in `openstack dr operation show` '
                 'output -- the replicated instance metadata carries network names, '
                 'not UUIDs, so a source UUID here matches nothing. The right side '
                 'may be an id or a name. '
                 'Can be repeated. If omitted, networks are resolved by name.',
        )
        parser.add_argument(
            '--subnet-mapping',
            metavar='<src-subnet>=<dst-subnet>',
            action='append',
            dest='subnet_mappings',
            help='Map a source subnet to a different subnet on the target site. '
                 'Format: source-subnet-id=target-subnet-id. '
                 'Can be repeated. If omitted, subnets are resolved from the '
                 'mappings recorded at sync.',
        )
        parser.add_argument(
            '--flavor-mapping',
            metavar='<src-flavor>=<dst-flavor>',
            action='append',
            dest='flavor_mappings',
            help='Map a source flavor to a different flavor on the target site. '
                 'Format: source-flavor-id=target-flavor-id. '
                 'Can be repeated. If omitted, flavors are resolved by name.',
        )
        parser.add_argument(
            '--all-projects',
            action='store_true',
            help='Access protection group from any project (admin only)',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {
            'failover_type': parsed_args.failover_type,
            'timeout': parsed_args.timeout,
        }
        if parsed_args.recovery_point:
            kwargs['recovery_point'] = parsed_args.recovery_point
        if parsed_args.force:
            kwargs['force'] = True
        if parsed_args.network_mappings:
            network_mapping = {}
            for mapping in parsed_args.network_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid network mapping format: {mapping}. "
                                    f"Use format: source-net-id=target-net-id")
                src, dst = mapping.split('=', 1)
                network_mapping[src.strip()] = dst.strip()
            kwargs['network_mapping'] = network_mapping
        if parsed_args.subnet_mappings:
            subnet_mapping = {}
            for mapping in parsed_args.subnet_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid subnet mapping format: {mapping}. "
                                    f"Use format: source-subnet-id=target-subnet-id")
                src, dst = mapping.split('=', 1)
                subnet_mapping[src.strip()] = dst.strip()
            kwargs['subnet_mapping'] = subnet_mapping
        if parsed_args.flavor_mappings:
            flavor_mapping = {}
            for mapping in parsed_args.flavor_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid flavor mapping format: {mapping}. "
                                    f"Use format: source-flavor-id=target-flavor-id")
                src, dst = mapping.split('=', 1)
                flavor_mapping[src.strip()] = dst.strip()
            kwargs['flavor_mapping'] = flavor_mapping
        if parsed_args.all_projects:
            kwargs['all_projects'] = True

        operation = client.operations.failover(
            parsed_args.protection_group,
            **kwargs
        )

        if parsed_args.wait:
            operation = _wait_for_operation(
                client, operation.get('id'), parsed_args.wait_timeout)

        # Enhanced output for failover results
        columns = (
            'id',
            'protection_group_id',
            'operation_type',
            'failover_type',
            'status',
            'source_site',
            'target_site',
            'instances_created',
            'instances_failed',
            'started_at',
            'completed_at',
            'floating_ips',
            'warnings',
        )

        # Count instances
        instances_created = len(operation.get('instances_created', []))
        errors = operation.get('errors', [])
        instances_failed = len(errors)

        # Floating IPs attached on the DR site: source -> DR address.
        fips = operation.get('floating_ips_allocated') or []
        fips_str = '\n'.join(
            f"{f.get('instance', '')}: {f.get('source', '')} -> "
            f"{f.get('address', '')}" + _pool_note(f) for f in fips
            if isinstance(f, dict)) or 'None'

        # Format warnings. Volume-attach warnings carry their text under
        # 'warning', everything else under 'message'.
        warnings = operation.get('warnings', [])
        warnings_str = '; '.join([w.get('message') or w.get('warning', '')
                                  for w in warnings]) if warnings else 'None'

        data = (
            operation.get('id', ''),
            operation.get('protection_group_id', ''),
            operation.get('operation_type', ''),
            operation.get('failover_type', ''),
            operation.get('status', ''),
            operation.get('source_site', ''),
            operation.get('target_site', ''),
            str(instances_created),
            str(instances_failed),
            operation.get('started_at', ''),
            operation.get('completed_at', ''),
            fips_str,
            warnings_str,
        )

        return (columns, data)


def _format_failback_plan(plan):
    lines = [f"Failback plan ({plan.get('direction', '')}):",
             f"  strategy:     {plan.get('strategy')}"]
    for key, label in (('data', 'resumes on'), ('dr_instances', 'DR instances'),
                       ('dr_copy', 'DR copy'), ('end_state', 'end state')):
        if plan.get(key):
            lines.append(f"  {label + ':':<13} {plan[key]}")
    for r in plan.get('recreate') or []:
        lines.append(f"  recreate:     {r['name']} ({r['instance_id']} no "
                     f"longer exists)")
    if plan.get('recreate_note'):
        lines.append(f"                {plan['recreate_note']}")
    if plan.get('refused'):
        lines.append(f"  REFUSED:      {plan['refused']}")
    return '\n'.join(lines)


class Failback(command.ShowOne):
    """Execute failback operation

    Every failback is planned first. One that would resume production on
    data older than the DR copy, or recreate an instance, shows its plan
    and runs only once you confirm it -- exactly as shown; if anything
    changes in between, it is refused. --dry-run shows the plan only.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(Failback, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--resync',
            action='store_true',
            help='Resynchronize data before failback',
        )
        parser.add_argument(
            '--all-projects',
            action='store_true',
            help='Access protection group from any project (admin only)',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force failback even if validation fails',
        )
        parser.add_argument(
            '--failback-type',
            metavar='<failback-type>',
            choices=['planned', 'unplanned'],
            default='planned',
            help='Type of failback: planned (default) or unplanned',
        )
        parser.add_argument(
            '--network-mapping',
            metavar='<src-net-name>=<dst-net>',
            action='append',
            dest='network_mappings',
            help='Map a source network to a different network on the primary site. '
                 'Format: source-network-name=target-network-id. The left side is the '
                 'source network NAME as it appears in `openstack dr operation show` '
                 'output -- the replicated instance metadata carries network names, '
                 'not UUIDs, so a source UUID here matches nothing. The right side '
                 'may be an id or a name. '
                 'Can be repeated. If omitted, networks are resolved by name.',
        )
        parser.add_argument(
            '--subnet-mapping',
            metavar='<src-subnet>=<dst-subnet>',
            action='append',
            dest='subnet_mappings',
            help='Map a source subnet to a different subnet on the target site. '
                 'Format: source-subnet-id=target-subnet-id. '
                 'Can be repeated. If omitted, subnets are resolved from the '
                 'mappings recorded at sync.',
        )
        parser.add_argument(
            '--flavor-mapping',
            metavar='<src-flavor>=<dst-flavor>',
            action='append',
            dest='flavor_mappings',
            help='Map a source flavor to a different flavor on the primary site. '
                 'Format: source-flavor-id=target-flavor-id. '
                 'Can be repeated. If omitted, flavors are resolved by name.',
        )
        parser.add_argument(
            '--wait',
            action='store_true',
            help='Block until the operation finishes, polling its status. '
                 'Without this the command returns as soon as the operation '
                 'is accepted, with status "pending".',
        )
        parser.add_argument(
            '--wait-timeout',
            metavar='<seconds>',
            type=int,
            default=1800,
            help='How long --wait polls before giving up (default: 1800). '
                 'Giving up does not cancel anything -- the operation keeps '
                 'running on the server.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what the failback would do and change nothing.',
        )
        parser.add_argument(
            '--yes',
            action='store_true',
            help='Confirm the plan without prompting. The plan is still '
                 'fetched and shown, and the failback still runs only as '
                 'planned.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {}
        if parsed_args.resync:
            kwargs['resync'] = True
        if parsed_args.all_projects:
            kwargs['all_projects'] = True
        if parsed_args.force:
            kwargs['force'] = True
        if parsed_args.failback_type:
            kwargs['failover_type'] = parsed_args.failback_type
        if parsed_args.network_mappings:
            network_mapping = {}
            for mapping in parsed_args.network_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid network mapping format: {mapping}. "
                                    f"Use format: source-net-id=target-net-id")
                src, dst = mapping.split('=', 1)
                network_mapping[src.strip()] = dst.strip()
            kwargs['network_mapping'] = network_mapping
        if parsed_args.subnet_mappings:
            subnet_mapping = {}
            for mapping in parsed_args.subnet_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid subnet mapping format: {mapping}. "
                                    f"Use format: source-subnet-id=target-subnet-id")
                src, dst = mapping.split('=', 1)
                subnet_mapping[src.strip()] = dst.strip()
            kwargs['subnet_mapping'] = subnet_mapping
        if parsed_args.flavor_mappings:
            flavor_mapping = {}
            for mapping in parsed_args.flavor_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid flavor mapping format: {mapping}. "
                                    f"Use format: source-flavor-id=target-flavor-id")
                src, dst = mapping.split('=', 1)
                flavor_mapping[src.strip()] = dst.strip()
            kwargs['flavor_mapping'] = flavor_mapping

        plan = client.operations.plan_failback(
            parsed_args.protection_group, **dict(kwargs))
        # stderr: stdout carries the formatter's output (-f json), which
        # scripts parse.
        self.app.stderr.write(_format_failback_plan(plan) + '\n')
        if parsed_args.dry_run:
            return (('requires_confirmation', 'confirm_token'),
                    (plan.get('requires_confirmation'),
                     plan.get('confirm_token')))
        if plan.get('refused'):
            raise Exception(
                f"Failback refused: {plan['refused']}")
        if plan.get('requires_confirmation'):
            if not parsed_args.yes:
                if not sys.stdin.isatty():
                    raise Exception(
                        "This failback needs confirmation and there is no "
                        "terminal to ask on. Review the plan above, then "
                        "re-run with --yes.")
                answer = input("This cannot be undone. Type 'yes' to "
                               "proceed: ")
                if answer.strip().lower() != 'yes':
                    raise Exception("Failback not confirmed")
            kwargs['confirm_token'] = plan['confirm_token']

        operation = client.operations.failback(
            parsed_args.protection_group,
            **kwargs
        )

        if parsed_args.wait:
            operation = _wait_for_operation(
                client, operation.get('id'), parsed_args.wait_timeout)

        columns = (
            'id',
            'protection_group_id',
            'operation_type',
            'status',
            'source_site',
            'target_site',
            'started_at',
        )

        data = (
            operation.get('id', ''),
            operation.get('protection_group_id', ''),
            operation.get('operation_type', ''),
            operation.get('status', ''),
            operation.get('source_site', ''),
            operation.get('target_site', ''),
            operation.get('started_at', ''),
        )

        return (columns, data)


class Reconcile(command.ShowOne):
    """Reconcile protection group state with actual infrastructure.

    Inspects storage state, VMs, and operation history to determine the
    correct PG state. Fixes DB, links orphaned VMs, restarts SHUTOFF VMs
    on the site where storage is writable, and syncs to the peer site.

    Use this to recover from interrupted failover/failback operations.
    Works even when the primary site is unreachable.
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(Reconcile, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        result = client.operations.reconcile(
            parsed_args.protection_group,
        )

        changes = result.get('changes', [])
        changes_str = '\n'.join(changes) if changes else 'No changes needed'

        warnings = result.get('warnings', [])
        warnings_str = '\n'.join(warnings) if warnings else ''

        p_vms = result.get('primary_vms', {})
        s_vms = result.get('secondary_vms', {})

        def _fmt_counts(c):
            parts = []
            if c.get('active'):
                parts.append(f"{c['active']} active")
            if c.get('shutoff'):
                parts.append(f"{c['shutoff']} shutoff")
            if c.get('missing'):
                parts.append(f"{c['missing']} missing")
            return ', '.join(parts) if parts else 'none'

        columns = (
            'status',
            'current_primary',
            'storage_site',
            'primary_reachable',
            'primary_vms',
            'secondary_vms',
            'changes',
            'warnings',
        )
        data = (
            result.get('status', ''),
            result.get('current_primary', ''),
            result.get('storage_site', 'unknown'),
            str(result.get('primary_reachable', '')),
            _fmt_counts(p_vms),
            _fmt_counts(s_vms),
            changes_str,
            warnings_str,
        )

        return (columns, data)


class TestFailover(command.ShowOne):
    """Execute test failover (non-disruptive)

    Creates temporary VMs from a recovery point snapshot on an isolated
    test network. This allows validating DR readiness without affecting
    production workloads.

    REQUIREMENTS:
    - Must be executed from the secondary/DR site
    - Use --auto-network (recommended) or --network-mapping

    Examples:
        # Simplest: auto-create isolated test network
        openstack dr test failover my-pg --auto-network

        # With specific test network
        openstack dr test failover my-pg \\
            --network-mapping "prod-net-name=test-net-uuid"

        # With specific recovery point
        openstack dr test failover my-pg --auto-network \\
            --recovery-point "29"
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(TestFailover, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--auto-network',
            action='store_true',
            help='Auto-create an isolated test network (recommended). '
                 'The network is deleted during cleanup.',
        )
        parser.add_argument(
            '--network-mapping',
            metavar='<original-net-name>=<test-net>',
            action='append',
            dest='network_mappings',
            help='Map original network to isolated test network. '
                 'Format: original-network-name=test-network-id. The left side is '
                 'the source network NAME, not a UUID -- the replicated instance '
                 'metadata carries names only. The right side may be an id or a name. '
                 'Use instead of --auto-network for custom network setup.',
        )
        parser.add_argument(
            '--recovery-point',
            metavar='<recovery-point>',
            help='Specific recovery point name to use (default: latest replicated)',
        )
        parser.add_argument(
            '--subnet-mapping',
            metavar='<src-subnet>=<dst-subnet>',
            action='append',
            dest='subnet_mappings',
            help='Map a source subnet to a different subnet on the target site. '
                 'Format: source-subnet-id=target-subnet-id. '
                 'Can be repeated. If omitted, subnets are resolved from the '
                 'mappings recorded at sync.',
        )
        parser.add_argument(
            '--flavor-mapping',
            metavar='<original-flavor>=<test-flavor>',
            action='append',
            dest='flavor_mappings',
            help='Map original flavor to different flavor for test VMs. '
                 'Format: original-flavor-id=test-flavor-id',
        )
        parser.add_argument(
            '--security-group-mapping',
            metavar='<original-sg>=<test-sg>',
            action='append',
            dest='sg_mappings',
            help='Map original security group to test security group. '
                 'Format: original-sg-id=test-sg-id',
        )
        parser.add_argument(
            '--availability-zone',
            metavar='<az>',
            help='Target availability zone for test VMs',
        )
        parser.add_argument(
            '--instance-prefix',
            metavar='<prefix>',
            default='test-',
            help='Prefix for test instance names (default: "test-")',
        )
        parser.add_argument(
            '--all-projects',
            action='store_true',
            help='Access protection group from any project (admin only)',
        )
        parser.add_argument(
            '--wait',
            action='store_true',
            help='Block until the operation finishes, polling its status. '
                 'Without this the command returns as soon as the operation '
                 'is accepted, with status "pending".',
        )
        parser.add_argument(
            '--wait-timeout',
            metavar='<seconds>',
            type=int,
            default=1800,
            help='How long --wait polls before giving up (default: 1800). '
                 'Giving up does not cancel anything -- the operation keeps '
                 'running on the server.',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        # Parse network mappings
        network_mapping = {}
        if parsed_args.network_mappings:
            for mapping in parsed_args.network_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid network mapping format: {mapping}. "
                                  f"Use format: original-net-id=test-net-id")
                original, test = mapping.split('=', 1)
                network_mapping[original.strip()] = test.strip()

        # Validate: either --auto-network or --network-mapping must be specified
        if not parsed_args.auto_network and not network_mapping:
            raise Exception("Either --auto-network or --network-mapping is required. "
                          "Use --auto-network for automatic isolated network creation.")

        # Parse flavor mappings
        flavor_mapping = {}
        subnet_mapping = {}
        if parsed_args.subnet_mappings:
            for mapping in parsed_args.subnet_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid subnet mapping format: {mapping}. "
                                    f"Use format: source-subnet-id=target-subnet-id")
                src, dst = mapping.split('=', 1)
                subnet_mapping[src.strip()] = dst.strip()
        if parsed_args.flavor_mappings:
            for mapping in parsed_args.flavor_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid flavor mapping format: {mapping}")
                original, test = mapping.split('=', 1)
                flavor_mapping[original.strip()] = test.strip()

        # Parse security group mappings
        sg_mapping = {}
        if parsed_args.sg_mappings:
            for mapping in parsed_args.sg_mappings:
                if '=' not in mapping:
                    raise Exception(f"Invalid security group mapping format: {mapping}")
                original, test = mapping.split('=', 1)
                sg_mapping[original.strip()] = test.strip()

        kwargs = {
            'instance_prefix': parsed_args.instance_prefix,
        }

        if parsed_args.auto_network:
            kwargs['auto_network'] = True
        if network_mapping:
            kwargs['network_mapping'] = network_mapping

        if flavor_mapping:
            kwargs['flavor_mapping'] = flavor_mapping

        if subnet_mapping:
            kwargs['subnet_mapping'] = subnet_mapping

        if sg_mapping:
            kwargs['security_group_mapping'] = sg_mapping

        if parsed_args.recovery_point:
            kwargs['recovery_point'] = parsed_args.recovery_point

        if parsed_args.availability_zone:
            kwargs['availability_zone'] = parsed_args.availability_zone

        if parsed_args.all_projects:
            kwargs['all_projects'] = True

        operation = client.operations.test_failover(
            parsed_args.protection_group,
            **kwargs
        )

        if parsed_args.wait:
            operation = _wait_for_operation(
                client, operation.get('id'), parsed_args.wait_timeout)

        columns = (
            'id',
            'protection_group_id',
            'operation_type',
            'status',
            'recovery_point_used',
            'test_instances_count',
            'started_at',
        )

        # Extract info from operation result
        result_data = operation.get('result_data') or {}
        if isinstance(result_data, str):
            import json
            try:
                result_data = json.loads(result_data)
            except:
                result_data = {}

        rp_used = result_data.get('recovery_point_used') or {}
        rp_name = rp_used.get('name', 'N/A') if isinstance(rp_used, dict) else 'N/A'
        test_instances = result_data.get('test_instances', [])

        data = (
            operation.get('id', ''),
            operation.get('protection_group_id', ''),
            operation.get('operation_type', ''),
            operation.get('status', ''),
            rp_name,
            len(test_instances),
            operation.get('started_at', ''),
        )

        # A test failover assigns no floating IPs; it reports what a real
        # failover would attach, so a test also proves the addresses.
        plan = result_data.get('floating_ip_plan') or []
        if plan:
            columns += ('floating_ip_plan',)
            data += ('\n'.join(
                f"{f.get('member', '')}: {f.get('source', '')} -> "
                f"{f.get('target') or '-'} [{f.get('state', '')}]"
                + (f" {f['reason']}" if f.get('reason') else '')
                for f in plan if isinstance(f, dict)),)
        # Nor does it use the reserved ports; it reports them the same way.
        identity = _identity_lines(result_data.get('identity_plan'))
        if identity:
            columns += ('identity_plan',)
            data += (identity,)

        return (columns, data)


class CleanupTestFailover(command.ShowOne):
    """Cleanup test failover resources

    Deletes the test VMs and cloned volumes created during a previous
    test failover operation.

    Examples:
        # Cleanup most recent test failover for a protection group
        openstack dr test failover cleanup my-pg

        # Cleanup specific test failover operation
        openstack dr test failover cleanup my-pg --operation <operation-id>

        # Force cleanup (continue even if some resources fail to delete)
        openstack dr test failover cleanup my-pg --force
    """

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(CleanupTestFailover, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--operation',
            metavar='<operation-id>',
            help='Specific test failover operation ID to clean up '
                 '(default: most recent test failover)',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force cleanup - continue even if some resources fail to delete',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        kwargs = {
            'force': parsed_args.force,
        }

        if parsed_args.operation:
            kwargs['operation_id'] = parsed_args.operation

        result = client.operations.cleanup_test_failover(
            parsed_args.protection_group,
            **kwargs
        )

        columns = (
            'operation_id',
            'status',
            'instances_deleted',
            'volumes_deleted',
            'errors',
        )

        # Extract counts from result
        instances_deleted = result.get('instances_deleted', [])
        volumes_deleted = result.get('volumes_deleted', [])
        errors = result.get('errors', [])

        data = (
            result.get('cleaning_operation_id', 'N/A'),
            result.get('status', ''),
            len(instances_deleted) if isinstance(instances_deleted, list) else instances_deleted,
            len(volumes_deleted) if isinstance(volumes_deleted, list) else volumes_deleted,
            len(errors) if isinstance(errors, list) else errors,
        )

        return (columns, data)


class CancelOperation(command.Command):
    """Cancel a running operation"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(CancelOperation, self).get_parser(prog_name))
        parser.add_argument(
            'operation',
            metavar='<operation>',
            help='Operation ID to cancel',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        client.operations.cancel(parsed_args.operation)
        print(f"Operation {parsed_args.operation} cancel requested")


class SyncMetadata(command.ShowOne):
    """Synchronize metadata between sites"""

    def get_parser(self, prog_name):
        parser = args.strip_parser(super(SyncMetadata, self).get_parser(prog_name))
        parser.add_argument(
            'protection_group',
            metavar='<protection-group>',
            help='Protection group ID or name',
        )
        parser.add_argument(
            '--direction',
            metavar='<direction>',
            choices=['primary_to_secondary', 'secondary_to_primary'],
            default='primary_to_secondary',
            help='Which way to sync. After a failover the DR site holds the '
                 'current state, so use secondary_to_primary to push it '
                 'back (default: primary_to_secondary).',
        )
        return parser

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector

        # --force is gone. It set force=True, which reached the server as a
        # parameter no handler read, so it never did anything -- and the
        # comprehensive sync has nothing for it to bypass: the only guard on
        # that path is a missing auth_url, which force must not override.
        # The non-comprehensive force_sync it was named after differs from
        # the ordinary path by a log string. A flag that cannot work is
        # worse than no flag: this is the second one (see --wait).
        result = client.operations.sync_metadata(
            parsed_args.protection_group,
            direction=parsed_args.direction,
        )

        # Handle both old operation format and new sync_result format
        if 'sync_result' in result:
            sync_result = result['sync_result']

            # The comprehensive sync does two things and reports on both:
            #
            #   {'local_sync':  <this site's VM/volume state>,
            #    'remote_sync': <what the peer said>}
            #
            # Both halves have to reach the operator. They diverge in
            # practice -- a customer's local sync reported one member synced
            # while the remote half was being refused outright -- and
            # showing only one of them is how a failed sync reads as a
            # clean one.
            remote = sync_result.get('remote_sync') or {}
            local = sync_result.get('local_sync')

            peer_result = remote.get('result', {})
            if isinstance(peer_result, dict):
                peer_inner = peer_result.get('sync_result', peer_result)
            else:
                peer_inner = {}

            success = remote.get('success', sync_result.get('success'))
            error = remote.get('error') or sync_result.get('error')

            columns = ['success', 'remote_site']
            data = [str(success if success is not None
                        else peer_inner.get('success', '')),
                    remote.get('remote_site', '')]

            # An error is shown whenever there is one, rather than only when
            # success is exactly False. A refusal with no error text still
            # has to say something, and an error alongside success=True is
            # worth seeing rather than hiding.
            if error:
                columns.append('error')
                data.append(str(error))

            message = remote.get('message') or peer_inner.get('message', '')
            if message:
                columns.append('message')
                data.append(str(message))

            if not error:
                columns.extend(['protection_group_id', 'sync_type',
                                'members_synced', 'local_version'])
                data.extend([
                    peer_inner.get('protection_group_id', ''),
                    peer_inner.get('sync_type', ''),
                    str(remote.get('members_synced',
                                   peer_inner.get('members_synced', 0))),
                    str(peer_inner.get('local_version', '')),
                ])

            # The local half. skip_local_sync leaves it None, which is not
            # the same as having run and failed, so the three states are
            # reported differently.
            columns.append('local_sync')
            if local is None:
                data.append('skipped')
            elif local.get('error'):
                data.append('FAILED: %s' % local['error'])
            else:
                # total_members is absent from the early return taken when
                # the group has no members, so it is not assumed.
                synced = local.get('members_synced', 0)
                total = local.get('total_members')
                data.append('%s of %s member(s) synced' % (synced, total)
                            if total is not None
                            else '%s member(s) synced' % synced)

            columns = tuple(columns)
            data = tuple(data)
        else:
            # Fallback to old operation format
            columns = (
                'id',
                'protection_group_id',
                'operation_type',
                'status',
                'started_at',
            )
            data = (
                result.get('id', ''),
                result.get('protection_group_id', ''),
                result.get('operation_type', ''),
                result.get('status', ''),
                result.get('started_at', ''),
            )

        return (columns, data)
