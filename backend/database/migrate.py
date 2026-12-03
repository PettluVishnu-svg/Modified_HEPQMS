import argparse
from getpass import getpass
import sys

from backend.database.connection import (
    execute_migration,
    execute_schema,
    init_pool,
    init_test_pool,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply the RBAC SQL migration to an explicitly selected database."
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--test", action="store_true", help="Use the configured test database")
    target.add_argument("--production", action="store_true", help="Use the configured production database")
    parser.add_argument(
        "--migration",
        default="001_add_rbac.sql",
        help="Migration filename to apply (default: 001_add_rbac.sql)",
    )
    args = parser.parse_args()

    if args.production:
        confirmation = getpass(
            "Type PRODUCTION to confirm the migration target (input hidden): "
        )
        if confirmation != "PRODUCTION":
            raise SystemExit("Migration cancelled.")

    if args.test:
        init_test_pool()
        print("[Migration] Target: test database")
    else:
        init_pool()
        print("[Migration] Target: production database")

    try:
        execute_schema()
        status = execute_migration(args.migration)
    except Exception as exc:
        print(f"[Migration] FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"[Migration] {status}: {args.migration}")


if __name__ == "__main__":
    main()
