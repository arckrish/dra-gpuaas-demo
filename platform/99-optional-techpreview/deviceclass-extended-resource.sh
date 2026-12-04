#!/usr/bin/env bash
# After enabling DRAExtendedResource: let classic `nvidia.com/gpu` requests be
# satisfied by DRA. Kueue indexes DeviceClasses with extendedResourceName
# automatically; if the class is also in deviceClassMappings, the mapped quota
# name wins (one quota across both request styles).
set -euo pipefail
oc patch deviceclass gpu.nvidia.com --type=merge -p '{"spec":{"extendedResourceName":"nvidia.com/gpu"}}'
oc get deviceclass gpu.nvidia.com -o jsonpath='{.spec.extendedResourceName}{"\n"}'
