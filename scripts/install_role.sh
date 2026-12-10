#!/bin/bash
#
# Copy the tsro Ansible role into an existing kolla-ansible installation's
# own roles directory, so tsro_site.yml's "roles: [tsro]" resolves it --
# same mechanism the sibling TrilioVault product uses for the same reason
# (ansible-galaxy roles_path lookup order checks the playbook's own
# roles/ directory and the Ansible config's roles_path before anything
# else, and kolla-ansible's installed share/kolla-ansible/ansible/roles/
# is what every other kolla-ansible role actually resolves through).
#
# Run this again after any change to ansible/roles/tsro/ in this repo, and
# any time kolla-ansible itself is upgraded/reinstalled (which replaces
# its whole roles/ directory, tsro included).
#
# Usage:
#   bash install_role.sh [kolla-ansible-share-dir]
#
# With no argument, auto-detects the common install locations in order:
#   $VIRTUAL_ENV/share/kolla-ansible          (an active venv)
#   /opt/kolla-venv/share/kolla-ansible       (kolla-ansible's own convention)
#   /opt/kolla/share/kolla-ansible            (seen on Lab Manager-built clouds)
#   /usr/local/share/kolla-ansible            (system-wide pip install)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROLE_SRC="${SCRIPT_DIR}/../ansible/roles/tsro"

RED='\033[0;31m'; GREEN='\033[0;32m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; }

TARGET="${1:-}"

if [ -z "${TARGET}" ]; then
    for candidate in \
        "${VIRTUAL_ENV:-}/share/kolla-ansible" \
        "/opt/kolla-venv/share/kolla-ansible" \
        "/opt/kolla/share/kolla-ansible" \
        "/usr/local/share/kolla-ansible"
    do
        if [ -n "${candidate}" ] && [ -d "${candidate}/ansible/roles" ]; then
            TARGET="${candidate}"
            info "Auto-detected kolla-ansible install: ${TARGET}"
            break
        fi
    done
fi

if [ -z "${TARGET}" ] || [ ! -d "${TARGET}/ansible/roles" ]; then
    error "Could not find a kolla-ansible installation."
    error "Pass its share directory explicitly, e.g.:"
    error "  bash install_role.sh /opt/kolla/share/kolla-ansible"
    exit 1
fi

DEST="${TARGET}/ansible/roles/tsro"
info "Installing tsro role: ${ROLE_SRC} -> ${DEST}"
rm -rf "${DEST}"
cp -R "${ROLE_SRC}" "${DEST}"
info "Done. Also make sure tsro_inventory.txt's groups are in your"
info "kolla-ansible inventory, then run (as this repo's scripts/tsro-ansible,"
info "or by hand):"
info "  ansible-playbook -i <inventory> $(cd "${SCRIPT_DIR}/.." && pwd)/ansible/tsro_site.yml -e kolla_action=deploy"
