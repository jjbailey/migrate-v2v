# Vaults Required by the Playbooks

[Documentation index](README.md) · [Configuration](configuration.md)

<!-- markdownlint-disable MD013 -->

Run the commands below from the repository root, as the account that owns
`ARTIFACT_ROOT`. Keep the vault password file outside that directory and back
it up separately; see [artifact storage and backup](configuration.md#artifact-root).

## Secrets

All credentials live in the Ansible-vault-encrypted files under
`$ARTIFACT_ROOT/vaults/` (`/work/migrate-v2v/vaults/` when unset).
`MIGRATE_V2V_VAULT_DIR` overrides that directory. See [Artifact Root](configuration.md#artifact-root)
for shared path settings. The vault password is looked up in this order (see `bin/ansible-run.sh`):

1. a vault option on the command line (`--ask-vault-pass`,
   `--vault-password-file <file>`, or `--vault-id`);
2. `VAULT_PASSWORD_FILE`. If it is set but names a missing, unreadable or
   empty file, the run stops (exit 2) instead of trying the next source;
3. Ansible's own `ANSIBLE_VAULT_PASSWORD_FILE` or
   `ANSIBLE_VAULT_IDENTITY_LIST`, which the wrapper leaves to Ansible;
4. `~/.dib-vault-pass`;
5. an interactive prompt.

### Editing a Vault

Edit (or create) a vault with its helper, which uses the same lookup order.
The dialog pickers that list vault entries follow it too, so a bad
`VAULT_PASSWORD_FILE` stops them rather than silently using another
password. Keep the password file outside
the repository with owner-only permissions:

```bash
chmod 600 "$HOME/.dib-vault-pass"
```

```bash
./bin/aws-vault.sh                      # aws.yml under the resolved vault directory
./bin/azure-vault.sh                    # azure.yml under the resolved vault directory
./bin/gcp-vault.sh                      # gcp.yml under the resolved vault directory
./bin/openstack-vault.sh                # openstack.yml under the resolved vault directory
./bin/vsphere-vault.sh                  # vsphere.yml under the resolved vault directory
```

When upgrading from a checkout that still keeps its vaults in the repository's
`vaults/` directory, move them once. Until you do, the playbooks fail to find
`vsphere.yml`, and a vault helper opens a new, empty vault instead of yours.
The old files do not show in `git status`, because `vaults/.gitignore` ignores
everything in that directory:

```bash
vault_dir="${MIGRATE_V2V_VAULT_DIR:-${ARTIFACT_ROOT:-/work/migrate-v2v}/vaults}"
install -d -m 750 "${ARTIFACT_ROOT:-/work/migrate-v2v}"
install -d -m 700 "$vault_dir"
mv -n vaults/*.yml "$vault_dir/"
chmod 600 "$vault_dir/"*.yml
```

For a Docker bind mount, mount `/work/migrate-v2v` at that same container path
and run the container with the host directory owner's UID and GID. Create the
workspace with mode `750` and the vault directory with mode `700`, as above
(the vault helpers and the example setup scripts create theirs that way), and
keep vault files at mode `600`, so a different non-root container user cannot
read or write them. Directories the playbooks
and catalog tools create below the workspace follow the process umask.

For the vault password, use a separate read-only file mount. Mount the host's
`$HOME/.dib-vault-pass` at `/run/secrets/migrate-v2v-vault-password` in the
container and set `VAULT_PASSWORD_FILE` to that container path. This works
with a direct Docker bind mount or a file-backed Compose secret; Swarm can
provide a native Docker secret at the same path. The variable contains only
the path, not the password. Do not pass the password as an environment value
or build argument, bake it into the image, or put it in the shared workspace.
For interactive runs, the existing vault prompt also works. The container
needs `ansible-vault`, either on `PATH` or under `DIB7_VENV_BIN`.

The helpers are symlinks to `bin/edit-vault.sh`; set `VAULT=<path>` and run
`bin/edit-vault.sh` for any other file. For example, to edit a separate staging
vault:

```bash
VAULT="${MIGRATE_V2V_VAULT_DIR:-${ARTIFACT_ROOT:-/work/migrate-v2v}/vaults}/aws-staging.yml" ./bin/aws-vault.sh
```

The playbooks still load `aws.yml` from the configured vault directory; editing a
separate file does not select it for migration. Plain
`ansible-vault edit "${MIGRATE_V2V_VAULT_DIR:-${ARTIFACT_ROOT:-/work/migrate-v2v}/vaults}/aws.yml" --vault-password-file ~/.dib-vault-pass`
works too.

The provider sections below define the vault layouts.

The control host is assumed to be single-user, or used only by trusted
admins. `no_log` keeps credentials out of Ansible output, and secrets stay
out of `environment:`, which Ansible puts on an `sh -c 'VAR=...'` command
line that `ps` shows to every local user: `govc` calls and the AWS S3 upload
read theirs on stdin through `bin/exec-with-stdin-env.sh`, and the
`amazon.aws` and Azure modules take theirs as module parameters. One
exposure remains: the vCenter password in the `ovftool` export URL, readable
in `ps` for the whole export. On a shared host, mount `/proc` with
`hidepid=2`.

## Credentials for the bin/ Tools

The playbooks read only the vaults. The standalone reconcile tools
(`reconcile-catalog-*.py`) and `enable-cbt.py` follow the usual
command-line > environment > config-file convention, with cached logins
last:

1. An explicit command-line choice: `--profile` (AWS), `--credentials-file`
   (GCP), `--cloud` (OpenStack).
2. Credential variables exported in the shell: `AWS_PROFILE`,
   `AWS_ACCESS_KEY_ID`, or `AWS_WEB_IDENTITY_TOKEN_FILE`; `AZURE_TENANT`,
   `AZURE_CLIENT_ID`, and `AZURE_SECRET` (or the SDK's `*_ID`/`CLIENT_SECRET`
   spellings); `GOOGLE_APPLICATION_CREDENTIALS`; `OS_CLOUD` or `OS_AUTH_URL`
   (with the rest of `OS_*`); `VCENTER_USERNAME` and `VCENTER_PASSWORD`.
3. The vault entry for the account, subscription, project, or vCenter in
   scope, matched the way the playbooks match it.
4. Cached logins: the default `~/.aws` profile or an instance profile,
   `az login` or managed identity, the gcloud application-default login.
   OpenStack has no such fallback and stops with a message instead.

So a shell with nothing exported uses the vault, and exporting credentials
overrides it for that shell without editing the vault. The vault is
decrypted only when steps 1 and 2 did not decide, so a user working from
exported credentials is never asked for the vault password; one that exists
but cannot be decrypted stops the run rather than falling through to a cached
login. The password comes from `VAULT_PASSWORD_FILE`, else
`~/.dib-vault-pass`, else an interactive prompt. A `VAULT_PASSWORD_FILE` that
is set but missing, unreadable or empty stops the run, as it does for the
playbook wrappers, `edit-vault.sh` and the dialog pickers. See
[Secrets](#secrets) for the full order.

Each reconcile prints the source it used, for example `(credentials: vault
entry 'lab')` or `(credentials: AZURE_* environment; azure.yml not
consulted)`; the second form is the cue to check for a stale export. They
also refuse to run when the credentials belong to a different account,
subscription, or project than the catalog scope. `--vault` names another
vault file.

The `*-project-facts.py` scripts feed the launch dialogs, so they select the
same vault entry the launch playbook will use. With no PROJECT argument,
`openstack-project-facts.py` can use `OS_*`, and `aws-project-facts.py` can use
exported AWS credentials or `--profile` instead of the vault.

## AWS Vault

aws.yml

```yaml
aws_projects:
  "123456789012":
    aws_account_id: "123456789012"
    aws_region: "my-region"
    s3_bucket: "my-bucket"
    vmimport_role_name: "vmimport-role"
    # Optional: aws_profile (alias profile), aws_access_key_id,
    # aws_secret_access_key, aws_session_token. account_id is accepted as an
    # alias of aws_account_id. A profile is used only when the entry has no
    # access keys.
```

Select an account with `-e aws_target_project=<key-or-account-id>`. A
single-entry map is auto-selected; there is no separate default-account
setting. A legacy flat mapping containing
`aws_region`, `s3_bucket`, and `vmimport_role_name` remains supported.
When both layouts exist and no account is specified, the playbook and facts
tool use the legacy mapping; an explicit account selects `aws_projects`.

`bin/aws-project-facts.py` reads `aws.yml` and selects an account
the same way the playbooks do (vault key, account ID, or profile).
Without exported AWS credentials, `bin/reconcile-catalog-aws.py` uses the
entry whose key or `aws_account_id` matches the catalog's account (see
[Credentials for the bin/ Tools](#credentials-for-the-bin-tools)).

The `amazon.aws` modules receive explicit credential parameters through
`module_defaults`; keys stay out of task environments and process command
lines. The AWS CLI upload receives credentials over stdin. If the vault keys
are empty, boto3 can use local `~/.aws` configuration or an instance profile;
the playbooks warn when no credentials resolve.

## Azure Vault

azure.yml

```yaml
azure_projects:
  my-subscription:
    tenant_id: "00000000-0000-0000-0000-000000000000"
    subscription_id: "11111111-1111-1111-1111-111111111111"
    client_id: "22222222-2222-2222-2222-222222222222"
    client_secret: "client-secret"
    resource_group: "my-rg"
    location: "westus2"
    storage_account: "mystorageaccount"
    # Optional: storage_container (defaults to migrate-v2v-images)
```

Each entry holds one service principal and where its migration lands: the
subscription the principal works in, the existing resource group for
managed images and snapshots, the location for those artifacts and the
staging storage account, and the storage account VHDs are staged in (3-24
lowercase letters and digits; created when missing, used as-is when it
exists). Select a subscription with `-e
azure_target_project=<vault-key-or-subscription-id>`; a single-entry map is
auto-selected. This is the same file and schema `dib7` uses, so the two
repositories can share one vault.

Credentials reach the `azure.azcollection` modules through `module_defaults`.
The page-blob uploader reads the service principal from a temporary
owner-only file. Its command arguments carry the path to that file.
`bin/reconcile-catalog-azure.py` and `bin/azure-project-facts.py` decrypt
this vault and use the matching entry's service principal, so a personal
`az login` (which Entra ID security defaults may block) is not needed.
Exported `AZURE_TENANT`/`AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, and
`AZURE_SECRET`/`AZURE_CLIENT_SECRET` override the vault for
`reconcile-catalog-azure.py`; `az login` is tried only when neither has
credentials for the subscription.

## GCP Vault

gcp.yml

```yaml
gcp_projects:
  my-project:
    gcp_project: "my-project"
    gcs_bucket: "my-bucket"
    gcp_import_location: "us-central1"
    service_account_key: |
      {
        "type": "service_account",
        "project_id": "my-project",
        "client_email": "you@my-project.iam.gserviceaccount.com"
      }
```

Select a project with `-e gcp_target_project=<key-or-project-id>`; the
request matches an entry's key, its `gcp_project`, or an optional entry-level
`project_id`. Keep each `gcp_projects` key equal to its `gcp_project`:
`tests/check_vault_schema.py` (run by `tests/validate.sh`) rejects a key that
differs, even though the playbooks accept it. A single-entry map is
auto-selected. A legacy flat mapping containing
`gcp_project`, `gcs_bucket`, optional `gcp_import_location`, and
`service_account_key` remains supported.
When both layouts exist and no project is specified, the playbook and facts
tool use the legacy mapping; an explicit project selects `gcp_projects`.

`bin/gcp-project-facts.py` reads `gcp.yml` and selects a project
the same way the playbooks do (vault key, `gcp_project`, or `project_id`).

Create the staging bucket before migration. Preflight checks that the
configured bucket is accessible before taking a snapshot or exporting the VM;
it does not create the bucket. The service account needs GCS, Compute, Cloud
Build, and M2VM permissions; see [required privileges](configuration.md#required-privileges).

### `gcp_import_location`

Optional; `us-central1` when the entry leaves it out. The region the Migrate
to Virtual Machines _import job_ runs in - the value
passed to `gcloud compute migration image-imports --location`. It is easy to
misread this as a storage setting, so, concretely, it does **not** control:

- **Where `gcs_bucket` lives.** A bucket's location is fixed when the bucket
  is created and is not settable from here. The import reads the staged VMDK
  across regions perfectly well when the two differ.
- **Where the finished image lives.** A GCE Compute image is a _global_
  resource, so the imported image is equally usable from every region no
  matter which one converted it.

So this is purely a choice of which region does the conversion work, and a
new run can use another region - for example to route around a regional
outage:

```sh
./bin/migrate-gcp-vm.sh -e vm_name=my-vm -e gcp_import_location=us-east1
```

A failed run resumes only in the location it started in. To move a failed
run to another region, start a new run there, then remove the old run's
staging objects (`gcloud storage rm --recursive
gs://<bucket>/migrate-v2v/<old-run-id>/`) and any images it created
(`<vm>-migration-<old-run-id>-disk-N`).

On 2026-08-12 the import service in `us-central1` failed four consecutive
times at the `loadingSourceFiles` step with `code 13`, "Internal migration
service error", while the byte-identical staged object imported cleanly in
`us-east1`. If an import fails with an internal error and no useful detail,
retrying in another region is the fastest way to tell a bad artifact apart
from a bad region.

## OpenStack Vault

openstack.yml

```yaml
openstack_projects:
  my-project-a:
    auth_url: "https://keystone.example.com:5000/v3"
    username: "my-username"
    password: "my-password"
    project_name: "my-project-a"
    project_id: "project-id-a"
    region_name: "my-region"
    user_domain_name: "Default"
    project_domain_name: "Default"
  my-project-b:
    auth_url: "https://keystone.example.com:5000/v3"
    username: "my-username"
    password: "my-password"
    project_name: "my-project-b"
    project_id: "project-id-b"
    region_name: "my-region"
    user_domain_name: "Default"
    project_domain_name: "Default"

# A legacy single-project openstack_auth mapping remains supported.
```

A vault may contain the legacy single `openstack_auth` mapping, an
`openstack_projects` mapping, or both. Select a project with
`-e openstack_target_project=<vault-key-or-project-name-or-project-id>`; with
no explicit target, the legacy mapping is used when present, and otherwise a
single-entry map is selected automatically. Quote numeric project names and IDs.
`region_name` should be set for multi-region clouds and is recorded on the
image catalog entry.

Without `--cloud` or exported `OS_*` credentials,
`bin/reconcile-catalog-openstack.py` uses the entry whose key,
`project_name`, or `project_id` matches the catalog's project, and only that
entry (no `clouds.yaml` values are mixed in). See
[Credentials for the bin/ Tools](#credentials-for-the-bin-tools).

`bin/openstack-project-facts.py` also reads `openstack.yml` and selects a
project the same way the playbooks do (vault key, `project_name`, or
`project_id`). See
[OpenStack Launch Networking](providers/openstack.md#openstack-launch-networking).

The wrappers use `OS_PROJECT_NAME` as the project selector and honor
`OS_REGION_NAME` when the selected vault project does not specify a region.
Other `OS_*` launch settings are convenience options for that project;
authentication remains in the encrypted vault. Keep each project key equal
to its `project_name`. Quote numeric keys and names so they remain strings.
`project_id` is optional and recommended for ID-scoped clouds. It is recorded
as `openstack_project_id` for catalog matching; `region_name` is also recorded.
A single-region cloud may leave the region empty, in which case reconciliation
uses the credentials' default region.

## vSphere Vault

`vsphere.yml`

```yaml
vsphere_projects:
  example:
    vcenter_hostname: "my-vcenter"
    vcenter_username: "my-admin-user"
    vcenter_password: "my-admin-password"
    datacenter: "Datacenter"
    validate_certs: true
    # Optional: govc_insecure ("1" or "0") overrides the GOVC_INSECURE value
    # govc gets, which otherwise follows validate_certs.
    # Optional guest SSH login, used only by bin/stage-v2v.sh
    ssh_username: "root"
    ssh_password: "my-guest-password"
    ssh_private_key_file: "~/.ssh/id_ed25519"
  other-site:
    vcenter_hostname: "other-vcenter"
    vcenter_username: "my-admin-user"
    vcenter_password: "other-password"
    datacenter: "Other-Datacenter"
    validate_certs: true

# A legacy flat vcenter_hostname/vcenter_username/vcenter_password mapping
# remains supported.
```

Unless `VCENTER_USERNAME` and `VCENTER_PASSWORD` are exported,
`bin/enable-cbt.py` selects its vCenter the same way (`--vcenter
<key-or-hostname>`), taking the datacenter and `validate_certs` from the
entry.

Select a vCenter with `-e vsphere_target_vcenter=<key-or-hostname>`. A
single-entry map is auto-selected. The optional guest-login `ssh_*` keys may
also be set flat at the top level or with `-e`, which override the selected
entry; unset values fall back to the inventory, ssh-agent, or `~/.ssh/config`.
Each migration catalog row records the selected vCenter key as
`source_vcenter_key` (or `legacy` for the flat mapping) alongside
`source_vcenter`, so a row names the vCenter it came from.

The selected entry's `datacenter` falls back to the existing playbook variable
(default `Datacenter`). Its `validate_certs` (default `true`) controls the
VMware modules, OVF Tool, and govc; `govc_insecure` can override govc alone.
When no explicit vCenter is selected, legacy flat credentials take precedence
if present, including when `vsphere_projects` is also present. A legacy flat
vault can set `GOVC_INSECURE` directly.

The migration wrappers forward `VSPHERE_TARGET_VCENTER`. When set, the selected
entry supplies the datacenter and `VCENTER_DATACENTER` is ignored; that variable
is a legacy single-vCenter override. `VALIDATE_CERTS` is forwarded only when
explicitly set.

A launch stops when `VM_NAME` has completed migrations from more than one
`source_vcenter_key`, instead of guessing which VM was meant. Name the run with
`MIGRATION_ID=<clone-name>` (`-e migration_id=`); the `bin/lookup-migration-*.py`
tools also accept `--source-vcenter-key`. Reconciliation checks cloud resource
IDs and does not use the vCenter key.

A shared dib7 vault can also contain these optional Content Library defaults;
this repository does not read them:

```yaml
vsphere_content_library: "my-content-library"
vsphere_template_name: "inventory-item-base.tmpl"
```

## Value precedence

Precedence is `-e` / `--extra-vars` > vault files > playbook defaults. Secrets
belong in the encrypted vaults. `vaults/env`, `secrets/vcenter_password.txt`,
and the old `VCENTER_PASSWORD` / `AWS_*` passthroughs are gone. Standalone tools
have the separate credential lookup described under
[Credentials for the bin/ Tools](#credentials-for-the-bin-tools).
