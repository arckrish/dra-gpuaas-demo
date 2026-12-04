#!/usr/bin/env bash
# GPUaaS demo platform installer — OpenShift 4.22 + OpenShift AI 3.5 + DRA.
#
#   ./platform/install.sh all          # everything, in order
#   ./platform/install.sh <phase>...   # operators | gpu | dra | kueue | tenants | rhoai | verify
#
# Profile: PROFILE=<name> selects app/config/profiles/<name> (default: reference).
# Idempotent: every phase can be re-run. Requires: oc (logged in as cluster-admin), jq.
# Channel overrides (used only for NEW subscriptions; existing ones are reused as-is):
#   GPU_CHANNEL (default v26.7), KUEUE_CHANNEL (stable-v1.5), RHOAI_CHANNEL (stable-3.5),
#   JOBSET_CHANNEL, CERT_MANAGER_CHANNEL, NFD_CHANNEL (unset = package default channel).
#
# New cluster prerequisites (not done by this script): OCP 4.22 cluster-admin access,
# GPU worker nodes (e.g. a g6e.* MachineSet on AWS), and access to the redhat-operators
# and certified-operators catalogs (mirror them first if disconnected).
set -euo pipefail
cd "$(dirname "$0")"

PROFILE="${PROFILE:-reference}"
GEN="generated/$PROFILE"
[[ -d "$GEN" ]] || { echo "unknown PROFILE=$PROFILE (see app/config/profiles/)"; exit 1; }
echo "GPUaaS demo platform — catalog profile: $PROFILE"

GPU_CHANNEL="${GPU_CHANNEL:-v26.7}"
KUEUE_CHANNEL="${KUEUE_CHANNEL:-stable-v1.5}"
RHOAI_CHANNEL="${RHOAI_CHANNEL:-stable-3.5}"
TIMEOUT="${TIMEOUT:-900}"

c_blue=$'\e[34m'; c_green=$'\e[32m'; c_yellow=$'\e[33m'; c_red=$'\e[31m'; c_off=$'\e[0m'
step() { echo "${c_blue}==>${c_off} $*"; }
ok()   { echo "${c_green}✓${c_off} $*"; }
warn() { echo "${c_yellow}!${c_off} $*"; }
die()  { echo "${c_red}✗ $*${c_off}" >&2; exit 1; }

need() { command -v "$1" >/dev/null || die "$1 is required"; }
need oc; need jq
oc whoami >/dev/null 2>&1 || die "not logged in — run 'oc login' first"

wait_for() { # wait_for "<description>" <command...>
  local desc="$1"; shift; local t=0
  echo "  … waiting for: $desc"
  until "$@" >/dev/null 2>&1; do
    (( t += 10 )); (( t > TIMEOUT )) && die "timed out after ${TIMEOUT}s waiting for: $desc"
    (( t % 60 == 0 )) && echo "  … still waiting (${t}s): $desc"
    sleep 10
  done
  ok "$desc"
}

wait_csv() { # wait_csv <ns> <package>  — fails fast if OLM marks the CSV Failed
  local ns="$1" pkg="$2" t=0 phase reason
  echo "  … waiting for operator $pkg in $ns"
  while :; do
    read -r phase reason < <(oc get csv -n "$ns" -o json | jq -r --arg p "$pkg" \
      '[.items[] | select(.metadata.name|startswith($p+".")) | select(.status.reason != "Copied")][0]
       | "\(.status.phase // "None") \(.status.reason // "-")"')
    case "$phase" in
      Succeeded) ok "$pkg ready"; return 0 ;;
      Failed) die "$pkg CSV Failed ($reason). Inspect: oc get csv -n $ns; oc get operatorgroup -n $ns" ;;
    esac
    (( t += 10 )); (( t > TIMEOUT )) && die "timed out waiting for $pkg (phase: $phase, reason: $reason)"
    (( t % 60 == 0 )) && echo "  … still waiting (${t}s): $pkg phase=$phase reason=$reason"
    sleep 10
  done
}

ensure_operatorgroup() { # ensure_operatorgroup <ns> <name> <own|all>
  local ns="$1" name="$2" mode="$3" existing spec='{}'
  existing=$(oc get operatorgroup -n "$ns" -o jsonpath='{.items[*].metadata.name}' 2>/dev/null || true)
  if [[ -n "$existing" ]]; then ok "OperatorGroup in $ns already present ($existing) — reusing"; return; fi
  [[ "$mode" == own ]] && spec="{\"targetNamespaces\":[\"$ns\"]}"
  echo "{\"apiVersion\":\"operators.coreos.com/v1\",\"kind\":\"OperatorGroup\",\"metadata\":{\"name\":\"$name\",\"namespace\":\"$ns\"},\"spec\":$spec}" | oc apply -f -
}

subscribe() { # subscribe <package> <namespace> <catalog-source> [channel]
  local pkg="$1" ns="$2" src="$3" ch="${4:-}" existing
  existing=$(oc get subscription -n "$ns" -o json 2>/dev/null | jq -r --arg p "$pkg" \
    '.items[] | select(.spec.name==$p) | "\(.metadata.name) (channel \(.spec.channel), \(.status.installedCSV // "installing"))"' | head -1)
  if [[ -n "$existing" ]]; then
    ok "Subscription for $pkg already present: $existing — reusing"
    if [[ -n "$ch" && "$existing" != *"channel $ch,"* ]]; then warn "$pkg is on a different channel than the demo expects ($ch); not changing it"; fi
    return 0
  fi
  if [[ -z "$ch" ]]; then
    ch=$(oc get packagemanifest "$pkg" -n openshift-marketplace -o jsonpath='{.status.defaultChannel}' 2>/dev/null || true)
    [[ -n "$ch" ]] || die "package $pkg not found in catalog (disconnected? mirror it first)"
  fi
  step "Subscribing $pkg (channel $ch) in $ns"
  oc apply -f - <<EOF
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata:
  name: $pkg
  namespace: $ns
spec:
  channel: "$ch"
  name: $pkg
  source: $src
  sourceNamespace: openshift-marketplace
  installPlanApproval: Automatic
EOF
}

alm_example() { # alm_example <ns> <csv-prefix> <kind>  -> JSON on stdout (empty if none)
  local csv
  csv=$(oc get csv -n "$1" -o json | jq -r --arg p "$2" '.items[] | select(.metadata.name|startswith($p)) | .metadata.name' | head -1)
  [[ -n "$csv" ]] || return 0
  oc get csv -n "$1" "$csv" -o jsonpath='{.metadata.annotations.alm-examples}' |
    jq -c --arg k "$3" 'map(select(.kind == $k)) | .[0] // empty'
}

# ------------------------------------------------------------------ phases
phase_operators() {
  step "Operator namespaces and OperatorGroups (existing ones are reused)"
  oc apply -f 00-operators/namespaces.yaml
  ensure_operatorgroup cert-manager-operator cert-manager-operator own
  ensure_operatorgroup openshift-nfd openshift-nfd own
  ensure_operatorgroup nvidia-gpu-operator nvidia-gpu-operator-group own
  ensure_operatorgroup openshift-kueue-operator openshift-kueue-operator all
  ensure_operatorgroup openshift-jobset-operator openshift-jobset-operator own
  subscribe openshift-cert-manager-operator cert-manager-operator redhat-operators "${CERT_MANAGER_CHANNEL:-}"
  subscribe nfd openshift-nfd redhat-operators "${NFD_CHANNEL:-}"
  subscribe gpu-operator-certified nvidia-gpu-operator certified-operators "$GPU_CHANNEL"
  subscribe kueue-operator openshift-kueue-operator redhat-operators "$KUEUE_CHANNEL"
  subscribe job-set openshift-jobset-operator redhat-operators "${JOBSET_CHANNEL:-}"
  if oc get csv -n redhat-ods-operator 2>/dev/null | grep -q '^rhods-operator'; then
    ok "OpenShift AI operator already installed"
  else
    ensure_operatorgroup redhat-ods-operator rhods-operator all
    subscribe rhods-operator redhat-ods-operator redhat-operators "$RHOAI_CHANNEL"
  fi
  wait_csv cert-manager-operator cert-manager-operator
  wait_csv openshift-nfd nfd
  wait_csv nvidia-gpu-operator gpu-operator-certified
  wait_csv openshift-kueue-operator kueue-operator
  wait_csv openshift-jobset-operator jobset-operator
  wait_csv redhat-ods-operator rhods-operator
  step "JobSet operand (required by Kueue's TrainJob integration)"
  wait_for "JobSetOperator CRD" oc get crd jobsetoperators.operator.openshift.io
  oc get jobsetoperator cluster >/dev/null 2>&1 || oc apply -f 00-operators/jobset-operator.yaml
  wait_for "JobSet CRD" oc get crd jobsets.jobset.x-k8s.io
}

phase_gpu() {
  step "Node Feature Discovery instance"
  if ! oc get nodefeaturediscovery -n openshift-nfd -o name | grep -q .; then
    local nfd; nfd=$(alm_example openshift-nfd nfd NodeFeatureDiscovery)
    if [[ -n "$nfd" ]]; then echo "$nfd" | oc apply -n openshift-nfd -f -; else oc apply -f 01-gpu-operator-dra/nfd-instance.yaml; fi
  fi
  wait_for "GPU nodes labelled by NFD (pci-10de.present)" \
    bash -c "oc get nodes -l feature.node.kubernetes.io/pci-10de.present=true -o name | grep -q ."

  step "NVIDIA GPU Operator in DRA mode (GPUCluster + NVIDIADriver)"
  if oc get clusterpolicy -o name 2>/dev/null | grep -q .; then
    die "a ClusterPolicy exists — the GPU Operator DRA mode (GPUCluster) requires that none exists"
  fi
  local gc nd
  gc=$(alm_example nvidia-gpu-operator gpu-operator-certified GPUCluster)
  nd=$(alm_example nvidia-gpu-operator gpu-operator-certified NVIDIADriver)
  if [[ -n "$gc" ]]; then echo "$gc" | oc apply -f -; else warn "no GPUCluster alm-example; using fallback"; oc apply -f 01-gpu-operator-dra/gpucluster.yaml; fi
  if ! oc get nvidiadriver -A -o name 2>/dev/null | grep -q .; then
    if [[ -n "$nd" ]]; then echo "$nd" | oc apply -n nvidia-gpu-operator -f -; else warn "no NVIDIADriver alm-example; using fallback"; oc apply -n nvidia-gpu-operator -f 01-gpu-operator-dra/nvidiadriver.yaml; fi
  fi
  wait_for "NVIDIA DRA DeviceClass gpu.nvidia.com" oc get deviceclass gpu.nvidia.com
  wait_for "ResourceSlices published by gpu.nvidia.com" \
    bash -c "oc get resourceslices -o json | jq -e '[.items[] | select(.spec.driver==\"gpu.nvidia.com\")] | length > 0'"
}

phase_dra() {
  step "GPUaaS DeviceClasses"
  oc apply -f $GEN/02-dra/deviceclasses.yaml
}

phase_kueue() {
  step "Kueue: DRA deviceClassMappings, flavor, priorities, ClusterQueues"
  wait_for "Kueue CRD" oc get crd kueues.kueue.openshift.io
  local ver; ver=$(oc get csv -n openshift-kueue-operator -o json | jq -r \
    '[.items[] | select(.metadata.name|startswith("kueue-operator.")) | select(.status.reason!="Copied") | .spec.version][0] // ""')
  if [[ -n "$ver" && "$(printf '%s\n1.4.0\n' "$ver" | sort -V | head -1)" != "1.4.0" ]]; then
    die "Red Hat build of Kueue $ver is installed; DRA deviceClassMappings needs 1.4+ (docs: 1.5.x).
      Run ./platform/upgrade-kueue.sh, then re-run this phase."
  fi
  if oc get kueues.kueue.openshift.io cluster >/dev/null 2>&1; then
    ok "Kueue CR 'cluster' present — keeping its framework list"
  else
    oc get crd jobsets.jobset.x-k8s.io >/dev/null 2>&1 || \
      die "JobSet CRD missing — run the 'operators' phase first (Kueue's TrainJob integration needs it)"
    step "Creating Kueue CR 'cluster' (fresh cluster)"
    oc apply -f 03-kueue/kueue-cluster.yaml
  fi
  # Merge-patch ONLY spec.config.resources so RHOAI's framework list (RayJob, PyTorchJob, TrainJob, ...) is kept.
  oc patch kueues.kueue.openshift.io cluster --type merge --patch-file $GEN/03-kueue/kueue-dra-patch.yaml
  wait_for "Kueue controller available (oc logs -n openshift-kueue-operator deploy/kueue-controller-manager if stuck)" \
    bash -c "oc get deploy kueue-controller-manager -n openshift-kueue-operator -o jsonpath='{.status.availableReplicas}' | grep -q '[1-9]'"
  local i; for i in 1 2 3 4 5 6; do
    oc apply -f $GEN/03-kueue/flavor.yaml -f $GEN/03-kueue/clusterqueues.yaml && break
    warn "Kueue webhook not ready yet, retrying ($i)"; sleep 10
  done
}

phase_tenants() {
  step "Tenant projects, LocalQueues and ResourceClaimTemplates"
  oc apply -f $GEN/04-tenants/namespaces.yaml -f $GEN/04-tenants/priorityclasses.yaml
  oc apply -f $GEN/04-tenants/localqueues.yaml -f $GEN/04-tenants/claimtemplates.yaml
}

phase_rhoai() {
  step "OpenShift AI: Kueue integration (Unmanaged), GPUaaS dashboard, hardware profiles"
  wait_for "DataScienceCluster CRD" oc get crd datascienceclusters.datasciencecluster.opendatahub.io
  local dsc; dsc=$(oc get datasciencecluster -o name 2>/dev/null | head -1)
  if [[ -n "$dsc" ]]; then
    oc patch "$dsc" --type merge -p '{"spec":{"components":{"kueue":{"managementState":"Unmanaged"}}}}'
  else
    oc apply -f 05-rhoai/datasciencecluster.yaml
  fi
  wait_for "OdhDashboardConfig" oc get odhdashboardconfig odh-dashboard-config -n redhat-ods-applications
  oc patch odhdashboardconfig odh-dashboard-config -n redhat-ods-applications --type merge \
    --patch-file 05-rhoai/dashboard-config-patch.yaml
  wait_for "HardwareProfile CRD" oc get crd hardwareprofiles.infrastructure.opendatahub.io
  oc apply -f 05-rhoai/hardwareprofiles.yaml || warn "hardware profiles rejected — check 'oc explain hardwareprofile.spec' and adjust 05-rhoai/hardwareprofiles.yaml"
}

phase_verify() {
  step "Verification"
  echo "--- DeviceClasses";   oc get deviceclass
  echo "--- ResourceSlices";  oc get resourceslices
  echo "--- GPU devices published";
  oc get resourceslices -o json | jq -r '.items[] | select(.spec.driver=="gpu.nvidia.com") | .spec.nodeName as $n |
    .spec.devices[] | [$n, .name, (.attributes.productName.string // "-"), (.attributes.type.string // "-"),
    (.attributes.profile.string // "-"), (.capacity.memory.value // "-")] | @tsv' | column -t
  echo "--- Does every GPUaaS DeviceClass match at least one device? (CEL attribute check)"
  oc get resourceslices -o json | jq -r '[.items[] | select(.spec.driver=="gpu.nvidia.com") | .spec.devices[] |
    .attributes | keys[]] | unique | "attributes seen: " + join(", ")'
  echo "--- ClusterQueues";   oc get clusterqueue -o wide
  echo "--- LocalQueues";     oc get localqueue -A
  echo "--- Kueue DRA mappings"; oc get kueues.kueue.openshift.io cluster -o jsonpath='{.spec.config.resources}{"\n"}'
  echo "--- RHOAI dashboard flags"
  oc get odhdashboardconfig odh-dashboard-config -n redhat-ods-applications \
    -o jsonpath='{"gpuaas="}{.spec.dashboardConfig.gpuaas}{"  disableKueue="}{.spec.dashboardConfig.disableKueue}{"\n"}' 2>/dev/null || true
}

phases=("$@"); [[ ${#phases[@]} -gt 0 ]] || phases=(all)
for p in "${phases[@]}"; do
  case "$p" in
    all) phase_operators; phase_gpu; phase_dra; phase_kueue; phase_tenants; phase_rhoai; phase_verify ;;
    operators|gpu|dra|kueue|tenants|rhoai|verify) "phase_$p" ;;
    *) die "unknown phase '$p' (operators|gpu|dra|kueue|tenants|rhoai|verify|all)" ;;
  esac
done
ok "done"
