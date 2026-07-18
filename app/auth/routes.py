import json

from datetime import datetime, timedelta

from flask import (Blueprint, flash, redirect, render_template, request, url_for)
from flask_login import current_user, login_required, login_user, logout_user

from ..extensions import db, limiter
from ..models import AVAILABILITY_META, ProfileChangeRequest, User, audit
from ..security import client_ip, save_retina_image

auth_bp = Blueprint("auth", __name__)


def _home(role):
    return {"healthworker": "healthworker.dashboard",
            "doctor": "doctor.dashboard",
            "admin": "admin.dashboard"}[role]


# ---------------------------------------------------------------------------
# Login — one form for every role
# ---------------------------------------------------------------------------
@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for(_home(current_user.role)))

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        user = User.query.filter_by(email=email).first()

        # Uniform error message: never reveal whether the account exists.
        generic_fail = "Email or password is incorrect."

        if user is None:
            flash(generic_fail, "danger")
            return render_template("auth/login.html"), 401

        if user.is_locked():
            flash("Account temporarily locked after repeated failed sign-ins. "
                  "Try again in a few minutes.", "danger")
            return render_template("auth/login.html"), 423

        if not user.check_password(password):
            user.failed_logins = (user.failed_logins or 0) + 1
            from flask import current_app
            if user.failed_logins >= current_app.config["MAX_FAILED_LOGINS"]:
                user.locked_until = datetime.utcnow() + timedelta(
                    minutes=current_app.config["LOCKOUT_MINUTES"])
                user.failed_logins = 0
                audit("account_locked", f"{user.email} locked after failed logins",
                      user=user, ip=client_ip())
            db.session.commit()
            flash(generic_fail, "danger")
            return render_template("auth/login.html"), 401

        if not user.is_active_account:
            flash("This account has been deactivated. Contact your administrator.", "danger")
            return render_template("auth/login.html"), 403

        if not user.is_approved:
            flash("Your account is awaiting admin approval. You'll be able to sign in "
                  "once it has been reviewed.", "warning")
            return render_template("auth/login.html"), 403

        user.failed_logins = 0
        user.locked_until = None
        user.last_login = datetime.utcnow()
        audit("login", "", user=user, ip=client_ip())
        db.session.commit()
        login_user(user)
        return redirect(request.args.get("next") or url_for(_home(user.role)))

    return render_template("auth/login.html")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    audit("logout", "", user=current_user, ip=client_ip())
    db.session.commit()
    logout_user()
    flash("You've been signed out.", "info")
    return redirect(url_for("auth.login"))


# ---------------------------------------------------------------------------
# Signup — health workers (default) and a separate doctor form
# ---------------------------------------------------------------------------
def _create_account(role):
    email = (request.form.get("email") or "").strip().lower()
    full_name = (request.form.get("full_name") or "").strip()
    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password") or ""
    practice_id = (request.form.get("practice_id") or "").strip().upper()
    phone = (request.form.get("phone") or "").strip()

    errors = []
    if len(full_name) < 3:
        errors.append("Enter your full name.")
    if "@" not in email or "." not in email:
        errors.append("Enter a valid email address.")
    if len(password) < 10:
        errors.append("Password must be at least 10 characters.")
    if password != confirm:
        errors.append("Passwords don't match.")
    if not practice_id:
        errors.append("Enter your practice ID.")
    if User.query.filter_by(email=email).first():
        errors.append("An account with this email already exists.")

    if role == User.ROLE_DOCTOR:
        if not (request.form.get("license_number") or "").strip():
            errors.append("Enter your medical license number.")
        if not (request.form.get("specialty") or "").strip():
            errors.append("Enter your specialty.")

    if errors:
        for e in errors:
            flash(e, "danger")
        return None

    user = User(
        full_name=full_name, email=email, phone=phone,
        practice_id=practice_id, role=role, is_approved=False,
    )
    if role == User.ROLE_DOCTOR:
        user.specialty = (request.form.get("specialty") or "").strip()
        user.license_number = (request.form.get("license_number") or "").strip()
        user.hospital = (request.form.get("hospital") or "").strip()
    user.set_password(password)
    db.session.add(user)
    audit("signup", f"New {role} signup: {email}", user=None, ip=client_ip())
    db.session.commit()
    return user


@auth_bp.route("/signup", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def signup():
    """Health worker / screener registration."""
    if request.method == "POST":
        if _create_account(User.ROLE_HEALTHWORKER):
            flash("Account created. An administrator will review and approve it "
                  "before you can sign in.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/signup.html")


@auth_bp.route("/signup/doctor", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def signup_doctor():
    """Doctors register with extra professional credentials."""
    if request.method == "POST":
        if _create_account(User.ROLE_DOCTOR):
            flash("Doctor account created. An administrator will verify your license "
                  "and approve the account before you can sign in.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/signup_doctor.html")


# ---------------------------------------------------------------------------
# Account settings - profile edits require admin approval
# ---------------------------------------------------------------------------
@auth_bp.route("/settings")
@login_required
def settings():
    pending = (ProfileChangeRequest.query
               .filter_by(user_id=current_user.id, status="pending")
               .order_by(ProfileChangeRequest.created_at.desc()).first())
    history = (ProfileChangeRequest.query
               .filter(ProfileChangeRequest.user_id == current_user.id,
                       ProfileChangeRequest.status != "pending")
               .order_by(ProfileChangeRequest.created_at.desc()).limit(5).all())
    return render_template("auth/settings.html", pending=pending, history=history,
                           AVAILABILITY_META=AVAILABILITY_META)


@auth_bp.route("/settings/profile", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def settings_profile():
    """Collect requested profile edits into an approval request."""
    changes = {}
    for field in ProfileChangeRequest.ALLOWED_FIELDS:
        # specialty/hospital only make sense for doctors
        if field in ("specialty", "hospital") and current_user.role != User.ROLE_DOCTOR:
            continue
        new_val = (request.form.get(field) or "").strip()
        if new_val and new_val != (getattr(current_user, field) or ""):
            changes[field] = new_val

    photo_path = None
    photo = request.files.get("photo")
    if photo and photo.filename:
        try:
            photo_path = save_retina_image(photo, subfolder="avatars")
        except ValueError as e:
            flash(str(e), "danger")
            return redirect(url_for("auth.settings"))

    if not changes and not photo_path:
        flash("Nothing to change.", "info")
        return redirect(url_for("auth.settings"))

    # One open request at a time - a new submission replaces it.
    ProfileChangeRequest.query.filter_by(
        user_id=current_user.id, status="pending").delete()
    req = ProfileChangeRequest(user_id=current_user.id,
                               changes=json.dumps(changes),
                               photo_path=photo_path)
    db.session.add(req)
    audit("profile_change_requested",
          f"{current_user.email}: {', '.join(list(changes) + (['photo'] if photo_path else []))}",
          user=current_user, ip=client_ip())
    db.session.commit()
    flash("Your changes were submitted and will apply once an admin approves them.",
          "success")
    return redirect(url_for("auth.settings"))


@auth_bp.route("/settings/password", methods=["POST"])
@login_required
@limiter.limit("5 per hour")
def settings_password():
    current = request.form.get("current_password") or ""
    new = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password") or ""
    if not current_user.check_password(current):
        flash("Your current password is incorrect.", "danger")
    elif len(new) < 10:
        flash("New password must be at least 10 characters.", "danger")
    elif new != confirm:
        flash("New passwords do not match.", "danger")
    else:
        current_user.set_password(new)
        audit("password_changed", current_user.email, user=current_user,
              ip=client_ip())
        db.session.commit()
        flash("Password updated.", "success")
    return redirect(url_for("auth.settings"))
