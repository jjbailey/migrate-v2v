#!/usr/bin/env python3
# bin/delete-migration-images.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Delete a single cataloged image set after controller confirmation."""

import argparse
import importlib
import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from catalog_common import default_catalog_path  # noqa: E402
from image_inventory import delete_image_set  # noqa: E402
from image_providers import provider_for  # noqa: E402

def expected_errors():
    """Errors a deletion is expected to hit: bad catalog/vault data, I/O, and
    the failures each cloud SDK reports. Only installed SDKs can raise theirs."""
    errors = [OSError, ValueError]
    for module, name in (("botocore.exceptions", "BotoCoreError"),
                         ("botocore.exceptions", "ClientError"),
                         ("azure.core.exceptions", "AzureError"),
                         ("google.auth.exceptions", "GoogleAuthError"),
                         ("requests", "RequestException"),
                         ("keystoneauth1.exceptions", "ClientException"),
                         ("openstack.exceptions", "SDKException")):
        try:
            errors.append(getattr(importlib.import_module(module), name))
        except (ImportError, AttributeError):
            continue
    return tuple(errors)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image_key", help="image-set key from the Maintenance inventory")
    parser.add_argument("--catalog", type=Path,
                        default=default_catalog_path("migration-catalog.json"),
                        help="migration catalog JSON file (default: "
                             "$MIGRATE_V2V_CATALOG_DIR/migration-catalog.json, or "
                             "$ARTIFACT_ROOT/catalogs/migration-catalog.json)")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{64}", args.image_key):
        parser.error("invalid image-set key")
    delete_image_set(args.catalog, args.image_key, provider_for)
    print("Image set deleted. The migration record is retired.")

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f"Image deletion failed: {error}")
    except Exception as error:
        if isinstance(error, expected_errors()):
            raise SystemExit(f"Image deletion failed: {error}")
        # A programming error: keep the traceback so it can be fixed.
        traceback.print_exc()
        raise SystemExit(f"Image deletion failed unexpectedly: {error}")
