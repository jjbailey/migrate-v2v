# Installation

[Documentation index](README.md) · [Project overview](../README.md)

<!-- markdownlint-disable MD013 -->

Choose how to run the controller before installing dependencies:

- [Docker Compose](../web/docker.md) bundles the runtime tools; follow that guide for container setup.
- For a direct host install, follow the prerequisites and one-time setup below.

Set [artifact paths](configuration.md#artifact-root) first. Create credentials
using the [vault guide](vaults.md), then continue with [Getting started](getting-started.md).

## Prepare the Control Host

The commands in this section run on the control host that reaches vCenter and
the chosen cloud APIs. For a container run, keep `/work/migrate-v2v` mounted at
the same path so artifacts remain available for resume. The paths in this
section assume the default artifact root, `/work/migrate-v2v`; see
[Artifact Root](configuration.md#artifact-root) to change it.

### Prerequisites

- Bash 4.4 or newer for the shell wrappers and dialog scripts.

- VMware OVF Tool. This repository is tested with the 5.1.0 Linux ZIP;
  Broadcom currently publishes 9.1.2, but newer releases are not part of the
  validated toolchain yet. Run `./bin/install-ovftool.py` to download the
  tested package from Broadcom and install it under
  `/work/migrate-v2v/tools/ovftool-5.1.0`. Standard migration wrappers invoke
  the installer automatically when `ovftool` is not on `PATH`. The standard
  migration playbooks do the same in preflight, including when run directly
  with `ansible-playbook`; the datastore-direct VDDK workflows do not need it.
  Broadcom states that downloading, installing, or using OVF Tool means
  agreeing to its terms; this project defaults `OVFTOOL_ACCEPT_LICENSE` to `1`
  when an operator runs these workflows. Review Broadcom's
  [OVF Tool 5.1.0 download page](https://developer.broadcom.com/tools/open-virtualization-format-ovf-tool/5.1.0).
  Set `OVFTOOL_INSTALL_DIR` to change the install location.
  If the portal requires sign-in or its download endpoint changes, download
  the Linux ZIP from that page and set `OVFTOOL_ARCHIVE` to its path. The
  installer verifies Broadcom's published checksum and never stores the ZIP in
  the repository. Broadcom's license does not permit redistribution, so do not
  include the downloaded package in a published container image.

  The standard migration wrappers add the install directory to `PATH` for the
  playbook run. Verify the installed binary directly with:

  ```bash
  "${OVFTOOL_INSTALL_DIR:-${ARTIFACT_ROOT:-/work/migrate-v2v}/tools/ovftool-5.1.0}/ovftool" --version
  ```

- Access to vCenter and to each destination cloud you use, with accounts
  that already hold the privileges listed under
  [Required Privileges](configuration.md#required-privileges). AWS migrations
  require permission to create the VM import IAM role and policy, use the
  staging S3 bucket, and run `ec2:ImportImage`. OpenStack migrations require
  image, volume, network, and server permissions. Before the first GCP image
  import, enable the required Google Cloud APIs in the project selected by
  `gcp_project` and grant the permissions described under
  [Required Privileges](configuration.md#required-privileges). Follow
  [Google’s M2VM service setup guide](https://docs.cloud.google.com/migrate/virtual-machines/docs/5.0/get-started/enable-services)
  for the VM Migration and supporting APIs; this workflow also uses Cloud Storage
  for staging and Cloud Build during image import. Cloud Build may be enabled
  automatically on first use. For example, an administrator can enable them with:

  ```bash
  gcloud services enable \
    vmmigration.googleapis.com \
    servicemanagement.googleapis.com \
    servicecontrol.googleapis.com \
    iam.googleapis.com \
    cloudresourcemanager.googleapis.com \
    compute.googleapis.com \
    storage.googleapis.com \
    cloudbuild.googleapis.com \
    --project=my-project-id
  ```

- Network access from the control host to vCenter and the selected cloud APIs.

- Ansible, the `amazon.aws`, `azure.azcollection`, `community.vmware`,
  `vmware.vmware`, and `openstack.cloud` collections; `govc`, `gcloud` (installed on demand by the
  GCP plays if missing), the AWS CLI (`aws`),
  `qemu-img`, and the Python AWS/vSphere libraries. The `gcloud` and `aws`
  CLIs stage the large disk artifacts because both upload in parallel chunks
  and resume a failed part, which the collections' upload modules do not.
  Azure stages through `bin/upload-page-blob.py` (the Azure Python SDK),
  which writes only pages holding data, in parallel, and retries each page
  write on its own, so it needs no CLI. The control host also needs the Python
  dependencies used by the installed collections, including `boto3`,
  `pyVmomi`, `openstacksdk`, `google-auth`, `requests`, `PyYAML`, and - for
  Azure - the `azure.azcollection` SDK requirements listed in its own
  `requirements.txt` (see the note in [requirements.yml](../requirements.yml) and
  the version constraints in
  [requirements-azure-constraints.txt](../requirements-azure-constraints.txt)).
  [requirements.txt](../requirements.txt) pins `ansible-core` and the rest to
  the exact versions the workflows are verified against.
  `govc` should be installed as `/usr/local/bin/govc` or otherwise available
  on `PATH`.

- For the datastore-direct Azure and OpenStack migrations
  ([doc/datastore-direct.md](datastore-direct.md)): `nbdkit`, whose `curl`
  plugin is the fallback backend. The `vddk` plugin is an additional
  requirement. Preflight downloads, checksum-verifies, and builds the pinned
  upstream 2.0.0 release under
  `$ARTIFACT_ROOT/tools/nbdkit-vddk-plugin` when that directory is absent.
  Install the build dependencies described in the doc first; the container
  includes them. Existing plugin installations are never upgraded; versions
  are managed by the operator. When the plugin is present but no disk library loads,
  preflight downloads OpenVDDK's fixed-name `latest` runtime asset and checks it
  against the SHA-256 published with that release, to
  `/work/migrate-v2v/tools/openvddk` by default. Taking the latest release is
  deliberate, and the checksum shows only that the download is intact, not that
  it is a release you reviewed. An installed kit is never replaced, so the
  version is fixed from the first install; to review it before any migration
  uses it, install it ahead of time (below) and inspect it. This writable path works on a
  host or in a container using the `/work/migrate-v2v` bind mount; the kit is
  not bundled in the repository or container image. VDDK skips a thin disk's
  unallocated space and can read a powered-on VM on VMFS. OpenVDDK is an
  independent, read-only replacement for VMware's disk library; VMware's own
  VDDK also works where you are licensed for it. Run
  `./bin/install-openvddk.py` to install the latest kit ahead of time; the
  same script runs automatically from preflight when needed. See
  [Installing the vddk backend](datastore-direct.md#installing-the-vddk-backend)
  for `OPENVDDK_INSTALL_DIR` and `OPENVDDK_ARCHIVE` options.

- `dialog` or `whiptail` is required only for the interactive dialogs
  (`bin/*-dialog.sh`; see [Interactive Dialogs](operations.md#interactive-dialogs)) and
  should be available on `PATH`.

- Azure migrations use the service principal in the Azure vault
  (`azure.yml` under the artifact root's `vaults/` directory; see
  [Secrets](vaults.md#secrets)), and the `azure.azcollection` collection (pinned in
  [requirements.yml](../requirements.yml)). Install the collection's own Python
  SDK requirements into the environment that runs Ansible, as its note
  describes. The principal needs the privileges listed under
  [Required Privileges](configuration.md#required-privileges), and the resource group named in
  the vault must already exist. No playbook uses the `az` CLI; install it only
  to inspect what a migration created by hand.

### One-time Setup

For a first-time host controller and LAN web install, run
[`examples/controller-v2v.sh`](../examples/controller-v2v.sh). If Caddy is
missing, the script installs it from Caddy's official Debian/Ubuntu package
repository, then installs the Python environment and Ansible
collections, sets up the web account and artifact root, and starts the host
services. It does not install all host migration tools such as `govc`,
`qemu-img`, or the AWS CLI; install the ones required by your workflows using
the steps below.
Run it as the account that will own the controller and `ARTIFACT_ROOT`, not as
root, and export `ARTIFACT_ROOT` first if you are not using the default
`/work/migrate-v2v`.
See [Caddy on the Ansible Control Host](../examples/README.md#caddy-on-the-ansible-control-host)
for trusting the local HTTPS certificate and service details.

Ubuntu 24.04 marks its system Python as externally managed. Keep Ansible and
the `bin/` Python scripts together in a virtual environment; running the
global `python3 -m pip install` command fails on a fresh Ubuntu installation.
Install the base host packages and create the environment. The `~/.dib7`
virtual environment and the `~/.dib-vault-pass` password file are named after
dib7, the author's companion image-build project; sharing them lets both
projects use one Python environment and one vault password. Any other names
work if you set `DIB7_VENV_BIN` and `VAULT_PASSWORD_FILE` to match:

```bash
sudo apt-get update
sudo apt-get install -y git python3-venv
python3 -m venv "$HOME/.dib7"
export DIB7_VENV_BIN="$HOME/.dib7/bin"
export PATH="$DIB7_VENV_BIN:$PATH"
python -m pip install -r requirements.txt
ansible-galaxy collection install --no-deps -r requirements.yml
```

The collections come from their Git repositories at pinned commits, not from
Ansible Galaxy. Keep `--no-deps`, so that nothing is looked up on Galaxy.

Keep the `PATH` and `DIB7_VENV_BIN` exports in your shell profile, or run them
in each shell before using the wrappers. Install Azure's collection SDK into
the same environment only when using Azure:

```bash
python -m pip install \
  -r "$HOME/.ansible/collections/ansible_collections/azure/azcollection/requirements.txt" \
  -c requirements-azure-constraints.txt
```

Target-specific Ubuntu packages are:

```bash
sudo apt-get install -y qemu-utils      # Azure, OpenStack, or GCP Windows guests
sudo apt-get install -y nbdkit nbdkit-plugin-dev pkg-config build-essential perl
                                        # datastore-direct plugin builds
sudo apt-get install -y dialog          # interactive dialogs (or install whiptail)
```

The pinned `govc` used by the project image can be built from its Go module on
the host. Go's checksum database verifies the downloaded module source:

```bash
sudo apt-get install -y golang-go
GOTOOLCHAIN=local CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
  go install github.com/vmware/govmomi/govc@v0.33.0
sudo install -D -m 0755 "$HOME/go/bin/govc" /usr/local/bin/govc
```

AWS migrations also need the AWS CLI v2; install it from
[AWS's official guide](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
The GCP migration and launch plays install the pinned Google Cloud CLI from a
SHA256-verified versioned archive when `gcloud` is missing. The install is
stored under `ARTIFACT_ROOT/tools/` (default `/work/migrate-v2v/tools/`) and
needs no root access. The container image also includes the same pinned CLI.

The AWS and GCP CLIs are not needed for other destinations. Review Broadcom's
OVF Tool terms before using the installer for a standard export migration.

Then verify the tools for the workflows you use:

```bash
ansible-galaxy collection list
ansible --version
govc version
./bin/install-ovftool.py                    # optional; downloads OVF Tool under Broadcom's terms
"${OVFTOOL_INSTALL_DIR:-${ARTIFACT_ROOT:-/work/migrate-v2v}/tools/ovftool-5.1.0}/ovftool" --version
qemu-img --version                          # Azure and OpenStack migrations, and GCP Windows guests
nbdkit --version                            # datastore-direct Azure and OpenStack migrations
./bin/install-nbdkit-vddk-plugin.py         # optional; built by datastore-direct preflight when absent
./bin/install-openvddk.py                   # optional; auto-installed by datastore-direct preflight
nbdkit "${ARTIFACT_ROOT:-/work/migrate-v2v}/tools/nbdkit-vddk-plugin/lib/nbdkit/plugins/nbdkit-vddk-plugin.so" \
  libdir="${OPENVDDK_INSTALL_DIR:-${ARTIFACT_ROOT:-/work/migrate-v2v}/tools/openvddk}" --dump-plugin | grep vddk_library_version
aws --version                               # AWS migrations
az --version                                # optional; Azure inspection only
command -v dialog || command -v whiptail    # interactive dialogs only
```

Collections installed outside the default path should be installed into the
same Python environment that runs Ansible, and so should the
`azure.azcollection` Python SDK requirements (see the note in
[requirements.yml](../requirements.yml)).

The vault helpers (`bin/*-vault.sh`) prefer the `ansible-vault` in
`$DIB7_VENV_BIN` (default `~/.dib7/bin`) and otherwise use the one on `PATH`.
