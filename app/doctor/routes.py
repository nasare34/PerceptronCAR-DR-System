from datetime import date, datetime

from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   url_for)
from flask_login import current_user
from sqlalchemy import func

from ..extensions import db
from ..models import (Appointment, AVAILABILITY_META, DoctorNote, GRADE_META,
                      GRADE_ORDER, Patient, Referral, Screening, User, audit)
from ..security import client_ip, role_required

doctor_bp = Blueprint("doctor", __name__)


# ---------------------------------------------------------------------------
# Case-based access: a doctor only sees patients that were actually sent to
# them - through an appointment booked with them, or a referral to them (or
# one they made themselves). No browsing of the whole patient pool.
# ---------------------------------------------------------------------------
def _accessible_patient_ids():
    """IDs of patients this doctor is allowed to see."""
    via_appt = (db.session.query(Appointment.patient_id)
                .filter(Appointment.doctor_id == current_user.id))
    via_ref = (db.session.query(Screening.patient_id)
               .join(Referral, Referral.screening_id == Screening.id)
               .filter(db.or_(Referral.to_doctor_id == current_user.id,
                              Referral.from_doctor_id == current_user.id)))
    ids = {r[0] for r in via_appt.all()} | {r[0] for r in via_ref.all()}
    return ids


def _accessible_screenings_query():
    ids = _accessible_patient_ids()
    if not ids:
        return Screening.query.filter(db.false())
    return Screening.query.filter(Screening.patient_id.in_(ids))


def _require_patient_access(patient_id):
    if patient_id not in _accessible_patient_ids():
        abort(403)


@doctor_bp.route("/availability", methods=["POST"])
@role_required(User.ROLE_DOCTOR)
def set_availability():
    status = request.form.get("availability")
    if status in AVAILABILITY_META:
        current_user.availability = status
        audit("availability_changed",
              f"Dr {current_user.full_name} -> {AVAILABILITY_META[status]['label']}",
              user=current_user, ip=client_ip())
        db.session.commit()
        flash(f"Status set to: {AVAILABILITY_META[status]['label']}.", "success")
    return redirect(request.referrer or url_for("doctor.dashboard"))


@doctor_bp.route("/dashboard")
@role_required(User.ROLE_DOCTOR)
def dashboard():
    accessible = _accessible_screenings_query()
    pending_review = accessible.filter_by(status="pending_review").count()
    my_appts_today = Appointment.query.filter_by(
        doctor_id=current_user.id, date=date.today()).count()
    requested = Appointment.query.filter_by(
        doctor_id=current_user.id, status="requested").count()
    referrals_in = Referral.query.filter_by(
        to_doctor_id=current_user.id, status="pending").count()

    grade_counts = {}
    for s in accessible.all():
        grade_counts[s.overall_grade] = grade_counts.get(s.overall_grade, 0) + 1
    grade_series = [grade_counts.get(g, 0) for g in GRADE_ORDER]

    queue = (accessible.filter_by(status="pending_review")
             .order_by(Screening.created_at.desc()).limit(8).all())
    upcoming = (Appointment.query
                .filter(Appointment.doctor_id == current_user.id,
                        Appointment.date >= date.today(),
                        Appointment.status.in_(["requested", "confirmed"]))
                .order_by(Appointment.date, Appointment.time).limit(6).all())
    incoming_refs = (Referral.query.filter_by(to_doctor_id=current_user.id)
                     .order_by(Referral.created_at.desc()).limit(5).all())

    return render_template("doctor/dashboard.html",
                           pending_review=pending_review,
                           my_appts_today=my_appts_today,
                           requested=requested, referrals_in=referrals_in,
                           grade_labels=[GRADE_META[g]["label"] for g in GRADE_ORDER],
                           grade_series=grade_series,
                           queue=queue, upcoming=upcoming,
                           incoming_refs=incoming_refs)


# ---------------------------------------------------------------------------
# Review queue & screening review
# ---------------------------------------------------------------------------
@doctor_bp.route("/queue")
@role_required(User.ROLE_DOCTOR)
def queue():
    status = request.args.get("status", "pending_review")
    q = _accessible_screenings_query()
    if status != "all":
        q = q.filter_by(status=status)
    items = q.order_by(Screening.created_at.desc()).limit(300).all()
    return render_template("doctor/queue.html", screenings=items, status=status)


@doctor_bp.route("/screenings/<int:screening_id>")
@role_required(User.ROLE_DOCTOR)
def screening_detail(screening_id):
    s = db.get_or_404(Screening, screening_id)
    _require_patient_access(s.patient_id)
    doctors = (User.query.filter(User.role == User.ROLE_DOCTOR,
                                 User.is_approved.is_(True),
                                 User.is_active_account.is_(True),
                                 User.id != current_user.id)
               .order_by(User.full_name).all())
    return render_template("shared/screening_detail.html", s=s, doctors=doctors,
                           view="doctor")


@doctor_bp.route("/screenings/<int:screening_id>/review", methods=["POST"])
@role_required(User.ROLE_DOCTOR)
def review(screening_id):
    s = db.get_or_404(Screening, screening_id)
    _require_patient_access(s.patient_id)
    assessment = (request.form.get("assessment") or "").strip()
    if not assessment:
        flash("Write your clinical assessment before saving.", "danger")
        return redirect(url_for("doctor.screening_detail", screening_id=s.id))

    note = DoctorNote(
        screening_id=s.id, doctor_id=current_user.id,
        assessment=assessment,
        plan=(request.form.get("plan") or "").strip(),
        agrees_with_ai=request.form.get("agrees_with_ai") == "yes",
    )
    s.status = "reviewed"
    db.session.add(note)
    audit("screening_reviewed", f"Screening {s.reference}", user=current_user,
          ip=client_ip())
    db.session.commit()
    flash("Review saved.", "success")
    return redirect(url_for("doctor.screening_detail", screening_id=s.id))


@doctor_bp.route("/screenings/<int:screening_id>/refer", methods=["POST"])
@role_required(User.ROLE_DOCTOR)
def refer(screening_id):
    s = db.get_or_404(Screening, screening_id)
    _require_patient_access(s.patient_id)
    to_id = request.form.get("to_doctor_id", type=int)
    reason = (request.form.get("reason") or "").strip()
    target = db.session.get(User, to_id) if to_id else None
    if not target or target.role != User.ROLE_DOCTOR or target.id == current_user.id:
        flash("Choose a colleague to refer this patient to.", "danger")
        return redirect(url_for("doctor.screening_detail", screening_id=s.id))
    if not reason:
        flash("Give the receiving doctor a reason for the referral.", "danger")
        return redirect(url_for("doctor.screening_detail", screening_id=s.id))

    r = Referral(screening_id=s.id, from_doctor_id=current_user.id,
                 to_doctor_id=target.id, reason=reason,
                 urgency=request.form.get("urgency") or "routine")
    s.status = "referred"
    db.session.add(r)
    audit("referral_created",
          f"Screening {s.reference} referred to Dr {target.full_name}",
          user=current_user, ip=client_ip())
    db.session.commit()
    flash(f"Referred to Dr {target.full_name}.", "success")
    return redirect(url_for("doctor.screening_detail", screening_id=s.id))


@doctor_bp.route("/referrals")
@role_required(User.ROLE_DOCTOR)
def referrals():
    incoming = (Referral.query.filter_by(to_doctor_id=current_user.id)
                .order_by(Referral.created_at.desc()).all())
    outgoing = (Referral.query.filter_by(from_doctor_id=current_user.id)
                .order_by(Referral.created_at.desc()).all())
    return render_template("doctor/referrals.html", incoming=incoming,
                           outgoing=outgoing)


@doctor_bp.route("/referrals/<int:referral_id>/status", methods=["POST"])
@role_required(User.ROLE_DOCTOR)
def referral_status(referral_id):
    r = db.get_or_404(Referral, referral_id)
    if r.to_doctor_id != current_user.id:
        flash("Only the receiving doctor can update this referral.", "danger")
        return redirect(url_for("doctor.referrals"))
    new_status = request.form.get("status")
    if new_status in ("accepted", "completed"):
        r.status = new_status
        audit("referral_" + new_status, f"Referral #{r.id}", user=current_user,
              ip=client_ip())
        db.session.commit()
        flash("Referral updated.", "success")
    return redirect(url_for("doctor.referrals"))


# ---------------------------------------------------------------------------
# Appointments
# ---------------------------------------------------------------------------
@doctor_bp.route("/appointments")
@role_required(User.ROLE_DOCTOR)
def appointments():
    items = (Appointment.query.filter_by(doctor_id=current_user.id)
             .order_by(Appointment.date.desc(), Appointment.time.desc())
             .limit(300).all())
    return render_template("doctor/appointments.html", appointments=items,
                           today=date.today())


@doctor_bp.route("/appointments/<int:appt_id>/status", methods=["POST"])
@role_required(User.ROLE_DOCTOR)
def appointment_status(appt_id):
    a = db.get_or_404(Appointment, appt_id)
    if a.doctor_id != current_user.id:
        flash("This appointment belongs to another doctor.", "danger")
        return redirect(url_for("doctor.appointments"))
    new_status = request.form.get("status")
    if new_status in ("confirmed", "completed", "cancelled"):
        a.status = new_status
        a.doctor_comment = (request.form.get("comment") or a.doctor_comment)
        audit("appointment_" + new_status, f"Appt {a.reference}",
              user=current_user, ip=client_ip())
        db.session.commit()
        flash(f"Appointment {new_status}.", "success")
    return redirect(url_for("doctor.appointments"))


# ---------------------------------------------------------------------------
# Patients & history
# ---------------------------------------------------------------------------
@doctor_bp.route("/patients")
@role_required(User.ROLE_DOCTOR)
def patients():
    q = (request.args.get("q") or "").strip()
    ids = _accessible_patient_ids()
    query = (Patient.query.filter(Patient.id.in_(ids)) if ids
             else Patient.query.filter(db.false()))
    if q:
        like = f"%{q}%"
        query = query.filter(db.or_(Patient.full_name.ilike(like),
                                    Patient.patient_code.ilike(like)))
    items = query.order_by(Patient.created_at.desc()).limit(200).all()
    return render_template("doctor/patients.html", patients=items, q=q)


@doctor_bp.route("/patients/<int:patient_id>")
@role_required(User.ROLE_DOCTOR)
def patient_history(patient_id):
    p = db.get_or_404(Patient, patient_id)
    _require_patient_access(p.id)
    screenings = p.screenings.order_by(Screening.created_at.desc()).all()
    appointments = p.appointments.order_by(Appointment.date.desc()).all()
    # Grade trajectory for the trend chart
    history = list(reversed(screenings))
    trend_labels = [s.created_at.strftime("%d %b %y") for s in history]
    trend_values = [GRADE_ORDER.index(s.overall_grade)
                    if s.overall_grade in GRADE_ORDER else None for s in history]
    return render_template("doctor/patient_history.html", patient=p,
                           screenings=screenings, appointments=appointments,
                           trend_labels=trend_labels, trend_values=trend_values)
