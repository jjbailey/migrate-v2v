#!/bin/bash
# tests/validate.sh
# vim: set tabstop=4 shiftwidth=4 expandtab:

# Without set -e every check below could fail, be ignored, and the script
# would still print "Validation passed." and exit 0. Do not remove.
set -euo pipefail

# VALIDATE_FAST=1 skips the unit tests that run the real ansible-playbook
# (tests/playbook_support.py), which take most of a full run. Use it for a
# quick check while working; run the full gate before submitting.

# Resolve path settings while the caller's working directory is still active.
# The rest of this script changes to the repository root.
for validate_path_var in \
    VAULT_PASSWORD_FILE MIGRATE_V2V_VAULT_DIR MIGRATE_V2V_CATALOG_DIR \
    ARTIFACT_ROOT OVFTOOL_INSTALL_DIR OVFTOOL_ARCHIVE \
    OPENVDDK_INSTALL_DIR OPENVDDK_ARCHIVE VIRTIO_WIN \
    AZURE_SSH_KEY_FILE GCP_SSH_KEY_FILE OS_USER_DATA_FILE VCENTER_CA_BUNDLE ; do
    case "${!validate_path_var:-}" in
        "" | /*) ;;
        *) export "$validate_path_var=$PWD/${!validate_path_var}" ;;
    esac
done
unset validate_path_var

repo_dir="$(CDPATH= builtin cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." > /dev/null && builtin pwd -P)"
cd "$repo_dir"

failures=0

fail()
{
    echo "FAIL: $*" >&2
    failures=$((failures + 1))
}

echo "== ansible playbook syntax =="
for playbook in playbooks/*.yml ; do
    if ansible-playbook "$playbook" --syntax-check > /dev/null 2>&1 < /dev/null ; then
        echo "  ok   $playbook"
    else
        fail "$playbook failed --syntax-check"
    fi
done

echo "== shell syntax =="
mapfile -t shell_scripts < <(find -L bin local playbooks/templates -type f \( -name '*.sh' -o -name '*.sh.j2' \) 2> /dev/null)
if [ "${#shell_scripts[@]}" -eq 0 ] ; then
    fail "no shell scripts found to check"
else
    for script in "${shell_scripts[@]}" ; do
        if bash -n "$script" ; then
            echo "  ok   $script"
        else
            fail "$script failed bash -n"
        fi
    done
fi

echo "== shellcheck =="
# SC1007 is the intentional `CDPATH= builtin cd` idiom. local/ holds the
# maintainer's lab test wrappers and is not held to this gate.
if command -v shellcheck > /dev/null 2>&1 ; then
    if shellcheck -S warning --exclude=SC1007 bin/*.sh ; then
        echo "  ok   bin/*.sh"
    else
        fail "shellcheck reported warnings in bin/"
    fi
    if shellcheck -S warning playbooks/templates/*.sh.j2 ; then
        echo "  ok   playbooks/templates/*.sh.j2"
    else
        fail "shellcheck reported warnings in playbooks/templates/"
    fi
else
    echo "  skip shellcheck (not installed)"
fi

echo "== doc file references =="
# Every repository path or script name a tracked Markdown file mentions must
# exist, so renamed or deleted files cannot linger in the docs.
if python3 - << 'PYTHON' ; then
import fnmatch
import re
import subprocess
import sys
from pathlib import Path

# Paths the docs mention on purpose even though they are gone. The public
# GitHub export omits the maintainer-only local/ directory but retains guides
# that describe its helper scripts.
ALLOWED = {"vaults/env", "local/", "local/run-caddy.sh"}
# Runtime vault files under $MIGRATE_V2V_VAULT_DIR, outside the repository,
# which the docs name by file name.
RUNTIME_FILES = {f"{name}.yml" for name in ("aws", "azure", "gcp", "openstack", "vsphere")}

# Outside a Git checkout (a tarball or other copy), fall back to every file
# below the tree, skipping hidden directories, as the YAML check does.
try:
    listed = subprocess.run(["git", "ls-files", "-z"], capture_output=True,
                            text=True, check=True).stdout.split("\0")
except (OSError, subprocess.CalledProcessError):
    listed = [str(path) for path in Path(".").rglob("*")
              if path.is_file() and not any(part.startswith(".") for part in path.parts)]
tracked = [path for path in listed if path and Path(path).exists()]
dirs = {str(parent) + "/" for path in tracked for parent in Path(path).parents if str(parent) != "."}
basenames = {Path(path).name for path in tracked}
# The public export excludes private vault and catalog contents (see
# local/rsync-to-migrate-v2v.sh), so tracked files there are only validated
# when present.
private_dirs = [d for d in ("vaults/", "catalogs/")
                if not any(path.startswith(d) and Path(path).name != ".gitignore" for path in tracked)]
path_ref = re.compile(r"(?<![\w./-])(?:\./)?((?:bin|local|playbooks|tests|doc|examples|catalogs|vaults)/[\w./*-]*)")
bare_ref = re.compile(r"`([\w.-]+\.(?:sh|py|yml|md))`")

rc = 0
for doc in sorted(path for path in tracked if path.endswith(".md")):
    for number, line in enumerate(Path(doc).read_text(encoding="utf-8").splitlines(), 1):
        refs = [m.group(1).rstrip(".") for m in path_ref.finditer(line)]
        for ref in refs:
            if ref in ALLOWED or ref.startswith(tuple(private_dirs)) or ref in dirs or ref + "/" in dirs or ref in tracked:
                continue
            if "*" in ref and fnmatch.filter(tracked, ref):
                continue
            print(f"  {doc}:{number}: {ref} is not tracked", file=sys.stderr)
            rc = 1
        for name in bare_ref.findall(line):
            if name in RUNTIME_FILES:
                continue
            if name not in basenames and not any(ref.endswith("/" + name) for ref in refs):
                print(f"  {doc}:{number}: {name} is not tracked", file=sys.stderr)
                rc = 1
sys.exit(rc)
PYTHON
    echo "  ok   Markdown file references"
else
    fail "Markdown docs reference files that do not exist"
fi

echo "== vaults =="
# The playbooks load every credential from these encrypted files; make sure
# each one present is actually vault-encrypted (plaintext here would both fail
# at runtime and risk leaking secrets). Which ones a host needs depends on its
# targets; the schema check below requires vsphere.yml when it can decrypt.
vault_dir=${MIGRATE_V2V_VAULT_DIR:-/work/migrate-v2v/vaults}
vault_files=$(find "$vault_dir" -maxdepth 1 -type f -name '*.yml' -print 2> /dev/null | sort || true)
if [ -z "$vault_files" ] ; then
    echo "  skip vaults (none in $vault_dir; public checkout)"
fi
while IFS= read -r vault ; do
    [ -n "$vault" ] || continue
    if [ -s "$vault" ] && head -n 1 "$vault" | grep -q '^[$]ANSIBLE_VAULT;' ; then
        echo "  ok   $vault"
    else
        fail "$vault is missing, empty, or not an encrypted Ansible vault"
    fi
done <<< "$vault_files"

# Optional: decrypt the vaults and check their schemas (vsphere.yml required,
# each cloud vault when present). Skipped silently when the vault password is missing so
# the gate still runs on machines without credentials.
# Same lookup as bin/ansible-run.sh: an explicitly set VAULT_PASSWORD_FILE
# must name a non-empty readable file (ansible-run.sh exits 2 otherwise, so a
# silent fallback here would pass a gate the real run fails); unset, the
# default file is used when present.
vault_pass="$HOME/.dib-vault-pass"
if [ -n "${VAULT_PASSWORD_FILE:-}" ] ; then
    if [ -s "$VAULT_PASSWORD_FILE" ] && [ -r "$VAULT_PASSWORD_FILE" ] ; then
        vault_pass=$VAULT_PASSWORD_FILE
    else
        fail "VAULT_PASSWORD_FILE=$VAULT_PASSWORD_FILE is not a readable, non-empty file"
        vault_pass=
    fi
fi
if [ -n "$vault_files" ] && [ -n "$vault_pass" ] && [ -s "$vault_pass" ] && command -v ansible-vault > /dev/null 2>&1 ; then
    echo "== vault schema =="
    if python3 tests/check_vault_schema.py "$vault_pass" "$vault_dir" ; then
        echo "  ok   vault schemas (vsphere/openstack/aws/gcp/azure)"
    else
        fail "vault schema check failed"
    fi
else
    echo "  skip vault schema check (no vault password or ansible-vault)"
fi

echo "== Python syntax =="
python_checked=0
while IFS= read -r script ; do
    python_checked=$((python_checked + 1))
    if python3 -m py_compile "$script" ; then
        echo "  ok   $script"
    else
        fail "$script failed py_compile"
    fi
done < <(find bin local tests web playbooks/action_plugins -type f -name '*.py' -not -path '*/__pycache__/*' 2> /dev/null)
if [ "$python_checked" -eq 0 ] ; then
    fail "no Python files found to check"
fi

echo "== pyflakes =="
# Unused imports and variables, undefined names. CI installs pyflakes; a
# local run without it skips the check, as with shellcheck.
if command -v pyflakes > /dev/null 2>&1 ; then
    if pyflakes bin local tests web playbooks/action_plugins ; then
        echo "  ok   no pyflakes warnings"
    else
        fail "pyflakes reported warnings"
    fi
else
    echo "  skip pyflakes (not installed)"
fi

echo "== catalogs =="
# append-migration-catalog.py / append-deployment-catalog.py are the
# gatekeepers for entry-level validation (required fields, non-empty
# strings, disk and image order) at write time. Run every row already on
# disk back through those same validators, so a hand edit or a row written
# before a validator was tightened is caught here rather than at launch.
catalog_dir=${MIGRATE_V2V_CATALOG_DIR:-/work/migrate-v2v/catalogs}
if python3 - "$catalog_dir" << 'PYTHON' ; then
import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, "bin")

def validator(filename):
    spec = importlib.util.spec_from_file_location(filename.replace("-", "_")[:-3], Path("bin") / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate

expected = {
    "migration-catalog.json": ("migrations", validator("append-migration-catalog.py")),
    "deployment-catalog.json": ("deployments", validator("append-deployment-catalog.py")),
}
rc = 0
catalog_dir = Path(sys.argv[1])
for path in sorted(catalog_dir.glob("*.json")) if catalog_dir.is_dir() else []:
    if path.name not in expected:
        continue
    list_key, validate = expected[path.name]
    data = json.loads(path.read_text())
    if data.get("schema_version") != 1 or not isinstance(data.get(list_key), list):
        raise SystemExit(f"{path}: expected schema_version 1 and a {list_key} list")
    for position, entry in enumerate(data[list_key]):
        try:
            if not isinstance(entry, dict):
                raise ValueError("row is not an object")
            validate(entry)
        except ValueError as error:
            name = entry.get("vm_name", "<unknown>") if isinstance(entry, dict) else "<unknown>"
            print(f"  {path}: {list_key}[{position}] ({name}): {error}", file=sys.stderr)
            rc = 1
    print(f"  ok   {path}: {len(data[list_key])} row(s) checked")
sys.exit(rc)
PYTHON
    echo "  ok   catalogs (if present) pass the append validators"
else
    fail "catalog validation failed"
fi

echo "== yaml parse =="
if python3 - << 'PYTHON' ; then
import subprocess
import sys
from pathlib import Path

import yaml

# Tracked files plus untracked ones Git does not ignore, so an ignored
# .ansible/ collection cache or other local clutter is not parsed. Outside a
# Git checkout, fall back to a walk that skips hidden directories.
try:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        capture_output=True, check=True).stdout.decode().split("\0")
    candidates = [Path(name) for name in listed if name]
except (OSError, subprocess.CalledProcessError):
    candidates = [path for path in Path(".").rglob("*")
                  if not any(part.startswith(".") for part in path.parts)]
rc = 0
for path in sorted(path for path in candidates
                   if path.suffix in {".yml", ".yaml"} and path.is_file()):
    try:
        yaml.safe_load(path.read_text())
    except Exception as exc:
        print(f"  {path}: {exc}", file=sys.stderr)
        rc = 1
sys.exit(rc)
PYTHON
    echo "  ok   all yaml parsed"
else
    fail "YAML parse error"
fi

echo "== unit tests =="
if [ "${VALIDATE_FAST:-}" = "1" ] ; then
    echo "  note VALIDATE_FAST=1: skipping the ansible-playbook tests"
fi
# A test that skips (a missing nbdkit, qemu-img or ansible-playbook, say)
# still lets the run succeed, but say so: "ok" alone would read as though
# every test ran.
if python3 - << 'PYTHON' ; then
import os
import sys
import unittest

loader = unittest.defaultTestLoader
suite = unittest.TestSuite([loader.discover("tests", pattern="test_*.py")])
# web/tests is not a package; its modules import web from the repository
# root, which is on sys.path for this script. A public checkout may not ship
# web/, as the file checks above also allow.
if os.path.isdir("web/tests"):
    suite.addTests(loader.discover("web/tests", pattern="test_*.py",
                                   top_level_dir="web/tests"))
# Name each test as it runs: the ansible-playbook tests can each take a
# minute or more, and without names a slow test reads as a hang.
result = unittest.TextTestRunner(verbosity=2).run(suite)
if result.skipped:
    reasons = sorted({reason for _, reason in result.skipped})
    print(f"  WARN {len(result.skipped)} unit test(s) skipped: {'; '.join(reasons)}")
sys.exit(0 if result.wasSuccessful() else 1)
PYTHON
    echo "  ok   focused unit tests"
    # After the tests, which re-create bin/ and tests/ caches by importing.
    rm -rf bin/__pycache__ local/__pycache__ tests/__pycache__ \
        web/__pycache__ web/tests/__pycache__ playbooks/action_plugins/__pycache__
else
    fail "focused unit tests failed"
fi

echo "== Ansible collection versions =="
if python3 - << 'PYTHON' ; then
import re
import subprocess

import yaml

requirements = yaml.safe_load(open("requirements.yml", encoding="utf-8"))
result = subprocess.run(
    ["ansible-galaxy", "collection", "list"],
    check=True,
    capture_output=True,
    text=True,
)
for requirement in requirements.get("collections", []):
    name = requirement["name"]
    expected = str(requirement["version"])
    versions = re.findall(
        rf"^{re.escape(name)}\s+(\S+)\s*$",
        result.stdout,
        flags=re.MULTILINE,
    )
    if versions != [expected]:
        found = ", ".join(versions) if versions else "not installed"
        raise SystemExit(f"{name}: expected {expected}, found {found}")
PYTHON
    echo "  ok   installed collections match requirements.yml"
else
    fail "installed Ansible collections do not match requirements.yml"
fi

echo "== Galaxy fallback =="
if python3 - << 'PYTHON' ; then
import yaml

def load(path):
    with open(path, encoding="utf-8") as stream:
        return yaml.safe_load(stream)["collections"]

# Repository names differ from collection names, and tags may start with "v".
aliases = {
    "ansible-collections-openstack": "openstack.cloud",
    "azure": "azure.azcollection",
}
fallback = {}
for entry in load("requirements-git.yml"):
    repository = entry["name"].rsplit("/", 1)[-1].removesuffix(".git")
    fallback[aliases.get(repository, repository)] = str(entry["version"]).removeprefix("v")
for entry in load("requirements.yml"):
    name, expected = entry["name"], str(entry["version"])
    if fallback.get(name) != expected:
        raise SystemExit(f"{name}: requirements.yml has {expected}, "
                         f"requirements-git.yml has {fallback.get(name, 'nothing')}")
PYTHON
    echo "  ok   requirements-git.yml matches requirements.yml"
else
    fail "requirements-git.yml does not match requirements.yml"
fi

echo "== Python requirements =="
# Playbooks run bin/ scripts with the python3 on PATH, while collection modules
# run under the Python that runs ansible-playbook; both need requirements.txt.
if command -v ansible-playbook > /dev/null 2>&1 ; then
    ansible_python="$(ansible-playbook --version 2>/dev/null | sed -n 's/^ *python version = .*(\(\/[^)]*\))$/\1/p' || true)"
else
    ansible_python=""
    echo "  WARN ansible-playbook is not installed; cannot inspect its Python runtime" >&2
fi
for python_bin in python3 "${ansible_python:-python3}" ; do
    if "$python_bin" - << 'PYTHON' ; then
from importlib.metadata import PackageNotFoundError, version

from packaging.requirements import Requirement

problems = []
for line in open("requirements.txt", encoding="utf-8"):
    line = line.split("#", 1)[0].strip()
    if not line:
        continue
    requirement = Requirement(line)
    try:
        installed = version(requirement.name)
    except PackageNotFoundError:
        problems.append(f"{requirement.name}: not installed")
        continue
    if not requirement.specifier.contains(installed, prereleases=True):
        problems.append(f"{requirement.name}: {installed} does not satisfy {requirement.specifier}")
if problems:
    raise SystemExit("; ".join(problems))
PYTHON
        echo "  ok   $python_bin satisfies requirements.txt"
    else
        fail "$python_bin does not satisfy requirements.txt"
    fi
done

if [ "$failures" -ne 0 ] ; then
    echo "Validation FAILED: $failures problem(s)." >&2
    exit 1
fi

echo "Validation passed."
