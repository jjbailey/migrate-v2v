#!/bin/bash
# bin/launch-gcp-dialog.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

# Dialog front end for bin/launch-gcp-instance.sh. Nothing launches until the
# final confirmation.

script_dir=$(CDPATH='' builtin cd -- "$(dirname -- "${BASH_SOURCE[0]}")" > /dev/null && builtin pwd -P)
# shellcheck disable=SC2034 # read by launch-dialog-common.sh
orig_pwd=$PWD
cd "$script_dir/.." || exit
# shellcheck disable=SC2034 # read by launch-dialog-common.sh
DIALOG_NAME=launch-gcp-dialog
# shellcheck source=launch-dialog-common.sh
source "$script_dir/launch-dialog-common.sh"

GCP_TARGET_PROJECT=$(choose_target "Which GCP project should this VM launch into?" "$MIGRATE_V2V_VAULT_DIR/gcp.yml" gcp_projects "${GCP_TARGET_PROJECT:-}") || abort
choose_vm_required gcp GCP "$GCP_TARGET_PROJECT" || abort
# yesno takes yes/no for its default; GUEST_PROBE holds true/false.
probe_default=no
[ "${GUEST_PROBE:-false}" != true ] || probe_default=yes
if yesno "Wait for SSH TCP port 22 after launch?\n\nThis checks network reachability from this controller, not SSH authentication." "$probe_default" ; then
    GUEST_PROBE=true
else
    GUEST_PROBE=false
fi
INSTANCE_NAME=$(input "GCP instance name (blank to derive it from $VM_NAME):" "${INSTANCE_NAME:-}") || abort

# Query one gcp-project-facts.py section and format tag\item\status lines
# for radio(). KIND selects the formatter
# (zones|machine_types|networks|subnetworks|addresses) ; CURRENT pre-selects the
# existing value, or is kept as a "(current value, not in list)" row when
# absent; with no CURRENT the first row is selected, except for addresses. EXTRA carries mode flags (--zone/--region). Returns 1 when the
# lookup fails so the caller falls back to manual entry.
load_gcp_section_choices()
{
    local project=$1 flag=$2 kind=$3 current=${4:-} facts
    shift 4
    facts=$(project_facts_json gcp-project-facts.py "$project" "$flag" "$@") || return 1
    python3 -c '
import json, sys
facts = json.load(sys.stdin)
cur = sys.argv[1] if len(sys.argv) > 1 else ""
kind = sys.argv[2] if len(sys.argv) > 2 else ""
key = {"zones": "zones", "machine_types": "machine_types",
       "networks": "networks", "subnetworks": "subnetworks",
       "addresses": "addresses"}.get(kind, "")
rows = facts.get(key) or []
out = []
for row in rows:
    name = str(row.get("name") or "").strip()
    if not name:
        continue
    if kind == "zones":
        label = str(row.get("region") or "")
    elif kind == "machine_types":
        label = "%s vCPU, %s MB" % (row.get("vcpus") or "?",
                                     row.get("memory_mb") or "?")
    elif kind == "networks":
        label = ", ".join([str(part) for part in
                            (row.get("mode"), row.get("routing"))
                            if part]) or "network"
    elif kind == "subnetworks":
        cidr = str(row.get("cidr") or "")
        net = str(row.get("network") or "")
        label = " - ".join([part for part in (cidr, net) if part]) or "subnet"
    else:
        address = str(row.get("address") or "")
        detail = ", ".join(str(part) for part in
                           (row.get("name"), row.get("network_tier"),
                            row.get("description")) if part)
        label = address + (" (" + detail + ")" if detail else "")
    # With nothing chosen yet the first row is the default, except for
    # addresses: the caller offers an automatic address first, and a reserved
    # one is taken only when chosen.
    if cur:
        status = "ON" if name == cur else "OFF"
    else:
        status = "ON" if not out and kind != "addresses" else "OFF"
    out.append("%s\t%s\t%s" % (name, label, status))
if not out:
    raise SystemExit(1)
if cur and not any(row.split("\t")[0] == cur for row in out):
    out.append("%s\t%s\t%s" % (
        cur, cur + " (current value, not in list)", "ON"))
print("\n".join(out))' "$current" "$kind" <<< "$facts" 2> /dev/null
}

# Single-select GCP picker with manual fallback; see pick_from_facts.
pick_gcp_value()
{
    pick_from_facts load_gcp_section_choices "$@"
}

while : ; do
    GCP_ZONE=$(pick_gcp_value "Which zone should the instance launch into?" "$GCP_TARGET_PROJECT" "--zones" "zones" "${GCP_ZONE:-}" "us-central1-a" "GCP zone:") || abort
    GCP_MACHINE_TYPE=$(pick_gcp_value "Which machine type should the instance use?" "$GCP_TARGET_PROJECT" "--machine-types" "machine_types" "${GCP_MACHINE_TYPE:-}" "e2-standard-2" "Machine type:" --zone "$GCP_ZONE") || abort
    GCP_NETWORK=$(pick_gcp_value "Which network should the instance attach to?" "$GCP_TARGET_PROJECT" "--networks" "networks" "${GCP_NETWORK:-}" "default" "Network:") || abort
    [ -n "$GCP_ZONE" ] && [ -n "$GCP_MACHINE_TYPE" ] && [ -n "$GCP_NETWORK" ] && break
    bad "Zone, machine type, and network cannot be empty." || true
done
while : ; do
    sub_choices=$(load_gcp_section_choices "$GCP_TARGET_PROJECT" "--subnetworks" "subnetworks" "${GCP_SUBNETWORK:-}" --zone "$GCP_ZONE" --network "$GCP_NETWORK") || sub_choices=""
    if [ -z "$sub_choices" ] ; then
        GCP_SUBNETWORK=$(input "Subnetwork (optional):" "${GCP_SUBNETWORK:-}") || abort
        break
    fi
    sub_args=(_other "Type a subnetwork manually (skip the list)" OFF)
    while IFS=$'\t' read -r sub_tag sub_label sub_state ; do
        [ -n "$sub_tag" ] || continue
        sub_args+=("$sub_tag" "$sub_label" "$sub_state")
    done <<< "$sub_choices"
    sub_args+=(_none "No subnetwork (network default)" OFF)
    picked_sub=$(radio 'Which subnetwork should the instance use? (optional)\n(Select Type manually to enter a known value.)' "${sub_args[@]}") || abort
    if [ "$picked_sub" = _none ] ; then
        GCP_SUBNETWORK=""
        break
    elif [ "$picked_sub" = _other ] ; then
        GCP_SUBNETWORK=$(input "Subnetwork (optional):" "${GCP_SUBNETWORK:-}") || abort
        break
    else
        GCP_SUBNETWORK=$picked_sub
        break
    fi
done
# Offer an existing GCP_TAGS_JSON (a JSON array) back as the comma list the
# prompt takes.
tags_default=""
if [ -n "${GCP_TAGS_JSON:-}" ] ; then
    tags_default=$(printf '%s' "$GCP_TAGS_JSON" | python3 -c 'import json,sys
try:
    tags = json.load(sys.stdin)
except ValueError:
    raise SystemExit(1)
if isinstance(tags, list):
    print(",".join(str(tag) for tag in tags))' 2> /dev/null) || tags_default=""
fi
tags=$(input "Network tags, comma-separated (optional):" "$tags_default") || abort
GCP_TAGS_JSON=$(json_list "$tags")
address_default=yes
[ "${GCP_NO_ADDRESS:-false}" = true ] && address_default=no
if yesno "External IP?" "$address_default" ; then
    GCP_NO_ADDRESS=false
    address_choices=$(load_gcp_section_choices "$GCP_TARGET_PROJECT" "--addresses" "addresses" "${GCP_STATIC_ADDRESS:-}" --zone "$GCP_ZONE") || address_choices=""
    if [ -n "$address_choices" ] ; then
        address_args=(_none "Use an automatically assigned external IP" ON)
        while IFS=$'\t' read -r address_tag address_label address_state ; do
            [ -n "$address_tag" ] || continue
            address_args+=("$address_tag" "$address_label" "$address_state")
            [ "$address_state" = ON ] && address_args[2]=OFF
        done <<< "$address_choices"
        picked_address=$(radio 'Which external IP should the instance use?\n(Only unused static addresses in the selected region are listed.)' "${address_args[@]}") || abort
        if [ "$picked_address" = _none ] ; then
            GCP_STATIC_ADDRESS=""
        else
            GCP_STATIC_ADDRESS=$picked_address
        fi
    else
        GCP_STATIC_ADDRESS=""
    fi
    external_ip=${GCP_STATIC_ADDRESS:-automatic}
else
    GCP_NO_ADDRESS=true
    GCP_STATIC_ADDRESS=""
    external_ip=no
fi

GCP_SSH_KEY_FILE=${GCP_SSH_KEY_FILE:-}
GCP_SSH_USER=${GCP_SSH_USER:-cloudinit}
key_default=no
[ -n "$GCP_SSH_KEY_FILE" ] && key_default=yes
if yesno "Inject an additional SSH public key?\n\nThe project-level key is normally sufficient." "$key_default" ; then
    while : ; do
        GCP_SSH_KEY_FILE=$(input "SSH public key file:" "$GCP_SSH_KEY_FILE") || abort
        [ -r "$(anchor_path "$GCP_SSH_KEY_FILE")" ] && {
            GCP_SSH_KEY_FILE=$(realpath -- "$(anchor_path "$GCP_SSH_KEY_FILE")")
            break
        }
        bad "That file is not readable: $GCP_SSH_KEY_FILE" || true
    done
    GCP_SSH_USER=$(input_required "SSH metadata user:" "$GCP_SSH_USER" "The SSH metadata user cannot be empty.") || abort
else
    GCP_SSH_KEY_FILE=""
fi

say "Launch summary for $VM_NAME

  Migration run: $MIGRATION_ID
  SSH probe....: $GUEST_PROBE
  Instance name: ${INSTANCE_NAME:-derived from $VM_NAME}
  Project......: ${GCP_TARGET_PROJECT:-auto-select}
  Zone.........: $GCP_ZONE
  Machine type.: $GCP_MACHINE_TYPE
  Network......: $GCP_NETWORK
  Subnetwork...: ${GCP_SUBNETWORK:-default}
  Tags.........: $GCP_TAGS_JSON
  External IP..: $external_ip
  Extra SSH key: ${GCP_SSH_KEY_FILE:-none}" 17

file=$(mktemp "${TMPDIR:-/tmp}/launch-gcp.XXXXXX")
dialog_tmp_files+=("$file")
write_command "$file" launch-gcp-instance.sh "ARTIFACT_ROOT=$ARTIFACT_ROOT" "MIGRATE_V2V_VAULT_DIR=$MIGRATE_V2V_VAULT_DIR" "MIGRATE_V2V_CATALOG_DIR=$MIGRATE_V2V_CATALOG_DIR" \
        "VM_NAME=$VM_NAME" "MIGRATION_ID=$MIGRATION_ID" "GUEST_PROBE=$GUEST_PROBE" "GCP_ZONE=$GCP_ZONE" "GCP_MACHINE_TYPE=$GCP_MACHINE_TYPE" \
        "GCP_NETWORK=$GCP_NETWORK" "GCP_SUBNETWORK=$GCP_SUBNETWORK" "GCP_TAGS_JSON=$GCP_TAGS_JSON" \
        "GCP_NO_ADDRESS=$GCP_NO_ADDRESS" "GCP_STATIC_ADDRESS=$GCP_STATIC_ADDRESS" "GCP_TARGET_PROJECT=$GCP_TARGET_PROJECT" \
        "GCP_SSH_USER=$GCP_SSH_USER" "GCP_SSH_KEY_FILE=$GCP_SSH_KEY_FILE" \
        "INSTANCE_NAME=$INSTANCE_NAME"
finish "$file" "$VM_NAME"
