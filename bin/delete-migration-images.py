#!/usr/bin/env python3
# bin/delete-migration-images.py
# vim: set tabstop=4 shiftwidth=4 expandtab:

"""Delete a single cataloged image set after controller confirmation."""

import argparse
import re

from catalog_common import default_catalog_path
from image_inventory import delete_image_set
from image_providers import provider_for

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image_key", help="image-set key from the Maintenance inventory")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{64}", args.image_key):
        parser.error("invalid image-set key")
    delete_image_set(default_catalog_path("migration-catalog.json"), args.image_key, provider_for)
    print("Image set deleted. The migration record is retired.")

if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Image deletion failed: {error}")
