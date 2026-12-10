
"""
================================================================================
FILE: horizon-plugin/dashboards/dr_admin/panel.py
================================================================================
Admin-side panel registration.
"""

# --- dashboards/dr_admin/panel.py ---
from django.utils.translation import gettext_lazy as _
import horizon
from openstack_dashboard.dashboards.admin import dashboard


class DRAdmin(horizon.Panel):
    name = _("Site Recovery")
    slug = 'dr_admin'


dashboard.Admin.register(DRAdmin)
