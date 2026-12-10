# tsr-openstack

Kolla-ansible deployment glue for Trilio Site Recovery for OpenStack
(TSRO) -- the TSRO equivalent of `trilio-cfg-scripts`, which plays the
same role for the sibling backup product (TrilioVault/T4O).

This repo adds TSRO to an **existing** kolla-ansible installation as a
proper kolla-ansible add-on: an Ansible role following kolla-ansible's
own `<project>_services` convention, driven by `globals.yml` like every
built-in service, with its own site playbook run the same way
kolla-ansible's own `kolla-ansible deploy` is run.

It holds **no product source and builds no images itself at deploy
time** -- it only consumes an already-published `trilio/protector` image
from a registry. Building and pushing that image (`scripts/build_and_push_images.sh`)
needs a separate checkout of the product repo, `openstack-site-recovery`
(see that script's `--source-repo` option); every other script and
playbook here only ever talks to a registry and a kolla-ansible
installation, never to that other repo.

Two deliberate differences from T4O's own `trilio-cfg-scripts` pattern,
both explained inline where they matter:

1. **One set of role/playbook files, not one per OpenStack release.**
   T4O's per-release split (`triliovault_site_2023.1.yml`,
   `triliovault_site_2024.1.yml`, ...) exists to support both the old
   `kolla_docker` Ansible module (Zed/Antelope) and its replacement
   `kolla_container` (Bobcat onward) side by side. TSRO is a new product
   with no Zed/Antelope installs to support, so this role targets
   `kolla_container` only -- see `ansible/roles/tsro/defaults/main.yml`'s
   opening comment. Any genuine release difference is a plain Jinja
   `when`/`if` inline in the shared files, never a second copy of one.
2. **Config is mounted straight into `/etc/protector/`, not through
   kolla's `config_files`/`config.json` staging convention.** Protector's
   image has its own simple entrypoint that reads
   `/etc/protector/protector.conf` directly -- it doesn't implement
   `kolla_set_configs`. Mounting straight there uses the already-proven
   image unchanged; see `defaults/main.yml`'s volumes comment.

## Directory structure

```
tsr-openstack/
├── README.md                    (this file)
├── tsro_globals.yml              Reference globals.yml block (see below)
├── ansible/
│   ├── roles/tsro/                Main Ansible role
│   │   ├── defaults/main.yml       All role variables and their defaults
│   │   ├── handlers/main.yml       Container restart handlers
│   │   ├── tasks/
│   │   │   ├── main.yml            Entry point -- dispatches on kolla_action
│   │   │   ├── check.yml           Pre-flight checks (read-only)
│   │   │   ├── register.yml        Keystone service/endpoint/user/DR roles
│   │   │   ├── volume_type.yml     Optional: Cinder volume type (opt-in)
│   │   │   ├── config.yml          Render + push protector.conf etc.
│   │   │   ├── horizon.yml         Re-apply the Horizon dashboard panels (every run)
│   │   │   ├── bootstrap.yml        Database + user + ProxySQL registration
│   │   │   ├── bootstrap_service.yml  create-tables / db-sync / schema check
│   │   │   ├── pull.yml             Pull images
│   │   │   ├── deploy-containers.yml  Unconditional container (re)create
│   │   │   ├── deploy.yml           Orchestrates the above, first install
│   │   │   ├── reconfigure.yml      Config.yml + restart-if-changed
│   │   │   ├── upgrade.yml          New image + schema + unconditional recreate
│   │   │   └── stop.yml             Stop both containers
│   │   ├── templates/protector.conf.j2
│   │   └── files/
│   │       ├── {policy.yaml,api-paste.ini}   Protector's config defaults
│   │       └── horizon/{protector_dashboards,triliositerecovery,enabled/}
│   │           The Horizon DR dashboard plugin + OSC CLI plugin
│   ├── tsro_site.yml                Site playbook (run directly, see below)
│   └── tsro_inventory.txt           Inventory groups to merge in
└── scripts/
    ├── build_and_push_images.sh      Build the image (from a sibling product
    │                                  repo checkout), push to a registry
    ├── install_role.sh               Copy the role into a kolla-ansible install
    ├── tsro-ansible                  Thin CLI wrapper (deploy/reconfigure/...)
    └── merge_globals.py              Idempotent globals.yml merge
```

## Prerequisites this role does NOT configure

Two things need to exist first, neither of them TSRO-specific enough for
this role to own:

- **Cinder's TSR policy override** (`volume_extension:volume_manage` etc.
  → `admin_or_owner`) -- a `node_custom_config/cinder/policy.yaml`
  override, applied the same way any Cinder customization is, before
  `kolla-ansible deploy -t cinder` (or a full deploy).
- **For Pure Storage: `replication_device` in `cinder-volume.conf`, and
  the async-replicated volume type's extra-specs with the exact syntax
  Cinder and the Pure driver parse literally** --
  `replication_enabled='<is> True'`, `replication_type='<in> async'`
  (plain `'True'`/`'async'` without the operator prefix fails scheduling
  silently). `tsro_manage_volume_type: true` (see `tsro_globals.yml`) has
  this role create the volume type for you, once the Cinder-side
  `replication_device` prerequisite is already in place.

`tasks/check.yml` (`tsro-ansible check`) warns, read-only, if Cinder's
policy override does not look applied -- it doesn't catch the Pure
Storage prerequisites, which it has no safe way to probe without storage
credentials.

## End-to-end: add TSRO to an existing kolla-ansible tree

```bash
# 1. Build the image and push it to your registry (needs a checkout of
#    the openstack-site-recovery product repo to build from; defaults to
#    a sibling ../openstack-site-recovery directory, or pass --source-repo).
bash scripts/build_and_push_images.sh --registry 192.168.2.180:5000 --insecure

# 2. Copy the role into your kolla-ansible installation.
bash scripts/install_role.sh                    # auto-detects, or pass the path

# 3. Add TSRO's inventory groups to your kolla-ansible inventory.
cat ansible/tsro_inventory.txt >> /etc/kolla/multinode

# 4. Merge TSRO's variables into your real globals.yml (idempotent --
#    re-run any time the registry/namespace/tag changes).
python3 scripts/merge_globals.py /etc/kolla/globals.yml \
    --registry 192.168.2.180:5000 --namespace trilio --tag 1.0.25 \
    --registry-insecure
# Then fill in the per-cloud values tsro_globals.yml documents (passwords,
# tsro_local_site, and the Pure Storage section if applicable) -- these
# are secrets and per-site facts no script can discover on its own.

# 5. Deploy, exactly like kolla-ansible's own CLI.
TSRO_INVENTORY=/etc/kolla/multinode scripts/tsro-ansible check     # optional, read-only
TSRO_INVENTORY=/etc/kolla/multinode scripts/tsro-ansible deploy
```

## Day two

```bash
# Config-only change (e.g. a new tsro_local_site, a Pure array IP change):
scripts/tsro-ansible reconfigure -i /etc/kolla/multinode

# New TSRO release: push the new image (step 1 above with --tag), then:
scripts/tsro-ansible upgrade -i /etc/kolla/multinode -e tsro_tag=1.0.26

# Stop both containers (does not remove Keystone registration or the DB):
scripts/tsro-ansible stop -i /etc/kolla/multinode
```

Re-run `scripts/install_role.sh` after editing anything under
`ansible/roles/tsro/`, and any time kolla-ansible itself is
upgraded/reinstalled (which replaces its whole `roles/` directory, this
one included) -- it is a plain file copy, nothing kolla-ansible's own
installer knows to preserve.

## Why the Horizon dashboard is reapplied on every run

TSRO's dashboard panels are `docker cp`'d into the running `horizon`
container (`tasks/horizon.yml`) -- there is no Kolla-native way to add
panels to another service's image. A `horizon` container is recreated
wholesale by *any* kolla-ansible deploy/reconfigure that touches it for
any reason, including ones with nothing to do with TSRO (a different
product's own Horizon plugin, a Kolla upgrade, an unrelated `globals.yml`
change) -- which wipes everything `docker cp`'d onto it, since those files
only ever lived in that container's writable layer.

This happened for real: on a live two-site deployment, fixing an
unrelated product's Horizon integration (`kolla-ansible deploy -t
horizon`) silently took TSRO's dashboard down with it. The fix at the
time was a manual re-`docker cp` on each site. `tasks/horizon.yml` is that
same fix, now built into `config.yml` so it reapplies automatically on
every `tsro-ansible deploy` or `reconfigure` -- the mitigation is "remember
to reconfigure TSRO after any Horizon change on this cloud," not "nothing
can be done." Set `tsro_manage_horizon_plugin: false` to disable it.

## Known gaps (tracked, not blocking)

- **No HAProxy/VIP support yet.** Today's actual TSRO deployments are
  single-controller and address the API by that controller's own IP, not
  a VIP -- this role is parity with that, not a regression.
  `defaults/main.yml` already declares the `haproxy` stanza for `tsro-api`
  so a `tasks/loadbalancer.yml` slots in the same way the sibling T4O
  product's does, whenever a multi-controller cloud needs it.
- **No per-release file split**, by design -- see the top of this file.
  If TSRO ever needs to run on a pre-kolla_container release, that is the
  point to revisit this, not before.
