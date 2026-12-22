# Documentation

[Project overview](../README.md)

Start with [Getting started](getting-started.md) for the path from a configured
control host to a migrated VM and a launched instance. Commands in these guides
run from the repository root unless a step says otherwise.

## Setup

| Guide                                 | Use it for                                                                            |
| ------------------------------------- | ------------------------------------------------------------------------------------- |
| [Installation](installation.md)       | Control-host prerequisites, tools, and Python/Ansible setup                           |
| [Configuration](configuration.md)     | Artifact root, directory overrides, required privileges, and shared options           |
| [Vaults](vaults.md)                   | Creating encrypted credentials, password lookup, project selection, and vault schemas |
| [Docker deployment](../web/docker.md) | Building and running the controller with Docker Compose                               |
| [HTTPS with Caddy](../web/caddy.md)   | Reverse proxy, local certificate trust, and host services                             |

## Migrate and launch

| Destination  | Guide                                                                                     |
| ------------ | ----------------------------------------------------------------------------------------- |
| AWS          | [Migration, EC2 launch, and networking](providers/aws.md)                                 |
| Azure        | [Standard and datastore-direct migration, VM launch](providers/azure.md)                  |
| Google Cloud | [Migration, Compute Engine launch, and SSH access](providers/gcp.md)                      |
| OpenStack    | [Standard and datastore-direct migration, launch, and networking](providers/openstack.md) |

- [Workflow](workflow.md): shared stages and native cloud artifacts, with a diagram.
- [Datastore-direct migration](datastore-direct.md): Azure and OpenStack streaming, guest conversion, backends, and limits.
- [Windows guests](windows.md): support status, preparation, drivers, launch, and RDP access.
- [Controller web UI](../web/README.md): forms, accounts, job queue, and image management.
- [Command examples](../examples/README.md): executable examples, installation helpers, and the OpenStack launch matrix.

## Operate and recover

- [Operations](operations.md): wrappers and dialogs, resume and discard, manifests, catalogs, and reconciliation.
- [Troubleshooting](troubleshooting.md): common failures and recovery actions.
- [Artifact storage and backup](configuration.md#artifact-root): ownership, directory overrides, and the state to preserve.

## Develop and maintain

- [Project reference](development.md): source layout and the repository validation gate.
- [Pinned runtime image](ubuntu-24.04-container-dependencies.md): Ubuntu 24.04 dependencies and external tools.
- [Migratekit comparison](mk-vs-mv2v.md): migration approaches and project differences.
- [Maintenance and support terms](../MAINTENANCE-TERMS.md).
- [Presentation slides](migrate_v2v_presentation.pptx) and [recorded presentation](migrate_v2v_presentation.mp4).

Keep each procedure in its owning guide and link to it from related pages.
Provider guides own cloud-specific migration and launch steps; configuration
owns shared paths and privileges; vaults owns credential setup and layouts;
operations owns run recovery and catalog maintenance. Keep examples focused on
command variations and link to the owning guide for prerequisites and explanation.
