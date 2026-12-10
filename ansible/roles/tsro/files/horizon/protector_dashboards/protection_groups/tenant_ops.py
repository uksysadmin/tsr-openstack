"""Which of the project's protection groups a project-wide action starts.

Project Failover and Project Failback start every protection group of the
project at once, each as its own operation through the same API as the
per-group actions -- the dashboard's form of `openstack dr tenant failover`
and `tenant failback` (client osc/v1/tenant_operations.py), and the same
rules decide what starts:

  - a failover runs on each group's DR site, a failback on its primary;
  - a group not in the state the action needs is skipped, with why.

So the action on the wrong site starts nothing and names the right one.
A group a failover or failback left part-way is skipped too: its own
Resume action finishes it with the type it was started with.

Plain Python, no Django, so it can be tested on its own.
"""


def _get(pg, key):
    if isinstance(pg, dict):
        return pg.get(key)
    return getattr(pg, key, None)


def _status(pg):
    return str(_get(pg, 'status') or '').lower()


def _not_ready(pg, resume_label):
    status = _status(pg)
    interrupted = _get(pg, 'interrupted_operation') or {}
    if interrupted:
        return (f"interrupted {interrupted.get('operation_type') or ''}"
                .rstrip()
                + f"; finish it with the group's {resume_label} action")
    step = _get(pg, 'next_step')
    return f"status {status or 'unknown'}" + (f": {step}" if step else '')


def failover_skip_reason(pg, local_site_id):
    """Why Project Failover would not start this group here, or None."""
    if _get(pg, 'secondary_site_id') != local_site_id:
        return (f"its DR site is {_get(pg, 'secondary_site_name') or '?'}; "
                f"fail it over there")
    status = _status(pg)
    if status in ('failed_over', 'failed_over_partial'):
        return 'already failed over'
    if status != 'active':
        return _not_ready(pg, 'Resume Failover')
    return None


def failback_skip_reason(pg, local_site_id):
    """Why Project Failback would not start this group here, or None."""
    if _get(pg, 'primary_site_id') != local_site_id:
        return (f"its primary is {_get(pg, 'primary_site_name') or '?'}; "
                f"fail it back there")
    status = _status(pg)
    if status == 'active':
        return 'not failed over'
    if status != 'failed_over':
        return _not_ready(pg, 'Resume Failback')
    return None


SKIP_REASON = {
    'failover': failover_skip_reason,
    'failback': failback_skip_reason,
}


def split(groups, local_site_id, action):
    """(startable, skipped) for `action`, each sorted by name.

    skipped is a list of (group, reason).
    """
    reason_for = SKIP_REASON[action]
    startable, skipped = [], []
    for pg in sorted(groups, key=lambda g: _get(g, 'name') or ''):
        reason = reason_for(pg, local_site_id)
        if reason:
            skipped.append((pg, reason))
        else:
            startable.append(pg)
    return startable, skipped
