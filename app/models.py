import uuid
import json
from datetime import datetime, date

from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from .extensions import db, login_manager


def gen_public_id():
    return uuid.uuid4().hex[:12].upper()


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
class User(UserMixin, db.Model):
    __tablename__ = "users"

    ROLE_HEALTHWORKER = "healthworker"
    ROLE_DOCTOR = "doctor"
    ROLE_ADMIN = "admin"

    id = db.Column(db.Integer, primary_key=True)
    public_id = db.Column(db.String(12), unique=True, default=gen_public_id)
    practice_id = db.Column(db.String(20), index=True)      # facility / practice code
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(30))
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default=ROLE_HEALTHWORKER)

    # Doctor-only fields
    specialty = db.Column(db.String(80))
    license_number = db.Column(db.String(60))
    hospital = db.Column(db.String(120))
    # Doctor availability so health workers know who can take appointments
    availability = db.Column(db.String(20), default="available")

    # Profile photo (path under the uploads folder, served via /media)
    profile_image = db.Column(db.String(255))

    # Account state
    is_approved = db.Column(db.Boolean, default=False)      # admins approve signups
    is_active_account = db.Column(db.Boolean, default=True)
    failed_logins = db.Column(db.Integer, default=0)
    locked_until = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login = db.Column(db.DateTime)

    screenings = db.relationship(
        "Screening", backref="healthworker", lazy="dynamic",
        foreign_keys="Screening.healthworker_id",
    )

    # --- password helpers ---------------------------------------------------
    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)

    # --- account lock helpers -----------------------------------------------
    def is_locked(self):
        return self.locked_until is not None and self.locked_until > datetime.utcnow()

    @property
    def role_label(self):
        return {"healthworker": "Health worker", "doctor": "Doctor", "admin": "Admin"}[self.role]


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ---------------------------------------------------------------------------
# Patients
# ---------------------------------------------------------------------------
class Patient(db.Model):
    __tablename__ = "patients"

    id = db.Column(db.Integer, primary_key=True)
    patient_code = db.Column(db.String(12), unique=True, default=gen_public_id, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    date_of_birth = db.Column(db.Date)
    gender = db.Column(db.String(10))
    phone = db.Column(db.String(30))
    national_id = db.Column(db.String(40))
    country = db.Column(db.String(80))               # nationality / country of origin
    address = db.Column(db.String(200))

    # Vitals / clinical context used at diagnosis time
    diabetes_type = db.Column(db.String(20))          # Type 1 / Type 2 / Gestational
    years_with_diabetes = db.Column(db.Integer)
    hba1c = db.Column(db.Float)                       # %
    blood_glucose = db.Column(db.Float)               # mmol/L
    systolic_bp = db.Column(db.Integer)
    diastolic_bp = db.Column(db.Integer)
    weight_kg = db.Column(db.Float)
    height_cm = db.Column(db.Float)
    visual_acuity_left = db.Column(db.String(20))
    visual_acuity_right = db.Column(db.String(20))
    on_insulin = db.Column(db.Boolean, default=False)
    medications = db.Column(db.Text)
    notes = db.Column(db.Text)

    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    screenings = db.relationship("Screening", backref="patient", lazy="dynamic",
                                 cascade="all, delete-orphan")
    appointments = db.relationship("Appointment", backref="patient", lazy="dynamic",
                                   cascade="all, delete-orphan")

    @property
    def age(self):
        if not self.date_of_birth:
            return None
        today = date.today()
        return today.year - self.date_of_birth.year - (
            (today.month, today.day) < (self.date_of_birth.month, self.date_of_birth.day)
        )

    @property
    def bmi(self):
        if self.weight_kg and self.height_cm:
            return round(self.weight_kg / ((self.height_cm / 100) ** 2), 1)
        return None


# ---------------------------------------------------------------------------
# Screenings (one visit = both eyes)
# ---------------------------------------------------------------------------
GRADE_ORDER = ["No_DR", "Mild", "Moderate", "Severe", "Proliferate_DR"]

GRADE_META = {
    "No_DR":          {"label": "No DR",            "badge": "grade-0",
                       "advice": "No apparent retinopathy. Repeat screening in 12 months. "
                                 "Reinforce glycaemic and blood-pressure control."},
    "Mild":           {"label": "Mild NPDR",        "badge": "grade-1",
                       "advice": "Mild non-proliferative DR. Rescreen in 6–12 months. "
                                 "Optimise HbA1c, blood pressure and lipids."},
    "Moderate":       {"label": "Moderate NPDR",    "badge": "grade-2",
                       "advice": "Moderate non-proliferative DR. Refer to an ophthalmologist "
                                 "within 1–3 months."},
    "Severe":         {"label": "Severe NPDR",      "badge": "grade-3",
                       "advice": "Severe non-proliferative DR. Urgent ophthalmology referral "
                                 "within 2–4 weeks."},
    "Proliferate_DR": {"label": "Proliferative DR", "badge": "grade-4",
                       "advice": "Proliferative DR. Immediate referral — same-week ophthalmology "
                                 "review; laser/anti-VEGF may be required."},
}


class Screening(db.Model):
    __tablename__ = "screenings"

    id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(12), unique=True, default=gen_public_id, index=True)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    healthworker_id = db.Column(db.Integer, db.ForeignKey("users.id"))

    left_image = db.Column(db.String(255))
    right_image = db.Column(db.String(255))
    # Grad-CAM explainability overlays (where the model focused)
    left_heatmap = db.Column(db.String(255))
    right_heatmap = db.Column(db.String(255))
    left_grade = db.Column(db.String(20))
    right_grade = db.Column(db.String(20))
    left_confidence = db.Column(db.Text)     # JSON: {class: prob}
    right_confidence = db.Column(db.Text)
    overall_grade = db.Column(db.String(20), index=True)
    recommendation = db.Column(db.Text)

    status = db.Column(db.String(20), default="pending_review", index=True)
    # pending_review -> reviewed -> (optionally) referred
    source = db.Column(db.String(10), default="web")   # web | edge
    device_id = db.Column(db.Integer, db.ForeignKey("edge_devices.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    doctor_notes = db.relationship("DoctorNote", backref="screening", lazy="dynamic",
                                   cascade="all, delete-orphan")
    referrals = db.relationship("Referral", backref="screening", lazy="dynamic",
                                cascade="all, delete-orphan")

    def confidences(self, eye):
        raw = self.left_confidence if eye == "left" else self.right_confidence
        return json.loads(raw) if raw else {}

    @staticmethod
    def worst_grade(a, b):
        grades = [g for g in (a, b) if g in GRADE_ORDER]
        if not grades:
            return None
        return max(grades, key=GRADE_ORDER.index)

    @property
    def grade_meta(self):
        return GRADE_META.get(self.overall_grade, {"label": self.overall_grade,
                                                   "badge": "grade-0", "advice": ""})


class DoctorNote(db.Model):
    __tablename__ = "doctor_notes"
    id = db.Column(db.Integer, primary_key=True)
    screening_id = db.Column(db.Integer, db.ForeignKey("screenings.id"), nullable=False)
    doctor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    assessment = db.Column(db.Text, nullable=False)
    plan = db.Column(db.Text)
    agrees_with_ai = db.Column(db.Boolean)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    doctor = db.relationship("User", foreign_keys=[doctor_id])


class Referral(db.Model):
    __tablename__ = "referrals"
    id = db.Column(db.Integer, primary_key=True)
    screening_id = db.Column(db.Integer, db.ForeignKey("screenings.id"), nullable=False)
    from_doctor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    to_doctor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    urgency = db.Column(db.String(20), default="routine")   # routine | urgent | emergency
    status = db.Column(db.String(20), default="pending")    # pending | accepted | completed
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    from_doctor = db.relationship("User", foreign_keys=[from_doctor_id])
    to_doctor = db.relationship("User", foreign_keys=[to_doctor_id])


# ---------------------------------------------------------------------------
# Appointments
# ---------------------------------------------------------------------------
class Appointment(db.Model):
    __tablename__ = "appointments"
    id = db.Column(db.Integer, primary_key=True)
    reference = db.Column(db.String(12), unique=True, default=gen_public_id)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    screening_id = db.Column(db.Integer, db.ForeignKey("screenings.id"))
    doctor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    booked_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    date = db.Column(db.Date, nullable=False, index=True)
    time = db.Column(db.Time, nullable=False)
    reason = db.Column(db.Text)
    urgency = db.Column(db.String(20), default="routine")
    status = db.Column(db.String(20), default="requested", index=True)
    # requested -> confirmed -> completed | cancelled
    doctor_comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    doctor = db.relationship("User", foreign_keys=[doctor_id])
    booked_by = db.relationship("User", foreign_keys=[booked_by_id])
    screening = db.relationship("Screening", foreign_keys=[screening_id])


AVAILABILITY_META = {
    "available":  {"label": "Available",       "badge": "success"},
    "consulting": {"label": "In consultation", "badge": "warning"},
    "on_break":   {"label": "On a break",      "badge": "secondary"},
    "out_of_office": {"label": "Out of office", "badge": "dark"},
}


class ProfileChangeRequest(db.Model):
    """Self-service profile edits, held until an admin approves them."""
    __tablename__ = "profile_change_requests"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    # JSON dict of {field: new_value} for text fields
    changes = db.Column(db.Text, default="{}")
    # Optional new profile photo, stored immediately but only applied on approval
    photo_path = db.Column(db.String(255))
    status = db.Column(db.String(20), default="pending")   # pending|approved|rejected
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    reviewed_at = db.Column(db.DateTime)

    user = db.relationship("User", foreign_keys=[user_id],
                           backref=db.backref("profile_requests", lazy="dynamic"))
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_id])

    ALLOWED_FIELDS = ("full_name", "phone", "specialty", "hospital")

    def changes_dict(self):
        import json
        try:
            return json.loads(self.changes or "{}")
        except ValueError:
            return {}

    def apply(self):
        data = self.changes_dict()
        for field, value in data.items():
            if field in self.ALLOWED_FIELDS:
                setattr(self.user, field, value)
        if self.photo_path:
            self.user.profile_image = self.photo_path


# ---------------------------------------------------------------------------
# Edge devices (phone + ophthalmoscope adapters)
# ---------------------------------------------------------------------------
class EdgeDevice(db.Model):
    __tablename__ = "edge_devices"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    key_prefix = db.Column(db.String(8), index=True)         # first 8 chars, shown in UI
    key_hash = db.Column(db.String(255), nullable=False)     # hash of the full key
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    is_active = db.Column(db.Boolean, default=True)
    last_seen = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    owner = db.relationship("User", foreign_keys=[owner_id])

    def set_key(self, raw_key):
        self.key_prefix = raw_key[:8]
        self.key_hash = generate_password_hash(raw_key)

    def check_key(self, raw_key):
        return check_password_hash(self.key_hash, raw_key)


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------
class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(80), nullable=False)
    detail = db.Column(db.Text)
    ip = db.Column(db.String(45))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    user = db.relationship("User", foreign_keys=[user_id])


def audit(action, detail="", user=None, ip=None):
    db.session.add(AuditLog(
        user_id=user.id if user else None, action=action, detail=detail, ip=ip
    ))
