"""Server-side PDF generation for screening reports.

Built with reportlab so the "Download PDF" button produces a real file rather
than relying on the browser's print dialog.
"""
import io
import os

from flask import current_app
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdfcanvas

from .models import GRADE_META

INK = colors.HexColor("#10221f")
TEAL = colors.HexColor("#176b5d")
AMBER = colors.HexColor("#c4560f")
GREY = colors.HexColor("#6b7570")

GRADE_HEX = {
    "No_DR": "#2e8b57", "Mild": "#8aa62b", "Moderate": "#d99114",
    "Severe": "#c4560f", "Proliferate_DR": "#a52a2a",
}


def _text(c, x, y, s, size=9, bold=False, colour=INK):
    c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    c.setFillColor(colour)
    c.drawString(x, y, s or "")


def _wrap(c, x, y, text, width_chars=95, size=9, leading=12, colour=INK):
    import textwrap
    for line in textwrap.wrap(text or "", width_chars):
        _text(c, x, y, line, size=size, colour=colour)
        y -= leading
    return y


def _image(c, rel_path, x, y, size=52 * mm):
    if not rel_path:
        return False
    abs_path = os.path.join(current_app.config["UPLOAD_FOLDER"], rel_path)
    if not os.path.exists(abs_path):
        return False
    try:
        c.drawImage(ImageReader(abs_path), x, y, width=size, height=size,
                    preserveAspectRatio=True, anchor="c", mask="auto")
        return True
    except Exception:
        return False


def build_screening_pdf(s, generated_at):
    """Return the report for screening `s` as PDF bytes."""
    buf = io.BytesIO()
    c = pdfcanvas.Canvas(buf, pagesize=A4)
    W, H = A4
    x0 = 18 * mm
    y = H - 20 * mm

    # Header band
    c.setFillColor(INK)
    c.rect(0, H - 14 * mm, W, 14 * mm, stroke=0, fill=1)
    c.setFillColor(AMBER)
    c.circle(x0 + 2 * mm, H - 7 * mm, 2.6 * mm, stroke=0, fill=1)
    _text(c, x0 + 7 * mm, H - 8.5 * mm, "PerceptronCare", size=13, bold=True,
          colour=colors.white)
    _text(c, W - 90 * mm, H - 8.5 * mm,
          "AI-assisted diabetic retinopathy screening report", size=8,
          colour=colors.HexColor("#cfd8d4"))

    y = H - 22 * mm
    _text(c, x0, y, f"Report ref: {s.reference}", size=9, bold=True)
    _text(c, x0 + 70 * mm, y,
          f"Screened: {s.created_at.strftime('%d %b %Y, %H:%M')} UTC", size=9)
    _text(c, x0 + 135 * mm, y,
          f"Generated: {generated_at.strftime('%d %b %Y, %H:%M')} UTC", size=9)
    y -= 10 * mm

    # Patient block
    p = s.patient
    _text(c, x0, y, "PATIENT", size=8, bold=True, colour=GREY); y -= 5 * mm
    _text(c, x0, y, f"{p.full_name}  ·  {p.patient_code}", size=11, bold=True)
    y -= 5 * mm
    _text(c, x0, y,
          f"Age {p.age or '—'}  ·  {p.gender or '—'}  ·  "
          f"{p.country or 'country not recorded'}  ·  {p.phone or 'no phone'}")
    y -= 4.5 * mm
    _text(c, x0, y,
          f"Diabetes: {p.diabetes_type or '—'}, "
          f"{p.years_with_diabetes if p.years_with_diabetes is not None else '—'} yrs"
          f"  ·  Insulin: {'yes' if p.on_insulin else 'no'}"
          f"  ·  HbA1c {p.hba1c if p.hba1c is not None else '—'} %"
          f"  ·  Glucose {p.blood_glucose if p.blood_glucose is not None else '—'} mmol/L")
    y -= 4.5 * mm
    bp = f"{p.systolic_bp}/{p.diastolic_bp}" if p.systolic_bp else "—"
    _text(c, x0, y,
          f"BP {bp}  ·  BMI {p.bmi or '—'}  ·  Visual acuity "
          f"L {p.visual_acuity_left or '—'} / R {p.visual_acuity_right or '—'}")
    y -= 9 * mm

    # Overall result
    _text(c, x0, y, "AI SCREENING RESULT", size=8, bold=True, colour=GREY)
    y -= 6 * mm
    meta = GRADE_META.get(s.overall_grade, {})
    c.setFillColor(colors.HexColor(GRADE_HEX.get(s.overall_grade, "#666")))
    c.roundRect(x0, y - 2 * mm, 58 * mm, 7 * mm, 2 * mm, stroke=0, fill=1)
    _text(c, x0 + 3 * mm, y, f"Overall: {meta.get('label', s.overall_grade)}",
          size=10, bold=True, colour=colors.white)
    y -= 10 * mm

    # Per-eye panels: image + heatmap + grade
    panel_y = y
    for i, (eye, img, heat, grade) in enumerate([
            ("Left eye", s.left_image, s.left_heatmap, s.left_grade),
            ("Right eye", s.right_image, s.right_heatmap, s.right_grade)]):
        px = x0 + i * 90 * mm
        gmeta = GRADE_META.get(grade, {})
        _text(c, px, panel_y, f"{eye}: {gmeta.get('label', grade or '—')}",
              size=10, bold=True,
              colour=colors.HexColor(GRADE_HEX.get(grade, "#333")))
        img_y = panel_y - 5 * mm - 52 * mm
        drew = _image(c, img, px, img_y)
        if drew:
            _text(c, px, img_y - 4 * mm, "Fundus image", size=7, colour=GREY)
        if heat:
            drew_h = _image(c, heat, px + 42 * mm, img_y, size=40 * mm)
            if drew_h:
                _text(c, px + 42 * mm, img_y - 4 * mm,
                      "Model focus (Grad-CAM)", size=7, colour=GREY)
    y = panel_y - 5 * mm - 52 * mm - 10 * mm

    # Confidences
    _text(c, x0, y, "MODEL CONFIDENCE", size=8, bold=True, colour=GREY)
    y -= 5 * mm
    for i, side in enumerate(("left", "right")):
        conf = s.confidences(side) or {}
        px = x0 + i * 90 * mm
        yy = y
        for cls, prob in sorted(conf.items(), key=lambda kv: -kv[1])[:3]:
            label = GRADE_META.get(cls, {}).get("label", cls)
            _text(c, px, yy, f"{label:<28}", size=8)
            c.setFillColor(colors.HexColor("#e3e8e4"))
            c.rect(px + 42 * mm, yy - 0.5, 30 * mm, 2.6 * mm, stroke=0, fill=1)
            c.setFillColor(TEAL)
            c.rect(px + 42 * mm, yy - 0.5, 30 * mm * min(prob, 1.0), 2.6 * mm,
                   stroke=0, fill=1)
            _text(c, px + 74 * mm, yy, f"{prob * 100:.1f}%", size=8)
            yy -= 5 * mm
    y -= 18 * mm

    # Recommendation
    _text(c, x0, y, "RECOMMENDATION", size=8, bold=True, colour=GREY)
    y -= 5 * mm
    y = _wrap(c, x0, y, s.recommendation or GRADE_META.get(
        s.overall_grade, {}).get("advice", ""))
    y -= 4 * mm

    # Doctor notes
    notes = s.doctor_notes.all()
    if notes and y > 45 * mm:
        _text(c, x0, y, "DOCTOR REVIEW", size=8, bold=True, colour=GREY)
        y -= 5 * mm
        for n in notes[:3]:
            _text(c, x0, y,
                  f"Dr {n.doctor.full_name} — {n.created_at.strftime('%d %b %Y')} — "
                  f"{'agrees' if n.agrees_with_ai else 'disagrees'} with AI grading",
                  size=8, bold=True)
            y -= 4.5 * mm
            y = _wrap(c, x0, y, n.assessment, size=8, leading=10.5)
            if n.plan:
                y = _wrap(c, x0, y, "Plan: " + n.plan, size=8, leading=10.5,
                          colour=GREY)
            y -= 3 * mm
            if y < 35 * mm:
                break

    # Footer disclaimer
    c.setStrokeColor(colors.HexColor("#dfe5e1"))
    c.line(x0, 26 * mm, W - x0, 26 * mm)
    who = (f"Screened by {s.healthworker.full_name}"
           if s.healthworker else "Screened via edge device")
    _text(c, x0, 21 * mm, who, size=7, colour=GREY)
    _wrap(c, x0, 17 * mm,
          "This AI-generated grading is a screening aid and does not replace "
          "examination by a qualified ophthalmologist. The 'model focus' overlay "
          "shows regions weighted by the network, not a segmentation of pathology. "
          "Grades follow the international DR severity scale.",
          width_chars=130, size=7, leading=9, colour=GREY)

    c.showPage()
    c.save()
    return buf.getvalue()
