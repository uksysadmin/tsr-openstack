"""What removing a member from a protection group does, in words.

The CLI prints this and asks before it removes a member; the dashboard
shows it in the Remove VM confirmation. Removal used to happen with no
word of what it takes away: the instance stops being replicated, its
copy on the DR site goes, and it can no longer be failed over.
"""


def _sites(pg):
    here = pg.get('current_primary_site_name') or pg.get('primary_site_name')
    names = (pg.get('primary_site_name'), pg.get('secondary_site_name'))
    dr = next((n for n in names if n and n != here), None)
    return here or 'this site', dr or 'the DR site'


def removal_warning(pg):
    """Plain-text description of what removing a member of `pg` does.

    `pg` is the protection group as the API returns it.
    """
    here, dr = _sites(pg)
    rtype = pg.get('replication_type')
    if rtype == 'active_dr':
        storage = (
            f"Its volumes are moved out of the group's ActiveDR pod: "
            f"{dr} stops receiving their writes, and their replicas on "
            f"{dr} are removed. Snapshots of those volumes that are "
            f"already destroyed and waiting in the array's recycle bin "
            f"are eradicated, because the array will not move a volume "
            f"out of a pod while it has any.")
    elif rtype == 'async':
        storage = (
            f"Its volumes are taken out of the group's Pure protection "
            f"group: no new snapshots of them replicate to {dr}, and the "
            f"ones already there are removed as the group's retention "
            f"expires them.")
    else:
        storage = (f"Its volumes stop replicating to {dr}, and their copies "
                   f"on {dr} are removed.")
    return (
        f"Removing an instance from protection group "
        f"'{pg.get('name', '')}' stops protecting it. {storage} It can no "
        f"longer be failed over to {dr}. Floating IPs allocated for it from "
        f"{dr}'s pool are released; mapped floating IPs are kept. The "
        f"instance and its volumes on {here} are not changed.")
