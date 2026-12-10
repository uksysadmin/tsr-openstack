#!/bin/bash
#
# Build the TSRO (Protector) container image and push it to a Docker
# registry, ready for a kolla-ansible deployment to pull.
#
# Usage:
#   bash build_and_push_images.sh [options]
#
# Options:
#   --source-repo <path>      Path to a checkout of the openstack-site-recovery
#                             product repo (default: $TSRO_SOURCE_REPO, or a
#                             sibling ../openstack-site-recovery directory).
#                             This repo only holds kolla-ansible deployment
#                             glue -- the Dockerfile and product source it
#                             builds from live in that other repo.
#   --registry <host:port>   Registry to push to (default: $TSRO_REGISTRY or
#                             the Lab Manager internal registry, 192.168.2.180:5000)
#   --namespace <ns>          Image namespace (default: trilio)
#   --tag <tag>               Image tag (default: the version baked into the
#                             Dockerfile's PROTECTOR_VERSION build arg)
#   --insecure                Registry has no valid TLS (self-signed/plain
#                             HTTP) -- adds it to the local Docker daemon's
#                             insecure-registries list if not already there
#                             (macOS/Docker Desktop and Linux both handled;
#                             asks for confirmation before touching daemon.json)
#   --no-push                 Build and tag only, skip the push
#
# The resulting image is: <registry>/<namespace>/protector:<tag>
# That full reference is exactly what globals.yml's tsro_tag/tsro_docker_registry/
# tsro_docker_namespace variables must agree with -- see ../tsro_globals.yml.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_REPO="${TSRO_SOURCE_REPO:-}"

REGISTRY="${TSRO_REGISTRY:-192.168.2.180:5000}"
NAMESPACE="trilio"
TAG=""
INSECURE=false
DO_PUSH=true

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; }

while [ $# -gt 0 ]; do
    case "$1" in
        --source-repo) SOURCE_REPO="$2"; shift ;;
        --registry)  REGISTRY="$2"; shift ;;
        --namespace) NAMESPACE="$2"; shift ;;
        --tag)       TAG="$2"; shift ;;
        --insecure)  INSECURE=true ;;
        --no-push)   DO_PUSH=false ;;
        -h|--help)   sed -n '2,25p' "$0"; exit 0 ;;
        *) error "Unknown option: $1"; exit 1 ;;
    esac
    shift
done

if [ -z "${SOURCE_REPO}" ]; then
    DEFAULT_SOURCE_REPO="${SCRIPT_DIR}/../../openstack-site-recovery"
    if [ -f "${DEFAULT_SOURCE_REPO}/deploy/kolla/Dockerfile" ]; then
        SOURCE_REPO="$(cd "${DEFAULT_SOURCE_REPO}" && pwd)"
    else
        error "Can't find openstack-site-recovery's Dockerfile. This repo only"
        error "holds kolla-ansible deployment glue -- pass --source-repo <path>"
        error "pointing at a checkout of the product repo (or set \$TSRO_SOURCE_REPO)."
        exit 1
    fi
fi

if [ -z "${TAG}" ]; then
    # Portable: -P/\K are GNU-grep-only and silently fail on macOS's BSD
    # grep, which previously fell through to the "latest" fallback below --
    # and "latest" is not a valid PEP 440 version, so the Dockerfile's own
    # PBR_VERSION=${PROTECTOR_VERSION} build arg then broke pip's package
    # metadata step with "Invalid version: 'latest'". grep -E + sed is
    # POSIX extended regex, identical on BSD and GNU.
    TAG=$(grep -E '^ARG PROTECTOR_VERSION=' "${SOURCE_REPO}/deploy/kolla/Dockerfile" \
        | head -1 | sed -E 's/^ARG PROTECTOR_VERSION=//')
    if [ -z "${TAG}" ]; then
        warn "Could not read PROTECTOR_VERSION from the Dockerfile, using 'latest'"
        TAG="latest"
    else
        info "No --tag given, using the Dockerfile's PROTECTOR_VERSION: ${TAG}"
    fi
fi

IMAGE="${REGISTRY}/${NAMESPACE}/protector:${TAG}"

# ─── Insecure registry handling ─────────────────────────────────────────
# Only needed for a plain-HTTP or self-signed-TLS registry (a lab/dev
# registry, not a real CA-signed one). Scoped to this one host:port --
# never a blanket daemon setting that would also affect a real registry
# like quay.io that the rest of the cloud already pulls from.
if [ "${INSECURE}" = true ]; then
    DAEMON_JSON="/etc/docker/daemon.json"
    if [ "$(uname)" = "Darwin" ]; then
        info "macOS: add '${REGISTRY}' under Docker Desktop > Settings >"
        info "Docker Engine > insecure-registries, then Apply & Restart."
        info "(This script cannot edit Docker Desktop's daemon config for you.)"
    elif [ -w "$(dirname "${DAEMON_JSON}")" ] || sudo -n true 2>/dev/null; then
        if ! sudo grep -q "\"${REGISTRY}\"" "${DAEMON_JSON}" 2>/dev/null; then
            warn "Adding '${REGISTRY}' to ${DAEMON_JSON} insecure-registries"
            read -p "Proceed? [y/N] " -n 1 -r; echo
            if [[ $REPLY =~ ^[Yy]$ ]]; then
                CURRENT=$(sudo cat "${DAEMON_JSON}" 2>/dev/null || echo '{}')
                echo "${CURRENT}" | python3 -c "
import json, sys
d = json.load(sys.stdin) if sys.stdin.read().strip() else {}
" 2>/dev/null || true
                python3 - "${DAEMON_JSON}" "${REGISTRY}" <<'PY'
import json, sys
path, registry = sys.argv[1], sys.argv[2]
try:
    with open(path) as f:
        d = json.load(f)
except (FileNotFoundError, ValueError):
    d = {}
d.setdefault('insecure-registries', [])
if registry not in d['insecure-registries']:
    d['insecure-registries'].append(registry)
print(json.dumps(d, indent=2))
PY
                warn "Review the JSON above, then merge it into ${DAEMON_JSON}"
                warn "yourself and restart Docker -- this script does not write"
                warn "root-owned files automatically."
            fi
        fi
    fi
fi

# ─── Build ───────────────────────────────────────────────────────────────
info "Building ${IMAGE}"
docker build \
    --build-arg "PROTECTOR_VERSION=${TAG}" \
    -f "${SOURCE_REPO}/deploy/kolla/Dockerfile" \
    -t "${IMAGE}" \
    "${SOURCE_REPO}"

if [ "${DO_PUSH}" = false ]; then
    info "Built ${IMAGE} (--no-push given, not pushing)"
    exit 0
fi

# ─── Push ────────────────────────────────────────────────────────────────
info "Pushing ${IMAGE}"
if ! docker push "${IMAGE}" 2>&1 | tee /tmp/tsro-push.log; then
    if grep -qi "http: server gave HTTP response to HTTPS client\|x509\|certificate" /tmp/tsro-push.log; then
        error "Push failed on TLS/HTTP mismatch. Re-run with --insecure, or use"
        error "the registry's HTTPS port with a trusted certificate."
    fi
    exit 1
fi

info "Pushed: ${IMAGE}"
info "Set in globals.yml (or tsro_globals.yml before merging):"
info "  tsro_docker_registry: \"${REGISTRY}\""
info "  tsro_docker_namespace: \"${NAMESPACE}\""
info "  tsro_tag: \"${TAG}\""
