![migrate-v2v — VMware migration without vendor lock-in. Move your workloads to the infrastructure that makes sense for you.](doc/migrate-v2v-splash.svg)

# migrate-v2v

Migrate a vSphere VM to AWS, Azure, Google Cloud, or OpenStack, then launch
an instance from its recorded image. Run the Ansible playbooks on a Linux
control host, through guided command-line dialogs, or through the web controller.

**Choose `ARTIFACT_ROOT` before setup.** It holds migration disks, encrypted
vaults, catalogs, downloaded tools, and controller state. The default is
`/work/migrate-v2v`. Run the controller and command-line tools as the same
account that owns this directory. See [artifact paths](doc/configuration.md#artifact-root).

## Start here

- [Getting started](doc/getting-started.md): prepare access, check a VM, migrate, and launch.
- [Installation](doc/installation.md): control-host requirements and setup; links to Docker and HTTPS guides.
- [Configuration](doc/configuration.md): artifact paths, required privileges, and shared options.
- [Documentation index](doc/README.md): all provider guides, operations, troubleshooting, and development.

## Flow

Choose a destination and a source disk method, then follow the same sequence:
prepare the control host, configure access, migrate the VM, launch it from the
recorded image, and reconcile catalogs if cloud resources are later removed.
The [workflow diagram](doc/workflow.md) shows the shared stages.

| Destination                                       | Standard export                              | Datastore-direct                                                                   | Launch                                       |
| ------------------------------------------------- | -------------------------------------------- | ---------------------------------------------------------------------------------- | -------------------------------------------- |
| [AWS](doc/providers/aws.md#aws)                   | OVF/OVA to an AMI                            | —                                                                                  | EC2 instance                                 |
| [Azure](doc/providers/azure.md#azure)             | OVF/VMDK to managed image and snapshots      | [VDDK or curl](doc/providers/azure.md#azure-datastore-direct-migration)            | Azure VM                                     |
| [GCP](doc/providers/gcp.md#gcp)                   | OVF/VMDK through Migrate to Virtual Machines | —                                                                                  | Compute Engine instance and persistent disks |
| [OpenStack](doc/providers/openstack.md#openstack) | OVF/VMDK to Glance images                    | [VDDK or curl](doc/providers/openstack.md#datastore-direct-migration-to-openstack) | Nova server and Cinder volumes               |

The standard method takes a source snapshot, makes a full clone, and exports
its disks. Datastore-direct snapshots the VM and streams its disks without a
clone or OVF export. Both methods leave the source VM powered on, subject to
the [curl backend's VMFS limitation](doc/datastore-direct.md).

Run the playbooks on the Linux **control host** (or in the controller's
container). Guest preparation runs on the **source vSphere VM** before
migration; launch networking and SSH settings apply to the **destination
cloud and guest**. The [web controller](web/README.md) has its own guides, for [Docker](web/docker.md) and [Caddy HTTPS](web/caddy.md).

## Existing section links

The sections below keep links from earlier versions working. Follow each link
to the complete guide. Command examples in all guides run from the repository root.

## Prepare the Control Host

See [Prepare the Control Host](doc/installation.md#prepare-the-control-host).

### Artifact Root

See [Artifact Root](doc/configuration.md#artifact-root).

### Prerequisites

See [Prerequisites](doc/installation.md#prerequisites).

### One-time Setup

See [One-time Setup](doc/installation.md#one-time-setup).

## Configure Access

See [Configure Access](doc/configuration.md#configure-access).

### Required Privileges

See [Required Privileges](doc/configuration.md#required-privileges).

### Secrets

See [Secrets](doc/vaults.md#secrets).

## Migrate and Launch

See [Migrate and Launch](doc/getting-started.md#migrate-and-launch).

### AWS

See [AWS](doc/providers/aws.md#aws).

#### AWS Migration

See [AWS Migration](doc/providers/aws.md#aws-migration).

#### AWS Launch

See [AWS Launch](doc/providers/aws.md#aws-launch).

#### AWS Launch Networking

See [AWS Launch Networking](doc/providers/aws.md#aws-launch-networking).

### Azure

See [Azure](doc/providers/azure.md#azure).

#### Azure Migration

See [Azure Migration](doc/providers/azure.md#azure-migration).

#### Azure Datastore-Direct Migration

See [Azure Datastore-Direct Migration](doc/providers/azure.md#azure-datastore-direct-migration).

#### Azure Launch

See [Azure Launch](doc/providers/azure.md#azure-launch).

### GCP

See [GCP](doc/providers/gcp.md#gcp).

#### GCP Migration

See [GCP Migration](doc/providers/gcp.md#gcp-migration).

#### GCP Launch

See [GCP Launch](doc/providers/gcp.md#gcp-launch).

#### GCP SSH Access

See [GCP SSH Access](doc/providers/gcp.md#gcp-ssh-access).

### OpenStack

See [OpenStack](doc/providers/openstack.md#openstack).

#### OpenStack Migration

See [OpenStack Migration](doc/providers/openstack.md#openstack-migration).

#### Datastore-Direct Migration to OpenStack

See [Datastore-Direct Migration to OpenStack](doc/providers/openstack.md#datastore-direct-migration-to-openstack).

#### Staging CentOS 7 Guests for OpenStack

See [Staging CentOS 7 Guests for OpenStack](doc/providers/openstack.md#staging-centos-7-guests-for-openstack).

#### OpenStack Launch

See [OpenStack Launch](doc/providers/openstack.md#openstack-launch).

#### OpenStack Launch Networking

See [OpenStack Launch Networking](doc/providers/openstack.md#openstack-launch-networking).

## Operate and Recover

See [Operate and Recover](doc/operations.md#operate-and-recover).

### Running Playbooks and Wrappers

See [Running Playbooks and Wrappers](doc/operations.md#running-playbooks-and-wrappers).

### Interactive Dialogs

See [Interactive Dialogs](doc/operations.md#interactive-dialogs).

### Resume and Discard

See [Resume and Discard](doc/operations.md#resume-and-discard).

### Migration and Launch Options

See [Migration and Launch Options](doc/configuration.md#migration-and-launch-options).

### Export Artifact Manifest

See [Export Artifact Manifest](doc/operations.md#export-artifact-manifest).

### Migration Catalog

See [Migration Catalog](doc/operations.md#migration-catalog).

### Deployment Catalog

See [Deployment Catalog](doc/operations.md#deployment-catalog).

### Remove an individual catalog record

See [Remove an individual catalog record](doc/operations.md#remove-an-individual-catalog-record).

### Catalog Reconciliation

See [Catalog Reconciliation](doc/operations.md#catalog-reconciliation).

#### AWS Catalog Reconciliation

See [AWS Catalog Reconciliation](doc/operations.md#aws-catalog-reconciliation).

#### Azure Catalog Reconciliation

See [Azure Catalog Reconciliation](doc/operations.md#azure-catalog-reconciliation).

#### GCP Project Reconciliation

See [GCP Project Reconciliation](doc/operations.md#gcp-project-reconciliation).

#### OpenStack Catalog Reconciliation

See [OpenStack Catalog Reconciliation](doc/operations.md#openstack-catalog-reconciliation).

### Troubleshooting

See [Troubleshooting](doc/troubleshooting.md#troubleshooting).

## Project Reference

See [Project Reference](doc/development.md#project-reference).

### Project Structure

See [Project Structure](doc/development.md#project-structure).

### Development and Validation

See [Development and Validation](doc/development.md#development-and-validation).

### Documentation

See [Documentation](doc/README.md).

## License

migrate-v2v: Migrate a VMware VM to another cloud provider

Copyright (C) 2026 Jack Bailey

This program is free software: you can redistribute it and/or modify it
under the terms of the GNU General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option)
any later version.

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
FITNESS FOR A PARTICULAR PURPOSE. See the [LICENSE](LICENSE) file for
details.
