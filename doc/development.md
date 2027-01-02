# Project Reference

[Documentation index](README.md) · [Project overview](../README.md)

<!-- markdownlint-disable MD013 -->

## Project Structure

```bash
migrate-v2v/
├── ansible.cfg                  # Ansible configuration
├── bin/                         # Utility scripts
│   ├── ansible-run.sh           # ansible-playbook wrapper that supplies the vault password
│   ├── append-*-catalog.py      # Migration and deployment catalog appenders
│   ├── aws-project-facts.py     # Subnets, security groups, keypairs, Elastic IPs for one AWS account/region
│   ├── azure-project-facts.py   # SSH public keys, regional VM sizes, and public IPs for Azure
│   ├── check-artifact-space.py  # Estimates local artifact space from a source VM (preflight check)
│   ├── delete-migration-images.py  # Deletes one image set for a controller deletion job (--catalog overrides the catalog path)
│   ├── enable-cbt.py            # Enables Changed Block Tracking without a power cycle
│   ├── gcp-project-facts.py     # Zones, machine types, networks, subnetworks, static addresses for one GCP project
│   ├── inspect-ova.py           # OVA inspection
│   ├── inspect-vm.py            # Disk manifest from a source VM (datastore-direct)
│   ├── install-nbdkit-vddk-plugin.py # Builds the upstream plugin on demand
│   ├── install-openvddk.py      # Installs the latest OpenVDDK runtime kit on demand
│   ├── install-ovftool.py       # Downloads and installs VMware OVF Tool 5.1.0
│   ├── launch-{aws,azure,gcp,openstack}-instance.sh  # Environment-aware launch wrappers
│   ├── launch-*-dialog.sh       # Interactive front ends for the launch wrappers
│   ├── list-image-catalog.py    # Browse migrated images across all target platforms
│   ├── lookup-migration-*.py    # Migration catalog lookups
│   ├── migrate-{aws,azure,gcp,openstack}-vm.sh  # Environment-aware migration wrappers
│   ├── migrate-azure-vddk-dialog.sh  # Interactive front end for datastore-direct Azure migration
│   ├── migrate-azure-vm-vddk.sh # Datastore-direct Azure migration wrapper
│   ├── migrate-*-dialog.sh      # Interactive front ends for the migration wrappers
│   ├── migrate-openstack-vddk-dialog.sh  # Interactive front end for datastore-direct OpenStack migration
│   ├── migrate-openstack-vm-vddk.sh      # Datastore-direct OpenStack migration wrapper
│   ├── migration_run.py         # Run directory ownership, attempt staging, and discard logic
│   ├── openstack-project-facts.py # Images, flavors, security groups, networks, keys, quotas for one project
│   ├── prepare-windows-guest.sh # Offline Windows guest registry/driver preparation via libguestfs
│   ├── reconcile-catalog-*.py   # Removes catalog entries gone from AWS, Azure, GCP, or OpenStack
│   ├── remove-catalog-entry.py  # Preview and remove migration or launch catalog records
│   ├── image_inventory.py, image_providers.py  # Image-set retention and per-cloud deletion
│   ├── *-common.sh, catalog_common.py, vault_common.py, lookup_migration_common.py, table_common.py  # Shared helpers
│   ├── exec-with-stdin-env.sh   # Passes secrets to a child process on stdin
│   ├── run-playbook.sh          # Playbook runner (cd's to the repo, calls ansible-run.sh)
│   ├── stage-v2v.sh             # Stages a CentOS 7 VM for DHCP before migration
│   ├── upload-page-blob.py      # Sparse parallel Azure page-blob uploader
│   └── edit-vault.sh            # Vault editor
├── Dockerfile, container-entrypoint.sh, .dockerignore  # Controller container image
├── doc/                         # Start at doc/README.md for the documentation index
│   ├── getting-started.md       # First migration and launch
│   ├── installation.md, configuration.md, vaults.md  # Host setup, paths, access
│   ├── providers/              # AWS, Azure, GCP, and OpenStack procedures
│   ├── operations.md, troubleshooting.md  # Run recovery and catalogs
│   └── development.md          # Project structure and validation
├── examples/                    # First-time installers (compose-v2v.sh, controller-v2v.sh, check-vault-password.py), cloud-init data, Caddy and systemd units
├── playbooks/                   # Ansible playbooks
│   ├── action_plugins/migration_run.py  # Ansible action plugin backing run locking and staging
│   ├── bootstrap-aws-import.yml
│   ├── launch-{aws,azure,gcp,openstack}-instance.yml
│   ├── migrate-{aws,azure,gcp,openstack}-vm.yml
│   ├── migrate-{azure,openstack}-vm-vddk.yml  # Datastore-direct: no clone, no OVF
│   ├── stage-v2v.yml            # Installs the one-time DHCP reconfigure script
│   ├── tasks/migration/         # Per-target task pipelines (aws, azure, gcp, openstack, common)
│   ├── templates/               # Files installed on guests
│   └── vars/                    # Shared variables
├── local/                       # Site-specific wrappers and helpers (not part of the public tree)
├── requirements*.txt            # Pinned Python packages (container Azure constraints included)
├── requirements.yml             # Ansible collections, pinned to Git commits
├── tests/                       # Static validation gate and catalog tests
└── web/                         # Controller web UI (see web/README.md)
    ├── app.py                   # Stdlib HTTP server: accounts, job queue, maintenance pages
    ├── facts.py                 # Launch choices from bin/*-project-facts.py
    ├── forms.py                 # Form fields derived from the bin/*-dialog.sh exports
    ├── dialog-checksums.json    # Dialog hashes; a changed dialog needs form review
    ├── Caddyfile                # HTTPS reverse proxy config
    ├── caddy.md, docker.md      # Guides: Caddy HTTPS; Docker Compose deployment
    ├── compose.yaml             # Container deployment (compose.lan.yaml adds a LAN address, compose.kvm.yaml /dev/kvm)
    ├── .env.example             # Compose settings template
    ├── icons/, static/          # Cloud icons and the stylesheet
    └── tests/                   # Web unit tests
```

The tree shows the main files, not every one.

The migration playbooks are thin target entry points. Shared vSphere
preflight, snapshot, clone, export, manifest inspection, datastore-direct disk
streaming, catalog append, and cleanup tasks live under
`playbooks/tasks/migration/common/`. Target-specific
tasks live under the sibling `aws/`, `azure/`, `gcp/`, and `openstack/`
directories. Shared defaults are in `playbooks/vars/migration-common.yml`.

## Development and Validation

Run the repository gate with:

```bash
tests/validate.sh
```

It checks playbook and shell syntax, shellcheck warnings in `bin/` and in the
shell templates under `playbooks/templates/`, file references in the Markdown
docs, vault headers, Python compilation, YAML, catalog structure, and the pinned
Ansible collection versions, the installed Python requirements, and the vault
schema. It also runs every unit test in `tests/test_*.py` and `web/tests`
(wrappers, dialogs, catalog tools, per-cloud facts and launch guards, vault
credentials, datastore-direct streams, and the web controller). It is a
static/structure gate rather than a cloud integration test: no vSphere or cloud
operations are performed. Run it before submitting changes. It also runs
pyflakes when it is installed (CI installs it).

The GitHub Actions workflow (`.github/workflows/validate.yml`) runs the gate on
every push and pull request and weekly. It installs the hash-locked
`requirements-container-lock.txt` and fails if a pin in `requirements.txt` or
`requirements-container-azure.txt` disagrees with the lock. A second job builds
the container image without pushing it and checks that it runs as UID 10001,
unpacks the libguestfs appliance, and runs Ansible. That build is heavy, so it
runs only weekly and on demand (`workflow_dispatch`).

The unit tests that run the real `ansible-playbook` take most of a full run,
which can approach 40 minutes. For a quick check while working, skip them:

```bash
VALIDATE_FAST=1 tests/validate.sh
```

The run then warns how many tests it skipped. A new test that runs the real
`ansible-playbook` should use `needs_ansible_playbook()` from
`tests/playbook_support.py`, so the fast mode stays fast.

## Documentation

See the [documentation index](README.md).
