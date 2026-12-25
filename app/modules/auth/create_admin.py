"""Create the first super admin, or reset one's second step:

python -m app.modules.auth.create_admin admin@example.com
python -m app.modules.auth.create_admin admin@example.com --reset-two-step
"""

import argparse
import sys
from getpass import getpass

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.infrastructure.database import transaction
from app.models import User
from app.modules.auth import sessions
from app.modules.auth.schemas import Email, NewPassword
from app.modules.auth.security import hash_password


class _Account(BaseModel):
    email: Email
    password: NewPassword


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.modules.auth.create_admin")
    parser.add_argument("email")
    parser.add_argument("--reset-two-step", action="store_true")
    options = parser.parse_args()
    if options.reset_two_step:
        with transaction() as session:
            email = options.email.strip().lower()
            user = session.scalar(
                select(User).where(func.lower(User.email) == email, User.role == "ADMIN")
            )
            if user is None:
                sys.exit("No staff account has this email")
            user.totp_secret = user.totp_last_step = None
            sessions.close_all(session, user.id)
        print("Done. The next sign-in links a new authenticator app.")
        return
    try:
        account = _Account(email=options.email, password=getpass("Password: "))
    except ValidationError as exc:
        sys.exit("; ".join(f"{e['loc'][0]}: {e['msg']}" for e in exc.errors()))
    with transaction() as session:
        user_id = session.scalar(
            insert(User)
            .values(
                email=account.email,
                password_hash=hash_password(account.password),
                role="ADMIN",
                staff_role="SUPER_ADMIN",
            )
            .on_conflict_do_nothing()
            .returning(User.id)
        )
    if user_id is None:
        sys.exit("This email is already registered")
    print(f"Created super admin {user_id}. Sign in at /ops to link an authenticator app.")


if __name__ == "__main__":
    main()
