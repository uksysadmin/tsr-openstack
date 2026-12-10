"""Operation progress on the protection group list.

Two things read from here:

  - the Progress column: each group's running operation -- its type,
    percentage and current phase, linked to the operation -- refreshed
    with the row while the group is moving;
  - the project banner: every operation a Project Failover or Failback
    started, counted (done / failed / running) until all have finished,
    then shown once with the outcome.

The operations a project action started are kept in the session
(TRACKED_KEY), so the banner and the column can still name a group's
failed or finished operation after it stops running.
"""
import logging

try:
    from django.core.urlresolvers import reverse
except ImportError:
    from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from protector_dashboards import protectormgr

LOG = logging.getLogger(__name__)

TRACKED_KEY = 'dr_tenant_operations'
RUNNING = ('pending', 'running', 'rolling_back')
TERMINAL = ('completed', 'failed', 'cancelled')
# The banner's count line; its script refills the same sentence.
COUNTS = _("%(done)s of %(total)s done, %(failed)s failed, "
           "%(running)s running")

_TYPE_LABEL = {
    'failover': _('Failover'),
    'failback': _('Failback'),
    'test_failover': _('Test failover'),
    'test_cleanup': _('Test cleanup'),
    'reconcile': _('Reconcile'),
}


def _op_url(op_id):
    return reverse('horizon:project:protection_groups:operation_detail',
                   args=[op_id])


def type_label(op_type):
    return _TYPE_LABEL.get(op_type, str(op_type or _('Operation'))
                           .replace('_', ' ').capitalize())


def running_operations(request, pg_id=None):
    """{pg id: its newest unfinished operation}, with its current phase.

    Asks the API for the unfinished statuses only, so the list stays
    short however long the project's history is. Best-effort: a failure
    leaves the column empty rather than breaking the page.
    """
    found = {}
    api = protectormgr.protector_api(request).operations
    for status in RUNNING:
        params = {'status': status}
        if pg_id:
            params['pg_id'] = pg_id
        try:
            ops = api.list(**params)
        except Exception as ex:
            LOG.warning("Could not list %s operations: %s", status, ex)
            continue
        for op in ops:
            key = op.get('protection_group_id')
            if not key:
                continue
            if (key not in found or (op.get('started_at') or '')
                    > (found[key].get('started_at') or '')):
                found[key] = op
    for op in found.values():
        # The phase is only on the operation itself, not in the list.
        try:
            op['current_phase'] = (protectormgr.operation_get(
                request, op['id']) or {}).get('current_phase')
        except Exception as ex:
            LOG.debug("Could not read phase of %s: %s", op.get('id'), ex)
    return found


def tracked(request):
    """The project action's operations kept in the session, or None."""
    return request.session.get(TRACKED_KEY)


def track(request, action, started):
    """Remember what a project action started, for the banner and column.

    started: [{'name', 'pg_id', 'operation_id'}]. Replaces any earlier
    project action's record.
    """
    ops = [{'name': s.get('name'), 'pg_id': s.get('pg_id'),
            'operation_id': s.get('operation_id')}
           for s in started if s.get('operation_id')]
    if ops:
        request.session[TRACKED_KEY] = {'action': action, 'ops': ops}


def _tracked_by_group(request):
    record = tracked(request) or {}
    return {o['pg_id']: o for o in record.get('ops') or []}


def progress_cell(request, pg_id, running, finished=None):
    """The Progress cell for one group.

    running: the group's unfinished operation, if any. finished: the
    last-known state of a tracked operation that has stopped running
    ({'operation_id', 'status', 'operation_type', 'error_message'}).
    """
    op = running
    if op:
        pct = op.get('progress')
        phase = op.get('current_phase')
        return format_html(
            '<a href="{}">{} {}</a>{}',
            _op_url(op['id']), type_label(op.get('operation_type')),
            f"{pct}%" if pct is not None else op.get('status') or '',
            format_html(' <span class="text-muted">&middot; {}</span>',
                        phase) if phase else '')
    if finished and finished.get('operation_id'):
        status = finished.get('status')
        label = type_label(finished.get('operation_type'))
        if status == 'completed':
            return format_html(
                '<a href="{}" class="text-success"><span class="fa '
                'fa-check"></span> {} {}</a>',
                _op_url(finished['operation_id']), label, _('completed'))
        if status in ('failed', 'cancelled'):
            err = (finished.get('error_message') or '').strip()
            if len(err) > 80:
                err = err[:77] + '...'
            return format_html(
                '<a href="{}" class="text-danger"><span class="fa '
                'fa-times"></span> {} {}</a>{}',
                _op_url(finished['operation_id']), label, status,
                format_html(': <span class="text-danger">{}</span>', err)
                if err else '')
    return ''


def finished_for(request, pg_id):
    """The tracked operation of this group once it has stopped, or None."""
    entry = _tracked_by_group(request).get(pg_id)
    if not entry:
        return None
    try:
        op = protectormgr.operation_get(request, entry['operation_id']) or {}
    except Exception as ex:
        LOG.debug("Could not read %s: %s", entry['operation_id'], ex)
        return None
    if op.get('status') not in TERMINAL:
        return None
    return dict(op, operation_id=entry['operation_id'])


def banner(request):
    """The project banner's content, or None.

    Every tracked operation's latest state and the counts. Once all have
    finished, the outcome is returned this one time and the record is
    dropped, so the banner does not outlive the action it reports.
    """
    record = tracked(request)
    if not record or not record.get('ops'):
        return None
    items = []
    for entry in record['ops']:
        item = {'name': entry.get('name'), 'pg_id': entry.get('pg_id'),
                'operation_id': entry['operation_id'],
                'url': _op_url(entry['operation_id'])}
        try:
            op = protectormgr.operation_get(request,
                                            entry['operation_id']) or {}
            item.update(status=op.get('status'),
                        progress=op.get('progress'),
                        error=op.get('error_message'))
        except Exception as ex:
            LOG.warning("Could not read %s: %s", entry['operation_id'], ex)
            item.update(status='unknown', progress=None, error=None)
        items.append(item)
    done = sum(1 for i in items if i['status'] == 'completed')
    failed = sum(1 for i in items if i['status'] in ('failed', 'cancelled'))
    finished = all(i['status'] in TERMINAL for i in items)
    if finished:
        request.session.pop(TRACKED_KEY, None)
    running = len(items) - done - failed
    return {
        'counts': COUNTS % {'done': done, 'total': len(items),
                            'failed': failed, 'running': running},
        'action': record.get('action'),
        'items': items,
        'total': len(items),
        'done': done,
        'failed': failed,
        'running': running,
        'finished': finished,
    }
