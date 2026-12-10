"""
================================================================================
FILE: horizon-plugin/dashboards/protection_groups/panel.py
================================================================================
Project-side panel registration (tenant-facing).
"""

# --- dashboards/protection_groups/panel.py ---
from django.utils.translation import gettext_lazy as _
import horizon
from openstack_dashboard.dashboards.project import dashboard


class ProtectionGroups(horizon.Panel):
    name = _("Protection Groups")
    slug = 'protection_groups'
    # Gate visibility to users whose service catalog includes protector:
    # permissions = ('openstack.services.protector',)


dashboard.Project.register(ProtectionGroups)
