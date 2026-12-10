
"""
================================================================================
FILE: horizon-plugin/dashboards/dr_admin/workflows.py
================================================================================
Admin panel workflow definitions.
"""

# --- dashboards/dr_admin/workflows.py ---
import logging

try:
    from django.core.urlresolvers import reverse
except ImportError:
    from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from horizon import exceptions
from horizon import forms
from horizon import workflows

from openstack_dashboard import api
from protector_dashboards import protectormgr

LOG = logging.getLogger(__name__)
INDEX_URL = "horizon:admin:dr_admin:index"


# ===== Register Site ======================================================

class RegisterSiteAction(workflows.Action):
    name = forms.CharField(
        max_length=255,
        label=_("Site Name"),
        help_text=_("The real name of this site, e.g. 'useast-prod'. "
                    "Primary/secondary is a per-protection-group role, not a "
                    "property of the site, so it is not set here."),
    )
    auth_url = forms.URLField(
        label=_("Keystone Auth URL"),
        help_text=_("Public Keystone endpoint for this site "
                    "(e.g., https://keystone.acme-east.example.com:5000/v3). "
                    "Must be identical on both clusters."),
    )
    description = forms.CharField(
        max_length=255, label=_("Description"), required=False,
    )
    service_username = forms.CharField(
        max_length=255,
        label=_("Service Username"),
        required=False,
        help_text=_("Keystone service account on this site "
                    "(e.g., 'protector'). Required for cross-site "
                    "operations and tenant mappings."),
    )
    service_password = forms.CharField(
        max_length=255,
        label=_("Service Password"),
        required=False,
        widget=forms.PasswordInput(render_value=False),
    )
    service_user_id = forms.CharField(
        max_length=64,
        label=_("Service User ID"),
        required=False,
        help_text=_("Get with: openstack user show protector -f value -c id. "
                    "Required for tenant mapping creation."),
    )
    service_project_name = forms.CharField(
        max_length=255,
        label=_("Service Project"),
        required=False, initial='service',
    )
    protector_api_url = forms.URLField(
        label=_("Protector API URL"),
        required=False,
        help_text=_(
            "Where this site's Protector API answers, as the OTHER site "
            "must reach it, e.g. https://dr.example:8788. Needed whenever "
            "it is not on the same host as Keystone: without it the URL is "
            "guessed from the Keystone host, which is wrong for split "
            "deployments."
        ),
    )
    service_project_id = forms.CharField(
        max_length=64,
        label=_("Service Project ID"),
        required=False,
        help_text=_(
            "openstack project show <project> -f value -c id. Needed when "
            "the service account cannot look the project up by name, which "
            "is the usual case without Keystone admin."
        ),
    )
    service_user_domain_name = forms.CharField(
        max_length=255,
        label=_("User Domain"),
        required=False, initial='Default',
    )
    service_project_domain_name = forms.CharField(
        max_length=255,
        label=_("Project Domain"),
        required=False, initial='Default',
    )

    class Meta:
        name = _("Register DR Site")
        slug = "register_site_info"


class RegisterSiteStep(workflows.Step):
    action_class = RegisterSiteAction
    contributes = ('name', 'auth_url', 'description',
                   'protector_api_url',
                   'service_username', 'service_password', 'service_user_id',
                   'service_project_name', 'service_project_id',
                   'service_user_domain_name',
                   'service_project_domain_name')


class RegisterSiteWorkflow(workflows.Workflow):
    slug = "register_site"
    name = _("Register DR Site")
    finalize_button_name = _("Register")
    success_message = _('Registered site "%s".')
    failure_message = _('Unable to register site "%s".')
    success_url = INDEX_URL
    default_steps = (RegisterSiteStep,)

    def format_status_message(self, message):
        return message % self.context.get('name', 'Unknown')

    def handle(self, request, context):
        try:
            kwargs = dict(
                name=context['name'],
                auth_url=context['auth_url'],
            )
            if context.get('description'):
                kwargs['description'] = context['description']
            for field in ('protector_api_url',
                          'service_username', 'service_password',
                          'service_user_id', 'service_project_name',
                          'service_project_id',
                          'service_user_domain_name',
                          'service_project_domain_name'):
                if context.get(field):
                    kwargs[field] = context[field]
            protectormgr.site_create(request, **kwargs)
            return True
        except Exception as ex:
            exceptions.handle(request, protectormgr.api_error_message(
                ex, _("The operation could not be completed.")))
            return False


# ===== Edit Site ==========================================================

class EditSiteAction(workflows.Action):
    site_id = forms.CharField(widget=forms.HiddenInput())
    name = forms.CharField(
        max_length=255,
        label=_("Site Name"),
    )
    auth_url = forms.URLField(
        label=_("Keystone Auth URL"),
        help_text=_("Public Keystone endpoint for this site. "
                    "Must be identical on both clusters."),
    )
    description = forms.CharField(
        max_length=255, label=_("Description"), required=False,
    )
    status = forms.ChoiceField(
        label=_("Status"),
        choices=[
            ('ACTIVE', _("Active")),
            ('MAINTENANCE', _("Maintenance")),
        ],
        required=False,
    )
    service_username = forms.CharField(
        max_length=255,
        label=_("Service Username"),
        required=False,
    )
    service_password = forms.CharField(
        max_length=255,
        label=_("Service Password"),
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text=_("Leave blank to keep the current password."),
    )
    service_user_id = forms.CharField(
        max_length=64,
        label=_("Service User ID"),
        required=False,
    )
    service_project_name = forms.CharField(
        max_length=255,
        label=_("Service Project"),
        required=False,
    )
    protector_api_url = forms.URLField(
        label=_("Protector API URL"),
        required=False,
        help_text=_(
            "Where this site's Protector API answers, as the OTHER site "
            "must reach it, e.g. https://dr.example:8788. Needed whenever "
            "it is not on the same host as Keystone: without it the URL is "
            "guessed from the Keystone host, which is wrong for split "
            "deployments."
        ),
    )
    service_project_id = forms.CharField(
        max_length=64,
        label=_("Service Project ID"),
        required=False,
        help_text=_(
            "openstack project show <project> -f value -c id. Needed when "
            "the service account cannot look the project up by name, which "
            "is the usual case without Keystone admin."
        ),
    )
    service_user_domain_name = forms.CharField(
        max_length=255,
        label=_("User Domain"),
        required=False,
    )
    service_project_domain_name = forms.CharField(
        max_length=255,
        label=_("Project Domain"),
        required=False,
    )

    class Meta:
        name = _("Edit Site")
        slug = "edit_site_info"


class EditSiteStep(workflows.Step):
    action_class = EditSiteAction
    contributes = ('site_id', 'name', 'auth_url', 'description', 'status',
                   'protector_api_url', 'service_project_id',
                   'service_username', 'service_password', 'service_user_id',
                   'service_project_name', 'service_user_domain_name',
                   'service_project_domain_name')


class EditSiteWorkflow(workflows.Workflow):
    slug = "edit_site"
    name = _("Edit DR Site")
    finalize_button_name = _("Save")
    success_message = _('Updated site "%s".')
    failure_message = _('Unable to update site "%s".')
    success_url = INDEX_URL
    default_steps = (EditSiteStep,)

    def format_status_message(self, message):
        return message % self.context.get('name', 'Unknown')

    def handle(self, request, context):
        try:
            kwargs = {}
            # Two rules, because the fields want different things.
            #
            # The password field says "Leave blank to keep the current
            # password", so a blank one must NOT be sent -- sending ''
            # would overwrite the stored credential with nothing, and the
            # first cross-site operation would be where that surfaced.
            #
            # Every other field is editable in both directions: an
            # operator clearing a description means to clear it. Skipping
            # blanks for all of them, which is what `if val:` and
            # `if val is not None and val != ''` both do, silently ignores
            # that edit and leaves the old text on screen after a save
            # that reported success.
            for field in ('name', 'auth_url', 'description', 'status',
                          'protector_api_url',
                          'service_username',
                          'service_user_id', 'service_project_name',
                          'service_project_id',
                          'service_user_domain_name',
                          'service_project_domain_name'):
                val = context.get(field)
                if val is not None:
                    kwargs[field] = val

            password = context.get('service_password')
            if password:
                kwargs['service_password'] = password
            protectormgr.site_update(request, context['site_id'], **kwargs)
            return True
        except Exception as ex:
            exceptions.handle(request, protectormgr.api_error_message(
                ex, _("The operation could not be completed.")))
            return False


# ===== Create Tenant Mapping ==============================================

class CreateTenantMappingInfoAction(workflows.Action):
    """
    Admin workflow to map tenants between cloud1 and cloud2.

    This is the key admin task that has no Trilio equivalent — since
    Protector manages two independent OpenStack clouds with separate
    Keystone deployments, tenant IDs are different on each side.
    """
    local_tenant_id = forms.ChoiceField(
        label=_("Local Tenant (this site)"),
        help_text=_("Tenant on this OpenStack cloud"),
    )
    remote_site_id = forms.ChoiceField(
        label=_("Remote Site"),
        help_text=_("The other OpenStack cloud"),
    )
    remote_tenant_id = forms.CharField(
        max_length=36,
        label=_("Remote Tenant ID"),
        help_text=_(
            "UUID of the corresponding tenant on the remote site. "
            "Get this from: openstack project list (on the remote cloud)."
        ),
    )
    description = forms.CharField(
        max_length=255, label=_("Description"), required=False,
        help_text=_("e.g., 'Production tenant DR mapping'"),
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)

        # Populate local tenants from Keystone
        try:
            tenants, _more = api.keystone.tenant_list(request)
            tenant_choices = [
                (t.id, f"{t.name} ({t.id[:8]}...)")
                for t in tenants
            ]
        except Exception:
            tenant_choices = []
            exceptions.handle(request, _("Unable to retrieve tenants."))
        self.fields['local_tenant_id'].choices = tenant_choices

        # Populate remote sites from Protector API
        try:
            sites = protectormgr.site_list(request)
            site_choices = [(s['id'], s['name']) for s in sites]
        except Exception:
            site_choices = []
        self.fields['remote_site_id'].choices = site_choices

    class Meta:
        name = _("Tenant Mapping")
        slug = "create_tenant_mapping_info"


class CreateTenantMappingInfo(workflows.Step):
    action_class = CreateTenantMappingInfoAction
    contributes = (
        'local_tenant_id', 'remote_site_id',
        'remote_tenant_id', 'description',
    )


class CreateTenantMappingWorkflow(workflows.Workflow):
    slug = "create_tenant_mapping"
    name = _("Create Tenant Mapping")
    finalize_button_name = _("Create Mapping")
    success_message = _("Tenant mapping created and synced to remote site.")
    failure_message = _("Unable to create tenant mapping.")
    success_url = INDEX_URL
    default_steps = (CreateTenantMappingInfo,)

    def handle(self, request, context):
        try:
            protectormgr.tenant_mapping_create(
                request,
                local_tenant_id=context['local_tenant_id'],
                remote_site_id=context['remote_site_id'],
                remote_tenant_id=context['remote_tenant_id'],
                description=context.get('description'),
            )
            return True
        except Exception as ex:
            exceptions.handle(request, protectormgr.api_error_message(
                ex, _("The operation could not be completed.")))
            return False


# ===== Site Failover ========================================================

class SiteFailoverInfoAction(workflows.Action):
    """
    Site-level failover action - the "Big Red Button".

    This fails over ALL protection groups at a site simultaneously.
    Requires dr_site_admin role.
    """
    site_id = forms.CharField(widget=forms.HiddenInput())
    site_name = forms.CharField(
        label=_("Site"),
        widget=forms.TextInput(attrs={'readonly': 'readonly'}),
        required=False,
    )
    failover_type = forms.ChoiceField(
        label=_("Failover Type"),
        choices=[
            ('planned', _("Planned (graceful shutdown)")),
            ('unplanned', _("Unplanned (disaster recovery)")),
        ],
        initial='planned',
        help_text=_(
            "Planned failover gracefully shuts down VMs on the source site. "
            "Unplanned failover is for when the source site is unavailable."
        ),
    )
    force = forms.BooleanField(
        label=_("Force failover"),
        required=False,
        initial=False,
        help_text=_(
            "Force failover even if some protection groups have validation errors."
        ),
    )
    confirm = forms.BooleanField(
        label=_("I understand this will fail over ALL protection groups at this site"),
        required=True,
        help_text=_(
            "This action affects all tenants with protection groups at this site."
        ),
    )

    class Meta:
        name = _("Site Failover")
        slug = "site_failover_info"


class SiteFailoverInfo(workflows.Step):
    action_class = SiteFailoverInfoAction
    contributes = ('site_id', 'site_name', 'failover_type', 'force', 'confirm')


class SiteFailoverWorkflow(workflows.Workflow):
    slug = "site_failover"
    name = _("Site Failover")
    finalize_button_name = _("Execute Failover")
    success_message = _('Site failover initiated for "%s". Check Site Operations for progress.')
    failure_message = _('Unable to initiate site failover for "%s".')
    success_url = INDEX_URL
    default_steps = (SiteFailoverInfo,)

    def format_status_message(self, message):
        return message % self.context.get('site_name', 'Unknown')

    def handle(self, request, context):
        try:
            site_id = context['site_id']
            failover_type = context.get('failover_type', 'planned')
            force = context.get('force', False)

            result = protectormgr.site_failover(
                request,
                site_id=site_id,
                failover_type=failover_type,
                force=force,
            )

            # Store operation ID for progress tracking
            if result and result.get('id'):
                request.session['site_operation_id'] = result['id']

            return True
        except Exception as ex:
            exceptions.handle(request, protectormgr.api_error_message(
                ex, _("The operation could not be completed.")))
            return False


# ===== Failover to This Site (Simplified Big Red Button) ====================

class FailoverToThisSiteInfoAction(workflows.Action):
    """
    Simplified 'Failover to This Site' - the Big Red Button.

    This fails over ALL protection groups from remote sites TO this site.
    PGs already on this site are unaffected.

    This is the simplest failover UX - just "bring everything here".
    Requires dr_site_admin role.
    """
    failover_type = forms.ChoiceField(
        label=_("Failover Type"),
        choices=[
            ('planned', _("Planned (graceful shutdown)")),
            ('unplanned', _("Unplanned (disaster recovery)")),
        ],
        initial='planned',
        help_text=_(
            "Planned failover gracefully shuts down VMs on remote sites. "
            "Unplanned failover is for when remote sites are unavailable."
        ),
    )
    force = forms.BooleanField(
        label=_("Force failover"),
        required=False,
        initial=False,
        help_text=_(
            "Force failover even if some protection groups have validation errors."
        ),
    )
    confirm = forms.BooleanField(
        label=_("I understand this will bring ALL remote protection groups to this site"),
        required=True,
        help_text=_(
            "This action brings all PGs from remote sites to this site. "
            "PGs already on this site are unaffected."
        ),
    )

    class Meta:
        name = _("Failover to This Site")
        slug = "failover_to_this_site_info"


class FailoverToThisSiteInfo(workflows.Step):
    action_class = FailoverToThisSiteInfoAction
    contributes = ('failover_type', 'force', 'confirm')


class FailoverToThisSiteWorkflow(workflows.Workflow):
    slug = "failover_to_this_site"
    name = _("Failover to This Site")
    finalize_button_name = _("Execute Failover")
    success_message = _('Failover initiated - bringing all PGs to this site. Check Site Operations for progress.')
    failure_message = _('Unable to initiate failover to this site.')
    success_url = INDEX_URL
    default_steps = (FailoverToThisSiteInfo,)

    def handle(self, request, context):
        try:
            failover_type = context.get('failover_type', 'planned')
            force = context.get('force', False)

            result = protectormgr.failover_to_this_site(
                request,
                failover_type=failover_type,
                force=force,
            )

            # Store operation ID for progress tracking
            if result and result.get('id'):
                request.session['site_operation_id'] = result['id']

            return True
        except Exception as ex:
            exceptions.handle(request, protectormgr.api_error_message(
                ex, _("The operation could not be completed.")))
            return False

