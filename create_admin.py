"""Create the first admin account (or reset an admin's password).

    python create_admin.py

Run it on your own computer with DATABASE_URL in .env. Afterwards, the admin can
create the other team members from the app (Step 4) or via the API.
"""
import getpass
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from db import close_pool
from auth import (
    MIN_PASSWORD_LENGTH, DuplicateEmail, find_user_by_email, hash_password,
    insert_user, update_user,
)


def main() -> int:
    email = input("Admin email: ").strip().lower()
    name = input("Full name: ").strip()
    if "@" not in email or not name:
        print("Email and name are required.")
        return 1

    password = getpass.getpass(f"Password (min {MIN_PASSWORD_LENGTH} characters, hidden): ")
    if len(password) < MIN_PASSWORD_LENGTH:
        print("Password too short.")
        return 1
    if password != getpass.getpass("Repeat password: "):
        print("Passwords do not match.")
        return 1

    existing = find_user_by_email(email)
    if existing:
        answer = input("That email already exists. Reset its password and make it an admin? [y/N] ")
        if answer.strip().lower() != "y":
            print("Nothing changed.")
            return 0
        update_user(existing["id"], {
            "password_hash": hash_password(password),
            "role": "admin",
            "is_active": True,
        })
        print(f"Updated {email}.")
        return 0

    try:
        insert_user(email, name, hash_password(password), "admin")
    except DuplicateEmail:
        print("That email already exists.")
        return 1
    print(f"Admin created: {email}")
    close_pool()
    return 0


if __name__ == "__main__":
    sys.exit(main())
