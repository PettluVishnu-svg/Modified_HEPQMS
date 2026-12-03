import argparse
import os
from getpass import getpass

from backend.database.connection import init_pool, init_test_pool
from backend.services.user_service import (
    bootstrap_admin_account,
    normalize_username,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bootstrap the first active Admin account. Password is always entered securely."
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--test", action="store_true", help="Use the configured test database")
    target.add_argument("--production", action="store_true", help="Use the configured production database")
    args = parser.parse_args()

    if args.test:
        init_test_pool()
    else:
        confirmation = getpass(
            "Type PRODUCTION to confirm the Admin bootstrap target (input hidden): "
        )
        if confirmation != "PRODUCTION":
            raise SystemExit("Admin bootstrap cancelled.")
        init_pool()

    username = os.getenv("ADMIN_BOOTSTRAP_USERNAME")
    if not username:
        username = input("Initial Admin username: ")

    normalized = normalize_username(username)
    password = os.getenv("ADMIN_BOOTSTRAP_PASSWORD")
    if not password:
        password = getpass("Initial Admin password: ")
    confirmation = getpass("Confirm initial Admin password: ")
    if password != confirmation:
        raise SystemExit("Bootstrap cancelled: passwords do not match.")

    created = bootstrap_admin_account(normalized, password)
    if not created:
        raise SystemExit("Bootstrap cancelled: an active Admin account already exists.")
    print("[Bootstrap] Initial Admin account created.")


if __name__ == "__main__":
    main()
