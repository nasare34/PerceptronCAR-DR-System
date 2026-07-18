import secrets
from datetime import date, datetime, timedelta

from flask import (Blueprint, flash, redirect, render_template, request, url_for)
from flask_login import current_user
from sqlalchemy import func

from ..extensions import db
from ..models import (Appointment, AuditLog, EdgeDevice, GRADE_META, GRADE_ORDER,
                      Patient, ProfileChangeRequest, Screening, User, audit)
from ..security import client_ip, role_required

admin_bp = Blueprint("admin", __name__)


@admin_bp.route("/dashboard")
@role_required(User.ROLE_ADMIN)
def dashboard():
    stats = {
        "users": User.query.count(),
        "pending_approvals": User.query.filter_by(is_approved=False,
                                                  is_active_account=True).count(),
        "patients": Patient.query.count(),
        "screenings": Screening.query.count(),
        "appointments": Appointment.query.count(),
        "devices": EdgeDevice.query.filter_by(is_active=True).count(),
        "profile_requests": ProfileChangeRequest.query.filter_by(
            status="pending").count(),
    }

    grade_counts = dict(db.session.query(Screening.overall_grade,
                                         func.count(Screening.id))
                        .group_by(Screening.overall_grade).all())
    grade_series = [grade_counts.get(g, 0) for g in GRADE_ORDER]

    start = date.today() - timedelta(days=29)
    daily = dict(db.session.query(func.date(Screening.created_at),
                                  func.count(Screening.id))
                 .filter(Screening.created_at >= start)
                 .group_by(func.date(Screening.created_at)).all())
    days = [(start + timedelta(days=i)) for i in range(30)]
    daily_labels = [d.strftime("%d %b") for d in days]
    daily_series = [daily.get(str(d), daily.get(d, 0)) for d in days]

    # Health-worker productivity
    hw_activity = (db.session.query(User.full_name, func.count(Screening.id))
                   .join(Screening, Screening.healthworker_id == User.id)
                   .group_by(User.id).order_by(func.count(Screening.id).desc())
                   .limit(8).all())

    pending_users = (User.query.filter_by(is_approved=False, is_active_account=True)
                     .order_by(User.created_at.desc()).all())
    recent_audit = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(10).all()

    return render_template("admin/dashboard.html", stats=stats,
                           grade_labels=[GRADE_META[g]["label"] for g in GRADE_ORDER],
                           grade_series=grade_series,
                           daily_labels=daily_labels, daily_series=daily_series,
                           hw_activity=hw_activity, pending_users=pending_users,
                           recent_audit=recent_audit)


# ---------------------------------------------------------------------------
# Users: approve, add, deactivate, delete
# ---------------------------------------------------------------------------
@admin_bp.route("/users")
@role_required(User.ROLE_ADMIN)
def users():
    role = request.args.get("role", "all")
    q = User.query
    if role in (User.ROLE_HEALTHWORKER, User.ROLE_DOCTOR, User.ROLE_ADMIN):
        q = q.filter_by(role=role)
    items = q.order_by(User.is_approved, User.created_at.desc()).all()
    return render_template("admin/users.html", users=items, role=role)


@admin_bp.route("/users/<int:user_id>/approve", methods=["POST"])
@role_required(User.ROLE_ADMIN)
def approve_user(user_id):
    u = db.get_or_404(User, user_id)
    u.is_approved = True
    audit("user_approved", f"{u.email} ({u.role})", user=current_user, ip=client_ip())
    db.session.commit()
    flash(f"{u.full_name} approved — they can now sign in.", "success")
    return redirect(request.referrer or url_for("admin.users"))


@admin_bp.route("/users/<int:user_id>/toggle-active", methods=["POST"])
@role_required(User.ROLE_ADMIN)
def toggle_active(user_id):
    u = db.get_or_404(User, user_id)
    if u.id == current_user.id:
        flash("You can't deactivate your own account.", "danger")
        return redirect(url_for("admin.users"))
    u.is_active_account = not u.is_active_account
    action = "user_activated" if u.is_active_account else "user_deactivated"
    audit(action, u.email, user=current_user, ip=client_ip())
    db.session.commit()
    flash(f"{u.full_name} {'activated' if u.is_active_account else 'deactivated'}.", "info")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/<int:user_id>/delete", methods=["POST"])
@role_required(User.ROLE_ADMIN)
def delete_user(user_id):
    u = db.get_or_404(User, user_id)
    if u.id == current_user.id:
        flash("You can't delete your own account.", "danger")
        return redirect(url_for("admin.users"))
    audit("user_deleted", f"{u.email} ({u.role})", user=current_user, ip=client_ip())
    db.session.delete(u)
    db.session.commit()
    flash(f"{u.full_name}'s account deleted.", "info")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/new", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def user_new():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        role = request.form.get("role")
        errors = []
        if role not in (User.ROLE_HEALTHWORKER, User.ROLE_DOCTOR, User.ROLE_ADMIN):
            errors.append("Pick a role.")
        if len(password) < 10:
            errors.append("Password must be at least 10 characters.")
        if User.query.filter_by(email=email).first():
            errors.append("An account with this email already exists.")
        if errors:
            for e in errors:
                flash(e, "danger")
        else:
            u = User(full_name=(request.form.get("full_name") or "").strip(),
                     email=email, role=role,
                     practice_id=(request.form.get("practice_id") or "").strip().upper(),
                     specialty=(request.form.get("specialty") or "").strip() or None,
                     license_number=(request.form.get("license_number") or "").strip() or None,
                     is_approved=True)
            u.set_password(password)
            db.session.add(u)
            audit("user_created_by_admin", f"{email} ({role})", user=current_user,
                  ip=client_ip())
            db.session.commit()
            flash(f"{u.full_name} added and approved.", "success")
            return redirect(url_for("admin.users"))
    return render_template("admin/user_form.html")


# ---------------------------------------------------------------------------
# Edge devices
# ---------------------------------------------------------------------------
@admin_bp.route("/devices", methods=["GET", "POST"])
@role_required(User.ROLE_ADMIN)
def devices():
    new_key = None
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        if not name:
            flash("Give the device a name (e.g. 'Clinic 3 — ophthalmoscope phone').",
                  "danger")
        else:
            raw_key = "pcare_" + secrets.token_urlsafe(32)
            d = EdgeDevice(name=name, owner_id=current_user.id)
            d.set_key(raw_key)
            db.session.add(d)
            audit("device_registered", name, user=current_user, ip=client_ip())
            db.session.commit()
            new_key = raw_key   # shown once, never stored in plain text
            flash("Device registered. Copy the API key now — it won't be shown again.",
                  "success")
    items = EdgeDevice.query.order_by(EdgeDevice.created_at.desc()).all()
    return render_template("admin/devices.html", devices=items, new_key=new_key)


@admin_bp.route("/devices/<int:device_id>/toggle", methods=["POST"])
@role_required(User.ROLE_ADMIN)
def device_toggle(device_id):
    d = db.get_or_404(EdgeDevice, device_id)
    d.is_active = not d.is_active
    audit("device_toggled", f"{d.name} -> {'active' if d.is_active else 'revoked'}",
          user=current_user, ip=client_ip())
    db.session.commit()
    return redirect(url_for("admin.devices"))


@admin_bp.route("/devices/<int:device_id>/delete", methods=["POST"])
@role_required(User.ROLE_ADMIN)
def device_delete(device_id):
    d = db.get_or_404(EdgeDevice, device_id)
    name = d.name
    # Preserve any screenings this device produced - just detach them so the
    # historical record and images survive the device being removed.
    detached = Screening.query.filter_by(device_id=d.id).update(
        {Screening.device_id: None})
    db.session.delete(d)
    audit("device_deleted",
          f"{name} deleted (screenings detached: {detached})",
          user=current_user, ip=client_ip())
    db.session.commit()
    flash(f"Deleted device “{name}”. Its past screenings were kept.", "success")
    return redirect(url_for("admin.devices"))


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------
@admin_bp.route("/audit")
@role_required(User.ROLE_ADMIN)
def audit_log():
    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(500).all()
    return render_template("admin/audit.html", logs=logs)


# ---------------------------------------------------------------------------
# Profile change approvals
# ---------------------------------------------------------------------------
@admin_bp.route("/profile-requests")
@role_required(User.ROLE_ADMIN)
def profile_requests():
    pending = (ProfileChangeRequest.query.filter_by(status="pending")
               .order_by(ProfileChangeRequest.created_at).all())
    decided = (ProfileChangeRequest.query
               .filter(ProfileChangeRequest.status != "pending")
               .order_by(ProfileChangeRequest.reviewed_at.desc()).limit(20).all())
    return render_template("admin/profile_requests.html", pending=pending,
                           decided=decided)


@admin_bp.route("/profile-requests/<int:req_id>/decide", methods=["POST"])
@role_required(User.ROLE_ADMIN)
def profile_request_decide(req_id):
    req = db.get_or_404(ProfileChangeRequest, req_id)
    if req.status != "pending":
        flash("This request was already decided.", "info")
        return redirect(url_for("admin.profile_requests"))
    decision = request.form.get("decision")
    if decision == "approve":
        req.apply()
        req.status = "approved"
        flash(f"Applied profile changes for {req.user.full_name}.", "success")
    elif decision == "reject":
        req.status = "rejected"
        flash(f"Rejected profile changes for {req.user.full_name}.", "info")
    else:
        return redirect(url_for("admin.profile_requests"))
    req.reviewed_by_id = current_user.id
    req.reviewed_at = datetime.utcnow()
    audit("profile_request_" + req.status,
          f"{req.user.email}: {', '.join(req.changes_dict())}",
          user=current_user, ip=client_ip())
    db.session.commit()
    return redirect(url_for("admin.profile_requests"))
