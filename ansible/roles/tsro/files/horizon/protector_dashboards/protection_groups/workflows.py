
"""
================================================================================
FILE: horizon-plugin/dashboards/protection_groups/workflows.py
================================================================================
Horizon Workflow definitions for Protection Group actions.
"""

# --- dashboards/protection_groups/workflows.py ---
import json
import logging
import re

try:
    from django.core.urlresolvers import reverse
except ImportError:
    from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from horizon import exceptions
from horizon import forms
from horizon import messages
from horizon import workflows

from openstack_dashboard import api
from protector_dashboards import protectormgr
from protector_dashboards.protection_groups import progress
from protector_dashboards.protection_groups import tenant_ops

LOG = logging.getLogger(__name__)
INDEX_URL = "horizon:project:protection_groups:index"


def api_error_text(exc):
    """The protector API's own message for a failed call.

    keystoneauth appends " (HTTP 503) (Request-ID: ...)"; drop it. The API
    puts curated text there -- an unanticipated error reads "Internal
    Server Error" -- so it is safe to show.
    """
    text = getattr(exc, 'message', None) or str(exc)
    return re.sub(r'\s*\(HTTP \d+\).*$', '', str(text), flags=re.S)


def group_mappings_url(pg_id):
    """The group's page, where its Resource Mappings table is.

    A mapping action belongs to one group, so its result is shown there
    rather than on the group list, where the mappings are not visible.
    No "#resource_mappings" anchor: the dialog is opened from this same
    page, and a same-page anchor only scrolls -- the browser never
    reloads, so the modal's "Working" spinner never clears.
    """
    if not pg_id:
        return reverse(INDEX_URL)
    return reverse("horizon:project:protection_groups:detail", args=[pg_id])


# ---- Shared helpers for failover / failback mapping UI -------------------

def _fetch_mapping_data(request, pg_id, target_site_key):
    """Return (source_networks, target_networks, source_flavors, target_flavors).

    Uses protector's own member API (which stores network/flavor metadata at
    member-add time) so the UI works regardless of which project the Horizon
    user is scoped to.
    """
    try:
        pg = protectormgr.protection_group_get(request, pg_id)
        target_site_id = pg.get(target_site_key)
        members = protectormgr.member_list(request, pg_id)
    except Exception:
        LOG.exception("Failed to load PG/members for resource mapping")
        return [], [], [], []

    src_net_names = set()
    src_flavor_map = {}
    for member in (members or []):
        networks = member.get('networks') or {}
        if isinstance(networks, dict):
            for net_name in networks:
                src_net_names.add(net_name)
        elif isinstance(networks, list):
            for entry in networks:
                if isinstance(entry, dict) and entry.get('network'):
                    src_net_names.add(entry['network'])
        flavor = member.get('flavor') or {}
        fid = member.get('flavor_id') or (
            flavor.get('id') if isinstance(flavor, dict) else None)
        fname = (flavor.get('original_name') or flavor.get('name', '')
                 if isinstance(flavor, dict) else '')
        if fid and fid not in src_flavor_map:
            src_flavor_map[fid] = fname

    local_nets = protectormgr.get_local_networks(request)
    net_lookup = {n['name']: n for n in local_nets}
    source_networks = []
    for name in sorted(src_net_names):
        if name in net_lookup:
            source_networks.append(net_lookup[name])
        else:
            source_networks.append({'name': name, 'id': name,
                                    'display': name})

    # Members carry only the flavor ID. Name it from the group's synced
    # resource mappings -- local data. Never ask the primary site: this
    # dialog is opened on the DR site precisely when the primary is down.
    if any(not n for n in src_flavor_map.values()):
        try:
            by_id = {m.get('primary_resource_id'): m.get('primary_resource_name')
                     for m in protectormgr.mapping_list(request, pg_id)
                     if m.get('resource_type') == 'flavor'}
            for fid in src_flavor_map:
                src_flavor_map[fid] = src_flavor_map[fid] or by_id.get(fid) or ''
        except Exception:
            LOG.warning("Failed to read synced flavor mappings for %s", pg_id)

    source_flavors = []
    for fid, fname in sorted(src_flavor_map.items(), key=lambda x: x[1]):
        display = fname or fid
        source_flavors.append({'name': fname, 'id': fid, 'display': display})

    # None, not [], when the lookup fails: the widget then says the target
    # could not be read and falls back to matching by name, instead of
    # claiming the target site has no networks or flavors.
    target_networks = None
    target_flavors = None
    if target_site_id:
        try:
            target_networks = protectormgr.site_list_resources(
                request, target_site_id, 'networks')
        except Exception:
            LOG.warning("Failed to fetch target networks from site %s",
                        target_site_id)
        try:
            target_flavors = protectormgr.site_list_resources(
                request, target_site_id, 'flavors')
        except Exception:
            LOG.warning("Failed to fetch target flavors from site %s",
                        target_site_id)

    return source_networks, target_networks, source_flavors, target_flavors


class _ResourceMappingWidget(forms.Widget):
    """Consolidated per-resource dropdowns for network and flavor mapping."""

    def __init__(self, source_networks=None, target_networks=None,
                 source_flavors=None, target_flavors=None,
                 *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.source_networks = source_networks or []
        self.target_networks = target_networks
        self.source_flavors = source_flavors or []
        self.target_flavors = target_flavors

    def render(self, name, value, attrs=None, renderer=None):
        if not self.source_networks and not self.source_flavors:
            return (
                '<p class="text-muted">'
                'Resource mapping is optional &mdash; networks and flavors '
                'are resolved by matching names automatically.</p>')

        parts = [
            '<style>'
            '.dr-mapping h5{margin:12px 0 6px;font-weight:700;font-size:13px;'
            'text-transform:uppercase;letter-spacing:.5px;color:#666;'
            'border-bottom:1px solid #eee;padding-bottom:4px}'
            '.dr-mapping h5:first-child{margin-top:0}'
            '.dr-mapping .m-row{display:flex;align-items:center;margin-bottom:8px}'
            '.dr-mapping .m-src{flex:0 0 38%;font-weight:500;'
            'overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
            '.dr-mapping .m-arr{flex:0 0 30px;text-align:center;color:#999}'
            '.dr-mapping .m-tgt{flex:1}'
            '.dr-mapping .m-tgt select{width:100%}'
            '</style>'
            '<div class="dr-mapping">'
        ]

        if self.source_networks:
            parts.append('<h5>Networks</h5>')
            for src in self.source_networks:
                opts = self._build_options(self.target_networks, src['name'])
                parts.append(
                    '<div class="m-row">'
                    '<span class="m-src" title="{name}">{name}</span>'
                    '<span class="m-arr">&rarr;</span>'
                    '<span class="m-tgt">'
                    '<select class="form-control" name="netmap__{id}">'
                    '{opts}</select></span>'
                    '</div>'.format(name=escape(src['name']),
                                   id=escape(src['id']), opts=opts))

        if self.source_flavors:
            parts.append('<h5>Flavors</h5>')
            for src in self.source_flavors:
                opts = self._build_options(self.target_flavors, src['name'])
                parts.append(
                    '<div class="m-row">'
                    '<span class="m-src" title="{display}">{display}</span>'
                    '<span class="m-arr">&rarr;</span>'
                    '<span class="m-tgt">'
                    '<select class="form-control" name="flvmap__{id}">'
                    '{opts}</select></span>'
                    '</div>'.format(
                        display=escape(src.get('display', src['name'])),
                        id=escape(src['id']), opts=opts))

        parts.append('</div>')
        return mark_safe(''.join(parts))

    @staticmethod
    def _build_options(targets, src_name):
        if targets is None:
            return ('<option value="" selected>&mdash; match by name '
                    '(target site list unavailable) &mdash;</option>')
        if not targets:
            return '<option value="">No resources on target site</option>'
        same_idx = next(
            (i for i, t in enumerate(targets) if t.get('name') == src_name),
            None)
        # Where no target carries the same name, offer no guess. Selecting
        # whichever target sorted first would submit a mapping the operator
        # never chose, and attaching a recovered VM to the wrong network is
        # not a cosmetic failure. The empty value means "match by name",
        # which is what the free-text field this replaced did when left blank.
        opts = []
        if same_idx is None:
            opts.append('<option value="" selected>'
                        '&mdash; match by name &mdash;</option>')
        for i, tgt in enumerate(targets):
            sel = ' selected' if i == same_idx else ''
            opts.append('<option value="{id}"{sel}>{disp}</option>'.format(
                id=escape(tgt['id']), sel=sel,
                disp=escape(tgt.get('display', tgt['name']))))
        return ''.join(opts)

    def value_from_datadict(self, data, files, name):
        nm, fm = {}, {}
        for key, val in data.items():
            if key.startswith('netmap__') and val:
                nm[key[len('netmap__'):]] = val
            elif key.startswith('flvmap__') and val:
                fm[key[len('flvmap__'):]] = val
        result = {}
        if nm:
            result['network_mapping'] = nm
        if fm:
            result['flavor_mapping'] = fm
        return json.dumps(result) if result else ''


_SPLIT_BUTTON_JS = """<script>
(function(){
  var _tries=0;
  function init(){
    var fld=document.getElementById('__FIELD_ID__');
    if(!fld)return;
    var root=fld.closest('form')||fld.closest('.modal-content')||document;
    var btn=root.querySelector('.button-final')
         ||root.querySelector('input[type="submit"].btn-primary')
         ||root.querySelector('button[type="submit"].btn-primary')
         ||document.querySelector('.modal-footer .btn-primary');
    if(!btn){if(++_tries<20)setTimeout(init,200);return;}
    if(btn.dataset.splitDone)return;
    btn.dataset.splitDone='1';

    var grp=document.createElement('div');
    grp.className='btn-group dropup';
    grp.style.display='inline-flex';
    btn.parentNode.insertBefore(grp,btn);
    grp.appendChild(btn);
    btn.style.borderTopRightRadius='0';
    btn.style.borderBottomRightRadius='0';
    btn.addEventListener('click',function(){fld.value='';},true);

    var tog=document.createElement('button');
    tog.type='button';
    tog.className='btn btn-primary dropdown-toggle';
    tog.setAttribute('data-toggle','dropdown');
    tog.setAttribute('aria-haspopup','true');
    tog.setAttribute('aria-expanded','false');
    tog.style.cssText=
      'border-top-left-radius:0;border-bottom-left-radius:0;padding:6px 10px;';
    tog.innerHTML='<span class="caret"></span>';
    grp.appendChild(tog);

    var menu=document.createElement('ul');
    menu.className='dropdown-menu';
    menu.style.minWidth='100%';
    var li=document.createElement('li');
    var a=document.createElement('a');
    a.href='#';
    a.textContent='__OP_LABEL__ (Force)';
    a.style.cssText='padding:6px 16px;color:#c9302c;white-space:nowrap;';
    a.addEventListener('click',function(e){
      e.preventDefault();e.stopPropagation();
      fld.value='True';btn.click();
    });
    li.appendChild(a);menu.appendChild(li);grp.appendChild(menu);
  }
  setTimeout(init,300);
})();
</script>"""


class _SplitButtonWidget(forms.HiddenInput):
    """Hidden force field + JS that converts the submit into a split-button."""

    def __init__(self, op_label='Submit', *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.op_label = op_label

    def render(self, name, value, attrs=None, renderer=None):
        html = super().render(name, value, attrs=attrs, renderer=renderer)
        field_id = (attrs or {}).get('id', f'id_{name}')
        js = (_SPLIT_BUTTON_JS
              .replace('__FIELD_ID__', field_id)
              .replace('__OP_LABEL__', self.op_label))
        return html + mark_safe(js)


# ===== Create Protection Group ============================================

class _ReplicationTypeWidget(forms.Select):
    """Select widget that injects JS to hide volume_type when ActiveDR."""

    _TOGGLE_JS = """
    <script>
    (function(){
      var sel=document.getElementById('id_replication_type');
      if(!sel)return;
      function t(){
        var vt=document.getElementById('id_volume_type_id');
        if(!vt)return;
        var row=vt.closest('.form-group');
        if(!row)return;
        var hide=(sel.value==='active_dr');
        row.style.display=hide?'none':'';
        if(hide)vt.value='';
      }
      sel.addEventListener('change',t);
      t();
    })();
    </script>
    """

    def render(self, name, value, attrs=None, renderer=None):
        html = super().render(name, value, attrs=attrs, renderer=renderer)
        return html + mark_safe(self._TOGGLE_JS)


class _SecondarySiteWidget(forms.Select):
    """Keeps the Secondary Site in step with the Primary, in the browser.

    A group cannot recover to the site it protects, so the chosen primary is
    removed from the secondary's options. With exactly two sites that leaves
    one option, which is selected automatically -- the common create stays a
    single choice, as it was before the secondary became explicit. With more
    than two sites a placeholder stays selected so the operator picks the
    recovery site deliberately rather than inheriting whichever one is left.
    A selection the operator already made is preserved whenever it is still a
    valid (non-primary) site.

    Rendered on the secondary field, which comes after the primary in the
    form, so both <select>s exist when the script runs. The server still
    enforces secondary != primary in handle(); this only spares the operator
    reaching an error that was avoidable.
    """

    _SYNC_JS = """
    <script>
    (function(){
      function init(){
        var pri=document.getElementById('id_primary_site_id');
        var sec=document.getElementById('id_secondary_site_id');
        if(!pri||!sec)return false;
        if(sec.dataset.syncReady)return true;
        sec.dataset.syncReady='1';
        var all=[];
        for(var i=0;i<sec.options.length;i++){
          all.push({v:sec.options[i].value,t:sec.options[i].text});
        }
        function sync(){
          var pv=pri.value, prev=sec.value, lastReal='';
          sec.innerHTML='';
          all.forEach(function(o){
            if(o.v===pv && o.v!=='')return;  // drop the chosen primary
            var opt=document.createElement('option');
            opt.value=o.v; opt.text=o.t; sec.appendChild(opt);
            if(o.v!=='')lastReal=o.v;
          });
          var valid=false;
          for(var j=0;j<sec.options.length;j++){
            if(sec.options[j].value===prev){valid=true;break;}
          }
          if(valid && prev!=='')sec.value=prev;         // keep their choice
          else if(sec.querySelector('option[value=""]'))sec.value='';  // >2: placeholder
          else sec.value=lastReal;                       // 2 sites: the other one
        }
        pri.addEventListener('change',sync);
        sync();
        return true;
      }
      var n=0;
      function go(){ if(!init() && n++<20) setTimeout(go,150); }
      setTimeout(go,0);
    })();
    </script>
    """

    def render(self, name, value, attrs=None, renderer=None):
        html = super().render(name, value, attrs=attrs, renderer=renderer)
        return html + mark_safe(self._SYNC_JS)


class CreatePGInfoAction(workflows.Action):
    name = forms.CharField(
        max_length=255,
        label=_("Name"),
    )
    description = forms.CharField(
        max_length=255, label=_("Description"), required=False,
    )
    primary_site_id = forms.ChoiceField(
        label=_("Primary Site"),
        help_text=_("Site where VMs currently run. "
                    "The other site becomes the DR target."),
    )
    replication_type = forms.ChoiceField(
        label=_("Replication Type"),
        choices=[
            ('async', _('Periodic Async (Snapshot-based)')),
            ('active_dr', _('ActiveDR (Continuous Replication)')),
        ],
        initial='async',
        widget=_ReplicationTypeWidget(attrs={
            'class': 'form-control',
        }),
    )
    secondary_site_id = forms.ChoiceField(
        label=_("Secondary Site"),
        required=True,
        widget=_SecondarySiteWidget(attrs={'class': 'form-control'}),
        help_text=_("Site this group recovers to. Primary and secondary are "
                    "this group's roles for these two sites, not properties "
                    "of the sites themselves."),
    )
    volume_type_id = forms.ChoiceField(
        label=_("Volume Type"),
        required=False,
        help_text=_("Cinder volume type with replication enabled."),
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        self._sites = []
        try:
            self._sites = protectormgr.site_list(request)
            site_choices = [(s['id'], s['name']) for s in self._sites]
        except protectormgr.SiteRecoveryNotRegistered as ex:
            # Not a data problem -- the catalogue lookup failed. Say so,
            # rather than implying the site list came back bad.
            site_choices = []
            exceptions.handle(request, str(ex))
        except Exception:
            site_choices = []
            exceptions.handle(request, _("Unable to retrieve sites."))
        self.fields['primary_site_id'].choices = site_choices
        # The secondary used to be derived as "the first site that is not the
        # primary", which is right for a pair and arbitrary for anything
        # else: with a third site registered a group could be created
        # replicating somewhere nobody chose, and nothing on the form said
        # so. Ask instead. The secondary field offers every site; _Secondary-
        # SiteWidget then drops the chosen primary in the browser and, with
        # exactly two sites, auto-selects the only other one -- so the common
        # two-site create stays a single choice. With more than two sites a
        # placeholder is added and kept selected, so the operator picks the
        # recovery site deliberately.
        self.fields['secondary_site_id'].choices = site_choices
        if len(site_choices) > 2:
            self.fields['secondary_site_id'].choices = (
                [('', _('--- Select secondary site ---'))] + site_choices)

        try:
            volume_types = api.cinder.volume_type_list(request)
            vt_choices = [
                (vt.id, vt.name) for vt in volume_types
                if getattr(vt, 'extra_specs', {}).get(
                    'replication_enabled', '') == '<is> True'
            ]
        except Exception:
            vt_choices = []
            exceptions.handle(request, _("Unable to retrieve volume types."))
        vt_choices.insert(0, ('', _('--- Select volume type ---')))
        self.fields['volume_type_id'].choices = vt_choices


    class Meta:
        name = _("Protection Group Information")
        slug = "create_pg_info"


class CreatePGInfo(workflows.Step):
    action_class = CreatePGInfoAction
    contributes = (
        'name', 'description', 'primary_site_id', 'secondary_site_id',
        'replication_type', 'volume_type_id',
    )


class CreateProtectionGroup(workflows.Workflow):
    slug = "create_protection_group"
    name = _("Create Protection Group")
    finalize_button_name = _("Create")
    success_message = _('Created protection group "%s".')
    failure_message = _('Unable to create protection group "%s".')
    success_url = INDEX_URL
    default_steps = (CreatePGInfo,)

    def format_status_message(self, message):
        return message % self.context.get('name', 'Unknown')

    def handle(self, request, context):
        try:
            secondary_site_id = context.get('secondary_site_id')
            if not secondary_site_id:
                raise ValueError(
                    _("Select the secondary site for this protection "
                      "group."))
            if secondary_site_id == context['primary_site_id']:
                raise ValueError(
                    _("The secondary site must be a different site from the "
                      "primary. A protection group cannot recover to the "
                      "site it is protecting."))
            protectormgr.protection_group_create(
                request,
                name=context['name'],
                description=context.get('description', ''),
                primary_site_id=context['primary_site_id'],
                secondary_site_id=secondary_site_id,
                replication_type=context.get('replication_type', 'async'),
                volume_type_id=context.get('volume_type_id'),
            )
            return True
        except Exception as ex:
            exceptions.handle(request, str(ex))
            return False


# ===== Failover ===========================================================

def _interrupted_op(request, pg_id, op_type):
    """The interrupted `op_type` the API names for this group, or None.

    A group a failover or failback left part-way is resumed by running it
    again, with the type it was started with: an unplanned failback (the
    primary was down) re-run as planned would follow the wrong plan.
    """
    try:
        op = protectormgr.protection_group_get(request, pg_id).get(
            'interrupted_operation') or {}
    except Exception as ex:
        LOG.debug("Could not read interrupted operation of %s: %s",
                  pg_id, ex)
        return None
    return op if op.get('operation_type') == op_type else None


def _resume_note(action, op, field):
    """Say on `field` that this run resumes `op`, and preselect its type.

    The message carries site names, which are data: escaped, as help
    text is rendered as HTML.
    """
    field.help_text = _(
        "RESUMING: %(msg)s Keep the type it was started with. "
        "%(rest)s") % {'msg': escape(op.get('message') or ''),
                       'rest': field.help_text}
    if op.get('failover_type') in ('planned', 'unplanned'):
        field.initial = op['failover_type']
        # The form's initial is the workflow context, which wins over a
        # field's own initial.
        action.initial[action._resume_field] = op['failover_type']
    return op.get('failover_type') or 'planned'


class FailoverInfoAction(workflows.Action):
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    failover_type = forms.ChoiceField(
        label=_("Failover Type"),
        choices=[
            ('planned', _('Planned (zero data loss)')),
            ('unplanned', _('Unplanned (emergency)')),
        ],
        initial='planned',
        help_text=_(
            "Planned: all data synced before switching. "
            "Unplanned: emergency, potential data loss up to RPO."
        ),
    )
    recovery_point = forms.ChoiceField(
        label=_("Recovery Point"),
        required=False,
        help_text=_(
            "Select a specific recovery point (snapshot) to failover to. "
            "Use 'Latest' to create a new snapshot with the most recent data. "
            "Select an older point for ransomware or corruption recovery."
        ),
    )
    resource_mapping = forms.CharField(
        label=_("Resource Mapping"),
        required=False,
        widget=_ResourceMappingWidget(),
        help_text=_(
            "Map source networks and flavors to their equivalents on the "
            "target site. Pre-selected by matching names."
        ),
    )
    force = forms.CharField(
        widget=_SplitButtonWidget(op_label='Initiate Failover'),
        required=False,
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        pg_id = context.get('pg_id')
        if not pg_id:
            return
        self.fields['pg_id'].initial = pg_id

        # Volume replication-coverage pre-warning. A Planned failover is
        # refused when a member volume is not in the replicated group (it would
        # be lost), so surface it right here, on the field where the operator
        # chooses Planned vs Unplanned -- better than discovering it as a
        # failed operation afterwards. Best-effort; never break the modal.
        try:
            detail = protectormgr.protection_group_get(request, pg_id)
            interrupted = detail.get('interrupted_operation') or {}
            if interrupted.get('operation_type') == 'failover':
                # Resuming: say so where the operator chooses the type.
                self._resume_field = 'failover_type'
                _resume_note(self, interrupted, self.fields['failover_type'])
            cov = detail.get('replication_coverage') or {}
            uncovered = cov.get('uncovered', 0)
            if uncovered:
                names = ', '.join(
                    str(v.get('name') or v.get('volume_id'))
                    for v in (cov.get('uncovered_volumes') or [])[:3])
                warn = _(
                    "WARNING: %(n)d volume(s) attached to protected VMs are "
                    "NOT replicating (%(names)s) and would be lost on failover. "
                    "A Planned failover will be refused -- run Sync or Reconcile "
                    "first, or choose Unplanned to proceed and accept the loss."
                ) % {'n': uncovered, 'names': names}
                self.fields['failover_type'].help_text = (
                    warn + " " + str(self.fields['failover_type'].help_text))
        except Exception as ex:
            LOG.debug("Could not load coverage for failover warning "
                      "(PG %s): %s", pg_id, ex)

        # Recovery points
        try:
            rp_data = protectormgr.recovery_points(request, pg_id)
            if isinstance(rp_data, list):
                points = rp_data
            elif isinstance(rp_data, dict):
                points = rp_data.get('recovery_points', [])
            else:
                points = []
            choices = [('', _('Latest (create new snapshot)'))]
            for pt in points:
                name = pt.get('name', '')
                age = pt.get('age_seconds', 0)
                replicated = pt.get('is_replicated', False)
                if age > 86400:
                    age_str = f"{age // 86400}d {(age % 86400) // 3600}h"
                elif age > 3600:
                    age_str = f"{age // 3600}h {(age % 3600) // 60}m"
                else:
                    age_str = f"{age // 60}m"
                suffix = name.split('.', 1)[1] if '.' in name else name
                label = f"{suffix} ({age_str} ago)"
                if replicated:
                    label += " [replicated]"
                choices.append((suffix, label))
            self.fields['recovery_point'].choices = choices
        except Exception as ex:
            LOG.exception("Failed to load recovery points for PG %s: %s",
                          pg_id, ex)
            self.fields['recovery_point'].choices = [
                ('', _('Latest (create new snapshot)'))
            ]

        # Resource mapping dropdowns
        src_nets, tgt_nets, src_flvs, tgt_flvs = _fetch_mapping_data(
            request, pg_id, 'secondary_site_id')
        self.fields['resource_mapping'].widget = _ResourceMappingWidget(
            source_networks=src_nets, target_networks=tgt_nets,
            source_flavors=src_flvs, target_flavors=tgt_flvs)

    class Meta:
        name = _("Failover Options")
        slug = "failover_info"


class FailoverInfo(workflows.Step):
    action_class = FailoverInfoAction
    contributes = ('pg_id', 'failover_type', 'recovery_point',
                   'resource_mapping', 'force',)


class FailoverWorkflow(workflows.Workflow):
    slug = "failover"
    name = _("Failover Protection Group")
    finalize_button_name = _("Initiate Failover")
    success_message = _("Failover initiated successfully.")
    failure_message = _("Unable to initiate failover.")
    success_url = INDEX_URL
    default_steps = (FailoverInfo,)

    def handle(self, request, context):
        try:
            pg_id = context.get('pg_id')
            kwargs = {
                'failover_type': context['failover_type'],
                'force': context.get('force') == 'True',
            }
            if context.get('recovery_point'):
                kwargs['recovery_point'] = context['recovery_point']
            if context.get('resource_mapping'):
                try:
                    mapping = json.loads(context['resource_mapping'])
                    if mapping.get('network_mapping'):
                        kwargs['network_mapping'] = mapping['network_mapping']
                    if mapping.get('flavor_mapping'):
                        kwargs['flavor_mapping'] = mapping['flavor_mapping']
                except (json.JSONDecodeError, TypeError):
                    pass
            operation = protectormgr.failover(request, pg_id, **kwargs)

            op_id = operation.get('id') if operation else None
            if op_id:
                request.session['dr_pending_operation'] = {
                    'operation_id': op_id,
                    'pg_id': pg_id,
                    'type': 'failover',
                }
                messages.info(
                    request,
                    _("Failover started. The protection group status will update automatically."),
                )
            return True
        except Exception as ex:
            exceptions.handle(request, str(ex))
            return False


# ===== Failback ===========================================================

def _failback_plan_html(plan):
    """The engine's failback plan as the dialog shows it.

    The same facts, in the same order, as the CLI prints before a failback
    (client osc/v1/operations.py _format_failback_plan).
    """
    if plan.get('error'):
        return (f"<div class='alert alert-danger'><strong>"
                f"{escape(_('Could not get the failback plan.'))}</strong> "
                f"{escape(plan['error'])}</div>")
    title = (_('Plan for an unplanned failback')
             if plan.get('failback_type') == 'unplanned'
             else _('Plan for a planned failback'))
    rows = []
    for key, label in (('direction', _('Direction')),
                       ('strategy', _('Strategy')),
                       ('data', _('Resumes on')),
                       ('dr_instances', _('DR instances')),
                       ('dr_copy', _('DR copy')),
                       ('end_state', _('End state'))):
        if plan.get(key):
            rows.append(f"<dt>{escape(label)}</dt>"
                        f"<dd>{escape(plan[key])}</dd>")
    for r in plan.get('recreate') or []:
        rows.append(f"<dt>{escape(_('Recreate'))}</dt><dd>"
                    f"{escape(r.get('name') or '')} "
                    f"({escape(r.get('instance_id') or '')} no longer "
                    f"exists)</dd>")
    if plan.get('recreate_note'):
        rows.append(f"<dt></dt><dd><em>{escape(plan['recreate_note'])}"
                    f"</em></dd>")
    html = (f"<p><strong>{escape(title)}</strong></p>"
            f"<dl>{''.join(rows)}</dl>")
    if plan.get('refused'):
        html += (f"<div class='alert alert-danger'><strong>"
                 f"{escape(_('Refused:'))}</strong> "
                 f"{escape(plan['refused'])}</div>")
    elif plan.get('requires_confirmation'):
        warn = _("This failback cannot be undone. It runs only once you "
                 "confirm this plan, exactly as shown.")
        html += f"<div class='alert alert-warning'>{escape(warn)}</div>"
    return html


class FailbackConfirmAction(workflows.Action):
    """Failback options, opened on the plan the engine would run.

    Every failback is planned first, as the CLI does: the dialog shows what
    a planned failback will do before anything starts. One that cannot be
    taken back -- production resuming on data older than the DR copy, or
    an instance recreated -- runs only once the operator ticks the
    confirmation under that plan; the plan's confirm_token goes with the
    request, and the engine refuses it if anything changed in between.
    """
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    failback_type = forms.ChoiceField(
        label=_("Failback Type"),
        choices=[
            ('planned', _('Planned (zero data loss)')),
            ('unplanned', _('Unplanned (emergency)')),
        ],
        initial='planned',
        help_text=_(
            "Planned: validates site health and syncs data before switching. "
            "Unplanned: emergency failback when primary site was unavailable."
        ),
    )
    resource_mapping = forms.CharField(
        label=_("Resource Mapping"),
        required=False,
        widget=_ResourceMappingWidget(),
        help_text=_(
            "Map networks and flavors to their equivalents on the "
            "primary site. Pre-selected by matching names."
        ),
    )
    # Shown only under a plan that needs confirmation.
    accept = forms.BooleanField(
        label=_("I have reviewed the plan and want to run it"),
        required=False,
        widget=forms.HiddenInput(),
    )
    confirm_token = forms.CharField(widget=forms.HiddenInput(),
                                    required=False)
    force = forms.CharField(
        widget=_SplitButtonWidget(op_label='Initiate Failback'),
        required=False,
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        pg_id = context.get('pg_id')
        self._pg_id = pg_id
        self.plan = None
        if not pg_id:
            return
        self.fields['pg_id'].initial = pg_id

        src_nets, tgt_nets, src_flvs, tgt_flvs = _fetch_mapping_data(
            request, pg_id, 'primary_site_id')
        self.fields['resource_mapping'].widget = _ResourceMappingWidget(
            source_networks=src_nets, target_networks=tgt_nets,
            source_flavors=src_flvs, target_flavors=tgt_flvs)

        if self.is_bound:
            # clean() plans what was actually submitted.
            return
        # Resuming an interrupted failback: open on the type it was
        # started with, and plan that -- not always planned.
        failback_type = 'planned'
        interrupted = _interrupted_op(request, pg_id, 'failback')
        if interrupted:
            self._resume_field = 'failback_type'
            failback_type = _resume_note(self, interrupted,
                                         self.fields['failback_type'])
        self.plan = self._get_plan(failback_type, False)
        if self.plan.get('requires_confirmation'):
            # A planned failback that recreates an instance.
            self.fields['accept'].widget = forms.CheckboxInput()
            # The form's initial is the workflow context, which wins over
            # a field's own initial.
            self.initial['confirm_token'] = self.plan['confirm_token']

    def _get_plan(self, failback_type, force):
        try:
            return protectormgr.failback_plan(
                self.request, self._pg_id, failover_type=failback_type,
                force=force)
        except Exception as e:
            LOG.warning(f"Failback plan failed: {e}")
            return {'error': api_error_text(e)}

    def clean(self):
        cleaned = super().clean()
        failback_type = cleaned.get('failback_type') or 'planned'
        force = cleaned.get('force') == 'True'
        # The plan for what was submitted, fetched now: the one shown
        # when the dialog opened may be for another type, or out of date.
        plan = self._get_plan(failback_type, force)
        self.plan = plan
        if plan.get('error'):
            raise forms.ValidationError(plan['error'])
        if plan.get('refused'):
            raise forms.ValidationError(
                _("Failback refused: %s") % plan['refused'])
        if not plan.get('requires_confirmation'):
            cleaned['confirm_token'] = ''
            return cleaned
        if (cleaned.get('accept')
                and cleaned.get('confirm_token') == plan['confirm_token']):
            return cleaned
        changed = bool(cleaned.get('accept'))
        # Ask again under this plan: the checkbox unticked, carrying this
        # plan's token, so what is confirmed is what was shown.
        self.fields['accept'].widget = forms.CheckboxInput()
        data = self.data.copy()
        data['confirm_token'] = plan['confirm_token']
        data.pop('accept', None)
        self.data = data
        if changed:
            raise forms.ValidationError(_(
                "The plan changed after you confirmed it. Review the plan "
                "shown now and confirm it again."))
        raise forms.ValidationError(_(
            "Confirm the plan to continue: tick the box under the options, "
            "then submit again."))

    def get_help_text(self, extra_context=None):
        intro = escape(_("Failback reverses the failover, returning "
                         "workloads to the original primary site. Nothing "
                         "starts until you submit."))
        body = (_failback_plan_html(self.plan) if self.plan is not None
                else '')
        return mark_safe(f"<p>{intro}</p>{body}")

    class Meta:
        name = _("Failback Options")
        slug = "failback_confirm"


class FailbackConfirm(workflows.Step):
    action_class = FailbackConfirmAction
    contributes = ('pg_id', 'failback_type', 'resource_mapping',
                   'confirm_token', 'force',)


class FailbackWorkflow(workflows.Workflow):
    slug = "failback"
    name = _("Failback Protection Group")
    finalize_button_name = _("Initiate Failback")
    success_message = _("Failback initiated successfully.")
    failure_message = _("Unable to initiate failback.")
    success_url = INDEX_URL
    default_steps = (FailbackConfirm,)

    def handle(self, request, context):
        try:
            pg_id = context.get('pg_id')
            kwargs = {
                # The API's key for both directions is failover_type; a
                # failback_type key was ignored, so Unplanned ran planned.
                'failover_type': context.get('failback_type', 'planned'),
                'force': context.get('force') == 'True',
            }
            if context.get('confirm_token'):
                kwargs['confirm_token'] = context['confirm_token']
            if context.get('resource_mapping'):
                try:
                    mapping = json.loads(context['resource_mapping'])
                    if mapping.get('network_mapping'):
                        kwargs['network_mapping'] = mapping['network_mapping']
                    if mapping.get('flavor_mapping'):
                        kwargs['flavor_mapping'] = mapping['flavor_mapping']
                except (json.JSONDecodeError, TypeError):
                    pass
            operation = protectormgr.failback(request, pg_id, **kwargs)

            op_id = operation.get('id') if operation else None
            if op_id:
                request.session['dr_pending_operation'] = {
                    'operation_id': op_id,
                    'pg_id': pg_id,
                    'type': 'failback',
                }
                messages.info(
                    request,
                    _("Failback started. The protection group status will update automatically."),
                )
            return True
        except Exception as ex:
            exceptions.handle(request, str(ex))
            return False


# ===== Project Failover / Failback ========================================

def _replication_label(pg):
    return {'async': 'Periodic Async',
            'active_dr': 'ActiveDR'}.get(pg.get('replication_type'),
                                         pg.get('replication_type') or '')


def _route(pg, action):
    """Where the group moves: primary -> DR for a failover, back for a
    failback."""
    src, dst = pg.get('primary_site_name'), pg.get('secondary_site_name')
    if action == 'failback':
        src, dst = dst, src
    return f"{src or '?'} → {dst or '?'}"


class _GroupPickerWidget(forms.Widget):
    """The project's groups: a ticked box for each one the action can
    start, and each one it cannot, greyed, with why.

    The value is a JSON list of the ticked group ids. Unbound, every group
    that can start is ticked; re-shown after a validation error, the
    operator's own ticks are kept.
    """

    def __init__(self, startable=(), skipped=(), action='failover',
                 form_id='', *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.startable = list(startable)
        self.skipped = list(skipped)
        self.action = action
        self.form_id = form_id

    def render(self, name, value, attrs=None, renderer=None):
        picked = None
        if value:
            try:
                picked = set(json.loads(value))
            except (TypeError, ValueError):
                picked = None
        rows = []
        for pg in self.startable:
            checked = picked is None or pg['id'] in picked
            rows.append(
                "<tr><td><input type='checkbox' name='pg_{id}' "
                "value='true'{checked}></td><td>{name}</td>"
                "<td>{rep}</td><td>{route}</td></tr>".format(
                    id=escape(pg['id']), name=escape(pg.get('name') or ''),
                    checked=' checked' if checked else '',
                    rep=escape(_replication_label(pg)),
                    route=escape(_route(pg, self.action))))
        for pg, reason in self.skipped:
            rows.append(
                "<tr class='text-muted'><td></td><td>{name}</td>"
                "<td>{rep}</td><td><em>{why}</em></td></tr>".format(
                    name=escape(pg.get('name') or ''),
                    rep=escape(_replication_label(pg)),
                    why=escape(_('Skipped: %s') % reason)))
        if not rows:
            return mark_safe("<p class='text-muted'>%s</p>" % escape(
                _("This project has no protection groups.")))
        # Submit stays disabled while nothing is ticked.
        script = (
            "<script>(function() {"
            "var step = document.getElementById(%s);"
            "var form = step && step.closest('form');"
            "if (!form) return;"
            "var btn = form.querySelector('.button-final')"
            " || form.querySelector('input[type=\"submit\"]');"
            "if (!btn) return;"
            "function update() {"
            " var any = form.querySelectorAll("
            "  'input[type=\"checkbox\"][name^=\"pg_\"]:checked').length > 0;"
            " btn.disabled = !any;"
            " btn.title = any ? '' : %s; }"
            "update(); form.addEventListener('change', update);"
            "})();</script>"
        ) % (json.dumps(self.form_id),
             json.dumps(str(_("Select at least one protection group"))))
        return mark_safe(
            "<table class='table table-condensed'><thead><tr>"
            "<th style='width:30px;'></th><th>%s</th><th>%s</th>"
            "<th>%s</th></tr></thead><tbody>%s</tbody></table>%s"
            % (escape(_('Protection Group')), escape(_('Replication')),
               escape(_('Moves')), ''.join(rows),
               script if self.startable else ''))

    def value_from_datadict(self, data, files, name):
        # Every ticked id, even one that can no longer start: the action
        # reports those rather than dropping them silently.
        return json.dumps(sorted(k[3:] for k in data
                                 if k.startswith('pg_') and data.get(k)))


class _TenantActionBase(workflows.Action):
    """The project's groups and which of them this site can start.

    Read when the dialog opens, and again on submit. With nothing to
    start, or the groups not readable, offer_submit is False and the
    dialog offers Close only.
    """
    action = None              # 'failover' or 'failback'
    groups = forms.CharField(label=_("Protection Groups"), required=False,
                             widget=_GroupPickerWidget())

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        self.load_error = None
        self.local_name = ''
        self.startable, self.skipped = [], []
        try:
            local = protectormgr.site_local(request) or {}
            self.local_name = local.get('name') or ''
            groups = [dict(g) for g in
                      protectormgr.protection_group_list(request)]
            self.startable, self.skipped = tenant_ops.split(
                groups, local.get('id'), self.action)
        except Exception as ex:
            LOG.exception(f"Could not list protection groups: {ex}")
            self.load_error = api_error_text(ex)
        self.fields['groups'].widget = _GroupPickerWidget(
            self.startable, self.skipped, self.action,
            form_id=f"tenant_{self.action}__tenant_{self.action}_info")

    @property
    def offer_submit(self):
        return not self.load_error and bool(self.startable)

    @staticmethod
    def _ticked(cleaned):
        try:
            return set(json.loads(cleaned.get('groups') or '[]'))
        except (TypeError, ValueError):
            return set()

    def selected(self, cleaned):
        """The ticked groups that can still start, in name order."""
        ids = self._ticked(cleaned)
        return [pg for pg in self.startable if pg['id'] in ids]

    def gone(self, cleaned):
        """Ticked groups that can no longer start (their state changed
        since the dialog opened), as (group, reason)."""
        ids = self._ticked(cleaned)
        return [(pg, why) for pg, why in self.skipped if pg['id'] in ids]

    def clean(self):
        cleaned = super().clean()
        if self.load_error:
            raise forms.ValidationError(self.load_error)
        if not self.selected(cleaned):
            gone = self.gone(cleaned)
            if gone:
                raise forms.ValidationError(
                    _("Nothing was started; the ticked groups changed "
                      "since the dialog opened: %s.") % '; '.join(
                        f"{pg.get('name')} ({why})" for pg, why in gone))
            raise forms.ValidationError(
                _("Select at least one protection group."))
        return cleaned

    def get_help_text(self, extra_context=None):
        html = f"<p>{escape(self._intro())}</p>"
        if self.load_error:
            html += (f"<div class='alert alert-danger'>"
                     f"{escape(_('Could not list the protection groups:'))} "
                     f"{escape(self.load_error)}</div>")
        elif not self.startable:
            verb = (_('fail over') if self.action == 'failover'
                    else _('fail back'))
            html += ("<div class='alert alert-info'>%s</div>" % escape(
                _("No protection group of this project can %(verb)s on "
                  "%(site)s; each is listed with why.") % {
                    'verb': verb,
                    'site': self.local_name or _('this site')}))
        return mark_safe(html + self._extra_help())

    def _intro(self):
        raise NotImplementedError

    def _extra_help(self):
        return ''


class TenantFailoverAction(_TenantActionBase):
    action = 'failover'
    failover_type = forms.ChoiceField(
        label=_("Failover Type"),
        choices=[
            ('planned', _('Planned (zero data loss)')),
            ('unplanned', _('Unplanned (emergency)')),
        ],
        initial='planned',
        help_text=_("Applies to every group. Planned: all data synced "
                    "before switching. Unplanned: emergency, potential "
                    "data loss up to RPO."),
    )

    def _intro(self):
        return _("Fails over the ticked protection groups of this project "
                 "to this site, all at once; each runs as its own "
                 "operation. Each fails over to its latest data with its "
                 "own resource mappings. To pick a recovery point or a "
                 "one-off mapping, fail that group over on its own.")

    class Meta:
        name = _("Project Failover")
        slug = "tenant_failover_info"


class TenantFailbackAction(_TenantActionBase):
    """Project failback, opened on the plan of every group.

    As the CLI does, every group is planned before any starts, and the
    plans are shown. A refused or unplannable group stops the submit;
    untick it to fail back the rest. Plans that cannot be taken back need
    one confirmation, which carries each plan's confirm_token -- the
    engine refuses a group whose plan changed in between.
    """
    action = 'failback'
    failback_type = forms.ChoiceField(
        label=_("Failback Type"),
        choices=[
            ('planned', _('Planned (zero data loss)')),
            ('unplanned', _('Unplanned (emergency)')),
        ],
        initial='planned',
        help_text=_("Applies to every group. Planned: validates site "
                    "health and syncs data before switching. Unplanned: "
                    "emergency failback when the primary site was "
                    "unavailable."),
    )
    # Shown only when a plan needs confirmation.
    accept = forms.BooleanField(
        label=_("I have reviewed the plans and want to run them"),
        required=False,
        widget=forms.HiddenInput(),
    )
    confirm_tokens = forms.CharField(widget=forms.HiddenInput(),
                                     required=False)

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        self.plans = {}
        if self.is_bound or not self.startable:
            # clean() plans what was actually submitted.
            return
        self.plans = {pg['id']: self._get_plan(pg['id'], 'planned')
                      for pg in self.startable}
        tokens = {i: p['confirm_token'] for i, p in self.plans.items()
                  if p.get('requires_confirmation')}
        if tokens:
            self.fields['accept'].widget = forms.CheckboxInput()
            # The form's initial is the workflow context, which wins over
            # a field's own initial.
            self.initial['confirm_tokens'] = json.dumps(tokens)

    def _get_plan(self, pg_id, failback_type):
        try:
            return protectormgr.failback_plan(
                self.request, pg_id, failover_type=failback_type)
        except Exception as e:
            LOG.warning(f"Failback plan for {pg_id} failed: {e}")
            return {'error': api_error_text(e)}

    def clean(self):
        cleaned = super().clean()
        picked = self.selected(cleaned)
        failback_type = cleaned.get('failback_type') or 'planned'
        # The plans for what was submitted, fetched now: those shown when
        # the dialog opened may be for another type, or out of date.
        self.plans = {pg['id']: self._get_plan(pg['id'], failback_type)
                      for pg in picked}
        names = {pg['id']: pg.get('name') or pg['id'] for pg in picked}
        blocked = [f"{names[i]} ({p.get('error') or p.get('refused')})"
                   for i, p in self.plans.items()
                   if p.get('error') or p.get('refused')]
        if blocked:
            raise forms.ValidationError(
                _("Nothing was started. These cannot fail back: %s. Untick "
                  "them to fail back the others.") % '; '.join(blocked))
        wanted = {i: p['confirm_token'] for i, p in self.plans.items()
                  if p.get('requires_confirmation')}
        if not wanted:
            cleaned['confirm_tokens'] = '{}'
            return cleaned
        try:
            sent = json.loads(cleaned.get('confirm_tokens') or '{}')
        except (TypeError, ValueError):
            sent = {}
        if cleaned.get('accept') and all(sent.get(i) == t
                                         for i, t in wanted.items()):
            cleaned['confirm_tokens'] = json.dumps(wanted)
            return cleaned
        changed = bool(cleaned.get('accept'))
        # Ask again under these plans: the box unticked, carrying their
        # tokens, so what is confirmed is what was shown.
        self.fields['accept'].widget = forms.CheckboxInput()
        data = self.data.copy()
        data['confirm_tokens'] = json.dumps(wanted)
        data.pop('accept', None)
        self.data = data
        if changed:
            raise forms.ValidationError(_(
                "A plan changed after you confirmed it. Review the plans "
                "shown now and confirm them again."))
        raise forms.ValidationError(_(
            "Confirm the plans to continue: tick the box under the "
            "options, then submit again."))

    def _intro(self):
        return _("Fails back the ticked protection groups of this project "
                 "to this site, all at once; each runs as its own "
                 "operation. Every group is planned first, and nothing "
                 "starts until you submit.")

    def _extra_help(self):
        names = {pg['id']: pg.get('name') or pg['id']
                 for pg in self.startable}
        return ''.join(
            f"<h5><strong>{escape(names.get(i, i))}</strong></h5>"
            f"{_failback_plan_html(plan)}"
            for i, plan in self.plans.items())

    class Meta:
        name = _("Project Failback")
        slug = "tenant_failback_info"


class _TenantWorkflow(workflows.Workflow):
    action = None
    success_url = INDEX_URL

    def step_action(self):
        return self.get_step(f"tenant_{self.action}_info").action

    @property
    def offer_submit(self):
        """Read by the dialog template: False offers Close only."""
        return self.step_action().offer_submit

    def start_all(self, request, context, start):
        """start(pg) for each group; self.result says what happened.

        The result dialog reads self.result: started (with operation
        ids), not_started (with the API's reason) and skipped. Every group
        is tried even when one is refused: they are independent
        operations, and those already started are not undone.
        """
        step = self.step_action()
        started = []
        not_started = [{'name': pg.get('name'), 'reason': why}
                       for pg, why in step.gone(context)]
        gone = {id(pg) for pg, _why in step.gone(context)}
        for pg in step.selected(context):
            try:
                op = start(pg) or {}
                started.append({'name': pg.get('name'), 'pg_id': pg['id'],
                                'operation_id': op.get('id'),
                                'route': _route(pg, self.action)})
            except Exception as ex:
                LOG.warning(f"Could not start the {self.action} of "
                            f"{pg['id']}: {ex}")
                not_started.append({'name': pg.get('name'),
                                    'reason': api_error_text(ex)})
        self.result = {
            'started': started,
            'not_started': not_started,
            'skipped': [{'name': pg.get('name'), 'reason': why}
                        for pg, why in step.skipped if id(pg) not in gone],
        }
        # The group list's banner and Progress column follow these.
        progress.track(request, self.action, started)
        return bool(started)


class TenantFailoverInfo(workflows.Step):
    action_class = TenantFailoverAction
    contributes = ('groups', 'failover_type')


class TenantFailoverWorkflow(_TenantWorkflow):
    slug = "tenant_failover"
    action = 'failover'
    name = _("Project Failover")
    finalize_button_name = _("Fail Over Selected")
    success_message = _("Project failover started.")
    failure_message = _("No protection group failover was started.")
    default_steps = (TenantFailoverInfo,)

    def handle(self, request, context):
        failover_type = context.get('failover_type') or 'planned'
        return self.start_all(
            request, context,
            lambda pg: protectormgr.failover(
                request, pg['id'], failover_type=failover_type))


class TenantFailbackInfo(workflows.Step):
    action_class = TenantFailbackAction
    contributes = ('groups', 'failback_type', 'confirm_tokens')


class TenantFailbackWorkflow(_TenantWorkflow):
    slug = "tenant_failback"
    action = 'failback'
    name = _("Project Failback")
    finalize_button_name = _("Fail Back Selected")
    success_message = _("Project failback started.")
    failure_message = _("No protection group failback was started.")
    default_steps = (TenantFailbackInfo,)

    def handle(self, request, context):
        failback_type = context.get('failback_type') or 'planned'
        tokens = json.loads(context.get('confirm_tokens') or '{}')

        def start(pg):
            # The API's key for both directions is failover_type.
            kwargs = {'failover_type': failback_type}
            if tokens.get(pg['id']):
                kwargs['confirm_token'] = tokens[pg['id']]
            return protectormgr.failback(request, pg['id'], **kwargs)
        return self.start_all(request, context, start)


# ===== Add Member (VM) ====================================================

class _VMSelectorWidget(forms.Widget):
    """Renders a table of VMs with checkboxes and per-VM boot order inputs."""

    def __init__(self, instances=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instances = instances or []

    def render(self, name, value, attrs=None, renderer=None):
        if not self.instances:
            return '<p class="text-muted">No eligible VMs found.</p>'
        rows = []
        for inst_id, inst_name in self.instances:
            rows.append(
                '<tr>'
                '<td><input type="checkbox" name="vm_{id}" value="true"></td>'
                '<td>{name}</td>'
                '<td><code>{short_id}</code></td>'
                '<td><input type="number" name="bo_{id}" '
                'value="0" min="0" style="width:70px"></td>'
                '</tr>'.format(id=escape(inst_id), name=escape(inst_name),
                               short_id=escape(inst_id[:8]))
            )
        return (
            '<style>'
            '#add_member__add_member_info .row > .col-sm-6:first-child '
            '{{ width:100%; }}'
            '#add_member__add_member_info .row > .col-sm-6:last-child '
            '{{ display:none; }}'
            '</style>'
            '<table class="table table-condensed table-striped">'
            '<thead><tr>'
            '<th style="width:40px;"></th>'
            '<th>Instance</th>'
            '<th style="width:80px;">ID</th>'
            '<th style="width:100px;">Boot Order</th>'
            '</tr></thead>'
            '<tbody>{rows}</tbody>'
            '</table>'
            '<script>'
            '(function() {{'
            '  var form = document.getElementById("add_member__add_member_info")'
            '              .closest("form");'
            '  if (!form) return;'
            '  var btn = form.querySelector(".button-final")'
            '         || form.querySelector(\'input[type="submit"]\');'
            '  if (!btn) return;'
            '  function update() {{'
            '    var any = form.querySelectorAll('
            '      \'input[type="checkbox"][name^="vm_"]:checked\').length > 0;'
            '    btn.disabled = !any;'
            '    btn.title = any ? "" : "Select at least one VM";'
            '  }}'
            '  update();'
            '  form.addEventListener("change", update);'
            '}})();'
            '</script>'
        ).format(rows=''.join(rows))

    def value_from_datadict(self, data, files, name):
        result = []
        for inst_id, _ in self.instances:
            if data.get(f'vm_{inst_id}'):
                boot_order = int(data.get(f'bo_{inst_id}', 0) or 0)
                result.append({'id': inst_id, 'boot_order': boot_order})
        return json.dumps(result)


class AddMemberInfoAction(workflows.Action):
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    vm_selections = forms.CharField(
        label=_(""),
        required=False,
        widget=_VMSelectorWidget(),
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        pg_id = context.get('pg_id')
        if pg_id:
            self.fields['pg_id'].initial = pg_id

        replication_type = None
        volume_type_name = None
        if pg_id:
            try:
                pg = protectormgr.protection_group_get(request, pg_id)
                replication_type = pg.get('replication_type')
                volume_type_name = pg.get('volume_type_name')
            except Exception:
                LOG.warning("Could not fetch PG %s for volume type filtering",
                            pg_id)

        try:
            instances, _more = api.nova.server_list(request)
            not_protected = [
                inst for inst in instances
                if not getattr(inst, 'metadata', {}).get('protector_pg_id')
            ]
        except Exception:
            not_protected = []
            exceptions.handle(request, _("Unable to retrieve instances."))

        eligible = self._filter_by_volumes(
            request, not_protected, replication_type, volume_type_name)
        self.fields['vm_selections'].widget = _VMSelectorWidget(
            instances=eligible)

    @staticmethod
    def _filter_by_volumes(request, instances, replication_type,
                           volume_type_name):
        if not instances:
            return []

        if replication_type == 'active_dr':
            # ActiveDR manages replication out-of-band via Pure pods.
            # Only show VMs whose volumes do NOT use a Cinder-managed
            # replicated type (e.g. pure-replicated), since those
            # conflict with ActiveDR pod replication.
            try:
                volumes = api.cinder.volume_list(request)
                server_volumes = {}
                for vol in volumes:
                    for att in getattr(vol, 'attachments', []):
                        sid = att.get('server_id')
                        if sid:
                            server_volumes.setdefault(sid, []).append(vol)
                eligible = []
                for inst in instances:
                    vols = server_volumes.get(inst.id)
                    if not vols:
                        continue
                    has_replicated = any(
                        'replicated' in (
                            getattr(v, 'volume_type', '') or ''
                        ).lower()
                        for v in vols
                    )
                    if not has_replicated:
                        eligible.append((inst.id, inst.name))
                return eligible
            except Exception:
                return [(inst.id, inst.name) for inst in instances]

        if not volume_type_name:
            return [(inst.id, inst.name) for inst in instances]

        # Periodic async (or any type with a volume type constraint):
        # only show VMs whose *every* attached volume matches the PG's
        # volume type.
        try:
            volumes = api.cinder.volume_list(request)
        except Exception:
            return [(inst.id, inst.name) for inst in instances]

        server_volumes = {}
        for vol in volumes:
            for att in getattr(vol, 'attachments', []):
                sid = att.get('server_id')
                if sid:
                    server_volumes.setdefault(sid, []).append(vol)

        eligible = []
        for inst in instances:
            vols = server_volumes.get(inst.id)
            if not vols:
                continue
            if all(getattr(v, 'volume_type', None) == volume_type_name
                   for v in vols):
                eligible.append((inst.id, inst.name))
        return eligible

    class Meta:
        name = _("Select Instances")
        slug = "add_member_info"


class AddMemberInfo(workflows.Step):
    action_class = AddMemberInfoAction
    contributes = ('pg_id', 'vm_selections',)


class AddMemberWorkflow(workflows.Workflow):
    slug = "add_member"
    name = _("Add VMs to Protection Group")
    finalize_button_name = _("Add")
    success_message = _("VMs added to protection group.")
    failure_message = _("Unable to add VMs.")
    success_url = INDEX_URL
    default_steps = (AddMemberInfo,)

    def handle(self, request, context):
        pg_id = context.get('pg_id')
        try:
            selections = json.loads(context.get('vm_selections', '[]'))
        except (json.JSONDecodeError, TypeError):
            selections = []
        if not selections:
            messages.warning(request, _("No VMs selected."))
            return False
        errors = []
        unsynced = []
        added = 0
        for entry in selections:
            try:
                member = protectormgr.member_add(
                    request, pg_id, entry['id'],
                    boot_order=entry.get('boot_order', 0))
                added += 1
                if (member or {}).get('sync_warning'):
                    unsynced.append(member['sync_warning'])
            except Exception as ex:
                errors.append(self._clean_error(str(ex)))
        if unsynced:
            # The DR site starts these VMs on failover; say when it did not
            # get them, rather than let "added" imply it did.
            messages.warning(request, _(
                "The DR site was NOT updated: %s. Its boot order for "
                "these VMs is whatever it had; set it again with Edit "
                "Boot Order once the DR site answers.") % unsynced[0])
        if errors:
            messages.warning(request,
                             _("Added %d VM(s). Failures: %s") % (
                                 added, "; ".join(errors)))
        if added > 0:
            return True
        if errors:
            exceptions.handle(request, errors[0])
        return False

    @staticmethod
    def _clean_error(msg):
        """Strip oslo.messaging traceback noise from remote errors."""
        import re
        msg = re.sub(r"\s*\['Traceback.*$", "", msg, flags=re.DOTALL)
        msg = re.sub(
            r"Remote error:\s*\w+\s+Validation error:\s*", "", msg)
        msg = re.sub(r"\s*\(HTTP \d+\).*$", "", msg)
        return msg.strip()


# ===== Edit Member Boot Order ================================================

class EditMemberInfoAction(workflows.Action):
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    member_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    instance_name = forms.CharField(
        label=_("Instance"),
        widget=forms.TextInput(attrs={'readonly': 'readonly'}),
        required=False,
    )
    boot_order = forms.IntegerField(
        label=_("Boot Order"),
        help_text=_("VMs with the same boot order start in parallel. "
                    "Lower numbers start first (0 = highest priority)."),
        initial=0,
        min_value=0,
    )

    class Meta:
        name = _("Edit Boot Order")
        slug = "edit_member_info"


class EditMemberInfo(workflows.Step):
    action_class = EditMemberInfoAction
    contributes = ('pg_id', 'member_id', 'instance_name', 'boot_order',)


class EditMemberWorkflow(workflows.Workflow):
    slug = "edit_member"
    name = _("Edit Boot Order")
    finalize_button_name = _("Save")
    success_message = _("Boot order updated.")
    failure_message = _("Unable to update boot order.")
    success_url = INDEX_URL
    default_steps = (EditMemberInfo,)

    def handle(self, request, context):
        try:
            pg_id = context.get('pg_id')
            member_id = context.get('member_id')
            boot_order = context.get('boot_order', 0)
            member = protectormgr.member_update(request, pg_id, member_id,
                                                boot_order=boot_order)
            if (member or {}).get('sync_warning'):
                # Failover starts the VMs in the DR site's boot order.
                messages.warning(request, _(
                    "Boot order saved on this site, but the DR site was "
                    "NOT updated: %s. Save it again once the DR site "
                    "answers.") % member['sync_warning'])
            return True
        except Exception as ex:
            exceptions.handle(request, str(ex))
            return False


# ===== Add Resource Mapping ================================================

# The mapping types the API accepts, each with where its resources come
# from on each site and what the operator should know when picking them.
# (local fetch, site-resources kind, primary label, DR label, help)
MAPPING_TYPES = (
    ('network', _('Network'),
     'get_local_networks', 'networks',
     _('Primary Network'), _('DR Network'),
     _("The DR network a recovered VM's NIC on this network is attached "
       "to.")),
    ('flavor', _('Flavor'),
     'get_local_flavors', 'flavors',
     _('Primary Flavor'), _('DR Flavor'),
     _("The DR flavor a recovered VM of this flavor is booted with.")),
    ('floating_ip', _('Floating IP (one to one)'),
     'get_local_floating_ips', 'floating_ips',
     _('Primary Floating IP'), _('DR Floating IP'),
     _("A floating IP already allocated in this project on the DR site. "
       "Failover attaches it to the recovered VM, so DNS can point at it in "
       "advance. Sync the group afterwards so the DR site has the mapping.")),
    ('floating_ip_pool', _('Floating IP Pool'),
     'get_local_floating_ip_pools', 'floating_ip_pools',
     _('Primary External Network'), _('DR External Network'),
     _("Fallback for floating IPs with no one-to-one mapping: failover "
       "gives the VM a NEW address from this DR external network (DNS must "
       "follow it) and failback releases it.")),
)


class AddMappingInfoAction(workflows.Action):
    """Pick a type first; then only that type's resources are offered.

    Each type has its own pair of lists, shown by Horizon's switchable
    fields only once that type is chosen -- one pair of lists holding
    every type let an operator pick a network for a floating IP mapping.
    """
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    resource_type = forms.ChoiceField(
        label=_("Resource Type"),
        choices=[('', _('Select a resource type'))]
        + [(t[0], t[1]) for t in MAPPING_TYPES],
        widget=forms.ThemableSelectWidget(attrs={
            'class': 'switchable', 'data-slug': 'maptype'}),
        help_text=_("What to map. The lists of primary and DR resources "
                    "appear once a type is chosen, holding only that "
                    "type."),
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        for t in MAPPING_TYPES:
            for side, label, help_text in (
                    ('primary', t[4], _("On the primary site.")),
                    ('secondary', t[5], t[6])):
                self.fields[f'{t[0]}_{side}'] = forms.ChoiceField(
                    label=label, required=False, help_text=help_text,
                    widget=forms.ThemableSelectWidget(attrs={
                        'class': 'switched',
                        'data-switch-on': 'maptype',
                        'data-required-when-shown': 'true',
                        f'data-maptype-{t[0]}': label}))
        pg_id = context.get('pg_id')
        if pg_id:
            self.fields['pg_id'].initial = pg_id
            self._populate_resource_choices(request, pg_id)

    def _populate_resource_choices(self, request, pg_id):
        """Each type's lists, from the primary (this site) and the DR site.

        A list that could not be read, or is empty, says so in its one
        option rather than being blank.
        """
        try:
            pg = protectormgr.protection_group_get(request, pg_id)
            secondary_site_id = pg.get('secondary_site_id')
        except Exception as e:
            LOG.exception(f"Failed to load protection group {pg_id}: {e}")
            secondary_site_id = None

        # A floating IP mapping is for an address on one of this group's
        # VMs; the project's other floating IPs belong to other groups.
        try:
            instances = {m['instance_id']: m.get('instance_name')
                         or m['instance_id']
                         for m in protectormgr.member_list(request, pg_id)}
        except Exception as e:
            LOG.warning(f"Failed to list members of {pg_id}: {e}")
            instances = None
        # What this group already maps, so both lists can say so.
        try:
            fip_rows = [m for m in protectormgr.mapping_list(request, pg_id)
                        if m.get('resource_type') == 'floating_ip'
                        and m.get('secondary_resource_id')]
        except Exception:
            fip_rows = []
        mapped_to = {m['primary_resource_id']: m.get('secondary_resource_name')
                     for m in fip_rows}
        self._pg_id = pg_id
        self._fip_address = {}   # primary floating IP id -> address
        self._fip_taken = {}     # DR floating IP id -> its listing entry

        def fetch_primary(t):
            if t[0] == 'floating_ip':
                if instances is None:
                    raise ValueError('members unknown')
                items = protectormgr.get_local_floating_ips(request,
                                                            instances)
                for r in items:
                    self._fip_address[r['id']] = r['name']
                    if r['name'] in mapped_to:
                        r['display'] += ' -- ' + str(_(
                            "mapped to %s; choosing it replaces that")
                            % mapped_to[r['name']])
                return items
            return getattr(protectormgr, t[2])(request)

        def fetch_secondary(t):
            items = protectormgr.site_list_resources(
                request, secondary_site_id, t[3])
            if t[0] == 'floating_ip':
                # The API marks a DR address any group already maps (its
                # display says whose); remember them so clean() can refuse
                # one before the API's 409 does.
                for r in items:
                    if r.get('mapped_source'):
                        self._fip_taken[r['id']] = r
            return items

        for t in MAPPING_TYPES:
            for side, fetch in (
                    ('primary', lambda: fetch_primary(t)),
                    ('secondary', lambda: fetch_secondary(t))):
                try:
                    if side == 'secondary' and not secondary_site_id:
                        raise ValueError('no DR site')
                    items = fetch()
                    choices = [(r['id'], r['display']) for r in items]
                    empty = (_("No VM in this group has a floating IP")
                             if (t[0], side) == ('floating_ip', 'primary')
                             else _("None in this project on this site"))
                except Exception as e:
                    LOG.warning(f"Failed to fetch {side} {t[3]}: {e}")
                    choices, empty = [], _("Could not be listed")
                self.fields[f'{t[0]}_{side}'].choices = (
                    [('', _('Select'))] + choices if choices
                    else [('', empty)])

    def clean(self):
        cleaned = super().clean()
        rtype = cleaned.get('resource_type')
        if not rtype:
            return cleaned
        # The other types' lists are hidden; whatever they still hold (a
        # pick made before the type was changed) is not part of this
        # mapping and must not block it.
        for t in MAPPING_TYPES:
            if t[0] != rtype:
                for side in ('primary', 'secondary'):
                    self._errors.pop(f'{t[0]}_{side}', None)
        for side in ('primary', 'secondary'):
            value = cleaned.get(f'{rtype}_{side}')
            if not value:
                self.add_error(f'{rtype}_{side}', _("This field is required."))
            cleaned[f'{side}_resource_id'] = value
        if rtype == 'floating_ip':
            taken = getattr(self, '_fip_taken', {}).get(
                cleaned.get('floating_ip_secondary'))
            source = getattr(self, '_fip_address', {}).get(
                cleaned.get('floating_ip_primary'))
            # The same pair again is a re-map, not a conflict.
            if taken and not (taken.get('mapped_group_id') == self._pg_id
                              and taken.get('mapped_source') == source):
                self.add_error('floating_ip_secondary', _(
                    "%(dr)s is already the DR address of %(src)s in "
                    "%(group)s; a DR address stands in for one address "
                    "only. Choose another, or use Prepare DR Floating IPs "
                    "to allocate a new one.") % {
                        'dr': taken.get('name'),
                        'src': taken.get('mapped_source'),
                        'group': taken.get('mapped_group')})
        return cleaned

    class Meta:
        name = _("Resource Mapping")
        slug = "add_mapping_info"


class AddMappingInfo(workflows.Step):
    action_class = AddMappingInfoAction
    contributes = ('pg_id', 'resource_type', 'primary_resource_id', 'secondary_resource_id')


class AddMappingWorkflow(workflows.Workflow):
    slug = "add_mapping"
    name = _("Add Resource Mapping")
    finalize_button_name = _("Create Mapping")
    success_message = _("Resource mapping created.")
    failure_message = _("Unable to create resource mapping.")
    success_url = INDEX_URL
    default_steps = (AddMappingInfo,)

    def get_success_url(self):
        return group_mappings_url(self.context.get('pg_id'))

    def handle(self, request, context):
        try:
            reply = protectormgr.mapping_create(
                request, context.get('pg_id'),
                resource_type=context['resource_type'],
                primary_id=context['primary_resource_id'],
                secondary_id=context['secondary_resource_id'],
            )
        except Exception as ex:
            # Not exceptions.handle: it repeats the message as "Details"
            # with the HTTP status and request id appended.
            LOG.warning(f"Creating a mapping failed: {ex}")
            messages.error(request, api_error_text(ex))
            return False
        # The API sends the new mapping to the DR site at once.
        dr_site = (reply or {}).get('dr_site') or {}
        if dr_site.get('synced'):
            self.success_message = _(
                "Resource mapping created and synced to the DR site.")
        elif dr_site.get('synced') is False:
            messages.warning(request, _(
                "Created here, but the DR site does not have it yet: %s")
                % dr_site.get('warning'))
        return True


# ===== Prepare DR Floating IPs ==============================================

class PrepareFloatingIPsAction(workflows.Action):
    """Allocate and map a DR address for every unmapped floating IP.

    The dialog opens on a preview (a dry run with the automatic network
    choice), so the operator sees the addresses before anything is
    allocated -- and, when there is nothing to allocate, is told why
    instead of being offered a button that does nothing.
    """
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    dr_network = forms.ChoiceField(
        label=_("DR External Network"),
        required=False,
        help_text=_("Where the DR addresses are allocated. Automatic: the "
                    "DR side of the address's Floating IP Pool mapping, "
                    "else the DR site's only external network."),
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        self._pg_id = context.get('pg_id')
        self.fields['pg_id'].initial = self._pg_id
        try:
            self.plan = protectormgr.mapping_prepare_floating_ips(
                request, self._pg_id, dry_run=True)
        except Exception as e:
            LOG.warning(f"Prepare preview failed: {e}")
            self.plan = {'error': api_error_text(e)}
        if not self.offer_submit:
            # Nothing a network choice could change, so do not ask for one
            # -- nor, when the preview failed, wait on the DR site again.
            self.fields['dr_network'].widget = forms.HiddenInput()
            self.fields['dr_network'].choices = [('', '')]
            return
        choices = [('', _('Automatic'))]
        try:
            pg = protectormgr.protection_group_get(request, self._pg_id)
            for n in protectormgr.site_list_resources(
                    request, pg.get('secondary_site_id'),
                    'floating_ip_pools'):
                choices.append((n['id'], n['display']))
        except Exception as e:
            LOG.warning(f"Failed to list DR external networks: {e}")
        self.fields['dr_network'].choices = choices

    @property
    def nothing_to_do(self):
        """True when no address needs, or could get, a DR mapping.

        A skipped address is not "nothing": picking a DR network can
        resolve it, so the form stays usable then.
        """
        plan = self.plan or {}
        return (not plan.get('error') and not plan.get('prepared')
                and not plan.get('skipped'))

    @property
    def offer_submit(self):
        """Whether the dialog offers "Allocate and Map" at all."""
        return not (self.plan or {}).get('error') and not self.nothing_to_do

    def clean(self):
        cleaned = super().clean()
        if (self.plan or {}).get('error'):
            raise forms.ValidationError(self.plan['error'])
        if self.nothing_to_do:
            raise forms.ValidationError(_("Nothing to prepare."))
        return cleaned

    def get_help_text(self, extra_context=None):
        plan = self.plan or {}
        mapped = plan.get('already_mapped') or []
        intro = _("For each floating IP on this group's VMs with no "
                  "one-to-one mapping, allocate a floating IP in this "
                  "project on the DR site, map the two, and sync the group. "
                  "The DR addresses stay the project's; failback never "
                  "releases them. Point DNS at them before a failover.")
        if plan.get('error'):
            # The API's message already says what was (not) done and what
            # to do next; adding our own would only repeat it.
            return mark_safe(
                f"<div class='alert alert-danger'><strong>"
                f"{escape(_('Cannot prepare DR floating IPs now.'))}"
                f"</strong> {escape(plan['error'])}</div>")
        nothing = escape(_("Nothing to prepare."))
        if self.nothing_to_do and not mapped:
            why = _("None of the VMs in this group has a floating IP, so "
                    "there is no address to map. Associate a floating IP "
                    "with a VM on this site first, then come back here.")
            return mark_safe(
                f"<p><strong>{nothing}</strong> {escape(why)}</p>")
        rows = []
        for e in plan.get('prepared') or []:
            rows.append(f"<li><code>{escape(e['source'])}</code> "
                        f"({escape(e['member'])}) &rarr; a new address on "
                        f"{escape(e.get('network', ''))}</li>")
        for e in plan.get('skipped') or []:
            rows.append(f"<li><code>{escape(e.get('source') or '-')}</code> "
                        f"({escape(e['member'])}): <em>skipped</em> &mdash; "
                        f"{escape(e.get('reason', ''))}</li>")
        done = ''.join(
            f"<li><code>{escape(e['source'])}</code> "
            f"({escape(e['member'])}) &rarr; "
            f"<code>{escape(e.get('target') or '')}</code></li>"
            for e in mapped)
        if self.nothing_to_do:
            why = _("Every floating IP on this group's VMs is already "
                    "mapped:")
            return mark_safe(
                f"<p><strong>{nothing}</strong> {escape(why)}</p>"
                f"<ul>{done}</ul>")
        body = f"<p><strong>{escape(_('Will allocate and map'))}</strong></p>"
        body += f"<ul>{''.join(rows)}</ul>"
        if done:
            body += (f"<p><strong>{escape(_('Already mapped'))}</strong>"
                     f"</p><ul>{done}</ul>")
        return mark_safe(f"<p>{escape(intro)}</p>{body}")

    class Meta:
        name = _("Prepare DR Floating IPs")
        slug = "prepare_fips_info"


class PrepareFloatingIPsStep(workflows.Step):
    action_class = PrepareFloatingIPsAction
    contributes = ('pg_id', 'dr_network')


class PrepareFloatingIPsWorkflow(workflows.Workflow):
    slug = "prepare_floating_ips"
    name = _("Prepare DR Floating IPs")
    finalize_button_name = _("Allocate and Map")
    success_message = _("DR floating IPs prepared.")
    failure_message = _("Unable to prepare DR floating IPs.")
    success_url = INDEX_URL
    default_steps = (PrepareFloatingIPsStep,)

    @property
    def offer_submit(self):
        """Read by the dialog template: False offers Close only."""
        step = self.get_step('prepare_fips_info')
        return not step or step.action.offer_submit

    def get_success_url(self):
        return group_mappings_url(self.context.get('pg_id'))

    def handle(self, request, context):
        pg_id = context.get('pg_id')
        try:
            res = protectormgr.mapping_prepare_floating_ips(
                request, pg_id, dr_network=context.get('dr_network') or None)
        except Exception as ex:
            exceptions.handle(request, api_error_text(ex))
            return False
        # Kept for the result dialog the view shows after the spinner.
        self.result = res
        self.synced = None
        self.sync_error = None
        pairs = ', '.join(f"{e['source']} -> {e['target']}"
                          for e in res.get('prepared') or [])
        if res.get('prepared'):
            try:
                # The DR site needs the mappings before a failover can use
                # them, so sync now rather than leave it to be remembered.
                protector_sync = protectormgr.protector_api(
                    request).protection_groups.sync
                outcome = protector_sync(pg_id) or {}
                # A 200 can still mean the DR site missed it: the engine
                # treats the push as non-fatal and says so here.
                self.sync_error = outcome.get('sync_warning')
                self.synced = not self.sync_error
                if self.sync_error:
                    messages.warning(request, _(
                        "Mapped, but the group could not be synced (%s); "
                        "sync it before a failover needs the mappings.")
                        % self.sync_error)
            except Exception as ex:
                self.synced = False
                self.sync_error = api_error_text(ex)
                LOG.exception(f"Sync after preparing failed: {ex}")
                messages.warning(request, _(
                    "Mapped, but the group could not be synced (%s); sync "
                    "it before a failover needs the mappings.")
                    % self.sync_error)
            messages.info(request, _("Mapped: %s") % pairs)
        for e in res.get('skipped') or []:
            messages.warning(request, _("Skipped %(src)s (%(vm)s): %(why)s")
                             % {'src': e.get('source') or '-',
                                'vm': e.get('member'),
                                'why': e.get('reason')})
        if not res.get('prepared'):
            # Not a success: say what the server found instead of the
            # generic "prepared" banner.
            self.success_message = res.get('message') or _(
                "Nothing to prepare.")
        return True


# ─── Test Failover Workflow ──────────────────────────────────────────────

class TestFailoverInfoAction(workflows.Action):
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    recovery_point = forms.ChoiceField(
        label=_("Recovery Point"),
        required=False,
        help_text=_("Select a snapshot to create test VMs from."),
    )
    auto_network = forms.BooleanField(
        label=_("Auto-create isolated test network"),
        required=False,
        initial=True,
        help_text=_("Creates a temporary isolated network for test VMs. "
                     "Deleted during cleanup."),
    )
    instance_prefix = forms.CharField(
        label=_("Test Instance Prefix"),
        initial="test-",
        required=False,
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        if 'pg_id' in context:
            self.fields['pg_id'].initial = context['pg_id']
            try:
                rp_data = protectormgr.recovery_points(request, context['pg_id'])
                if isinstance(rp_data, list):
                    points = rp_data
                elif isinstance(rp_data, dict):
                    points = rp_data.get('recovery_points', [])
                else:
                    points = []
                choices = [('', _('Latest replicated snapshot'))]
                for pt in points:
                    name = pt.get('name', '')
                    age = pt.get('age_seconds', 0)
                    if age > 86400:
                        age_str = f"{age // 86400}d {(age % 86400) // 3600}h"
                    elif age > 3600:
                        age_str = f"{age // 3600}h {(age % 3600) // 60}m"
                    else:
                        age_str = f"{age // 60}m"
                    suffix = name.split('.', 1)[1] if '.' in name else name
                    choices.append((suffix, f"{suffix} ({age_str} ago)"))
                self.fields['recovery_point'].choices = choices
            except Exception:
                self.fields['recovery_point'].choices = [('', _('Latest replicated snapshot'))]

    class Meta:
        name = _("Test Failover Options")
        slug = "test_failover_info"


class TestFailoverInfo(workflows.Step):
    action_class = TestFailoverInfoAction
    contributes = ('pg_id', 'recovery_point', 'auto_network', 'instance_prefix',)


class TestFailoverWorkflow(workflows.Workflow):
    slug = "test_failover"
    name = _("Test Failover")
    finalize_button_name = _("Start Test Failover")
    success_message = _("Test failover initiated. Temporary VMs will be created on an isolated network.")
    failure_message = _("Unable to initiate test failover.")
    success_url = INDEX_URL
    default_steps = (TestFailoverInfo,)

    def handle(self, request, context):
        try:
            pg_id = context.get('pg_id')
            # Auto-network defaults to True — checkbox unchecked means False in HTML
            auto_net = context.get('auto_network')
            if auto_net is None or auto_net == '':
                auto_net = True
            kwargs = {
                'auto_network': bool(auto_net),
                'instance_prefix': context.get('instance_prefix', 'test-'),
            }
            if context.get('recovery_point'):
                kwargs['recovery_point'] = context['recovery_point']
            operation = protectormgr.test_failover(request, pg_id, **kwargs)
            op_id = operation.get('id') if operation else None
            if op_id:
                request.session['dr_pending_operation'] = {
                    'operation_id': op_id, 'type': 'test_failover', 'pg_id': pg_id,
                }
            return True
        except Exception as ex:
            LOG.exception("Test failover failed: %s", ex)
            exceptions.handle(request, str(ex))
            return False


# ─── Test Failover Cleanup Workflow ──────────────────────────────────────

class _ResourceTableWidget(forms.Widget):
    """Renders test failover resources as an HTML table."""

    def render(self, name, value, attrs=None, renderer=None):
        if not value:
            return '<p class="text-muted">No test resources found.</p>'
        # Break out of the col-sm-6 so the table spans the full modal width
        return (
            '<style>'
            '#test_cleanup__test_cleanup_info .row > .col-sm-6:first-child '
            '{ width:100%; }'
            '#test_cleanup__test_cleanup_info .row > .col-sm-6:last-child '
            '{ display:none; }'
            '</style>'
            + value
        )


class TestCleanupInfoAction(workflows.Action):
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)
    resources_info = forms.CharField(
        widget=_ResourceTableWidget(),
        label=_("Resources to be deleted"),
        required=False,
    )
    confirm = forms.BooleanField(
        label=_("I confirm deletion of all test failover resources"),
        required=True,
    )

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        pg_id = context.get('pg_id')
        if pg_id:
            self.fields['pg_id'].initial = pg_id

        result_data = context.get('test_resources', {})
        self.fields['resources_info'].initial = self._build_table(result_data)

    @staticmethod
    def _build_table(result_data):
        if not result_data:
            return ''
        rows = []
        for inst in result_data.get('test_instances', []):
            rows.append(
                '<tr>'
                '<td><span class="fa fa-server"></span>&nbsp; Instance</td>'
                '<td>{name}</td>'
                '<td><code>{id}</code></td>'
                '</tr>'.format(
                    name=escape(inst.get('test_instance_name', '?')),
                    id=escape(inst.get('test_instance_id', '')),
                )
            )
        for vol in result_data.get('test_volumes', []):
            rows.append(
                '<tr>'
                '<td><span class="fa fa-hdd-o"></span>&nbsp; Volume</td>'
                '<td>{name}</td>'
                '<td><code>{id}</code></td>'
                '</tr>'.format(
                    name=escape(vol.get('test_volume_name', '?')),
                    id=escape(vol.get('cinder_volume_id', '')),
                )
            )
        net = result_data.get('auto_network', {})
        if net:
            rows.append(
                '<tr>'
                '<td><span class="fa fa-sitemap"></span>&nbsp; Network</td>'
                '<td>{name}</td>'
                '<td><code>{id}</code></td>'
                '</tr>'.format(
                    name=escape(net.get('name', '?')),
                    id=escape(net.get('id', '')),
                )
            )
        if not rows:
            return ''
        return (
            '<table class="table table-condensed table-striped" '
            'style="margin-bottom:10px;">'
            '<thead><tr>'
            '<th style="width:100px;">Type</th>'
            '<th>Name</th>'
            '<th>ID</th>'
            '</tr></thead>'
            '<tbody>{rows}</tbody>'
            '</table>'
        ).format(rows=''.join(rows))

    class Meta:
        name = _("Confirm Test Cleanup")
        slug = "test_cleanup_info"


class TestCleanupInfo(workflows.Step):
    action_class = TestCleanupInfoAction
    contributes = ('pg_id', 'confirm', 'test_resources',)


class TestCleanupWorkflow(workflows.Workflow):
    slug = "test_cleanup"
    name = _("Cleanup Test Failover")
    finalize_button_name = _("Delete Test Resources")
    success_message = _("Test cleanup initiated.")
    failure_message = _("Unable to cleanup test resources.")
    success_url = INDEX_URL
    default_steps = (TestCleanupInfo,)

    def handle(self, request, context):
        try:
            pg_id = context.get('pg_id')
            operation = protectormgr.cleanup_test_failover(request, pg_id)
            op_id = operation.get('id') if operation else None
            if op_id:
                request.session['dr_pending_operation'] = {
                    'operation_id': op_id, 'type': 'test_cleanup', 'pg_id': pg_id,
                }
            return True
        except Exception as ex:
            LOG.exception("Test cleanup failed: %s", ex)
            exceptions.handle(request, str(ex))
            return False



# ===== Reconcile ==========================================================

class ReconcileConfirmAction(workflows.Action):
    pg_id = forms.CharField(widget=forms.HiddenInput(), required=False)

    def __init__(self, request, context, *args, **kwargs):
        super().__init__(request, context, *args, **kwargs)
        pg_id = context.get('pg_id')
        if pg_id:
            self.fields['pg_id'].initial = pg_id

    class Meta:
        name = _("Reconcile Protection Group")
        slug = "reconcile_confirm"
        help_text = _(
            "Reconcile inspects storage, VMs, and operation history and "
            "repairs a protection group left inconsistent by an interrupted "
            "failover or failback -- fixing its status and owner, relinking "
            "VMs, and restarting stopped instances on the site where storage "
            "is writable. It is safe to run on a healthy group (it reports no "
            "changes) and works when the primary site is unreachable. The "
            "result is recorded in the group's operation history."
        )


class ReconcileConfirm(workflows.Step):
    action_class = ReconcileConfirmAction
    contributes = ('pg_id',)


class ReconcileWorkflow(workflows.Workflow):
    slug = "reconcile"
    name = _("Reconcile Protection Group")
    finalize_button_name = _("Reconcile")
    success_message = _("Reconcile completed.")
    failure_message = _("Unable to reconcile the protection group.")
    success_url = INDEX_URL
    default_steps = (ReconcileConfirm,)

    def handle(self, request, context):
        try:
            pg_id = context.get('pg_id')
            result = protectormgr.reconcile(request, pg_id) or {}
            changes = result.get('changes') or []
            warnings = result.get('warnings') or []
            if changes:
                messages.info(
                    request,
                    _("Reconcile made %(n)d change(s); see the group's "
                      "operation history for details.") % {'n': len(changes)},
                )
            if warnings:
                messages.warning(request, " ".join(str(w) for w in warnings))
            return True
        except Exception as ex:
            LOG.exception("Reconcile failed: %s", ex)
            exceptions.handle(request, str(ex))
            return False
