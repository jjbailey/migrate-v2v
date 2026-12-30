#!/bin/bash
# examples/compose-v2v.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

# this is an example script for first-time docker web site setup.
# have a vault password ready.
# have a password for the operator ready (at least 12 characters).
#
# usage: examples/compose-v2v.sh   (from any directory, on a terminal)
#   you are prompted for the vault password. Prefer the prompt: a password
#   typed as VAULT_PASSWORD=... on the command line lands in shell history.
#   VAULT_PASSWORD from the environment is still honored for automation that
#   sets it without a command line (a secret store, an exported variable).
# refuses to overwrite ~/.dib-vault-pass or web/.env if they exist;
# set FORCE=1 to overwrite them.
#
# this is a LAN install: by default it detects the host IPv4 address and sets
# WEB_ADDRESS to it. Set WEB_ADDRESS to override detection; either way it uses
# web/compose.lan.yaml.
# it creates the artifact root (ARTIFACT_ROOT, default /work/migrate-v2v)
# owned by the invoking user and sets HOST_UID/HOST_GID from that user.
# the encrypted vaults must already be in $ARTIFACT_ROOT/vaults.

set -euo pipefail

die()
{
    echo "ERROR: $*" >&2
    exit 1
}

# run from the repository root, wherever the checkout lives and wherever the
# script is invoked from
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." || die "cannot find the repository root"

for cmd in docker ip awk python3 sed sudo ; do
    command -v "$cmd" > /dev/null || die "required command not found: $cmd"
done
[ -f web/.env.example ] || die "web/.env.example not found in $PWD"

VAULT_PASS_FILE=$HOME/.dib-vault-pass
if [ "${FORCE:-}" != 1 ] ; then
    for f in "$VAULT_PASS_FILE" web/.env ; do
        [ ! -e "$f" ] || die "$f already exists; remove it or rerun with FORCE=1 to overwrite"
    done
fi

ARTIFACT_ROOT=${ARTIFACT_ROOT:-/work/migrate-v2v}
case "$ARTIFACT_ROOT" in
    /*) ;;
    *) ARTIFACT_ROOT="$PWD/$ARTIFACT_ROOT" ;;
esac

# Test the vault password against the vaults already in place, so a typo shows
# up here and not in a migration. Asks again if somebody is there to answer.
check_vault_password()
{
    local rc=0 tries=3
    while true ; do
        printf '%s\n' "$VAULT_PASSWORD" |
            python3 examples/check-vault-password.py "$ARTIFACT_ROOT/vaults" || rc=$?
        [ "$rc" -eq 3 ] || return 0
        rc=0
        tries=$((tries - 1))
        if [ ! -t 0 ] || [ "$tries" -eq 0 ] ; then
            die "that vault password does not open the vaults in $ARTIFACT_ROOT/vaults; nothing was changed"
        fi
        echo "That password does not open the vaults in $ARTIFACT_ROOT/vaults. Try again." >&2
        read -r -s -p "Vault password: " VAULT_PASSWORD
        echo
    done
}

# Avoid tracing the vault password if the caller invoked this script with -x.
TRACE_WAS_ON=0
case $- in
    *x*) TRACE_WAS_ON=1; set +x ;;
esac

# the vault password must be set and non-empty; prompt if we can, else fail
if [ -z "${VAULT_PASSWORD:-}" ] ; then
    if [ -t 0 ] ; then
        read -r -s -p "Vault password: " VAULT_PASSWORD
        echo
    fi
    [ -n "${VAULT_PASSWORD:-}" ] || die "VAULT_PASSWORD is empty or unset"
fi
check_vault_password

# write the password file privately from the start (no window where it is
# world-readable); printf avoids echo's option/escape handling
(
    umask 077
    printf '%s\n' "$VAULT_PASSWORD" > "$VAULT_PASS_FILE"
)
chmod 600 "$VAULT_PASS_FILE"
unset VAULT_PASSWORD
if [ "$TRACE_WAS_ON" = 1 ] ; then
    set -x
fi

sudo install -d -o "$(id -u)" -g "$(id -g)" -m 0750 "$ARTIFACT_ROOT"
# The vaults hold encrypted credentials; keep the directory private to the
# container user, as bin/edit-vault.sh does when it creates it.
install -d -m 0700 "$ARTIFACT_ROOT/vaults"
[ -n "$(ls -A "$ARTIFACT_ROOT/vaults")" ] ||
    echo "WARNING: $ARTIFACT_ROOT/vaults is empty; copy the encrypted vaults there" >&2

sed_replacement()
{
    printf '%s' "$1" | sed 's/[\\&|]/\\&/g'
}
VAULT_PASS_FILE_SED=$(sed_replacement "$VAULT_PASS_FILE")
ARTIFACT_ROOT_SED=$(sed_replacement "$ARTIFACT_ROOT")
sed -e "s|^\(VAULT_PASSWORD_FILE_HOST\)=.*|\1=$VAULT_PASS_FILE_SED|" \
    -e "s|^\(ARTIFACT_ROOT_HOST\)=.*|\1=$ARTIFACT_ROOT_SED|" \
    -e "s/^\(HOST_UID\)=.*/\1=$(id -u)/" \
    -e "s/^\(HOST_GID\)=.*/\1=$(id -g)/" \
    web/.env.example > web/.env
chmod 600 web/.env

WEB_ADDRESS=${WEB_ADDRESS:-$(ip -4 route get 1.1.1.1 2> /dev/null |
    awk '{for (i = 1; i <= NF; i++) if ($i == "src") {print $(i + 1); exit}}' || true)}
[ -n "$WEB_ADDRESS" ] || die "could not determine this host's IPv4 address; set WEB_ADDRESS and rerun"
if ! ip -4 -o addr show | awk -v wanted="$WEB_ADDRESS" '{split($4, cidr, "/"); if (cidr[1] == wanted) found = 1} END {exit !found}'; then
    die "WEB_ADDRESS=$WEB_ADDRESS is not assigned to this host"
fi
sed -i "s/^\(WEB_ADDRESS\)=.*/\1=$WEB_ADDRESS/" web/.env

compose=(sudo docker compose --env-file web/.env -f web/compose.yaml)
compose_lan=("${compose[@]}" -f web/compose.lan.yaml)

"${compose[@]}" build controller

add_operator=("${compose_lan[@]}" run --rm --no-deps controller
    python3 web/app.py user add operator)
start_web=("${compose_lan[@]}" up -d)

# The image is built by now, so a mistyped password must not end the setup.
# Without a terminal there is nobody to ask again.
tries=1
[ ! -t 0 ] || tries=3
echo "Choose a password for the web user 'operator': at least 12 characters, typed twice."
while true ; do
    rc=0
    "${add_operator[@]}" || rc=$?
    [ "$rc" -ne 0 ] || break
    tries=$((tries - 1))
    # 1 is the app refusing the password; anything else (130 is Ctrl-C) is not.
    if [ "$rc" -ne 1 ] || [ "$tries" -eq 0 ] ; then
        {
            echo "The operator account was not added, so the web server was not started."
            echo "The image is built and the settings are saved. To finish, run:"
            printf '  cd %q\n' "$PWD"
            printf '  %s\n' "${add_operator[*]}" "${start_web[*]}"
        } >&2
        die "setup is not complete"
    fi
    echo "Try again." >&2
done

"${start_web[@]}"

echo "Done. WEB_ADDRESS=$WEB_ADDRESS (see web/.env)"
