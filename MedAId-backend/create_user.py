"""Create an account from the command line - mainly the FIRST administrator.
The password is typed twice and never shown. Other accounts are easier to create
from the site's Administration page.

    python create_user.py --email admin@medaid.fr --name "Olivier Yammine"
    python create_user.py --email ruth@medaid.fr --name "Ruth" --role caregiver
    python create_user.py --email admin@medaid.fr --reset      # new password for an existing account
"""
import argparse
import getpass
import sys

from sqlalchemy import select

from app.auth import ROLES, check_password_rules, hash_password, normalize_email
from app.db import SessionLocal, User, init_db

p = argparse.ArgumentParser()
p.add_argument("--email", required=True)
p.add_argument("--name", default="")
p.add_argument("--role", choices=ROLES, default="admin", help="user, caregiver or admin (default: admin)")
p.add_argument("--reset", action="store_true", help="set a new password for an existing account")
args = p.parse_args()

try:
    email = normalize_email(args.email)
except ValueError as e:
    sys.exit(str(e))

init_db()
with SessionLocal() as db:
    user = db.scalar(select(User).where(User.email == email))
    if user and not args.reset:
        sys.exit(f"Un compte existe déjà pour {email}. Ajoutez --reset pour changer son mot de passe.")
    if not user and args.reset:
        sys.exit(f"Aucun compte pour {email}.")

    while True:
        pw = getpass.getpass("Mot de passe : ")
        try:
            check_password_rules(pw)
        except ValueError as e:
            print(e)
            continue
        if getpass.getpass("Confirmez : ") == pw:
            break
        print("Les deux saisies sont différentes.")

    if user:
        user.password_hash = hash_password(pw)
        user.active = True
        print(f"Mot de passe changé pour {email}.")
    else:
        db.add(User(email=email, name=args.name.strip() or email.split("@")[0],
                    role=args.role, password_hash=hash_password(pw), active=True))
        print(f"Compte {args.role} créé : {email}")
    db.commit()
