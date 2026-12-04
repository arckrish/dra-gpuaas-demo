#!/usr/bin/env bash
# Build and deploy the GPUaaS Control Center on OpenShift (in-cluster binary build,
# no external registry needed).
#
#   ./deploy/deploy.sh            # build + deploy (LIVE mode against this cluster)
#   SIM=1 ./deploy/deploy.sh      # deploy in SIMULATION mode (no GPUs needed)
#   PROFILE=l40s-4x ./deploy/deploy.sh   # catalog profile (app/config/profiles/<name>)
#
# Env: OAUTH_PROXY_IMAGE (default: the cluster's openshift/oauth-proxy imagestream)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NS=gpuaas-control-center
PROFILE="${PROFILE:-reference}"
PDIR="$ROOT/app/config/profiles/$PROFILE"
[[ -d "$PDIR" ]] || { echo "unknown PROFILE=$PROFILE"; exit 1; }
echo "Deploying GPUaaS Control Center with profile: $PROFILE"

oc whoami >/dev/null || { echo "oc login first"; exit 1; }

if [[ -z "${OAUTH_PROXY_IMAGE:-}" ]]; then
  OAUTH_PROXY_IMAGE=$(oc get istag -n openshift oauth-proxy:v4.4 -o jsonpath='{.image.dockerImageReference}' 2>/dev/null || true)
  OAUTH_PROXY_IMAGE="${OAUTH_PROXY_IMAGE:-registry.redhat.io/openshift4/ose-oauth-proxy-rhel9:latest}"
fi

oc apply -f <(sed -n '1,/^---$/p' "$ROOT/deploy/app.yaml" | sed '$d')   # namespace first
oc apply -f "$ROOT/platform/generated/$PROFILE/rbac-tenants.yaml" || echo "tenant namespaces missing? run platform/install.sh tenants (or SIM=1)"

oc -n "$NS" create configmap gpuaas-catalog \
  --from-file=catalog.yaml="$PDIR/catalog.yaml" \
  --from-file=scenarios.yaml="$PDIR/scenarios.yaml" \
  --dry-run=client -o yaml | oc apply -f -

oc -n "$NS" get secret gpuaas-control-center-cookie >/dev/null 2>&1 || \
  oc -n "$NS" create secret generic gpuaas-control-center-cookie \
    --from-literal=session_secret="$(head -c 32 /dev/urandom | base64 | tr -d '\n=+/' | cut -c1-32)"

oc -n "$NS" get bc gpuaas-control-center >/dev/null 2>&1 || \
  oc -n "$NS" new-build --name gpuaas-control-center --binary --strategy docker --to gpuaas-control-center:latest
oc -n "$NS" patch bc gpuaas-control-center --type merge -p '{"spec":{"strategy":{"dockerStrategy":{"dockerfilePath":"Containerfile"}}}}'
oc -n "$NS" start-build gpuaas-control-center --from-dir "$ROOT/app" --follow --wait

IMAGE="image-registry.openshift-image-registry.svc:5000/$NS/gpuaas-control-center:latest"
sed -e "s#IMAGE_PLACEHOLDER#$IMAGE#" -e "s#OAUTH_PROXY_PLACEHOLDER#$OAUTH_PROXY_IMAGE#" "$ROOT/deploy/app.yaml" | oc apply -f -
if [[ "${SIM:-0}" == "1" ]]; then
  oc -n "$NS" set env deploy/gpuaas-control-center MODE=simulation
fi
oc -n "$NS" rollout restart deploy/gpuaas-control-center
oc -n "$NS" rollout status deploy/gpuaas-control-center --timeout=300s
echo
echo "GPUaaS Control Center: https://$(oc -n "$NS" get route gpuaas-control-center -o jsonpath='{.spec.host}')"
