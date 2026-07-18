"""REST API for edge devices (smartphone + ophthalmoscope adapters).

Devices authenticate with an API key issued by an admin:

    Authorization: Bearer pcare_xxxxxxxx...

Endpoints
    GET  /api/v1/edge/ping                      health check + auth test
    POST /api/v1/edge/screenings                submit left+right images
         multipart form fields:
             patient_code   (required)  code shown on the patient's record
             left_image     (required)  fundus photo, left eye
             right_image    (required)  fundus photo, right eye
         returns the grading result as JSON.
"""
import json
import os
from datetime import datetime
from functools import wraps

from flask import (Blueprint, current_app, g, jsonify, render_template, request)

from ..extensions import db, limiter
from ..ml import inference
from ..models import EdgeDevice, GRADE_META, Patient, Screening, audit
from ..security import save_retina_image

edge_bp = Blueprint("edge_api", __name__)


def require_device_key(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return jsonify(error="Missing API key"), 401
        raw_key = header.removeprefix("Bearer ").strip()
        if len(raw_key) < 8:
            return jsonify(error="Invalid API key"), 401
        # Look up by prefix, then verify against the stored hash.
        candidates = EdgeDevice.query.filter_by(key_prefix=raw_key[:8],
                                                is_active=True).all()
        device = next((d for d in candidates if d.check_key(raw_key)), None)
        if device is None:
            return jsonify(error="Invalid or revoked API key"), 401
        device.last_seen = datetime.utcnow()
        db.session.commit()
        g.device = device
        return fn(*args, **kwargs)
    return wrapper


@edge_bp.route("/ping")
@require_device_key
def ping():
    return jsonify(ok=True, device=g.device.name)


@edge_bp.route("/screenings", methods=["POST"])
@require_device_key
@limiter.limit("60 per hour")
def submit_screening():
    patient_code = (request.form.get("patient_code") or "").strip().upper()
    patient = Patient.query.filter_by(patient_code=patient_code).first()
    if patient is None:
        return jsonify(error="Unknown patient_code. Register the patient on the "
                             "platform first."), 404

    left = request.files.get("left_image")
    right = request.files.get("right_image")
    if not (left and left.filename) or not (right and right.filename):
        return jsonify(error="Both left_image and right_image are required."), 400

    try:
        left_path = save_retina_image(left, subfolder="edge")
        right_path = save_retina_image(right, subfolder="edge")
    except ValueError as e:
        return jsonify(error=str(e)), 400

    upload_root = current_app.config["UPLOAD_FOLDER"]
    try:
        def _grade(rel_path):
            heat_rel = os.path.join("heatmaps", os.path.basename(rel_path))
            heat_abs = os.path.join(upload_root, heat_rel)
            return inference.predict_with_heatmap(
                os.path.join(upload_root, rel_path), heat_abs, heat_rel)

        left_res = _grade(left_path)
        right_res = _grade(right_path)
    except Exception as e:
        current_app.logger.exception("Edge inference failed")
        return jsonify(error=f"Grading failed: {e}"), 502

    s = Screening(
        patient_id=patient.id, source="edge", device_id=g.device.id,
        left_image=left_path, right_image=right_path,
        left_heatmap=left_res.get("heatmap"),
        right_heatmap=right_res.get("heatmap"),
        left_grade=left_res["grade"], right_grade=right_res["grade"],
        left_confidence=json.dumps(left_res["confidences"]),
        right_confidence=json.dumps(right_res["confidences"]),
    )
    s.overall_grade = Screening.worst_grade(s.left_grade, s.right_grade)
    s.recommendation = GRADE_META[s.overall_grade]["advice"]
    db.session.add(s)
    audit("edge_screening", f"Device '{g.device.name}' screened {patient_code}: "
                            f"{s.overall_grade}")
    db.session.commit()

    return jsonify(
        reference=s.reference,
        patient_code=patient_code,
        left={"grade": s.left_grade, "confidences": left_res["confidences"]},
        right={"grade": s.right_grade, "confidences": right_res["confidences"]},
        overall_grade=s.overall_grade,
        overall_label=GRADE_META[s.overall_grade]["label"],
        recommendation=s.recommendation,
    ), 201


# ---------------------------------------------------------------------------
# Browser capture page for a phone acting as an edge device.
# No login/session: the operator supplies the device API key, which is used
# as a Bearer token for the same /screenings endpoint above. Served over the
# CSRF-exempt edge blueprint. Use HTTPS in production so the key and images
# are encrypted in transit.
# ---------------------------------------------------------------------------
@edge_bp.route("/capture")
def capture_page():
    # Key may be prefilled via ?key= for convenience (e.g. a saved bookmark or
    # QR code), but the operator can also paste it into the field.
    prefill_key = request.args.get("key", "")
    return render_template("edge/capture.html", prefill_key=prefill_key)


@edge_bp.route("/patient-lookup")
@require_device_key
@limiter.limit("120 per hour")
def patient_lookup():
    """Confirm a patient_code resolves to a real patient (name shown to the
    operator before they submit). Requires a valid device key."""
    code = (request.args.get("patient_code") or "").strip().upper()
    p = Patient.query.filter_by(patient_code=code).first()
    if not p:
        return jsonify(found=False), 404
    return jsonify(found=True, patient_code=p.patient_code, name=p.full_name)
