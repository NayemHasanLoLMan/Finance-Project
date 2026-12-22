#!/usr/bin/env python3
"""Verify application authentication and read access to the LCDA SharePoint list."""

import sys

from engine.sharepoint import SharePointAPIError, SharePointError, SharePointGraphClient


def main() -> int:
    client = SharePointGraphClient()
    try:
        client.validate_configuration()
        result = client.test_connection()
    except SharePointAPIError as exc:
        code = f", Graph code {exc.code}" if exc.code else ""
        print(
            f"SharePoint verification failed: Graph returned HTTP {exc.status_code}{code}: {exc}",
            file=sys.stderr,
        )
        return 1
    except SharePointError as exc:
        print(f"SharePoint verification failed: {exc}", file=sys.stderr)
        return 1

    print("SharePoint verification succeeded.")
    print(f"Site: {result['site_name']}")
    print(f"List ID: {result['list_id']}")
    print(f"Columns: {result['column_count']}")
    print(f"Sample item IDs retrieved: {len(result['sample_item_ids'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
