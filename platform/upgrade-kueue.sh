#!/usr/bin/env bash
# Upgrade an existing Red Hat build of Kueue (1.3/1.4) to 1.5, which the demo
# needs for DRA quota (deviceClassMappings). Shows what it will do and asks
# for confirmation.
#
#   ./platform/upgrade-kueue.sh
set -euo pipefail

confirm() { echo; read -r -p "Type 'yes' to continue: " a; [[ "$a" == yes ]] || { echo "aborted"; exit 1; }; }

kueue_upgrade() {
  local sub csv
  sub=$(oc get subscription -n openshift-kueue-operator -o json | jq -r '.items[] | select(.spec.name=="kueue-operator") | .metadata.name' | head -1)
  csv=$(oc get csv -n openshift-kueue-operator -o json | jq -r '.items[] | select(.metadata.name|startswith("kueue-operator.")) | select(.status.reason!="Copied") | .metadata.name' | head -1)
  echo "Installed: ${csv:-none} (subscription: ${sub:-none})"
  [[ "$csv" == kueue-operator.v1.5* ]] && { echo "Already on 1.5"; return; }
  cat <<MSG
Red Hat build of Kueue channels have no upgrade edges between minor versions, so the
documented upgrade (OCP 4.22 AI workloads §2.4.3) is: uninstall the operator WITHOUT
deleting operand instances, then install from the new channel. This will:
  1. delete Subscription/$sub and CSV/$csv in openshift-kueue-operator
     (the Kueue CR, ClusterQueues, LocalQueues and ResourceFlavors are KEPT)
  2. create Subscription/$sub on channel stable-v1.5
Kueue admission pauses for a few minutes while the new operator rolls out.
MSG
  confirm
  oc delete subscription "$sub" -n openshift-kueue-operator
  oc delete csv "$csv" -n openshift-kueue-operator
  oc apply -f - <<SUB
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata:
  name: $sub
  namespace: openshift-kueue-operator
spec:
  channel: stable-v1.5
  name: kueue-operator
  source: redhat-operators
  sourceNamespace: openshift-marketplace
  installPlanApproval: Automatic
SUB
  echo "Waiting for kueue-operator.v1.5.x ..."
  for _ in $(seq 1 60); do
    p=$(oc get csv -n openshift-kueue-operator -o json | jq -r '[.items[] | select(.metadata.name|startswith("kueue-operator.v1.5")) | .status.phase][0] // "none"')
    echo "  phase: $p"; [[ $p == Succeeded ]] && break; [[ $p == Failed ]] && exit 1; sleep 10
  done
  oc get kueues.kueue.openshift.io cluster -o jsonpath='{"frameworks: "}{.spec.config.integrations.frameworks}{"\n"}'
}

kueue_upgrade
