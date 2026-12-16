#!/bin/bash
# bin/launch-azure-instance.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

set -euo pipefail
wrapper_name=launch-azure-instance
export wrapper_name
wrapper_extra_args=()
# shellcheck source=wrapper-common.sh
# shellcheck disable=SC1091
source "$(CDPATH='' builtin cd -- "$(dirname -- "${BASH_SOURCE[0]}")" > /dev/null && builtin pwd -P)/wrapper-common.sh"
wrapper_capture_args "$@"

VM_NAME=${VM_NAME:-}
MIGRATION_ID=${MIGRATION_ID:-}
GUEST_PROBE=${GUEST_PROBE:-false}
INSTANCE_NAME=${INSTANCE_NAME:-}
AZURE_TARGET_PROJECT=${AZURE_TARGET_PROJECT:-}
AZURE_VM_SIZE=${AZURE_VM_SIZE:-}
AZURE_VNET_NAME=${AZURE_VNET_NAME:-}
AZURE_SUBNET_NAME=${AZURE_SUBNET_NAME:-}
AZURE_NSG_NAME=${AZURE_NSG_NAME:-}
AZURE_NO_PUBLIC_IP=${AZURE_NO_PUBLIC_IP:-false}
AZURE_PUBLIC_IP_NAME=${AZURE_PUBLIC_IP_NAME:-}
# Source the NSG SSH rule admits when this launch creates the NSG. A public-IP
# launch must explicitly supply this; use * only when world-wide SSH is intended.
AZURE_SSH_SOURCE_PREFIX=${AZURE_SSH_SOURCE_PREFIX:-}
# Windows guests: source the NSG RDP rule (TCP 3389) admits; empty uses
# AZURE_SSH_SOURCE_PREFIX. Set, it also adds the rule to an existing NSG
# that has none. AZURE_LICENSE_TYPE (Windows_Server or Windows_Client) applies
# Azure Hybrid Benefit or multitenant hosting rights.
AZURE_RDP_SOURCE_PREFIX=${AZURE_RDP_SOURCE_PREFIX:-}
AZURE_LICENSE_TYPE=${AZURE_LICENSE_TYPE:-}
# Azure provisions the admin user through cloud-init with the Azure SSH public
# key resource AZURE_SSH_KEY_NAME in the project's resource group, the way the
# AWS and OpenStack launches use a registered key pair. AZURE_SSH_KEY_FILE, a
# local .pub file, overrides it.
AZURE_ADMIN_USERNAME=${AZURE_ADMIN_USERNAME:-}
AZURE_SSH_KEY_NAME=${AZURE_SSH_KEY_NAME:-cloud}
AZURE_SSH_KEY_FILE=${AZURE_SSH_KEY_FILE:-}

wrapper_require_bool AZURE_NO_PUBLIC_IP "$AZURE_NO_PUBLIC_IP"
wrapper_require_bool GUEST_PROBE "$GUEST_PROBE"
if [ "$AZURE_NO_PUBLIC_IP" = true ] && [ -n "$AZURE_PUBLIC_IP_NAME" ] ; then
    echo "${wrapper_name}: AZURE_PUBLIC_IP_NAME cannot be used with AZURE_NO_PUBLIC_IP=true" >&2
    exit 1
fi

case "$AZURE_LICENSE_TYPE" in
    "" | Windows_Server | Windows_Client) ;;
    *)
        echo "${wrapper_name}: AZURE_LICENSE_TYPE must be Windows_Server or Windows_Client" >&2
        exit 1
        ;;
esac

if [ -n "$AZURE_SSH_KEY_FILE" ] && [ ! -r "$AZURE_SSH_KEY_FILE" ] ; then
    echo "${wrapper_name}: AZURE_SSH_KEY_FILE is not readable: $AZURE_SSH_KEY_FILE" >&2
    exit 1
fi

args=()
[ -n "$VM_NAME" ] && args+=(-e "$(wrapper_var vm_name "$VM_NAME")")
[ -n "$MIGRATION_ID" ] && args+=(-e "$(wrapper_var migration_id "$MIGRATION_ID")")
args+=(-e "$(wrapper_var guest_probe_enabled "$GUEST_PROBE")")
[ -n "$INSTANCE_NAME" ] && args+=(-e "$(wrapper_var instance_name "$INSTANCE_NAME")")
[ -n "$AZURE_TARGET_PROJECT" ] && args+=(-e "$(wrapper_var azure_target_project "$AZURE_TARGET_PROJECT")")
[ -n "$AZURE_VM_SIZE" ] && args+=(-e "$(wrapper_var azure_vm_size "$AZURE_VM_SIZE")")
[ -n "$AZURE_VNET_NAME" ] && args+=(-e "$(wrapper_var azure_vnet_name "$AZURE_VNET_NAME")")
[ -n "$AZURE_SUBNET_NAME" ] && args+=(-e "$(wrapper_var azure_subnet_name "$AZURE_SUBNET_NAME")")
[ -n "$AZURE_NSG_NAME" ] && args+=(-e "$(wrapper_var azure_nsg_name "$AZURE_NSG_NAME")")
[ "$AZURE_NO_PUBLIC_IP" = true ] && args+=(-e "$(wrapper_var azure_no_public_ip "true")")
[ -n "$AZURE_PUBLIC_IP_NAME" ] && args+=(-e "$(wrapper_var azure_public_ip_name "$AZURE_PUBLIC_IP_NAME")")
[ -n "$AZURE_SSH_SOURCE_PREFIX" ] && args+=(-e "$(wrapper_var azure_ssh_source_prefix "$AZURE_SSH_SOURCE_PREFIX")")
[ -n "$AZURE_RDP_SOURCE_PREFIX" ] && args+=(-e "$(wrapper_var azure_rdp_source_prefix "$AZURE_RDP_SOURCE_PREFIX")")
[ -n "$AZURE_LICENSE_TYPE" ] && args+=(-e "$(wrapper_var azure_license_type "$AZURE_LICENSE_TYPE")")
[ -n "$AZURE_ADMIN_USERNAME" ] && args+=(-e "$(wrapper_var azure_admin_username "$AZURE_ADMIN_USERNAME")")
[ -n "$AZURE_SSH_KEY_NAME" ] && args+=(-e "$(wrapper_var azure_ssh_key_name "$AZURE_SSH_KEY_NAME")")
[ -n "$AZURE_SSH_KEY_FILE" ] && args+=(-e "$(wrapper_var azure_ssh_public_key_file "$AZURE_SSH_KEY_FILE")")

wrapper_run_playbook playbooks/launch-azure-instance.yml "${args[@]}" "${wrapper_extra_args[@]}" -v
