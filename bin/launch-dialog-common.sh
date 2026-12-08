#!/bin/bash
# bin/launch-dialog-common.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

# Shared UI for the AWS, Azure, GCP, and OpenStack launch and migrate dialogs. A
# caller sets DIALOG_NAME, then sources this file. Every widget aborts the
# dialog on cancel or Esc, and nothing runs until finish() confirms it.

set -euo pipefail

# The dialogs cd into the repository. orig_pwd is where the operator started,
# so a relative path they gave (or typed) is anchored there, not in the repo.
orig_pwd=${orig_pwd:-$PWD}
# script_dir is the caller's bin/ directory; the facts scripts and wrappers
# below are found there.
: "${script_dir:?set script_dir before sourcing launch-dialog-common.sh}"

anchor_path()
{
    case "$1" in
        "" | /*) printf %s "$1" ;;
        *) printf %s "$orig_pwd/$1" ;;
    esac
}

for path_var in \
    ARTIFACT_ROOT MIGRATE_V2V_CATALOG_DIR MIGRATE_V2V_VAULT_DIR \
    VAULT_PASSWORD_FILE OVFTOOL_INSTALL_DIR OVFTOOL_ARCHIVE \
    OPENVDDK_INSTALL_DIR OPENVDDK_ARCHIVE VIRTIO_WIN \
    AZURE_SSH_KEY_FILE GCP_SSH_KEY_FILE OS_USER_DATA_FILE VCENTER_CA_BUNDLE ; do
    if [ -n "${!path_var:-}" ] ; then
        printf -v "$path_var" '%s' "$(anchor_path "${!path_var}")"
    fi
done
unset path_var

ARTIFACT_ROOT=${ARTIFACT_ROOT:-/work/migrate-v2v}
export ARTIFACT_ROOT
MIGRATE_V2V_CATALOG_DIR=${MIGRATE_V2V_CATALOG_DIR:-$ARTIFACT_ROOT/catalogs}
export MIGRATE_V2V_CATALOG_DIR
MIGRATE_V2V_VAULT_DIR=${MIGRATE_V2V_VAULT_DIR:-$ARTIFACT_ROOT/vaults}
export MIGRATE_V2V_VAULT_DIR

# dialog and whiptail both draw on stdout and write the answer on stderr, so
# dlg() swaps the two to let $(dlg ...) capture the answer.
if command -v dialog > /dev/null 2>&1 ; then
    DIALOG=(dialog --clear)
elif command -v whiptail > /dev/null 2>&1 ; then
    DIALOG=(whiptail --clear)
else
    echo "${DIALOG_NAME:-launch-dialog}: install dialog or whiptail" >&2
    exit 1
fi

if [ ! -t 0 ] || [ ! -t 1 ] || [ ! -t 2 ] ; then
    echo "${DIALOG_NAME}: an interactive terminal is required." >&2
    echo "Run it directly, without a pipe or a redirect." >&2
    exit 1
fi

# Match the erase character to the Backspace key the terminal advertises, then
# put the operator's settings back however this script exits.
tty_state=""
# Temporary files (the generated command, an editor buffer) to remove on exit,
# including after SIGINT or SIGTERM.
dialog_tmp_files=()
restore_tty()
{
    if [ -n "$tty_state" ] ; then
        stty "$tty_state" < /dev/tty 2> /dev/null || true
    fi
}
dialog_cleanup()
{
    restore_tty
    if [ "${#dialog_tmp_files[@]}" -gt 0 ] ; then
        rm -f -- "${dialog_tmp_files[@]}"
    fi
}
trap dialog_cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if tty_state=$(stty -g < /dev/tty 2> /dev/null) ; then
    backspace_key=$(tput kbs 2> /dev/null || true)
    if [ "${#backspace_key}" -eq 1 ] ; then
        stty erase "$backspace_key" < /dev/tty 2> /dev/null || true
    fi
fi

dlg()
{
    "${DIALOG[@]}" "$@" 3>&1 1>&2 2>&3
}

rows=$(tput lines 2> /dev/null || echo 24)
cols=$(tput cols 2> /dev/null || echo 80)
case "$rows" in '' | *[!0-9]*) rows=24 ;; esac
case "$cols" in '' | *[!0-9]*) cols=80 ;; esac
if [ "$cols" -lt 20 ] || [ "$rows" -lt 10 ] ; then
    echo "${DIALOG_NAME}: terminal is too small (${cols}x${rows}) ; minimum is 20x10." >&2
    exit 1
fi
COLS=$((cols - 4))
[ "$COLS" -le 92 ] || COLS=92

height()
{
    local h=$1
    [ "$h" -ge 8 ] || h=8
    [ "$h" -le "$((rows - 2))" ] || h=$((rows - 2))
    printf %s "$h"
}

# abort exits the script, so only call it from the top level. A helper that
# runs inside $(...) returns non-zero instead, and its caller does || abort.
abort()
{
    dlg --msgbox "${ACTION_VERB:-Launch} cancelled. Nothing was run." 7 "$COLS" || true
    exit 0
}

input()
{
    local value
    value=$(dlg --inputbox "$1" "$(height 9)" "$COLS" "$2") || return $?
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf %s "$value"
}

input_required()
{
    local prompt=$1 default=$2 message=$3 value
    while : ; do
        value=$(input "$prompt" "$default") || return 1
        if [ -n "$value" ] ; then
            printf %s "$value"
            return 0
        fi
        bad "$message" || true
    done
}

yesno()
{
    local a=()
    local status
    [ "$2" != no ] || a+=(--defaultno)
    dlg "${a[@]}" --yesno "$1" "$(height 10)" "$COLS" && return 0
    status=$?
    [ "$status" -eq 1 ] && return 1
    abort
}

radio()
{
    local title=$1
    shift
    dlg --radiolist "$title" "$(height 16)" "$COLS" 8 "$@"
}

checklist()
{
    local title=$1
    shift
    dlg --separate-output --checklist "$title" "$(height 18)" "$COLS" 10 "$@"
}

say()
{
    dlg --msgbox "$1" "$(height "$2")" "$COLS" || true
}

bad()
{
    say "Invalid input:\n\n$1" 9
    return 1
}

quote()
{
    printf "'%s'" "${1//\'/\'\\\'\'}"
}

emit_runtime_path_exports()
{
    local name value
    for name in VAULT_PASSWORD_FILE OVFTOOL_INSTALL_DIR OVFTOOL_ARCHIVE \
        OPENVDDK_INSTALL_DIR OPENVDDK_ARCHIVE ; do
        value=${!name:-}
        [ -n "$value" ] || continue
        printf 'export %s=%s\n' "$name" "$(quote "$(anchor_path "$value")")"
    done
}

json_list()
{
    python3 -c 'import json,sys ; print(json.dumps([x.strip() for x in sys.argv[1].split(",") if x.strip()],separators=(",",":")))' "$1"
}

json_string_array()
{
    python3 -c '
import json
import sys
try:
    values = json.loads(sys.argv[1])
except json.JSONDecodeError as error:
    raise SystemExit(str(error))
if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
    raise SystemExit("expected a JSON array of strings")
print(json.dumps(values, separators=(",", ":")))
' "$1"
}

json_lines_array()
{
    python3 -c 'import json,sys ; print(json.dumps([line for line in sys.stdin.read().splitlines() if line],separators=(",",":")))'
}

# Run bin/SCRIPT [PROJECT] ARGS... --json and print its output, or return 1
# when the script is missing, fails, times out, or prints nothing, so the
# caller falls back to manual entry. PROJECT may be empty for a single-entry
# vault (the facts script auto-selects). stdin is /dev/null so a missing vault
# password fails fast instead of prompting inside the dialog.
project_facts_json()
{
    local script=$script_dir/$1 project=$2 facts args=()
    shift 2
    [ -x "$script" ] || return 1
    [ -n "$project" ] && args+=("$project")
    args+=("$@" --json)
    if command -v timeout > /dev/null 2>&1 ; then
        facts=$(timeout 60 "$script" "${args[@]}" < /dev/null 2> /dev/null) || return 1
    else
        facts=$("$script" "${args[@]}" < /dev/null 2> /dev/null) || return 1
    fi
    [ -n "$facts" ] || return 1
    printf '%s\n' "$facts"
}

# Single-select picker over a facts section, with manual fallback. Prints the
# chosen value. LOADER is called as LOADER PROJECT FLAG KIND CURRENT EXTRA...
# and prints tag\item\status lines. _other is first so a known value can be
# typed without scrolling a long list ; a failed lookup goes straight to
# manual entry.
pick_from_facts()
{
    local loader=$1 title=$2 project=$3 flag=$4 kind=$5 current=$6 default=$7 prompt=$8
    shift 8
    local choices args=() tag label state
    [ -n "$current" ] || current=$default
    choices=$("$loader" "$project" "$flag" "$kind" "$current" "$@") || choices=""
    if [ -z "$choices" ] ; then
        say "Could not list ${kind} for '${project:-auto-select}'.\\n\\nEnter the value manually instead." 9 || true
        input "$prompt" "$current" && return
        return 1
    fi
    args=(_other "Type manually (skip the list)" OFF)
    while IFS=$'\t' read -r tag label state ; do
        [ -n "$tag" ] || continue
        args+=("$tag" "$label" "$state")
    done <<< "$choices"
    tag=$(radio "$title\\n(Select Type manually to enter a known value.)" "${args[@]}") || return 1
    if [ "$tag" = _other ] ; then
        input "$prompt" "$current" && return
        return 1
    fi
    printf %s "$tag"
}

# Write the generated command to FILE: the runtime path exports, one quoted
# export per NAME=VALUE pair (in order), then bin/WRAPPER.
write_command()
{
    local file=$1 wrapper=$2 pair
    shift 2
    {
        printf '#!/bin/bash\n'
        emit_runtime_path_exports
        for pair in "$@" ; do
            printf 'export %s=%s\n' "${pair%%=*}" "$(quote "${pair#*=}")"
        done
        printf '%s\n' "$(quote "$script_dir/$wrapper")"
    } > "$file"
    chmod +x "$file"
}

require_nonempty()
{
    local value=$1 message=$2
    [ -n "$value" ] || bad "$message" || abort
}

tristate()
{
    local title=$1 current=${2:-} picked
    local auto=OFF force_true=OFF force_false=OFF
    case "$current" in
        true) force_true=ON ;;
        false) force_false=ON ;;
        *) auto=ON ;;
    esac
    picked=$(radio "$title" \
        auto "Use the vault's default policy" "$auto" \
        true "Force true" "$force_true" \
        false "Force false" "$force_false") || return 1
    [ "$picked" != auto ] && printf %s "$picked" || printf %s ""
}

choose_vm()
{
    local platform=$1 label=$2 target_project=${3:-} id name detail picked state
    local choices=()
    local default_selected=0
    local -A names_by_id=()
    while IFS=$'\t' read -r id name detail ; do
        [ -n "$id" ] || continue
        state=OFF
        if [ -n "${MIGRATION_ID:-}" ] && [ "$id" = "$MIGRATION_ID" ] ; then
            state=ON
            default_selected=1
        elif [ -z "${MIGRATION_ID:-}" ] && [ "$default_selected" -eq 0 ] ; then
            state=ON
            default_selected=1
        fi
        names_by_id["$id"]=$name
        choices+=("$id" "$name — $detail" "$state")
    done < <(
        python3 -c 'import json,sys,datetime,os
def project_values(row, platform):
    fields={"aws":("aws_project","aws_account_id"),"azure":("azure_subscription_id",),
            "gcp":("gcp_project",),"openstack":("openstack_project","openstack_project_id")}
    return {str(row.get(field) or "") for field in fields.get(platform, ())}
def when(v):
    try:
        d=datetime.datetime.fromisoformat(v.replace("Z","+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
    except Exception:
        return datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
try: rows=json.load(open(os.path.join(os.environ["MIGRATE_V2V_CATALOG_DIR"],"migration-catalog.json"))).get("migrations",[])
except Exception: rows=[]
selected=[]
project_selected=[]
for row in rows:
    name=str(row.get("vm_name") or "")
    run_id=str(row.get("clone_name") or "")
    stamp=row.get("migrated_at") or ""
    if not name or not run_id or row.get("target_platform")!=sys.argv[1] or row.get("status")!="completed":
        continue
    region={"aws":row.get("aws_region"),"azure":row.get("azure_location"),
            "gcp":row.get("gcp_import_location"),"openstack":row.get("openstack_region")}.get(sys.argv[1]) or "region unknown"
    source=row.get("source_vcenter_key") or "source vCenter unknown"
    project=" / ".join(sorted(value for value in project_values(row, sys.argv[1]) if value)) or "project unknown"
    detail=" / ".join((source, project, str(region), stamp[:10] or "undated"))
    item=(when(stamp),run_id,name,detail)
    selected.append(item)
    if sys.argv[2] and sys.argv[2] in project_values(row, sys.argv[1]):
        project_selected.append(item)
if project_selected:
    selected=project_selected
clean=lambda value:str(value).replace("\t"," ").replace("\n"," ")
for _,run_id,name,detail in sorted(selected, reverse=True):
    print("%s\t%s\t%s" % tuple(map(clean,(run_id,name,detail))))' "$platform" "$target_project"
    )
    if [ ${#choices[@]} -eq 0 ] ; then
        say "No completed ${label} migrations for ${target_project:-the selected project} in $MIGRATE_V2V_CATALOG_DIR/migration-catalog.json." 10 || true
        VM_NAME=$(input "VM name (as recorded in the migration catalog):" "") || return 1
        MIGRATION_ID=""
        return 0
    fi
    choices+=("_other" "Enter a VM name and use its newest matching migration" OFF)
    picked=$(dlg --radiolist "Which completed ${label} migration should launch?\n(Choose a specific run; newest first.)" "$(height 18)" "$COLS" 8 "${choices[@]}") || return 1
    if [ "$picked" = _other ] ; then
        VM_NAME=$(input "VM name:" "") || return 1
        MIGRATION_ID=""
    else
        VM_NAME=${names_by_id["$picked"]}
        MIGRATION_ID=$picked
    fi
    [ -n "$VM_NAME" ]
}

choose_vm_required()
{
    local platform=$1 label=$2 target_project=${3:-}
    while : ; do
        choose_vm "$platform" "$label" "$target_project" || return 1
        [ -n "${VM_NAME:-}" ] && return 0
        bad "The VM name cannot be empty." || true
    done
}

vault_keys()
{
    local vault=$1 map_name=$2 pass_args=()
    # Same order as edit-vault.sh and ansible-run.sh: VAULT_PASSWORD_FILE
    # (set but missing or empty fails rather than trying another password),
    # then ansible's own ANSIBLE_VAULT_* environment, then ~/.dib-vault-pass.
    if [ -n "${VAULT_PASSWORD_FILE:-}" ] ; then
        [ -r "$VAULT_PASSWORD_FILE" ] && [ -s "$VAULT_PASSWORD_FILE" ] || return 1
        pass_args=(--vault-password-file "$VAULT_PASSWORD_FILE")
    elif [ -z "${ANSIBLE_VAULT_PASSWORD_FILE:-}" ] && [ -z "${ANSIBLE_VAULT_IDENTITY_LIST:-}" ] ; then
        [ -s "$HOME/.dib-vault-pass" ] || return 1
        pass_args=(--vault-password-file "$HOME/.dib-vault-pass")
    fi
    local vault_bin=ansible-vault
    local venv_bin="${DIB7_VENV_BIN:-$HOME/.dib7/bin}"
    [ -x "$venv_bin/ansible-vault" ] && vault_bin="$venv_bin/ansible-vault"
    command -v "$vault_bin" > /dev/null 2>&1 || return 1
    "$vault_bin" view "$vault" ${pass_args[@]+"${pass_args[@]}"} 2> /dev/null < /dev/null |
        python3 -c 'import sys
try:
    import yaml
    data = yaml.safe_load(sys.stdin) or {}
except Exception:
    raise SystemExit(1)
for key in (data.get(sys.argv[1]) or {}):
    print(key)' "$map_name" 2> /dev/null
}

choose_target()
{
    local title=$1 vault=$2 map_name=$3 current=$4 picked
    local choices=()
    local matched=false
    while IFS= read -r name ; do
        if [ -n "$name" ] ; then
            if [ "$name" = "$current" ] ; then
                choices+=("$name" "in ${vault}" ON)
                matched=true
            else
                choices+=("$name" "in ${vault}" OFF)
            fi
        fi
    done < <(vault_keys "$vault" "$map_name" || true)
    if [ ${#choices[@]} -eq 0 ] ; then
        input "$title (blank lets the playbook auto-select):" "$current"
        return
    fi
    [ "$matched" = true ] || [ -n "$current" ] || choices[2]=ON
    choices+=("_auto" "Let the playbook pick a single-entry vault" OFF)
    if [ -n "$current" ] && [ "$matched" = false ] ; then
        choices+=("_other" "Type a different name" ON)
    else
        choices+=("_other" "Type a different name" OFF)
    fi
    picked=$(dlg --radiolist "$title" "$(height 16)" "$COLS" 8 "${choices[@]}") || return 1
    case "$picked" in
        _auto) printf %s "" ;;
        _other) input "$title:" "$current" ;;
        *) printf %s "$picked" ;;
    esac
}

finish()
{
    local file=$1 vm=$2 verb=${3:-launch} saved=""
    if yesno "Review the generated command?\n\nNothing runs yet." yes ; then
        dlg --textbox "$file" "$(height 22)" "$COLS" || true
    fi
    if yesno "Save the command to a file?" no ; then
        while : ; do
            saved=$(input "Save where:" "$orig_pwd/${verb}-${vm//\//_}.sh") || abort
            if [ -z "$saved" ] ; then
                bad "Choose a file path." || true
                continue
            fi
            saved=$(anchor_path "$saved")
            if [ -e "$saved" ] || [ -L "$saved" ] ; then
                bad "The file already exists: $saved" || true
                continue
            fi
            if (set -C; umask 077; cat -- "$file" > "$saved") ; then
                saved=$(realpath -- "$saved")
                chmod +x "$saved"
                rm -f -- "$file"
                dialog_tmp_files=()
                file=$saved
                say "Saved to $saved." 8
                break
            fi
            bad "Could not write $saved." || true
        done
    fi
    if yesno "Run the ${verb} now?" no ; then
        local status=0
        bash "$file" || status=$?
        if [ "$status" -ne 0 ] && [ -z "$saved" ] ; then
            # A failed run is when the operator most needs the command, so do
            # not let the EXIT trap remove it.
            dialog_tmp_files=()
            printf '%s: the %s failed (exit %s). The generated command is kept in %s\nRerun it with: bash %s\n' \
                "${DIALOG_NAME:-launch-dialog}" "$verb" "$status" "$file" "$file" >&2
        fi
        return "$status"
    else
        # Declined: the operator was told where the command is, so keep it.
        dialog_tmp_files=()
        say "The command is in $file.\n\nRun it with:\n  bash $file" 10
    fi
}
