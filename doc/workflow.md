# Workflow

[Documentation index](README.md) · [Project overview](../README.md)

<!-- markdownlint-disable MD013 -->

Each standard AWS, Azure, GCP, or OpenStack migration is a separate run that
performs its own VMware snapshot, clone, OVF/OVA export, and manifest
generation. The target playbooks reuse the same task implementation for those
stages, then import the run's exported disks using the selected cloud's native
workflow and record the result in the migration catalog. The export manifest
is target-neutral and may include ordered `source_mac_addresses` from vSphere
for OpenStack launches that preserve network identity.

CentOS 7 guests with static IP addresses can first be staged with
`bin/stage-v2v.sh`, which installs a one-time boot script that switches the
guest to DHCP. This is a separate, optional step before an OpenStack run and
is not part of the diagram below.

Azure and OpenStack can alternatively use datastore-direct migration
(`playbooks/migrate-azure-vm-vddk.yml` and
`playbooks/migrate-openstack-vm-vddk.yml`). These runs skip the clone and OVF
export: they snapshot the running VM and stream the frozen disks from the
datastore. Both routes produce the same native artifacts for their target.
See [datastore-direct.md](datastore-direct.md).

```mermaid
flowchart LR
    VM["VMware"]

    subgraph RUNS["Separate Target Runs"]
        AWSRUN["AWS Run<br/>Snapshot / clone / export"]
        AZRUN["Azure Run<br/>OVF export or direct stream"]
        OSRUN["OpenStack Run<br/>OVF export or direct stream"]
        GCPRUN["GCP Run<br/>Snapshot / clone / export"]
    end

    subgraph LANDINGS["Native Cloud Landings"]
        AWS["S3 → AMI"]
        AZ["Fixed VHD → page blob<br/>Linux boot image or Windows boot snapshot<br/>+ data snapshots"]
        OS["QCOW2 → Glance / Cinder"]
        GCP["GCS → M2VM images"]
    end

    VM --> AWSRUN --> AWS
    VM --> AZRUN --> AZ
    VM --> OSRUN --> OS
    VM --> GCPRUN --> GCP
```

For a Windows guest, the target determines how the boot disk is prepared:

| Target       | Windows path                                                                                                                                                                                              |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AWS          | EC2 VM Import processes the OVA. A catalog-driven Windows launch omits the EC2 key pair.                                                                                                                  |
| Azure        | Both source routes prepare the boot VHD offline. Launch attaches a disk copied from a specialized Windows boot snapshot. Linux boots from a managed image, and both use managed snapshots for data disks. |
| Google Cloud | The controller prepares the boot VMDK offline before Migrate to Virtual Machines adapts the OS. Data disks skip Google OS adaptation.                                                                     |
| OpenStack    | Datastore-direct requires guest conversion. It installs virtio drivers, then prepares the Windows boot disk before upload to Glance.                                                                      |

The offline preparation enables Remote Desktop and disables any remaining
VMware Tools services on the migrated disk. See [Windows guests](windows.md)
for launch and RDP access by target.

The migration catalog records each completed target artifact and its provenance.
The launch playbooks select the newest completed migration for a VM unless an
artifact is supplied explicitly. Successful runs remove temporary VMware,
cloud-staging, and local artifacts. Failed Azure, GCP, and OpenStack runs
retain resumable artifacts; datastore-direct failures also retain the source
snapshot for resume or discard. Failed AWS imports delete the staged OVA from
S3 unless `aws_keep_failed_ova=true` asks to keep it. Retained artifacts are
deleted when `discard_failed_artifacts=true` is supplied; a datastore-direct
run's retained source snapshot is removed with `discard_run_id=<run-id>`
(`DISCARD_RUN_ID` for the wrappers).

See the [provider guides](README.md#migrate-and-launch) for command examples
and platform-specific requirements. [Getting started](getting-started.md) walks
through the shared preflight, migration, and launch sequence.

A static overview of the workflow is also available: [workflow.svg](workflow.svg)
([PNG](workflow.png)).
