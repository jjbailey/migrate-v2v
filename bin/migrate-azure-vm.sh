#!/bin/bash
# bin/migrate-azure-vm.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

set -euo pipefail
wrapper_name=migrate-azure-vm
export wrapper_name
wrapper_extra_args=()
# shellcheck source=wrapper-common.sh
# shellcheck disable=SC1091
source "$(CDPATH='' builtin cd -- "$(dirname -- "${BASH_SOURCE[0]}")" > /dev/null && builtin pwd -P)/wrapper-common.sh"
wrapper_capture_args "$@"

VSPHERE_TARGET_VCENTER=${VSPHERE_TARGET_VCENTER:-}
VCENTER_DATACENTER=${VCENTER_DATACENTER:-}
VM_NAME=${VM_NAME:-}
VALIDATE_CERTS=${VALIDATE_CERTS:-}
QUIESCE_SNAPSHOT=${QUIESCE_SNAPSHOT:-true}
AZURE_TARGET_PROJECT=${AZURE_TARGET_PROJECT:-}
ARTIFACT_ROOT=${ARTIFACT_ROOT:-/work/migrate-v2v}
PREFLIGHT_ONLY=${PREFLIGHT_ONLY:-false}

wrapper_require_bool VALIDATE_CERTS "$VALIDATE_CERTS"
wrapper_require_bool QUIESCE_SNAPSHOT "$QUIESCE_SNAPSHOT"
wrapper_require_bool PREFLIGHT_ONLY "$PREFLIGHT_ONLY"

# Discarding a run and the CA bundle belong to the datastore-direct path only.
# playbooks/migrate-azure-vm.yml reads neither, so accepting them here would
# start a full new migration where a discard was meant.
for vddk_only_var in DISCARD_RUN_ID VCENTER_CA_BUNDLE ; do
    [ -z "${!vddk_only_var:-}" ] ||
        wrapper_error "$vddk_only_var applies only to datastore-direct runs; use bin/migrate-azure-vm-vddk.sh"
done

args=()
[ -n "$VM_NAME" ] && args+=(-e "$(wrapper_var vm_name "$VM_NAME")")
[ -n "$VSPHERE_TARGET_VCENTER" ] && args+=(-e "$(wrapper_var vsphere_target_vcenter "$VSPHERE_TARGET_VCENTER")")
if [ -z "$VSPHERE_TARGET_VCENTER" ] && [ -n "$VCENTER_DATACENTER" ] ; then
    args+=(-e "$(wrapper_var datacenter "$VCENTER_DATACENTER")")
fi
[ -n "$VALIDATE_CERTS" ] && args+=(-e "$(wrapper_var validate_certs "$VALIDATE_CERTS")")
[ -n "$AZURE_TARGET_PROJECT" ] && args+=(-e "$(wrapper_var azure_target_project "$AZURE_TARGET_PROJECT")")
args+=(-e "$(wrapper_var quiesce_snapshot "$QUIESCE_SNAPSHOT")")
args+=(-e "$(wrapper_var preflight_only "$PREFLIGHT_ONLY")")
[ -n "$ARTIFACT_ROOT" ] && args+=(-e "$(wrapper_var artifact_root "$ARTIFACT_ROOT")")

wrapper_run_playbook playbooks/migrate-azure-vm.yml "${args[@]}" "${wrapper_extra_args[@]}" -v
