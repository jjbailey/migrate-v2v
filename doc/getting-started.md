# Getting started

[Documentation index](README.md) · [Project overview](../README.md)

This guide takes you through the first migration and launch. Commands run on
the Linux control host, from the repository root, as the account that owns the
controller's artifacts. Replace example VM and project names with your own.

## Prepare the host and access

1. Choose storage with room for the VM's exported disks. Set `ARTIFACT_ROOT`
   before installing the controller or creating vaults. Keep the same value
   for migration, launch, and any recovery attempt. See
   [artifact paths and ownership](configuration.md#artifact-root).
2. Follow [Installation](installation.md). Choose either the
   [Docker controller](../web/docker.md) or a direct host installation;
   host users must install the tools needed by their chosen workflow.
3. Confirm the vCenter and destination accounts have the
   [required privileges](configuration.md#required-privileges). Create the
   encrypted vSphere and destination [vaults](vaults.md#editing-a-vault),
   including the project and vCenter entries you will select.
4. Read the destination guide below for its prerequisites, supported source
   method, guest preparation, and launch networking. Check the
   [Windows support matrix](windows.md#support-at-a-glance) for Windows guests.

| Destination  | Procedure                           | Guided migration                    | Guided launch                      |
| ------------ | ----------------------------------- | ----------------------------------- | ---------------------------------- |
| AWS          | [AWS](providers/aws.md)             | `./bin/migrate-aws-dialog.sh`       | `./bin/launch-aws-dialog.sh`       |
| Azure        | [Azure](providers/azure.md)         | `./bin/migrate-azure-dialog.sh`     | `./bin/launch-azure-dialog.sh`     |
| Google Cloud | [GCP](providers/gcp.md)             | `./bin/migrate-gcp-dialog.sh`       | `./bin/launch-gcp-dialog.sh`       |
| OpenStack    | [OpenStack](providers/openstack.md) | `./bin/migrate-openstack-dialog.sh` | `./bin/launch-openstack-dialog.sh` |

Azure and OpenStack also offer [datastore-direct migration](datastore-direct.md),
using `./bin/migrate-azure-vddk-dialog.sh` or
`./bin/migrate-openstack-vddk-dialog.sh`. Choose this route when its requirements
fit the source VM. It skips the clone and OVF export.

## Migrate and Launch

The sequence is preflight, migration, launch, then destination access checks.
Migration creates cloud images; launch creates the instance from a completed
catalog entry. See the [workflow diagram](workflow.md) for the target artifacts.

### Check before migrating

Before a full migration, run the same source and destination checks without
creating a snapshot or exporting disks by setting `PREFLIGHT_ONLY=true` on a
wrapper, choosing **Preflight only** in a dialog or web form, or passing
`-e preflight_only=true` to a playbook. For a new run (not a resume or
discard, which may run after the source VM is gone) the check also estimates
local artifact space from the source disks' provisioned capacity (see
`bin/check-artifact-space.py`) and warns when that estimate is larger than
the available space. Thin disks can make this estimate high; review it as
guidance. The destination check signs in to the target cloud and reads what the
import needs. For OpenStack that is the image list, which does not prove the
project may upload images or has quota left. Preflight can still install missing command-line tools that the
selected workflow requires.

```bash
PREFLIGHT_ONLY=true ./bin/migrate-openstack-vm.sh \
  -e vm_name=my-vm -e openstack_target_project=my-project

./bin/run-playbook.sh playbooks/migrate-azure-vm.yml \
  -e vm_name=my-vm -e azure_target_project=my-project \
  -e preflight_only=true
```

In the destination's migration dialog, select **Preflight only** for this first
check. Review the output and resolve missing access, tools, or storage before
starting the full run. Preflight does not create a VMware snapshot or export disks.

### Migrate the VM

Run the same migration dialog with preflight-only mode disabled, select the
same vCenter and cloud project, and review the generated command before running
it. The [web controller](../web/README.md) exposes the same migration workflows.
For direct playbook and wrapper commands, use the destination guide.

Keep the printed run ID. A successful migration records its images in the
migration catalog. If a run fails, follow [resume and discard](operations.md#resume-and-discard)
before starting another attempt; the recovery behavior depends on the destination
and source method.

### Launch and verify

Run the destination's launch dialog. Select the same cloud project and source
VM name used for migration, then choose the destination network, instance size,
and access settings. Review and run the generated command. The launch uses the
completed image catalog entry; it does not repeat migration.

Verify that the destination instance boots, its disks and network interfaces
are present, and the application's expected services work. Use the destination
guide for SSH or networking details and [Windows guests](windows.md) for RDP.
Check the source and destination identities before directing production traffic
to the new instance. The migration workflows leave the source VM powered on,
subject to the datastore-direct curl backend's VMFS limitation.

For subsequent work, see [operations](operations.md),
[troubleshooting](troubleshooting.md), and the [command examples](../examples/README.md).
