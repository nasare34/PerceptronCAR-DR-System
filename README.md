# PerceptronCare

AI-assisted **diabetic retinopathy screening** for low-resource settings.
Health workers capture left and right retinal images (web upload or a phone
attached to an ophthalmoscope), a Keras CNN grades each eye on the
international DR scale, and doctors review, refer and manage appointments —
all under an admin-approved, audited, role-based platform.

Built with **Flask** (main app) + optional **FastAPI** inference microservice,
**Bootstrap 5** frontend, **SQLite** by default (any SQLAlchemy URL works).

---

## 1. The model

Place your trained weights file at the project root:

```
perceptroncare/retina_weights.hdf5
```

Expected model contract (matching your training code):

- Input: `256 × 256 × 3` RGB, scaled to `[0, 1]` (`/ 255.0`)
- Output: softmax over 5 classes, in this exact order:
  `["Mild", "Moderate", "No_DR", "Proliferate_DR", "Severe"]`
- Prediction = `argmax`

The overall screening grade is the **worse of the two eyes**
(`No_DR < Mild < Moderate < Severe < Proliferate_DR`), and a management
recommendation is generated automatically per grade.

## 2. Setup (PyCharm or terminal)

```bash
cd perceptroncare
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux:
source .venv/bin/activate
pip install -r requirements.txt
```

> TensorFlow 2.16 is the heaviest dependency. On machines that can't run TF,
> use "remote" inference mode (section 4) and install TF only on the
> inference host.

Copy the environment template and set a real secret key:

```bash
cp .env.example .env    # then edit SECRET_KEY
```

## 3. Create the first admin & run

```bash
python scripts/create_admin.py   # prompts for email, name, password (≥10 chars)
python run.py                    # http://127.0.0.1:5000
```

In PyCharm: right-click `run.py` → *Run*. Set env vars under
*Run/Debug Configurations → Environment variables* if needed.

**Sign-up flow:** health workers use *Create an account*; doctors have their
own sign-up form (licence number + specialty required). **Nobody can log in
until an admin approves them** from *Admin → Users*.

## 4. Inference modes

| Mode | Env | What happens |
|---|---|---|
| `local` (default) | `MODEL_MODE=local`, `MODEL_PATH=retina_weights.hdf5` | TF loads lazily inside the Flask process |
| `remote` | `MODEL_MODE=remote`, `INFERENCE_URL=http://127.0.0.1:8001` | Flask POSTs images to the FastAPI microservice |

Run the FastAPI service (same machine or a GPU box):

```bash
uvicorn inference_service.main:app --host 0.0.0.0 --port 8001
```

Endpoints: `GET /health`, `POST /predict` (multipart image → grade + confidences).

## 5. Edge devices (phone + ophthalmoscope)

Screenings can be captured three ways:

1. **Upload files** — the classic web form; pick two image files.
2. **Use camera** — a live in-page viewfinder (with front/back switching) on
   the New Screening form. Capture each eye, retake if needed, submit. Works on
   any phone or laptop browser; requires camera permission and, on phones,
   HTTPS (browsers only allow the camera on secure origins or `localhost`).
3. **Edge device** — a phone or relay that submits through the API without
   anyone logging into the web app.

For the edge-device path:

1. *Admin → Edge devices* → register a device → copy the **one-time API key**
   (`pcare_…`). Keys are stored hashed; revoke and re-register if leaked.
2. Either point an automated client at the API, or open the built-in
   **phone capture page** on the clinic phone:

   ```
   https://YOUR_SERVER/api/v1/edge/capture
   ```

   Paste the device key, verify the patient code, capture both eyes with the
   live camera, and submit — no login required. Results land in the doctors'
   review queue exactly like a web screening.

3. A programmatic client posts both eyes in one request:

```bash
python scripts/edge_client_example.py \
  --url http://127.0.0.1:5000 --key pcare_XXXX \
  --patient PC-000001 --left left.jpg --right right.jpg
```

`POST /api/v1/edge/screenings` with header `Authorization: Bearer <key>`,
form fields `patient_code`, files `left_image`, `right_image`.

> **Camera & HTTPS note:** browser camera access (both the in-form camera and
> the capture page) requires a secure context. It works on `http://localhost`
> during development, but on a real phone over the network you must serve the
> app over HTTPS or the browser will block the camera.

## 6. Roles at a glance

- **Health worker** — register patients (with nationality/country and vitals),
  run dual-eye screenings, view analytics dashboard, print or **download PDF
  reports**, book appointments with **available** doctors (double-booking
  blocked, urgency auto-set from grade), and manage **edge-device screenings**.
- **Doctor** — **only** sees patients sent to them (via an appointment booked
  with them or a referral), not the whole patient pool. Review queue with AI
  agreement tracking, referrals to colleagues, appointment confirm/complete/
  cancel with comments, patient history with a disease-trajectory chart. Can
  set their **availability** (available / in consultation / on break / out of
  office) so health workers know who can take bookings.
- **Admin** — approve/add/deactivate/delete users, **approve profile-change
  requests**, platform analytics, health-worker productivity, edge-device key
  management, audit log.

## 7. Visual explainability (Grad-CAM)

Every locally-graded screening also produces a **Grad-CAM overlay** per eye,
highlighting the retinal regions the model weighted most for its prediction.
Overlays appear beside each fundus image in the screening detail view and in
the PDF/print report. In `remote` mode the FastAPI service returns the overlay
as a base64 PNG (request `/predict?heatmap=1`). Grad-CAM is a localisation aid,
not a segmentation of pathology, and is best-effort: if the model architecture
doesn't expose a convolutional layer, grading still succeeds without an overlay.

## 8. Profile changes need admin approval

Any user can open **Settings** to update their name, phone, photo (and, for
doctors, specialty/hospital). These are held as a request and only take effect
once an admin approves them under **Admin → Profile changes**. Password changes
apply immediately (they aren't a profile field).

## 9. Security measures

- Passwords hashed (Werkzeug), minimum 10 characters
- Single login for all roles; **admin approval gate** before first login
- Account lockout: 5 failed attempts → 15-minute lock
- CSRF protection on all forms; strict Content-Security-Policy (no inline JS)
- Rate limiting (login 10/min, sign-up 5/min, screenings 30/hr, edge 60/hr)
- Uploads validated with Pillow, stored under random names, and served only
  to authenticated, approved users via `/media/…`
- Edge API keys hashed like passwords, shown once, revocable
- Audit log of logins, approvals, screenings, referrals, device events
- Session cookies `HttpOnly`, `SameSite=Lax`; set `SESSION_COOKIE_SECURE=1`
  behind HTTPS

## 10. Production notes

```bash
pip install gunicorn
gunicorn -w 4 -b 0.0.0.0:8000 "app:create_app()"
```

Put it behind Nginx/Caddy with TLS, set `DATABASE_URL` to Postgres for real
deployments, and back up the `instance/` folder (DB) and `uploads/` folder.

## 11. Project layout

```
perceptroncare/
├── run.py                     # dev entry point
├── config.py
├── requirements.txt
├── .env.example
├── app/
│   ├── __init__.py            # app factory, blueprints, /media, errors
│   ├── extensions.py          # db, login, csrf, limiter
│   ├── models.py              # User, Patient, Screening, DoctorNote,
│   │                          # Referral, Appointment, EdgeDevice, AuditLog
│   ├── security.py            # roles, headers/CSP, safe image saving
│   ├── ml/inference.py        # local TF or remote FastAPI prediction
│   ├── auth/ healthworker/ doctor/ admin/ edge_api/   # blueprints
│   ├── templates/             # Bootstrap 5 UI (base, auth, shared, per-role)
│   └── static/css|js          # design system + CSP-safe charts
├── inference_service/main.py  # FastAPI microservice
└── scripts/                   # create_admin.py, edge_client_example.py
```
