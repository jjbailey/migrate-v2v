#!/bin/bash
# container-entrypoint.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

set -eu

# The appliance is extracted into a scratch directory and moved into place only
# once tar has finished, and a marker is written last. A container killed
# mid-extract (OOM, stop timeout) keeps /tmp across a restart; without this, the
# next start would find README.fixed, which tar may write before the large root
# image, and run libguestfs on a truncated appliance.
baked_appliance_path=/tmp/libguestfs-appliance
appliance_marker="$baked_appliance_path/.extracted"
if [ "${LIBGUESTFS_PATH:-$baked_appliance_path}" = "$baked_appliance_path" ] \
    && [ ! -e "$appliance_marker" ]; then
    rm -rf "$baked_appliance_path" "$baked_appliance_path".partial.*
    staging=$(mktemp -d "$baked_appliance_path.partial.XXXXXX")
    tar --extract --xz --file /opt/libguestfs-appliance.tar.xz \
        --directory "$staging"
    chmod 0755 "$staging"
    mv "$staging" "$baked_appliance_path"
    : > "$appliance_marker"
fi

exec "$@"
