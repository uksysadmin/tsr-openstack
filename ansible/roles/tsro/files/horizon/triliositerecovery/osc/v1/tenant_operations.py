"""Tenant-wide failover and failback.

Every protection group of the caller's project in one command -- what an
operator asks for when a tenant, not one application, has to move. The
groups are started together and the server runs them in parallel, each as
its own operation through the same API as `openstack dr failover` and
`openstack dr failback`: the operation list shows one per group, and there
is no tenant-wide record. Needs no role beyond dr_operator in the project.

Only groups this site can act on are started: a failover runs on each
group's DR site, a failback on its primary. Anything else is listed as
skipped, with why, so one command on the right site moves the whole tenant
and the same command on the wrong one changes nothing.

Failback plans every group before starting any. If one is refused, or
needs a confirmation it has not been given, none is started -- a tenant
half failed back because the last group needed a "yes" is worse than one
not failed back at all.
"""

import sys
import time

from osc_lib.command import command
from triliositerecovery.osc.v1 import args
from triliositerecovery.osc.v1.operations import (
    _POLL_SECONDS, _TERMINAL, _format_failback_plan,
)

_COLUMNS = ('Protection Group', 'Operation', 'Status', 'Detail')


def _status(pg):
    return str(pg.get('status') or '').lower()


def _select(groups, wanted):
    """The groups named by --group (name or id), all if none named."""
    if not wanted:
        return groups
    picked, unknown = [], []
    for w in wanted:
        match = [g for g in groups if w in (g.get('id'), g.get('name'))]
        if not match:
            unknown.append(w)
        for g in match:
            if g not in picked:
                picked.append(g)
    if unknown:
        raise Exception(
            "No protection group %s in this project"
            % ', '.join(repr(u) for u in unknown))
    return picked


def _wait_all(client, started, timeout):
    """Poll every started operation until each settles or the deadline.

    started: {pg name: operation}. Returns {pg name: latest operation};
    one still running at the deadline is returned as it is, and keeps
    running on the server.
    """
    deadline = time.time() + timeout
    latest = dict(started)
    while True:
        pending = [n for n, op in latest.items()
                   if str(op.get('status') or '').lower() not in _TERMINAL]
        if not pending or time.time() >= deadline:
            return latest
        time.sleep(min(_POLL_SECONDS, max(0, deadline - time.time())))
        for name in pending:
            latest[name] = client.operations.get(latest[name].get('id'))


class _TenantAction(command.Lister):
    action = None          # 'failover' or 'failback'
    verb = None            # for messages: 'fail over' / 'fail back'

    def get_parser(self, prog_name):
        parser = args.strip_parser(
            super(_TenantAction, self).get_parser(prog_name))
        parser.add_argument(
            '--group',
            metavar='<protection-group>',
            action='append',
            dest='groups',
            help='Only this protection group (name or ID). Repeat for '
                 'several. Default: every group in the project.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='List what would be started, and why anything would be '
                 'skipped; start nothing.',
        )
        parser.add_argument(
            '--wait',
            action='store_true',
            help='Block until every operation finishes. Without this the '
                 'command returns as soon as all are accepted.',
        )
        parser.add_argument(
            '--wait-timeout',
            metavar='<seconds>',
            type=int,
            default=3600,
            help='How long --wait polls before giving up (default: 3600). '
                 'Giving up does not cancel anything.',
        )
        return parser

    def _skip_reason(self, pg, local):
        raise NotImplementedError

    def _prepare(self, client, todo, parsed_args):
        """{pg id: request kwargs} for the groups to start."""
        raise NotImplementedError

    def _start(self, client, pg, kwargs):
        return getattr(client.operations, self.action)(pg['id'], **kwargs)

    def take_action(self, parsed_args):
        client = self.app.client_manager.protector
        local = client.sites.local() or {}
        groups = sorted(_select(client.protection_groups.list(),
                                parsed_args.groups),
                        key=lambda g: g.get('name') or '')

        rows, todo = [], []
        for pg in groups:
            reason = self._skip_reason(pg, local)
            if reason:
                rows.append((pg.get('name'), self.action, 'skipped', reason))
            else:
                todo.append(pg)

        if not todo:
            detail = '\n'.join(f"  {r[0]}: {r[3]}" for r in rows)
            raise Exception(
                f"Nothing to {self.verb} on {local.get('name') or 'this site'}"
                + (f":\n{detail}" if detail else
                   ": the project has no protection groups"))

        kwargs = self._prepare(client, todo, parsed_args)

        if parsed_args.dry_run:
            rows += [(pg.get('name'), self.action, 'would start',
                      self._dry_run_detail(pg)) for pg in todo]
            return _COLUMNS, sorted(rows)

        started, failed_to_start = {}, []
        for pg in todo:
            try:
                started[pg['name']] = self._start(client, pg, kwargs[pg['id']])
            except Exception as e:
                failed_to_start.append(pg['name'])
                rows.append((pg['name'], self.action, 'not started', str(e)))

        if parsed_args.wait:
            started = _wait_all(client, started, parsed_args.wait_timeout)

        for name, op in started.items():
            status = str(op.get('status') or '').lower()
            detail = op.get('error_message') or op.get('id', '')
            if status not in _TERMINAL and op.get('progress') is not None:
                detail = f"{op.get('id', '')} ({op.get('progress')}%)"
            rows.append((name, self.action, status, detail))
        rows.sort()

        bad = [r for r in rows
               if r[2] not in ('skipped', 'completed', 'pending', 'running')
               or (parsed_args.wait and r[2] in ('pending', 'running'))]
        if bad:
            # The table would be lost with the error, so it goes to stderr.
            for r in rows:
                self.app.stderr.write('  %-24s %-9s %-12s %s\n' % r)
            raise Exception(
                f"{len(bad)} of {len(todo)} protection groups did not "
                f"{self.verb}: " + ', '.join(r[0] for r in bad)
                + ". The others were started and are not undone; see "
                  "'openstack dr operation list'.")
        return _COLUMNS, rows

    def _dry_run_detail(self, pg):
        return ''


class TenantFailover(_TenantAction):
    """Fail over every protection group in this project.

    Run on the DR site. Starts a failover of each active protection group
    whose DR site this is, all at once; the server runs them in parallel.
    Groups this site cannot fail over are listed as skipped, with why.
    """

    action = 'failover'
    verb = 'fail over'

    def get_parser(self, prog_name):
        parser = args.strip_parser(
            super(TenantFailover, self).get_parser(prog_name))
        parser.add_argument(
            '--failover-type',
            metavar='<failover-type>',
            choices=['planned', 'unplanned'],
            default='planned',
            help='planned (default) or unplanned, for every group',
        )
        return parser

    def _skip_reason(self, pg, local):
        status = _status(pg)
        if pg.get('secondary_site_id') != local.get('id'):
            return (f"its DR site is {pg.get('secondary_site_name') or '?'}; "
                    f"fail it over there")
        if status in ('failed_over', 'failed_over_partial'):
            return 'already failed over'
        if status != 'active':
            step = pg.get('next_step')
            return f"status {status}" + (f": {step}" if step else '')
        return None

    def _prepare(self, client, todo, parsed_args):
        return {pg['id']: {'failover_type': parsed_args.failover_type}
                for pg in todo}

    def _dry_run_detail(self, pg):
        return (f"{pg.get('primary_site_name') or '?'} -> "
                f"{pg.get('secondary_site_name') or '?'}")


class TenantFailback(_TenantAction):
    """Fail back every protection group in this project.

    Run on the primary site. Plans the failback of each failed-over group
    whose primary this is, then starts them all at once. If any plan is
    refused, or needs a confirmation not given (--yes, or 'yes' at the
    prompt), none is started.
    """

    action = 'failback'
    verb = 'fail back'

    def get_parser(self, prog_name):
        parser = args.strip_parser(
            super(TenantFailback, self).get_parser(prog_name))
        parser.add_argument(
            '--failback-type',
            metavar='<failback-type>',
            choices=['planned', 'unplanned'],
            default='planned',
            help='planned (default) or unplanned, for every group',
        )
        parser.add_argument(
            '--yes',
            action='store_true',
            help='Confirm every plan that needs it without prompting. The '
                 'plans are still fetched and shown, and each failback '
                 'still runs only as planned.',
        )
        return parser

    def _skip_reason(self, pg, local):
        status = _status(pg)
        if pg.get('primary_site_id') != local.get('id'):
            return (f"its primary is {pg.get('primary_site_name') or '?'}; "
                    f"fail it back there")
        if status == 'active':
            return 'not failed over'
        if status != 'failed_over':
            step = pg.get('next_step')
            return f"status {status}" + (f": {step}" if step else '')
        return None

    def _prepare(self, client, todo, parsed_args):
        self._plans = {}
        for pg in todo:
            plan = client.operations.plan_failback(
                pg['id'], failover_type=parsed_args.failback_type)
            self._plans[pg['id']] = plan
            self.app.stderr.write(f"== {pg['name']}\n"
                                  + _format_failback_plan(plan) + '\n')
        if parsed_args.dry_run:
            return {}

        refused = [pg['name'] for pg in todo
                   if self._plans[pg['id']].get('refused')]
        if refused:
            raise Exception(
                "Failback refused for " + ', '.join(refused)
                + " (see the plans above); nothing was started.")

        confirm = [pg['name'] for pg in todo
                   if self._plans[pg['id']].get('requires_confirmation')]
        if confirm and not parsed_args.yes:
            if not sys.stdin.isatty():
                raise Exception(
                    "The failback of " + ', '.join(confirm) + " needs "
                    "confirmation and there is no terminal to ask on; "
                    "nothing was started. Review the plans above, then "
                    "re-run with --yes.")
            answer = input(f"The failback of {', '.join(confirm)} cannot be "
                           f"undone. Type 'yes' to start all "
                           f"{len(todo)}: ")
            if answer.strip().lower() != 'yes':
                raise Exception("Failback not confirmed; nothing was started")

        kwargs = {}
        for pg in todo:
            k = {'failover_type': parsed_args.failback_type}
            plan = self._plans[pg['id']]
            if plan.get('requires_confirmation'):
                k['confirm_token'] = plan['confirm_token']
            kwargs[pg['id']] = k
        return kwargs

    def _dry_run_detail(self, pg):
        plan = self._plans.get(pg['id']) or {}
        if plan.get('refused'):
            return f"REFUSED: {plan['refused']}"
        return ('needs confirmation' if plan.get('requires_confirmation')
                else 'no confirmation needed')
