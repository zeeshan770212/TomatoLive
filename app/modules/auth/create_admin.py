"""Create an admin account: python -m app.modules.auth.create_admin admin@example.com"""

import sys
from getpass import getpass

from pydantic import ValidationError

from app.errors import ConflictError
from app.modules.auth.schemas import RegisterRequest
from app.modules.auth.service import create_user


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python -m app.modules.auth.create_admin EMAIL")
    try:
        account = RegisterRequest(email=sys.argv[1], password=getpass("Password: "))
        print(f"Created admin {create_user(account.email, account.password, 'ADMIN')}")
    except ValidationError as exc:
        sys.exit("; ".join(f"{e['loc'][0]}: {e['msg']}" for e in exc.errors()))
    except ConflictError as exc:
        sys.exit(exc.message)


if __name__ == "__main__":
    main()
