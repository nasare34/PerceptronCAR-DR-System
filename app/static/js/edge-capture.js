/* Standalone edge-device capture page.
 * Reuses the camera pattern from app.js but is self-contained: it holds the
 * device API key locally and posts directly to the edge API with a Bearer
 * header. No session / no CSRF (edge blueprint is exempt).
 */
(function () {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const steps = {
    setup: $('[data-step="setup"]'),
    capture: $('[data-step="capture"]'),
    result: $('[data-step="result"]'),
  };
  const keyInput = $("#device-key");
  const codeInput = $("#patient-code");
  const patientStatus = $("#patient-status");
  const submitBtn = $("#submit-btn");
  const toast = $("#edge-toast");

  const captured = { left_file: null, right_file: null };

  function showToast(msg, ok) {
    toast.hidden = false;
    toast.textContent = msg;
    toast.className = "edge-toast " + (ok ? "ok" : "err");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => { toast.hidden = true; }, 4000);
  }

  function apiBase() {
    // This page is served at /api/v1/edge/capture, so siblings share the base.
    return window.location.pathname.replace(/\/capture.*$/, "");
  }

  // ---- Patient verification -------------------------------------------
  $("#verify-btn").addEventListener("click", async function () {
    const key = keyInput.value.trim();
    const code = codeInput.value.trim().toUpperCase();
    if (!key) { showToast("Enter the device key first.", false); return; }
    if (!code) { showToast("Enter a patient code.", false); return; }
    patientStatus.innerHTML = '<span class="text-muted small">Checking…</span>';
    try {
      const resp = await fetch(
        apiBase() + "/patient-lookup?patient_code=" + encodeURIComponent(code),
        { headers: { Authorization: "Bearer " + key } });
      if (resp.status === 401) {
        patientStatus.innerHTML = '<span class="text-danger small">Invalid or revoked device key.</span>';
        return;
      }
      if (!resp.ok) {
        patientStatus.innerHTML = '<span class="text-danger small">No patient with that code. Register them on the platform first.</span>';
        return;
      }
      const data = await resp.json();
      patientStatus.innerHTML =
        '<span class="text-success small">✓ ' + data.name + ' (' + data.patient_code + ')</span>';
      steps.capture.hidden = false;
      steps.capture.scrollIntoView({ behavior: "smooth" });
    } catch (e) {
      patientStatus.innerHTML = '<span class="text-danger small">Network error: ' + e + '</span>';
    }
  });

  // ---- Camera capture (mirror of app.js, writes to hidden file inputs) --
  if (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {
    navigator.mediaDevices.enumerateDevices().then(function (devices) {
      if (devices.filter((d) => d.kind === "videoinput").length < 2) {
        document.querySelectorAll("[data-flip]").forEach((b) => (b.hidden = true));
      }
    }).catch(function () {});
  }
  document.querySelectorAll("[data-camera]").forEach(function (cam) {
    const video = cam.querySelector("video");
    const shot = cam.querySelector("[data-shoot]");
    const retake = cam.querySelector("[data-retake]");
    const flip = cam.querySelector("[data-flip]");
    const preview = cam.querySelector("img[data-shot-preview]");
    const err = cam.querySelector("[data-cam-error]");
    const which = cam.dataset.camera;
    let facing = "environment";
    let stream = null;

    function stop() {
      if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
    }
    async function start() {
      stop();
      if (err) err.hidden = true;
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        if (err) { err.hidden = false;
          err.textContent = "No camera API. Open this page over HTTPS (or localhost) and use a supported browser."; }
        return;
      }
      const attempts = [
        { video: { facingMode: { ideal: facing } }, audio: false },
        { video: true, audio: false },
      ];
      let lastErr = null;
      for (const c of attempts) {
        try { stream = await navigator.mediaDevices.getUserMedia(c); break; }
        catch (e) { lastErr = e; }
      }
      if (!stream) {
        if (err) { err.hidden = false;
          err.textContent = "Camera unavailable: " +
            (lastErr && (lastErr.name || lastErr.message) || "unknown") +
            ". Check permission, close other camera apps, or use HTTPS."; }
        return;
      }
      video.srcObject = stream;
      video.setAttribute("playsinline", "");
      video.muted = true;
      video.hidden = false; preview.hidden = true;
      shot.hidden = false; retake.hidden = true;
      try { await video.play(); } catch (e) {}
    }
    start();

    if (flip) flip.addEventListener("click", function () {
      facing = facing === "environment" ? "user" : "environment"; start();
    });
    shot.addEventListener("click", function () {
      if (!video.videoWidth) return;
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth; canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      canvas.toBlob(function (blob) {
        preview.src = URL.createObjectURL(blob);
        preview.hidden = false; video.hidden = true;
        shot.hidden = true; retake.hidden = false;
        captured[which] = blob;
        stop();
        submitBtn.disabled = !(captured.left_file && captured.right_file);
      }, "image/jpeg", 0.92);
    });
    retake.addEventListener("click", function () {
      preview.removeAttribute("src"); captured[which] = null;
      submitBtn.disabled = true; start();
    });
  });

  // ---- Submit ----------------------------------------------------------
  submitBtn.addEventListener("click", async function () {
    const key = keyInput.value.trim();
    const code = codeInput.value.trim().toUpperCase();
    if (!captured.left_file || !captured.right_file) return;
    submitBtn.disabled = true;
    submitBtn.textContent = "Grading…";
    const fd = new FormData();
    fd.append("patient_code", code);
    fd.append("left_image", new File([captured.left_file], "left.jpg", { type: "image/jpeg" }));
    fd.append("right_image", new File([captured.right_file], "right.jpg", { type: "image/jpeg" }));
    try {
      const resp = await fetch(apiBase() + "/screenings", {
        method: "POST",
        headers: { Authorization: "Bearer " + key },
        body: fd,
      });
      const data = await resp.json();
      if (!resp.ok) {
        showToast(data.error || "Submission failed.", false);
        submitBtn.disabled = false; submitBtn.textContent = "Submit both eyes for grading";
        return;
      }
      renderResult(data);
    } catch (e) {
      showToast("Network error: " + e, false);
      submitBtn.disabled = false; submitBtn.textContent = "Submit both eyes for grading";
    }
  });

  function renderResult(data) {
    steps.capture.hidden = true;
    steps.result.hidden = false;
    const gradeText = data.overall_label || data.overall_grade;
    $("#result-body").innerHTML =
      '<h5 class="mb-1">Screening complete</h5>' +
      '<div class="text-muted small mb-3">Ref ' + data.reference + '</div>' +
      '<div class="mb-2"><strong>Overall (worse eye): ' + gradeText + '</strong></div>' +
      '<div class="small mb-1">Left eye: ' + data.left.grade + '</div>' +
      '<div class="small mb-3">Right eye: ' + data.right.grade + '</div>' +
      '<div class="alert alert-info small mb-0">' + (data.recommendation || "") + '</div>';
    steps.result.scrollIntoView({ behavior: "smooth" });
  }

  $("#again-btn").addEventListener("click", function () {
    window.location.reload();
  });
})();
