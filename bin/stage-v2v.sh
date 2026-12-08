#!/bin/bash
# bin/stage-v2v.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

# Run playbooks/stage-v2v.yml against one VM.
#
# The VM is given to ansible as a one-host [migrate] inventory, so its name is
# the inventory_hostname the playbook uses for the vCenter lookup. SSH connects
# to that name too, unless -a gives an address (for VMs whose vCenter name is
# not in DNS). bin/ansible-run.sh supplies the vault password.

set -euo pipefail

script_dir=$(CDPATH='' builtin cd -- "$(dirname -- "${BASH_SOURCE[0]}")" > /dev/null && builtin pwd -P)
wrapper_name=stage-v2v
export wrapper_name
# shellcheck source=wrapper-common.sh
# shellcheck disable=SC1091
source "$script_dir/wrapper-common.sh"
repo_dir=$(CDPATH='' builtin cd -- "$script_dir/.." > /dev/null && builtin pwd -P)

usage()
{
    local out=1
    [ "${1:-2}" -eq 0 ] || out=2
    cat >&"$out" << EOF
Usage: $(basename -- "$0") -c vcenter -H vm [-a address] [-u ssh_username] [-k ssh_private_key_file] [-- ansible-playbook args]

  -c vcenter   vCenter hostname (or ${MIGRATE_V2V_VAULT_DIR:-${ARTIFACT_ROOT:-/work/migrate-v2v}/vaults}/vsphere.yml key) to use
  -H vm        VM name, as it appears in vCenter
  -a address   address to SSH to (default: the VM name, which must resolve)
  -u username  SSH username (default: from the vault, else ansible's default)
  -k keyfile   SSH private key file (default: from the vault, else ssh-agent)
EOF
    exit "${1:-2}"
}

vcenter_hostname=""
inventory_hostname=""
ssh_address=""
ssh_username=""
ssh_private_key_file=""

while getopts ":c:H:a:u:k:h" opt ; do
    case "$opt" in
        c) vcenter_hostname="$OPTARG" ;;
        H) inventory_hostname="$OPTARG" ;;
        a) ssh_address="$OPTARG" ;;
        u) ssh_username="$OPTARG" ;;
        k) ssh_private_key_file="$OPTARG" ;;
        h) usage 0 ;;
        *) usage ;;
    esac
done
shift $((OPTIND - 1))

if [ -z "$vcenter_hostname" ] || [ -z "$inventory_hostname" ] ; then
    usage
fi

# The key file is read after the cd into the repository, so anchor it to the
# caller's directory first (wrapper-common.sh does the same for variables).
case "$ssh_private_key_file" in
    "" | /*) ;;
    *) ssh_private_key_file="$PWD/$ssh_private_key_file" ;;
esac

# The name goes into an INI inventory line, where whitespace would split it,
# "[01:03]" would expand as a host range, and "=", "#" or ":" would be parsed
# as variables or comments.
case "$inventory_hostname" in
    -*)
        echo "$(basename -- "$0"): VM name must not begin with a hyphen" >&2
        exit 2
        ;;
    *[[:space:]\[\]=#:]*)
        echo "$(basename -- "$0"): VM name must not contain whitespace or any of [ ] = # :" >&2
        exit 2
        ;;
esac
case "$ssh_address" in
    -*)
        echo "$(basename -- "$0"): address must not begin with a hyphen" >&2
        exit 2
        ;;
    *[[:space:]=#]*)
        echo "$(basename -- "$0"): address must not contain whitespace, = or #" >&2
        exit 2
        ;;
esac

inventory=$(mktemp)
trap 'rm -f "$inventory"' EXIT
if [ -n "$ssh_address" ] ; then
    printf '[migrate]\n%s ansible_host=%s\n' "$inventory_hostname" "$ssh_address" > "$inventory"
else
    printf '[migrate]\n%s\n' "$inventory_hostname" > "$inventory"
fi

# The playbook matches vsphere_target_vcenter against a vault key or a
# vcenter_hostname, so the vCenter goes in under that name.
extra_vars=(-e "$(wrapper_var vsphere_target_vcenter "$vcenter_hostname")")
if [ -n "$ssh_username" ] ; then
    extra_vars+=(-e "$(wrapper_var ssh_username "$ssh_username")")
fi
if [ -n "$ssh_private_key_file" ] ; then
    extra_vars+=(-e "$(wrapper_var ssh_private_key_file "$ssh_private_key_file")")
fi

cd "$repo_dir"
# No exec: the EXIT trap has to remove the temporary inventory.
"$script_dir/ansible-run.sh" playbooks/stage-v2v.yml -i "$inventory" "${extra_vars[@]}" "$@"
