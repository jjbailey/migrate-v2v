# Configuration

[Documentation index](README.md) · [Project overview](../README.md)

<!-- markdownlint-disable MD013 -->

Choose the artifact root before installing the controller or creating vaults.
For credential creation, password lookup, and per-provider layouts, see
[Vaults](vaults.md).

## Artifact Root

All control-host data lives under one artifact root, `/work/migrate-v2v` by
default. Choose its location, with room for the largest exported disk set,
before setup. Moving it later also means moving the vaults, catalogs,
controller state, and every run you may still need to resume.

The root is owned by the account that runs the controller. Use that same
account for wrappers, dialogs, and playbooks so each entry point can read and
resume the others' runs. `examples/controller-v2v.sh` creates the root with
mode `0750` and configures the service to use that account.

| Path under the artifact root   | Contents                                                     | Override                                      |
| ------------------------------ | ------------------------------------------------------------ | --------------------------------------------- |
| `<target>/<vm-name>/<run-id>/` | migration run directories and exported disks                 | `-e migration_run_dir=`                       |
| `vaults/`                      | encrypted vaults                                             | `MIGRATE_V2V_VAULT_DIR`                       |
| `catalogs/`                    | migration and deployment catalogs                            | `MIGRATE_V2V_CATALOG_DIR`                     |
| `tools/`                       | OVF Tool, nbdkit VDDK plugin, OpenVDDK, and Google Cloud CLI | `OVFTOOL_INSTALL_DIR`, `OPENVDDK_INSTALL_DIR` |
| `libguestfs-appliance/`        | fixed appliance for datastore-direct OpenStack conversions   | `LIBGUESTFS_PATH`                             |
| `web-state/`, `web-inputs/`    | web controller accounts, jobs, and inputs                    | `WEB_STATE_DIR`, `WEB_INPUT_DIR`              |

A run directory looks like `/work/migrate-v2v/openstack/my-vm/<run-id>/`.
Override variables are only for keeping one directory outside the root;
normally you leave them unset.

Exporting `ARTIFACT_ROOT` in the shell profile of the account that owns the
directory covers every command-line entry point. The web controller instead
reads it from its systemd unit's `Environment=ARTIFACT_ROOT=` line, which
`controller-v2v.sh` writes. Per entry point:

| Started with                                         | How to change the artifact root                                                                                                                   |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bin/migrate-*-vm*.sh` wrappers                      | `ARTIFACT_ROOT=/mnt/migration-storage ./bin/migrate-openstack-vm.sh ...`                                                                          |
| `bin/*-dialog.sh` front ends                         | export `ARTIFACT_ROOT` before starting the dialog; the generated script records it as an `export ARTIFACT_ROOT=...` line, which you can also edit |
| `bin/run-playbook.sh` or `ansible-playbook` directly | export `ARTIFACT_ROOT`, or pass `-e artifact_root=/mnt/migration-storage`, which applies to that playbook run only                                |
| One run only, at an exact path                       | `-e migration_run_dir=/mnt/migration-storage/my-vm-run` (replaces the whole `<root>/<target>/<vm>/<run-id>` path)                                 |

The examples below run a migration, which also needs the vCenter and target
credentials from the vaults. Those are set up under
[Configure Access](#configure-access), which follows this section; the
examples are shown here only for where the data goes.

```bash
# Every run of this wrapper goes under /mnt/migration-storage/openstack/...
export ARTIFACT_ROOT=/mnt/migration-storage
./bin/migrate-openstack-vm.sh -e vm_name=my-vm -e openstack_target_project=my-project

# The same, calling the playbook directly
./bin/run-playbook.sh playbooks/migrate-openstack-vm.yml \
  -e vm_name=my-vm -e openstack_target_project=my-project \
  -e artifact_root=/mnt/migration-storage
```

Notes:

- The directory is owned by the account that runs the web controller (the
  `User=` in `migrate-v2v-web.service`). Run wrappers, dialogs, and playbooks
  as that same account so command-line runs and web jobs can read and resume
  each other's runs. Running them as root or another user leaves files the web
  controller cannot use. It needs room for the largest exported disk set (see
  [OpenStack Migration](providers/openstack.md#openstack-migration)). The playbooks create it on
  first use, owned by whoever runs them; to set the owner explicitly, create it
  yourself:

  ```bash
  sudo install -d -o "$(id -un)" -g "$(id -g)" -m 0750 "$ARTIFACT_ROOT"
  ```

- A relative `ARTIFACT_ROOT` given to a wrapper is resolved against the
  directory you ran the wrapper from, not the repository.

- `-e artifact_root=` moves everything that playbook run reads and writes,
  including its vaults, catalogs, and tools. The `bin/` Python tools, such as
  the catalog reconcilers, cannot see it, so export `ARTIFACT_ROOT` instead
  when they must find the same data.

- If an older checkout used a non-default `ARTIFACT_ROOT` only for run
  directories and kept vaults and catalogs in `/work/migrate-v2v`, those now
  resolve under the new root. Move them there, or set `MIGRATE_V2V_VAULT_DIR`
  and `MIGRATE_V2V_CATALOG_DIR` to their current locations.

- Resume (`resume_run_id`) and discard (`discard_failed_artifacts`,
  `DISCARD_RUN_ID`) look for the run under the current artifact root, so use
  the same `ARTIFACT_ROOT` / `artifact_root` (or the same `migration_run_dir`)
  as the original run. If you change the root between attempts, move the
  existing `<target>/<vm-name>/<run-id>` tree to the new root first.

- In a container, bind-mount the chosen root at the same path inside the
  container so resume finds the runs from either side.

- To back up the control host, or to move it to another host, keep these
  together:
  - `vaults/` and the vault password file (`~/.dib-vault-pass` or
    `VAULT_PASSWORD_FILE`), which is not under the artifact root;
  - `catalogs/`, the record of migrated images and launched instances that
    launches, reconciles and image deletion work from;
  - `.migration-runs/`, which records each run's ownership and state;
  - `web-state/` (`users.json`, `session.key`, `session-generations.json`
    and `jobs.sqlite3`): web accounts, sessions, and job history with logs.

  A `<target>/<vm-name>/<run-id>/` run directory matters only while you may
  still resume or discard that run, and it can be large. `tools/` and
  `libguestfs-appliance/` are reinstalled or rebuilt when a run needs them,
  and `web-inputs/` holds files you supplied and the downloaded virtio-win ISO.
  Restore everything at the same path under the same owning account (see the
  first note).

## Configure Access

Set up the vCenter and destination cloud accounts before running a migration.
The encrypted vaults hold credentials; the privilege lists describe what
those accounts must be allowed to do.

## Required Privileges

These playbooks do not create accounts or grant access. Credentials in the
vaults under `/work/migrate-v2v/vaults/` by default must already be allowed to
do what that stage needs. The lists below describe the operations the playbooks
perform, as a starting point for your administrator; they are not a tested
minimal policy, so tighten or adjust them for your environment. Migration
and launch can use different credentials, and the AWS bootstrap is a one-time
administrative step.

- **vCenter** (`vcenter_username`): read access to the inventory and the
  source VM's datastore; permission to create and remove a snapshot on the VM
  (`VirtualMachine.State.CreateSnapshot` and `RemoveSnapshot`). The standard
  export workflow also needs permission to clone the VM into its source folder
  and datastore, allocate space for the full clone, export the clone
  (`vApp.Export`), and delete it. Cleanup attempts to remove the temporary clone
  and source snapshot; review cleanup warnings for anything left behind.
  Datastore-direct migration does not create a clone and retains its snapshot
  after a failed run until the run is successfully resumed or explicitly discarded.

- **AWS**:
  - _Bootstrap_ (`bootstrap-aws-import.yml`, once): create the S3 staging
    bucket and the `vmimport` IAM role and its inline policy
    (`s3:CreateBucket`, `iam:CreateRole`, `iam:PutRolePolicy`, plus the
    matching `Get`/`List` calls to check for existing resources).
  - _Migration_: write, read, and delete objects in the staging bucket;
    `ec2:ImportImage`, `ec2:DescribeImportImageTasks`, and tagging the
    resulting image and snapshot.
  - _Launch_: `ec2:RunInstances` and tagging, and read access to the images,
    subnets, security groups, Availability Zones, and Elastic IPs you name.
    Selecting an existing Elastic IP also requires `ec2:AssociateAddress`;
    the picker uses `ec2:DescribeAddresses` and
    `ec2:DescribeAvailabilityZones`.

- **Azure** (the `azure_projects` entry): in the subscription selected by
  `azure_target_project`, create the staging storage account when it is
  missing, create blob containers, write and delete page blobs in them, and
  create, read, and delete managed images and snapshots in the resource
  group; for launches, also create virtual networks, subnets, network
  security groups, application security groups (Windows), public IPs, NICs,
  managed disks, and VMs. Contributor
  on the resource group covers all of it. The resource group must already
  exist, and an existing storage account is used exactly as it is configured.
  The Public IP picker reads Public IP resources in the resource group.
  Listing VM sizes in the launch forms also uses subscription-level
  `Microsoft.Compute/skus/read`. Without it, the forms accept a size manually.
  Leaving out sizes the core quota cannot fit uses
  `Microsoft.Compute/locations/usages/read`. Without it, every size is listed.
  [Azure Compute permissions](https://learn.microsoft.com/en-us/azure/role-based-access-control/permissions/compute#microsoftcompute)

- **GCP** (`service_account_key`): in the project selected by `gcp_project`,
  list, upload, and delete objects in `gcs_bucket`; create, read, and delete
  Compute images; create, read, and delete VM Migration image imports (the
  Cloud Build service account used by the import needs its usual access to
  the bucket and Compute); and, for launches, create instances and disks,
  attach disks, list and read regional static addresses, and act as the
  instance's service account. Predefined roles
  that cover this include Storage Object Admin, Compute Image User/Admin,
  Compute Instance Admin (v1), VM Migration Admin, and Service Account User.

- **OpenStack** (the `openstack_projects` entry): within the target project,
  create, upload, and delete Glance images; create and delete Cinder volumes;
  read networks and security groups; and create Neutron ports and Nova servers.
  Creating ports with explicit MAC addresses (`openstack_preserve_mac=true`)
  is restricted to administrators by default Neutron policy, so that option
  needs either an admin-capable account or a relaxed policy.

- **Control host**: write access to `artifact_root` with enough free space for
  the exported OVA and converted disks, and network reach to vCenter and the
  cloud APIs.

## Migration and Launch Options

Shared migration options include `validate_certs`, `quiesce_snapshot`, and
`govc_bin`. Import polling uses target-specific retry and delay variables.
Every launch names the instance after the source VM by default; set
`INSTANCE_NAME` in a wrapper or `-e instance_name=...` in a playbook to change
it. Catalog lookup still uses the source `VM_NAME`. Successful migrations
delete their staging object.

OpenStack supports `openstack_boot_mode` (`uefi` or `bios`; defaults to the
source VM's firmware), `openstack_nics`,
`openstack_preserve_mac`, `openstack_mac_addresses`, `openstack_fixed_ips`,
and `openstack_auto_ip`; pass `openstack_volume_type` and
`openstack_availability_zone` with `-e`. When supplying multiple image IDs
manually, also supply `source_artifact_manifest` with `capacity_bytes` for
every disk. AWS launch accepts `assign_public_ip` and `extra_tags`.
