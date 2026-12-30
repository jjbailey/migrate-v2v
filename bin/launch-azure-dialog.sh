#!/bin/bash
# bin/launch-azure-dialog.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

# Dialog front end for bin/launch-azure-instance.sh. Nothing launches until the
# final confirmation.

script_dir=$(CDPATH='' builtin cd -- "$(dirname -- "${BASH_SOURCE[0]}")" > /dev/null && builtin pwd -P)
# shellcheck disable=SC2034 # read by launch-dialog-common.sh
orig_pwd=$PWD
cd "$script_dir/.." || exit
# shellcheck disable=SC2034 # read by launch-dialog-common.sh
DIALOG_NAME=launch-azure-dialog
# shellcheck source=launch-dialog-common.sh
source "$script_dir/launch-dialog-common.sh"

# Try to list the Azure SSH public key resources for PROJECT, for the
# single-select picker. Prints tag\item\status lines for radio(). CURRENT
# pre-selects the existing value. Returns 1 when the lookup fails so the
# caller falls back to manual entry. stdin is /dev/null so a missing vault
# password fails fast instead of prompting inside the dialog.
load_azure_keypair_choices()
{
    local project=$1 current=${2:-} facts
    facts=$(project_facts_json azure-project-facts.py "$project" --keypairs) || return 1
    python3 -c '
import json, sys
try:
    facts = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
cur = sys.argv[1] if len(sys.argv) > 1 else ""
out = []
for pair in facts.get("keypairs") or []:
    name = str(pair.get("name") or "").strip()
    if not name:
        continue
    detail = ", ".join([str(part) for part in
                         (pair.get("type"), pair.get("fingerprint"))
                         if part]) or "SSH public key"
    if cur:
        status = "ON" if name == cur else "OFF"
    else:
        status = "ON" if name == "cloud" else "OFF"
    out.append("%s\t%s\t%s" % (name, detail, status))
if not out:
    raise SystemExit(1)
if cur and not any(row.split("\t")[0] == cur for row in out):
    out.append("%s\t%s\t%s" % (cur, cur + " (current value, not in list)", "ON"))
print("\n".join(out))' "$current" <<< "$facts" 2> /dev/null
}

load_azure_vm_size_choices()
{
    local project=$1 flag=$2 current=$4 facts
    facts=$(project_facts_json azure-project-facts.py "$project" "$flag") || return 1
    python3 -c '
import json, sys
current = sys.argv[1]
for size in json.load(sys.stdin).get("vm_sizes", []):
    name = size["name"]
    label = ", ".join(f"{size[key]} {unit}" for key, unit in
                      (("vcpus", "vCPU"), ("memory_gib", "GiB")) if size.get(key))
    print(name, label or "VM size", "ON" if name == current else "OFF", sep="\t")
' "$current" <<< "$facts" 2> /dev/null
}

load_azure_public_ip_choices()
{
    local project=$1 current=${2:-} facts
    facts=$(project_facts_json azure-project-facts.py "$project" --public-ips) || return 1
    python3 -c '
import json, sys
current = sys.argv[1] if len(sys.argv) > 1 else ""
out = []
for item in json.load(sys.stdin).get("public_ips", []):
    name = str(item.get("name") or "").strip()
    address = str(item.get("ip_address") or "").strip()
    if not name or not address:
        continue
    detail = ", ".join(str(value) for value in
                       (name, item.get("sku"), item.get("version")) if value)
    out.append("%s\t%s\t%s" % (
        name, address + (" (" + detail + ")" if detail else ""),
        "ON" if name == current else "OFF"))
if current and not any(row.split("\t")[0] == current for row in out):
    out.append("%s\t%s\tON" % (current, current + " (current value, not available)"))
print("\n".join(out))' "$current" <<< "$facts" 2> /dev/null
}

AZURE_TARGET_PROJECT=$(choose_target "Which Azure subscription should this VM launch into?" "$MIGRATE_V2V_VAULT_DIR/azure.yml" azure_projects "${AZURE_TARGET_PROJECT:-}") || abort
choose_vm_required azure Azure "$AZURE_TARGET_PROJECT" || abort
# yesno takes yes/no for its default; GUEST_PROBE holds true/false.
probe_default=no
[ "${GUEST_PROBE:-false}" != true ] || probe_default=yes
if yesno "Wait for SSH TCP port 22 after launch?\n\nThis checks network reachability from this controller, not SSH authentication." "$probe_default" ; then
    GUEST_PROBE=true
else
    GUEST_PROBE=false
fi

INSTANCE_NAME=$(input "Azure VM name (blank to derive it from $VM_NAME):" "${INSTANCE_NAME:-}") || abort
AZURE_VM_SIZE=$(pick_from_facts load_azure_vm_size_choices "Which VM size should the instance use?" \
    "$AZURE_TARGET_PROJECT" "--vm-sizes" "VM sizes" "${AZURE_VM_SIZE:-}" "Standard_B2s_v2" "VM size:") || abort
if [ -z "${AZURE_VM_SIZE//[[:space:]]/}" ] ; then
    AZURE_VM_SIZE=$(input_required "VM size:" "" "The VM size cannot be empty.") || abort
fi

# The playbook creates these in the vault's resource group only when missing,
# so the defaults give every launch one shared network.
AZURE_VNET_NAME=${AZURE_VNET_NAME:-migrate-v2v-vnet}
AZURE_SUBNET_NAME=${AZURE_SUBNET_NAME:-migrate-v2v-subnet}
AZURE_NSG_NAME=${AZURE_NSG_NAME:-migrate-v2v-nsg}
if ! yesno "Use the shared launch network?\n\n  VNet..: $AZURE_VNET_NAME\n  Subnet: $AZURE_SUBNET_NAME\n  NSG...: $AZURE_NSG_NAME\n\nEach is created when missing (the NSG allows SSH)." yes ; then
    AZURE_VNET_NAME=$(input_required "Virtual network name:" "$AZURE_VNET_NAME" "The virtual network name cannot be empty.") || abort
    AZURE_SUBNET_NAME=$(input_required "Subnet name:" "$AZURE_SUBNET_NAME" "The subnet name cannot be empty.") || abort
    AZURE_NSG_NAME=$(input_required "Network security group name:" "$AZURE_NSG_NAME" "The network security group name cannot be empty.") || abort
fi
public_ip_default=yes
[ "${AZURE_NO_PUBLIC_IP:-false}" = true ] && public_ip_default=no
if yesno "Public IP?" "$public_ip_default" ; then
    AZURE_NO_PUBLIC_IP=false
    public_ip_choices=$(load_azure_public_ip_choices "$AZURE_TARGET_PROJECT" "${AZURE_PUBLIC_IP_NAME:-}") || public_ip_choices=""
    if [ -n "$public_ip_choices" ] ; then
        public_ip_args=(_new "Create a new static Public IP for this VM" ON)
        while IFS=$'\t' read -r public_ip_tag public_ip_label public_ip_state ; do
            [ -n "$public_ip_tag" ] || continue
            public_ip_args+=("$public_ip_tag" "$public_ip_label" "$public_ip_state")
            [ "$public_ip_state" = ON ] && public_ip_args[2]=OFF
        done <<< "$public_ip_choices"
        picked_public_ip=$(radio 'Which Public IP should the VM use?\n(Only unused static Standard IPv4 resources are listed.)' "${public_ip_args[@]}") || abort
        if [ "$picked_public_ip" = _new ] ; then
            AZURE_PUBLIC_IP_NAME=""
        else
            AZURE_PUBLIC_IP_NAME=$picked_public_ip
        fi
    else
        AZURE_PUBLIC_IP_NAME=""
    fi
    public_ip=${AZURE_PUBLIC_IP_NAME:-new static address}
else
    AZURE_NO_PUBLIC_IP=true
    AZURE_PUBLIC_IP_NAME=""
    public_ip=no
fi

# The NSG's SSH rule is only created when the NSG is missing, and only matters
# when the VM is reachable from outside, so ask only for a public IP.
if [ "$AZURE_NO_PUBLIC_IP" = true ] ; then
    AZURE_SSH_SOURCE_PREFIX=""
else
    AZURE_SSH_SOURCE_PREFIX=$(input_required "Allow SSH from (CIDR, IP, service tag, or * for anywhere).\nOnly used if the NSG is created now; an existing NSG keeps its own rules.\nFor a Windows guest it also admits RDP, even into an existing NSG that has no RDP rule. * allows anywhere:" "${AZURE_SSH_SOURCE_PREFIX:-}" "Enter a restricted source or explicitly enter * to allow SSH from anywhere.") || abort
fi

# The migration catalog's guest is not known here, so ask; both only matter to a
# Windows guest and stay empty otherwise.
AZURE_RDP_SOURCE_PREFIX=${AZURE_RDP_SOURCE_PREFIX:-}
AZURE_LICENSE_TYPE=${AZURE_LICENSE_TYPE:-}
windows_default=no
[ -n "$AZURE_RDP_SOURCE_PREFIX$AZURE_LICENSE_TYPE" ] && windows_default=yes
if yesno "Set Windows guest options?\n\nA separate RDP source and the Azure Hybrid Benefit license type. Answer No for a Linux guest." "$windows_default" ; then
    AZURE_RDP_SOURCE_PREFIX=$(input "Allow RDP from (CIDR, IP, service tag, or * for anywhere ; blank uses the SSH source):" "$AZURE_RDP_SOURCE_PREFIX") || abort
    license_none=OFF license_server=OFF license_client=OFF
    case "$AZURE_LICENSE_TYPE" in
        Windows_Server) license_server=ON ;;
        Windows_Client) license_client=ON ;;
        *) license_none=ON ;;
    esac
    AZURE_LICENSE_TYPE=$(radio "Which Windows license do you already own?" \
        none "None (Azure bills for Windows)" "$license_none" \
        Windows_Server "Windows Server (Azure Hybrid Benefit)" "$license_server" \
        Windows_Client "Windows client (multitenant hosting rights)" "$license_client") || abort
    [ "$AZURE_LICENSE_TYPE" != none ] || AZURE_LICENSE_TYPE=""
else
    AZURE_RDP_SOURCE_PREFIX=""
    AZURE_LICENSE_TYPE=""
fi

AZURE_ADMIN_USERNAME=$(input_required "Admin user cloud-init creates:" "${AZURE_ADMIN_USERNAME:-azureuser}" "The admin user cannot be empty.") || abort

# Like the AWS and OpenStack key pairs, the key is an SSH public key resource
# registered in the subscription's resource group. Azure provisions the admin
# user with it, so unlike AWS there is no "no key" choice.
key_choices=$(load_azure_keypair_choices "$AZURE_TARGET_PROJECT" "${AZURE_SSH_KEY_NAME:-cloud}") || key_choices=""
picked_key=_other
if [ -n "$key_choices" ] ; then
    key_args=(_other "Type a different key name manually (skip the list)" OFF)
    while IFS=$'\t' read -r key_tag key_label key_state ; do
        [ -n "$key_tag" ] || continue
        key_args+=("$key_tag" "$key_label" "$key_state")
    done <<< "$key_choices"
    picked_key=$(radio "Which Azure SSH public key should $AZURE_ADMIN_USERNAME use?\n(Select Type manually to enter a known value.)" "${key_args[@]}") || abort
else
    say "Could not list SSH public keys for '${AZURE_TARGET_PROJECT:-auto-select}'.\n\nEnter the key name manually instead." 9 || true
fi
if [ "$picked_key" = _other ] ; then
    AZURE_SSH_KEY_NAME=$(input_required "Azure SSH public key resource for $AZURE_ADMIN_USERNAME:" "${AZURE_SSH_KEY_NAME:-cloud}" "The SSH key name cannot be empty.") || abort
else
    AZURE_SSH_KEY_NAME=$picked_key
fi

# Optional local SSH public key file that overrides the registered key resource.
AZURE_SSH_KEY_FILE=${AZURE_SSH_KEY_FILE:-}
key_file_default=no
[ -n "$AZURE_SSH_KEY_FILE" ] && key_file_default=yes
if yesno "Inject an additional SSH public key from a local file?\\n\\nThis overrides the registered Azure key resource $AZURE_SSH_KEY_NAME for the admin user $AZURE_ADMIN_USERNAME." "$key_file_default" ; then
    while : ; do
        AZURE_SSH_KEY_FILE=$(input "SSH public key file:" "$AZURE_SSH_KEY_FILE") || abort
        [ -r "$(anchor_path "$AZURE_SSH_KEY_FILE")" ] && {
            AZURE_SSH_KEY_FILE=$(realpath -- "$(anchor_path "$AZURE_SSH_KEY_FILE")")
            break
        }
        bad "That file is not readable: $AZURE_SSH_KEY_FILE" || true
    done
else
    AZURE_SSH_KEY_FILE=""
fi

say "Launch summary for $VM_NAME

  Migration run: $MIGRATION_ID
  SSH probe....: $GUEST_PROBE
  Subscription.: ${AZURE_TARGET_PROJECT:-auto-select}
  VM name......: ${INSTANCE_NAME:-derived from $VM_NAME}
  VM size......: $AZURE_VM_SIZE
  VNet / subnet: $AZURE_VNET_NAME / $AZURE_SUBNET_NAME
  NSG..........: $AZURE_NSG_NAME
  Public IP....: $public_ip
  SSH source...: ${AZURE_SSH_SOURCE_PREFIX:-n/a (no public IP)}
  RDP source...: ${AZURE_RDP_SOURCE_PREFIX:-same as SSH}
  License type.: ${AZURE_LICENSE_TYPE:-none}
  Admin user...: $AZURE_ADMIN_USERNAME
  SSH key......: $AZURE_SSH_KEY_NAME" 19

file=$(mktemp "${TMPDIR:-/tmp}/launch-azure.XXXXXX")
dialog_tmp_files+=("$file")
write_command "$file" launch-azure-instance.sh "ARTIFACT_ROOT=$ARTIFACT_ROOT" "VM_NAME=$VM_NAME" "MIGRATION_ID=$MIGRATION_ID" "GUEST_PROBE=$GUEST_PROBE" "AZURE_TARGET_PROJECT=$AZURE_TARGET_PROJECT" \
        "MIGRATE_V2V_VAULT_DIR=$MIGRATE_V2V_VAULT_DIR" "MIGRATE_V2V_CATALOG_DIR=$MIGRATE_V2V_CATALOG_DIR" \
        "AZURE_VM_SIZE=$AZURE_VM_SIZE" "AZURE_VNET_NAME=$AZURE_VNET_NAME" \
        "AZURE_SUBNET_NAME=$AZURE_SUBNET_NAME" "AZURE_NSG_NAME=$AZURE_NSG_NAME" \
        "AZURE_NO_PUBLIC_IP=$AZURE_NO_PUBLIC_IP" "AZURE_PUBLIC_IP_NAME=$AZURE_PUBLIC_IP_NAME" "AZURE_ADMIN_USERNAME=$AZURE_ADMIN_USERNAME" \
        "AZURE_SSH_KEY_NAME=$AZURE_SSH_KEY_NAME" "AZURE_SSH_KEY_FILE=$AZURE_SSH_KEY_FILE" \
        "INSTANCE_NAME=$INSTANCE_NAME" "AZURE_SSH_SOURCE_PREFIX=$AZURE_SSH_SOURCE_PREFIX" \
        "AZURE_RDP_SOURCE_PREFIX=$AZURE_RDP_SOURCE_PREFIX" "AZURE_LICENSE_TYPE=$AZURE_LICENSE_TYPE"
finish "$file" "$VM_NAME"
