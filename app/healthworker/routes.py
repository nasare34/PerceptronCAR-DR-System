import json
import os
from datetime import date, datetime, timedelta

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, url_for)
from flask_login import current_user
from sqlalchemy import func

from ..extensions import db, limiter
from ..ml import inference
from ..models import (Appointment, EdgeDevice, GRADE_META, GRADE_ORDER, Patient,
                      Referral, Screening, User, audit)
from ..security import client_ip, role_required, save_retina_image

hw_bp = Blueprint("healthworker", __name__)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
@hw_bp.route("/dashboard")
@role_required(User.ROLE_HEALTHWORKER)
def dashboard():
    my = Screening.query.filter_by(healthworker_id=current_user.id)
    total_screenings = my.count()
    total_patients = Patient.query.filter_by(created_by=current_user.id).count()
    referable = my.filter(Screening.overall_grade.in_(
        ["Moderate", "Severe", "Proliferate_DR"])).count()
    pending = my.filter_by(status="pending_review").count()

    # Grade distribution for the chart
    grade_counts = dict(
        db.session.query(Screening.overall_grade, func.count(Screening.id))
        .filter(Screening.healthworker_id == current_user.id)
        .group_by(Screening.overall_grade).all()
    )
    grade_series = [grade_counts.get(g, 0) for g in GRADE_ORDER]

    # Last 14 days of activity
    start = date.today() - timedelta(days=13)
    daily = dict(
        db.session.query(func.date(Screening.created_at), func.count(Screening.id))
        .filter(Screening.healthworker_id == current_user.id,
                Screening.created_at >= start)
        .group_by(func.date(Screening.created_at)).all()
    )
    days = [(start + timedelta(days=i)) for i in range(14)]
    daily_labels = [d.strftime("%d %b") for d in days]
    daily_series = [daily.get(str(d), daily.get(d, 0)) for d in days]

    recent = my.order_by(Screening.created_at.desc()).limit(6).all()
    upcoming = (Appointment.query
                .filter(Appointment.booked_by_id == current_user.id,
                        Appointment.date >= date.today(),
                        Appointment.status.in_(["requested", "confirmed"]))
                .order_by(Appointment.date, Appointment.time).limit(5).all())

    return render_template(
        "healthworker/dashboard.html",
        total_screenings=total_screenings, total_patients=total_patients,
        referable=referable, pending=pending,
        grade_labels=[GRADE_META[g]["label"] for g in GRADE_ORDER],
        grade_series=grade_series,
        daily_labels=daily_labels, daily_series=daily_series,
        recent=recent, upcoming=upcoming,
    )


# ---------------------------------------------------------------------------
# Patients
# ---------------------------------------------------------------------------
@hw_bp.route("/patients")
@role_required(User.ROLE_HEALTHWORKER)
def patients():
    q = (request.args.get("q") or "").strip()
    query = Patient.query
    if q:
        like = f"%{q}%"
        query = query.filter(db.or_(Patient.full_name.ilike(like),
                                    Patient.patient_code.ilike(like),
                                    Patient.phone.ilike(like)))
    items = query.order_by(Patient.created_at.desc()).limit(200).all()
    return render_template("healthworker/patients.html", patients=items, q=q)


def _patient_from_form(patient=None):
    p = patient or Patient(created_by=current_user.id)
    p.full_name = (request.form.get("full_name") or "").strip()
    dob = request.form.get("date_of_birth")
    p.date_of_birth = datetime.strptime(dob, "%Y-%m-%d").date() if dob else None
    p.gender = request.form.get("gender")
    p.phone = (request.form.get("phone") or "").strip()
    p.national_id = (request.form.get("national_id") or "").strip()
    p.country = (request.form.get("country") or "").strip()
    p.address = (request.form.get("address") or "").strip()
    p.diabetes_type = request.form.get("diabetes_type")
    p.years_with_diabetes = _to_int(request.form.get("years_with_diabetes"))
    p.hba1c = _to_float(request.form.get("hba1c"))
    p.blood_glucose = _to_float(request.form.get("blood_glucose"))
    p.systolic_bp = _to_int(request.form.get("systolic_bp"))
    p.diastolic_bp = _to_int(request.form.get("diastolic_bp"))
    p.weight_kg = _to_float(request.form.get("weight_kg"))
    p.height_cm = _to_float(request.form.get("height_cm"))
    p.visual_acuity_left = (request.form.get("visual_acuity_left") or "").strip()
    p.visual_acuity_right = (request.form.get("visual_acuity_right") or "").strip()
    p.on_insulin = request.form.get("on_insulin") == "on"
    p.medications = (request.form.get("medications") or "").strip()
    p.notes = (request.form.get("notes") or "").strip()
    return p


def _to_int(v):
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


def _to_float(v):
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


@hw_bp.route("/patients/new", methods=["GET", "POST"])
@role_required(User.ROLE_HEALTHWORKER)
def patient_new():
    if request.method == "POST":
        if not (request.form.get("full_name") or "").strip():
            flash("Patient name is required.", "danger")
        else:
            p = _patient_from_form()
            db.session.add(p)
            audit("patient_created", f"Patient {p.full_name}", user=current_user,
                  ip=client_ip())
            db.session.commit()
            flash(f"Patient registered. Code: {p.patient_code}", "success")
            return redirect(url_for("healthworker.patient_detail", patient_id=p.id))
    return render_template("healthworker/patient_form.html", patient=None)


@hw_bp.route("/patients/<int:patient_id>")
@role_required(User.ROLE_HEALTHWORKER)
def patient_detail(patient_id):
    p = db.get_or_404(Patient, patient_id)
    screenings = p.screenings.order_by(Screening.created_at.desc()).all()
    appointments = p.appointments.order_by(Appointment.date.desc()).all()
    return render_template("healthworker/patient_detail.html", patient=p,
                           screenings=screenings, appointments=appointments)


@hw_bp.route("/patients/<int:patient_id>/edit", methods=["GET", "POST"])
@role_required(User.ROLE_HEALTHWORKER)
def patient_edit(patient_id):
    p = db.get_or_404(Patient, patient_id)
    if request.method == "POST":
        _patient_from_form(p)
        audit("patient_updated", f"Patient {p.patient_code}", user=current_user,
              ip=client_ip())
        db.session.commit()
        flash("Patient details updated.", "success")
        return redirect(url_for("healthworker.patient_detail", patient_id=p.id))
    return render_template("healthworker/patient_form.html", patient=p)


# ---------------------------------------------------------------------------
# Screening: upload both eyes -> predict -> recommendation
# ---------------------------------------------------------------------------
@hw_bp.route("/screenings/new", methods=["GET", "POST"])
@hw_bp.route("/patients/<int:patient_id>/screen", methods=["GET", "POST"])
@role_required(User.ROLE_HEALTHWORKER)
@limiter.limit("30 per hour", methods=["POST"])
def screening_new(patient_id=None):
    patient = db.get_or_404(Patient, patient_id) if patient_id else None
    patients_list = Patient.query.order_by(Patient.full_name).all()

    if request.method == "POST":
        pid = patient_id or _to_int(request.form.get("patient_id"))
        patient = db.session.get(Patient, pid) if pid else None
        if patient is None:
            flash("Select the patient being screened.", "danger")
            return render_template("healthworker/screening_new.html",
                                   patient=None, patients_list=patients_list)

        left = request.files.get("left_image")
        right = request.files.get("right_image")
        if not (left and left.filename) or not (right and right.filename):
            flash("Upload a fundus image for each eye — left first, then right.", "danger")
            return render_template("healthworker/screening_new.html",
                                   patient=patient, patients_list=patients_list)

        try:
            left_path = save_retina_image(left)
            right_path = save_retina_image(right)
        except ValueError as e:
            flash(str(e), "danger")
            return render_template("healthworker/screening_new.html",
                                   patient=patient, patients_list=patients_list)

        s = Screening(patient_id=patient.id, healthworker_id=current_user.id,
                      left_image=left_path, right_image=right_path, source="web")
        try:
            upload_root = current_app.config["UPLOAD_FOLDER"]

            def _grade(rel_path):
                heat_rel = os.path.join("heatmaps",
                                        os.path.basename(rel_path))
                heat_abs = os.path.join(upload_root, heat_rel)
                return inference.predict_with_heatmap(
                    os.path.join(upload_root, rel_path), heat_abs, heat_rel)

            left_res = _grade(left_path)
            right_res = _grade(right_path)
        except Exception as e:
            current_app.logger.exception("Inference failed")
            flash(f"The images were saved but grading failed: {e}", "danger")
            return render_template("healthworker/screening_new.html",
                                   patient=patient, patients_list=patients_list)

        s.left_grade = left_res["grade"]
        s.right_grade = right_res["grade"]
        s.left_heatmap = left_res.get("heatmap")
        s.right_heatmap = right_res.get("heatmap")
        s.left_confidence = json.dumps(left_res["confidences"])
        s.right_confidence = json.dumps(right_res["confidences"])
        s.overall_grade = Screening.worst_grade(s.left_grade, s.right_grade)
        s.recommendation = GRADE_META[s.overall_grade]["advice"]
        db.session.add(s)
        audit("screening_created",
              f"Screening for {patient.patient_code}: {s.overall_grade}",
              user=current_user, ip=client_ip())
        db.session.commit()
        flash("Screening graded.", "success")
        return redirect(url_for("healthworker.screening_detail", screening_id=s.id))

    return render_template("healthworker/screening_new.html", patient=patient,
                           patients_list=patients_list)


@hw_bp.route("/screenings")
@role_required(User.ROLE_HEALTHWORKER)
def screenings():
    # Your own web screenings, plus edge-device screenings for patients you
    # registered (edge submissions have no health worker attached).
    my_patient_ids = db.session.query(Patient.id).filter_by(
        created_by=current_user.id)
    items = (Screening.query
             .filter(db.or_(
                 Screening.healthworker_id == current_user.id,
                 db.and_(Screening.source == "edge",
                         Screening.patient_id.in_(my_patient_ids))))
             .order_by(Screening.created_at.desc()).limit(300).all())
    return render_template("healthworker/screenings.html", screenings=items)


@hw_bp.route("/screenings/<int:screening_id>")
@role_required(User.ROLE_HEALTHWORKER)
def screening_detail(screening_id):
    s = db.get_or_404(Screening, screening_id)
    doctors = User.query.filter_by(role=User.ROLE_DOCTOR, is_approved=True,
                                   is_active_account=True).all()
    return render_template("shared/screening_detail.html", s=s, doctors=doctors,
                           view="healthworker")


@hw_bp.route("/screenings/<int:screening_id>/report")
@role_required(User.ROLE_HEALTHWORKER, User.ROLE_DOCTOR, User.ROLE_ADMIN)
def screening_report(screening_id):
    s = db.get_or_404(Screening, screening_id)
    return render_template("shared/report.html", s=s, generated_at=datetime.utcnow())


@hw_bp.route("/screenings/<int:screening_id>/report.pdf")
@role_required(User.ROLE_HEALTHWORKER, User.ROLE_DOCTOR, User.ROLE_ADMIN)
def screening_report_pdf(screening_id):
    from flask import Response
    from ..reports import build_screening_pdf
    s = db.get_or_404(Screening, screening_id)
    pdf = build_screening_pdf(s, datetime.utcnow())
    audit("report_downloaded", f"Screening {s.reference}", user=current_user,
          ip=client_ip())
    db.session.commit()
    return Response(
        pdf, mimetype="application/pdf",
        headers={"Content-Disposition":
                 f"attachment; filename=perceptroncare-report-{s.reference}.pdf"})


# ---------------------------------------------------------------------------
# Appointments
# ---------------------------------------------------------------------------
@hw_bp.route("/appointments")
@role_required(User.ROLE_HEALTHWORKER)
def appointments():
    items = (Appointment.query.filter_by(booked_by_id=current_user.id)
             .order_by(Appointment.date.desc(), Appointment.time.desc())
             .limit(300).all())
    return render_template("healthworker/appointments.html", appointments=items)


# ---------------------------------------------------------------------------
# Edge devices — phones on ophthalmoscopes that push screenings in directly
# ---------------------------------------------------------------------------
@hw_bp.route("/edge")
@role_required(User.ROLE_HEALTHWORKER)
def edge():
    devices = (EdgeDevice.query.filter_by(is_active=True)
               .order_by(EdgeDevice.name).all())
    my_patient_ids = db.session.query(Patient.id).filter_by(
        created_by=current_user.id)
    edge_screenings = (Screening.query
                       .filter(Screening.source == "edge",
                               Screening.patient_id.in_(my_patient_ids))
                       .order_by(Screening.created_at.desc()).limit(50).all())
    # Build the API base URL for the on-page instructions
    api_base = request.url_root.rstrip("/") + "/api/v1/edge"
    return render_template("healthworker/edge.html", devices=devices,
                           edge_screenings=edge_screenings, api_base=api_base)


@hw_bp.route("/referrals")
@role_required(User.ROLE_HEALTHWORKER)
def referrals():
    """Referrals doctors have made on screenings for this worker's patients."""
    my_patient_ids = db.session.query(Patient.id).filter_by(
        created_by=current_user.id)
    refs = (Referral.query
            .join(Screening, Referral.screening_id == Screening.id)
            .filter(Screening.patient_id.in_(my_patient_ids))
            .order_by(Referral.created_at.desc()).all())
    return render_template("healthworker/referrals.html", referrals=refs)


@hw_bp.route("/appointments/new", methods=["GET", "POST"])
@hw_bp.route("/screenings/<int:screening_id>/book", methods=["GET", "POST"])
@role_required(User.ROLE_HEALTHWORKER)
def appointment_new(screening_id=None):
    screening = db.session.get(Screening, screening_id) if screening_id else None
    doctors = User.query.filter_by(role=User.ROLE_DOCTOR, is_approved=True,
                                   is_active_account=True).order_by(User.full_name).all()
    patients_list = Patient.query.order_by(Patient.full_name).all()

    if request.method == "POST":
        pid = _to_int(request.form.get("patient_id")) or (screening.patient_id if screening else None)
        did = _to_int(request.form.get("doctor_id"))
        d = request.form.get("date")
        t = request.form.get("time")
        errors = []
        if not pid or not db.session.get(Patient, pid):
            errors.append("Select a patient.")
        doctor = db.session.get(User, did) if did else None
        if not doctor or doctor.role != User.ROLE_DOCTOR:
            errors.append("Select an available doctor.")
        elif (doctor.availability or "available") != "available":
            errors.append(f"Dr {doctor.full_name} is not receiving bookings "
                          "right now — choose an available doctor.")
        try:
            appt_date = datetime.strptime(d, "%Y-%m-%d").date()
            appt_time = datetime.strptime(t, "%H:%M").time()
            if appt_date < date.today():
                errors.append("The appointment date is in the past.")
        except (TypeError, ValueError):
            errors.append("Choose a valid date and time.")
            appt_date = appt_time = None

        # Prevent double-booking the same doctor slot
        if not errors and Appointment.query.filter_by(
                doctor_id=did, date=appt_date, time=appt_time)\
                .filter(Appointment.status.in_(["requested", "confirmed"])).first():
            errors.append("That doctor already has an appointment at this time — pick another slot.")

        if errors:
            for e in errors:
                flash(e, "danger")
        else:
            a = Appointment(
                patient_id=pid, doctor_id=did, booked_by_id=current_user.id,
                screening_id=screening.id if screening else None,
                date=appt_date, time=appt_time,
                reason=(request.form.get("reason") or "").strip(),
                urgency=request.form.get("urgency") or "routine",
            )
            db.session.add(a)
            audit("appointment_booked",
                  f"Appt {a.date} {a.time} with Dr {doctor.full_name}",
                  user=current_user, ip=client_ip())
            db.session.commit()
            flash("Appointment requested. The doctor will confirm it.", "success")
            return redirect(url_for("healthworker.appointments"))

    return render_template("healthworker/appointment_form.html", doctors=doctors,
                           patients_list=patients_list, screening=screening)
