#!/bin/bash
# bin/prepare-windows-guest.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

# Prepare a migrated Windows boot disk for its first boot in a cloud by
# editing its registry offline with virt-win-reg, before the disk is uploaded.
# The Azure and Google Cloud migrations run it on every Windows boot disk,
# and the OpenStack datastore-direct migration after virt-v2v-in-place:
#
#   - Remote Desktop on (Terminal Server fDenyTSConnections=0) and the
#     TermService service set to start automatically,
#   - the built-in Remote Desktop firewall rules (TCP and UDP 3389) enabled
#     for every profile: the cloud's network is new to the guest, so Windows
#     puts it in the Public profile, where the rules are usually off,
#   - SAN policy OnlineAll, so data disks on the new controller come online,
#   - VMware Tools switched off: its services set to Disabled and its
#     "VMware User Process" logon entry removed. Off VMware its hypervisor
#     backdoor calls fault (0xc0000096, "VMware Tools unrecoverable error"
#     at every logon). Tools stays installed, so it can be uninstalled from
#     Settings > Apps later; only services the guest has are touched.
#
# Without them RDP times out even when the cloud's firewall admits it, and
# Azure has no console to fix that from (no VM Agent, so no Run Command or
# password reset). On OpenStack virt-v2v-in-place also removes VMware Tools;
# disabling it here as well does no harm.
# Each change is what Remote Desktop's own setting, Enable-NetFirewallRule
# -DisplayGroup "Remote Desktop" and "diskpart san policy=onlineall" write.
#
# Usage: prepare-windows-guest.sh <disk image> [<format>]
#   format defaults to raw: a fixed VHD is the raw disk plus a 512-byte footer,
#   and libguestfs edits it in place. OpenStack passes qcow2.
#
# libguestfs's environment (LIBGUESTFS_BACKEND, LIBGUESTFS_PATH) is the
# caller's. Exits non-zero, saying why, when the disk is not a Windows system
# whose registry can be read (for example a BitLocker-encrypted volume).

set -euo pipefail

name=prepare-windows-guest

if [ $# -lt 1 ] || [ $# -gt 2 ] ; then
    echo "usage: $name <disk image> [<format>]" >&2
    exit 2
fi
disk=$1
format=${2:-raw}

if [ ! -f "$disk" ] ; then
    echo "$name: no such disk image: $disk" >&2
    exit 1
fi
if ! command -v virt-win-reg > /dev/null 2>&1 ; then
    echo "$name: virt-win-reg is not installed (Ubuntu package libguestfs-tools)" >&2
    exit 1
fi

# Print one DWORD value of a key as a decimal number. virt-win-reg is asked
# for the whole key, not the value: reading a single value needs hivexget,
# from a package libguestfs-tools does not pull in.
read_dword()
{
    local key=$1 value=$2 dump hex
    if ! dump=$(virt-win-reg --format "$format" "$disk" "$key" 2>&1) ; then
        echo "$name: cannot read the Windows registry on $disk: $dump" >&2
        return 1
    fi
    # sed reads all its input (no head, no q), so the pipeline never ends
    # early: under pipefail an early exit fails it with SIGPIPE.
    hex=$(printf '%s\n' "$dump" | tr -d '\r' \
        | sed -n "s/^\"$value\"=dword:\([0-9a-fA-F]\{8\}\)\$/\1/p")
    hex=${hex%%$'\n'*}
    if [ -z "$hex" ] ; then
        echo "$name: $key has no DWORD value $value" >&2
        return 1
    fi
    echo $((16#$hex))
}

workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT
reg="$workdir/guest.reg"

# Dump HKLM\SYSTEM once so reading Select\Current and checking for VMware
# Tools services share a single libguestfs appliance boot.
if ! virt-win-reg --format "$format" "$disk" 'HKLM\SYSTEM' \
        > "$workdir/system.reg" 2> "$workdir/system.err" ; then
    echo "$name: cannot read the Windows registry on $disk: $(cat "$workdir/system.err")" >&2
    exit 1
fi
tr -d '\r' < "$workdir/system.reg" > "$workdir/system.txt"

# CurrentControlSet exists only in a running Windows; in the hive it is
# ControlSet00N, where N is HKLM\SYSTEM\Select's Current value.
current_hex=$(awk '
    /^\[/ { in_select = (tolower($0) == "[hkey_local_machine\\system\\select]"); next }
    in_select && tolower($0) ~ /^"current"=dword:[0-9a-f]{8}$/ {
        sub(/^"[^"]*"=dword:/, "")
        print
        exit
    }
' "$workdir/system.txt")
if [ -z "$current_hex" ] ; then
    echo "$name: HKLM\\SYSTEM\\Select has no DWORD value Current" >&2
    exit 1
fi
current=$((16#$current_hex))
if [ "$current" -lt 1 ] || [ "$current" -gt 999 ] ; then
    echo "$name: unexpected HKLM\\SYSTEM\\Select Current value: $current" >&2
    exit 1
fi
control_set=$(printf 'ControlSet%03d' "$current")
system="HKEY_LOCAL_MACHINE\\SYSTEM\\$control_set"

# VMware Tools's user-mode services. Its drivers are left alone: Windows
# loads them only for VMware devices, which a cloud VM does not have.
vmware_services="VMTools VGAuthService vm3dservice VMwareCAFCommAmqpListener VMwareCAFManagementAgentHost"

# Disable only the services this guest has: a merge would create the others
# as empty service keys. grep reads a file, not a pipe, so exiting early on
# a match cannot trigger SIGPIPE under pipefail.
present_services=()
for service in $vmware_services ; do
    if grep -qixF "[$system\\Services\\$service]" "$workdir/system.txt" ; then
        present_services+=("$service")
    fi
done

# A merge cannot create a key whose parent is missing, so every key's parent
# is listed before it; listing an existing key changes nothing in it.
#
# The firewall rule values are Windows's own for these two built-in rules,
# with Active=TRUE and no Profile= field, which means every profile. Keeping
# their Name/Desc/EmbedCtxt keeps them in the Remote Desktop group, so the
# Settings switch still controls them. Backslashes are doubled for .reg.
cat > "$reg" <<EOF
Windows Registry Editor Version 5.00

[$system\\Control]

[$system\\Control\\Terminal Server]
"fDenyTSConnections"=dword:00000000

[$system\\Services]

[$system\\Services\\TermService]
"Start"=dword:00000002

[$system\\Services\\SharedAccess]

[$system\\Services\\SharedAccess\\Parameters]

[$system\\Services\\SharedAccess\\Parameters\\FirewallPolicy]

[$system\\Services\\SharedAccess\\Parameters\\FirewallPolicy\\FirewallRules]
"RemoteDesktop-UserMode-In-TCP"="v2.22|Action=Allow|Active=TRUE|Dir=In|Protocol=6|LPort=3389|App=%SystemRoot%\\\\system32\\\\svchost.exe|Svc=termservice|Name=@FirewallAPI.dll,-28775|Desc=@FirewallAPI.dll,-28756|EmbedCtxt=@FirewallAPI.dll,-28752|"
"RemoteDesktop-UserMode-In-UDP"="v2.22|Action=Allow|Active=TRUE|Dir=In|Protocol=17|LPort=3389|App=%SystemRoot%\\\\system32\\\\svchost.exe|Svc=termservice|Name=@FirewallAPI.dll,-28776|Desc=@FirewallAPI.dll,-28777|EmbedCtxt=@FirewallAPI.dll,-28752|"

[$system\\Services\\partmgr]

[$system\\Services\\partmgr\\Parameters]
"SanPolicy"=dword:00000001

[HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft]

[HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows]

[HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion]

[HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run]
"VMware User Process"=-
EOF

# Start=4 is Disabled.
for service in "${present_services[@]}" ; do
    printf '\n[%s\\Services\\%s]\n"Start"=dword:00000004\n' "$system" "$service" >> "$reg"
done

echo "$name: enabling Remote Desktop, its firewall rules and SAN policy OnlineAll in $control_set"
if [ ${#present_services[@]} -gt 0 ] ; then
    echo "$name: disabling VMware Tools: ${present_services[*]} and its logon entry"
else
    echo "$name: no VMware Tools services found; removing any VMware Tools logon entry"
fi
if ! output=$(virt-win-reg --merge --format "$format" "$disk" "$reg" 2>&1) ; then
    echo "$name: writing the Windows registry on $disk failed: $output" >&2
    exit 1
fi

# Read one change back, so a merge that silently wrote nothing is caught.
check=$(read_dword "HKLM\\SYSTEM\\$control_set\\Control\\Terminal Server" fDenyTSConnections)
if [ "$check" -ne 0 ] ; then
    echo "$name: Remote Desktop is still not enabled after the merge (fDenyTSConnections=$check)" >&2
    exit 1
fi
echo "$name: done"
