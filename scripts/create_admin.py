"""Create the first admin account (admins approve everyone else).

Usage:
    python scripts/create_admin.py admin@example.com "Full Name" "StrongPassword123"
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from app.extensions import db
from app.models import User


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(1)
    email, name, password = sys.argv[1].lower(), sys.argv[2], sys.argv[3]
    if len(password) < 10:
        print("Password must be at least 10 characters.")
        sys.exit(1)

    app = create_app()
    with app.app_context():
        if User.query.filter_by(email=email).first():
            print("A user with that email already exists.")
            sys.exit(1)
        u = User(full_name=name, email=email, role=User.ROLE_ADMIN,
                 is_approved=True, practice_id="HQ")
        u.set_password(password)
        db.session.add(u)
        db.session.commit()
        print(f"Admin created: {email}")


if __name__ == "__main__":
    main()
