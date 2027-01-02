# OpenStack

[Documentation index](../README.md) · [Project overview](../../README.md)

<!-- markdownlint-disable MD013 -->

Complete [installation](../installation.md) and [access configuration](../configuration.md)
first. [Getting started](../getting-started.md) explains preflight and the shared
migration-to-launch sequence. Run command examples from the repository root.
After cloud resources are removed, see [catalog reconciliation](../operations.md#openstack-catalog-reconciliation).

## Staging CentOS 7 Guests for OpenStack

When CentOS 7 servers with static IP addresses migrate to OpenStack, they may
need staging to reconfigure themselves for DHCP before the migration begins. The
stage-v2v playbook installs a one-time, boot-time reconfigure script to do this.

```bash
bin/stage-v2v.sh -c vcenter.example.com -H my-vm [-a address] [-u ssh_username] [-k ssh_private_key_file]
```

The VM is looked up in vCenter using the credentials in the vSphere vault. The same
vault entry can also supply the guest SSH login (`ssh_username`, `ssh_password`,
`ssh_private_key_file`); see [doc/vaults.md](../vaults.md#vsphere-vault). Windows
guests are detected and skipped, as are VMs that are not CentOS or not reachable
over SSH. `-a` gives an address for VMs whose vCenter name is not in DNS. On CentOS,
`playbooks/templates/stage-v2v.sh.j2` is installed as `/etc/init.d/stage-v2v.sh`
and enabled with `chkconfig`. On first boot on OpenStack (it acts only at start,
not at shutdown) it switches the NIC to DHCP, restarts networking (the legacy
`network` service where it exists, otherwise NetworkManager through `nmcli`, as
on EL8 without network-scripts and on EL9), and disables itself. If the NIC's ifcfg file is missing or cannot
be rewritten, it still disables itself, leaves networking alone, and exits non-zero,
so it never retries on every boot.

## OpenStack Migration

`playbooks/migrate-openstack-vm.yml` exports an OVF package, converts each
VMDK to QCOW2, and uploads each disk as a Glance image. The first disk is the
boot candidate; later disks become data volumes at launch. The next disk can
convert while the current one uploads. Before creating a snapshot, preflight
signs in to the project and lists its images, so bad credentials or a wrong
region stop the run early.
Use `bin/migrate-openstack-vm.sh` or the guided
`bin/migrate-openstack-dialog.sh` as alternatives to the playbook command below.

```bash
./bin/run-playbook.sh playbooks/migrate-openstack-vm.yml \
  -e vm_name=my-vm -e datacenter=Datacenter \
  -e openstack_target_project=my-project-a
```

OpenStack converts the next disk while the current one uploads to Glance,
which costs one extra staged QCOW2 under `migration_run_dir/.conversion-attempt-*`
and hides the shorter of the two steps on every disk after the first.
`openstack_convert_args` (default `['-m', '16', '-W']`) tunes the qemu-img
coroutine count, and `openstack_convert_async_timeout` bounds one conversion.
The arguments can also be a string, for example
`-e openstack_convert_args='-m 8 -W'`: a string that starts with `[` is read as
a YAML list, anything else is split on whitespace.

For large OpenStack migrations, the persistent run directory must have enough
space for the exported OVF disk set plus two temporary QCOW2 files: the disk
being uploaded and the next disk being converted alongside it. No extracted
VMDK copy is created. Set the [artifact root](../configuration.md#artifact-root) to place the
normal run hierarchy on another filesystem, or override one run's complete
directory with `migration_run_dir`:

```bash
./bin/run-playbook.sh playbooks/migrate-openstack-vm.yml \
  -e vm_name=my-large-vm \
  -e migration_run_dir=/mnt/migration-storage/my-large-vm-run
```

## Datastore-Direct Migration to OpenStack

`playbooks/migrate-openstack-vm-vddk.yml` migrates a running VM to OpenStack
without cloning it and without an OVF export: it takes a snapshot (quiesced by
default), then streams each frozen disk from the datastore, converts it to QCOW2, and uploads it
to Glance. It writes the same catalog entries as the OVF method. Disks are read
through VixDiskLib (nbdkit's `vddk` plugin) when it is installed, and otherwise
from vCenter's `/folder` endpoint (nbdkit's `curl` plugin). Install the `vddk`
backend: curl is about four times slower (it reads every byte of each flat disk
file, empty space included, which matters most for large thin disks), needs
flat disks with no existing snapshots, and cannot read a powered-on VM on VMFS,
whose disks ESXi locks. On a slow upload
link, `COMPRESS=true` compresses the QCOW2 images as they are written, which
cut the upload by more than half in testing. `GUEST_CONVERT=true` runs
`virt-v2v-in-place` on the disks first (virtio drivers, VMware tools removal,
and for Windows RDP enabled for every firewall profile), which Windows guests need (`VIRTIO_WIN=<virtio-win ISO or directory>`; see
[doc/windows.md](../windows.md)); it
converts every disk before uploading any. See
[doc/datastore-direct.md](../datastore-direct.md#guest-conversion-virt-v2v-in-place).
When `GUEST_CONVERT=true`, the OpenStack play installs Ubuntu's `virt-v2v` and
`libguestfs-tools` packages if needed, then builds a fixed libguestfs appliance
under `$ARTIFACT_ROOT/libguestfs-appliance`. A Windows conversion also installs
`rhsrvany` and downloads Fedora's stable virtio-win ISO on demand to
`$ARTIFACT_ROOT/web-inputs/virtio-win.iso`; set `VIRTIO_WIN` to use an existing
ISO or unpacked driver directory instead. The host needs sudo for missing
system packages. The supplied project image includes the migration and launch
code and required runtime packages; Compose runs it as the host UID without
package-install privileges. Keep the artifact root writable and shared with
the container for outputs and downloaded tools. The container unpacks its
compressed libguestfs appliance under `/tmp` at startup; a host run builds its
appliance under the artifact root.

```bash
VM_NAME=my-vm VSPHERE_TARGET_VCENTER=my-vcenter ./bin/migrate-openstack-vm-vddk.sh
COMPRESS=true VM_NAME=my-vm ./bin/migrate-openstack-vm-vddk.sh      # slow upload link
BACKEND=curl VM_NAME=my-vm ./bin/migrate-openstack-vm-vddk.sh       # force the fallback
```

For the guided datastore-direct route, use `bin/migrate-openstack-vddk-dialog.sh`.

It refuses independent, shared, raw-mapped, and encrypted disks before creating
a snapshot. Changed Block Tracking is not required. The controller host must be
Linux: the stream bookkeeping reads `/proc` and relies on POSIX signals. See
[doc/datastore-direct.md](../datastore-direct.md) for how it works, installing
the `vddk` backend, the limits, and what was tested.

Datastore-direct failure handling and resume have been tested against a real
vCenter for both of its targets, OpenStack and Azure, with both backends and
for a multi-disk run that failed part way through its uploads. See
[Resume and Discard](../operations.md#resume-and-discard) and the guide's tested section.

## OpenStack Launch

`playbooks/launch-openstack-instance.yml` creates a Nova server from the
latest completed migration in the selected project and region. It boots from
the first image and creates Cinder volumes for the remaining disks. If the
server comes up but its deployment-catalog entry cannot be appended, the run
fails without deleting the server: it saves the entry as
`$ARTIFACT_ROOT/openstack-deployment-entry-<server-id>.json` and prints the
`bin/append-deployment-catalog.py` command that records it (or the
`openstack server delete` command, if you would rather remove the server).

```bash
./bin/run-playbook.sh playbooks/launch-openstack-instance.yml \
  -e vm_name=my-vm \
  -e openstack_target_project=my-project-a \
  -e 'openstack_flavor=<available-flavor>' \
  -e openstack_network=Ext-Net \
  -e openstack_key_name=my-keypair \
  -e openstack_security_groups='["default","ssh"]' \
  -e openstack_auto_ip=true \
  -e openstack_dhcp_user_data=false
```

## OpenStack Launch Networking

When the server has a public address (a floating IP, or one from a provider
network such as `Ext-Net`), the launch warns if one of its security groups
admits SSH (RDP for a Windows guest) from `0.0.0.0/0`: the migrated guest keeps
its source credentials.

Copy-paste commands for every DHCP / fixed-IP and MAC / no-MAC combination live
in [examples/README.md](../../examples/README.md#openstack-launch-matrix). This
section explains the knobs; the examples file is the cheat sheet.

The following networking and user-data options apply only to
`playbooks/launch-openstack-instance.yml`,
`bin/launch-openstack-instance.sh`, and the interactive
`bin/launch-openstack-dialog.sh`. AWS, Azure, and GCP launches do not use
`openstack_auto_ip`, `openstack_dhcp_user_data`, or the OpenStack user-data
files described below.

Resource names are resolved to UUIDs before launch and must match exactly one
visible resource. If a name is duplicated or the cloud exposes inconsistent
results, the launch fails with candidate IDs. For deterministic launches,
provide `openstack_network_id` and
`openstack_security_group_ids` directly. The wrapper exposes these as
`OS_NETWORK_ID` and
`OS_SECURITY_GROUP_IDS_JSON`. `openstack_network_id` alone is enough; the
`Ext-Net` default for `openstack_network` is then not looked up. For several
NICs, `openstack_nics` (wrapper: `OS_NICS_JSON`) takes precedence over both
single-network settings, which are ignored with a note, so they need not be
cleared.

When the migration being launched recorded more than one source NIC
(`artifact_manifest.source_mac_addresses` has two or more entries), the dialog
and the web form show the NIC count and source MACs and ask whether to create
that many NICs, with "Yes" preselected. Yes asks for a network per NIC (each
may differ) and builds `openstack_nics` from the answers; fixed IPs and manual
MACs must then list one entry per NIC. No keeps the single-NIC flow. Older
catalog rows without MAC metadata skip the question. In the web form, use
**Update choices** after selecting a different migration run. Which NIC an
automatic floating IP attaches to is left to the OpenStack SDK.

The launch refuses an `instance_name` (default: the VM name) that an existing
server in the project already uses, before creating anything. If a later step
fails, it deletes what that attempt created: the server first, then the
pre-created ports and the data volumes.

To see which names and IDs a project can use, run
`./bin/openstack-project-facts.py <project>`. It lists the images, flavors,
security groups, networks, and keypairs that project can use, filtered to the
authenticated project even when the account is an admin. `<project>` is a
vault key, `project_name`, or `project_id` from the OpenStack vault. You
can leave it out when the vault has one project or `OS_*` credentials are
already set; `--cloud <name>` uses a `clouds.yaml` entry instead (that entry
picks the project, so a `<project>` given with it is ignored with a warning),
and `--json` prints machine-readable output. External networks are listed
only when open to the project: where the `access_as_external` RBAC policies
are visible, one with policies must have one for this project or `*`.
Keypairs belong to the OpenStack user, not the project, so the keypair list is
the authenticated user's.

Flavors are listed when enabled and either public or private with access
granted to the project, smallest first. The `FITS` column says whether one more
server of that flavor fits the project's remaining instance, core, and RAM
quota. Run `./bin/openstack-project-facts.py <project> --flavors` to see only
the flavors; `--security-groups`, `--networks`, `--keypairs`, and `--quotas`
narrow to those sections instead, and can be combined.

The same script ends with the project's quotas as `used/total` for compute
(instances, cores, RAM, server groups), volumes (count, GB, snapshots,
backups, and any per-volume-type limit), and network (floating IPs, networks,
subnets, ports, routers, security groups and rules). A quota is flagged `LOW`
at 80% used (`--warn-percent N` changes that), `FULL` at its limit, and
`none allowed` when the limit is 0. After a deployment, run
`./bin/openstack-project-facts.py <project> --quotas` to see only the quotas.

For interactive access to a launched OpenStack VM, provide an OpenStack
keypair and a security group that permits TCP/22. `openstack_auto_ip`
(passed through to `openstack.cloud.server: auto_ip`) asks the cloud to give
the server a public address however it does that (typically by allocating
and attaching a floating IP). It defaults to `false` in the playbook
(private/network address only); the wrapper defaults it to `true`, and
exposes the setting as `OS_AUTO_IP`. The guest image must have cloud-init
(or another image-initialization agent) installed and enabled for Nova's
keypair injection to add the public key; otherwise use credentials already
present in the source VM. The launch wrapper reads `OS_FLAVOR`, `OS_KEY_NAME`,
`OS_SECURITY_GROUPS_JSON`, and the explicit ID variables above. `OS_KEY_NAME`
defaults to a keypair named `cloud`, which must exist for the authenticated
OpenStack user; set it to the keypair you use. Set it to an empty value to
omit keypair injection. In that case, the image or user-data must already
provide a way to access the guest.

For a guided launch, run `./bin/launch-openstack-dialog.sh`. It collects
the same common wrapper settings, shows the generated shell command, and can
save or run it after confirmation. In that interface, choosing static
addressing automatically sets `OS_AUTO_IP=false` and skips the
floating-IP question. The playbook and environment-variable wrapper still
allow fixed and floating addresses together when that is intentionally needed.

Cloud-init must be installed and enabled in the migrated guest before
launch. A `network:` block in ordinary cloud-init user-data does not
reconfigure the guest network ([cloud-init network configuration docs](https://docs.cloud-init.io/en/latest/reference/network-config.html)). OpenStack network metadata is supplied through
the metadata service or config drive, so use `openstack_config_drive=true`
when the metadata service is unavailable. The configured OpenStack network
must provide DHCP, and the guest's cloud-init datasource must be enabled to
consume that metadata.

The playbook still supports custom cloud-init user-data for other
initialization tasks. Set exactly one of:

- `-e openstack_user_data_file=path/to/cloud-config.yml` for your own file;
- `-e openstack_user_data='#cloud-config ...'` for inline content.

The two explicit sources are mutually exclusive. `openstack_dhcp_user_data`
is a deprecated compatibility option that attaches the historical `network:`
sample as ordinary user-data. Cloud-init does not apply network configuration
from user-data, so leave this option false and configure DHCP through Neutron
and the instance network metadata/configuration instead. The launch dialog and
the web controller no longer offer it; `bin/launch-openstack-instance.sh`
still accepts `OS_DHCP_USER_DATA=true` for existing scripts and prints a
deprecation warning.

Recommended launch shape when using config-drive network metadata:

```bash
./bin/run-playbook.sh playbooks/launch-openstack-instance.yml \
  -e vm_name=my-vm \
  -e openstack_flavor=m1.medium \
  -e 'openstack_network_id=<network-uuid>' \
  -e openstack_security_group_ids='["<security-group-uuid>"]' \
  -e openstack_key_name=my-keypair \
  -e openstack_auto_ip=true \
  -e openstack_dhcp_user_data=false \
  -e openstack_config_drive=true
```

For a launch that must not send user-data, set
`-e openstack_dhcp_user_data=false` and leave
`openstack_user_data` and `openstack_user_data_file` unset.

The wrapper exposes the same user-data and config-drive knobs via
`OS_DHCP_USER_DATA`, `OS_USER_DATA_FILE`,
`OS_USER_DATA`, and `OS_CONFIG_DRIVE`.

MAC preservation is opt-in. Set `openstack_preserve_mac=true` to create
Neutron ports using the source VMware MAC addresses recorded in the
migration manifest. The source MAC must be free on the target network,
and the launch must have permission to create ports with explicit MAC
addresses. Supply security-group names through `openstack_security_groups`
(or `OS_SECURITY_GROUPS_JSON`); the launcher resolves unambiguous names to
IDs before creating the ports. UUIDs can also be supplied directly through
`openstack_security_group_ids` or `OS_SECURITY_GROUP_IDS_JSON`. When MACs
or fixed IPs are requested, at least one security group must be supplied
because the group is applied while the port is created. The source VM should
be powered off, or otherwise absent from the target L2 domain, before its MAC
is reused. The wrapper exposes this as `OS_PRESERVE_MAC=true`. An optional
`openstack_mac_addresses` list (or `OS_MAC_ADDRESSES_JSON`) can override the
catalog MACs when an operator needs to provide replacement values. This is
also useful for launches from older migration catalog entries that do not
yet contain source MAC metadata; a new migration run is otherwise required.

For example:

```bash
VM_NAME=my-vm \
  OS_FLAVOR=m1.medium \
  OS_PRESERVE_MAC=true \
  OS_MAC_ADDRESSES_JSON='["00:50:56:aa:bb:cc"]' \
  ./bin/launch-openstack-instance.sh
```

Fixed IPs are independent of MAC preservation. Set `openstack_fixed_ips` to one
IP per NIC to create ports with requested fixed addresses; Neutron will still
choose the MAC unless `openstack_preserve_mac=true` is also set. The requested
fixed IP must be available on the selected network and is not discovered
automatically from the VMware guest. The wrapper accepts fixed IPs through
`OS_FIXED_IPS_JSON`; set `OS_AUTO_IP=false` when no floating IP is wanted:

```bash
VM_NAME=my-vm \
  OS_FLAVOR=m1.medium \
  OS_PRESERVE_MAC=true \
  OS_MAC_ADDRESSES_JSON='["00:50:56:aa:bb:cc"]' \
  OS_AUTO_IP=false \
  OS_FIXED_IPS_JSON='["192.0.2.25"]' \
  ./bin/launch-openstack-instance.sh
```

See [examples/README.md](../../examples/README.md#openstack-launch-matrix) for the
full matrix (DHCP-only, fixed-IP-only, multi-NIC, config-drive, and cleanup).
