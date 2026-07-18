/* PerceptronCare front-end behaviours (kept external so the CSP can stay strict). */
(function () {
  "use strict";

  const css = getComputedStyle(document.documentElement);
  const gradeColors = [
    css.getPropertyValue("--grade-0").trim(),
    css.getPropertyValue("--grade-1").trim(),
    css.getPropertyValue("--grade-2").trim(),
    css.getPropertyValue("--grade-3").trim(),
    css.getPropertyValue("--grade-4").trim(),
  ];
  const teal = css.getPropertyValue("--teal").trim();
  const fundus = css.getPropertyValue("--fundus").trim();

  // ---- Charts: <canvas data-chart="doughnut|line|bar" data-labels='[]' data-values='[]'>
  document.querySelectorAll("canvas[data-chart]").forEach(function (el) {
    if (typeof Chart === "undefined") return;
    const type = el.dataset.chart;
    const labels = JSON.parse(el.dataset.labels || "[]");
    const values = JSON.parse(el.dataset.values || "[]");

    if (type === "doughnut") {
      new Chart(el, {
        type: "doughnut",
        data: { labels: labels, datasets: [{ data: values, backgroundColor: gradeColors, borderWidth: 0 }] },
        options: { plugins: { legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 11 } } } }, cutout: "62%" },
      });
    } else if (type === "line") {
      new Chart(el, {
        type: "line",
        data: { labels: labels, datasets: [{ data: values, borderColor: teal, backgroundColor: "rgba(23,107,93,.12)", fill: true, tension: 0.35, pointRadius: 2 }] },
        options: { plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } },
      });
    } else if (type === "bar") {
      new Chart(el, {
        type: "bar",
        data: { labels: labels, datasets: [{ data: values, backgroundColor: fundus, borderRadius: 4 }] },
        options: { indexAxis: "y", plugins: { legend: { display: false } }, scales: { x: { beginAtZero: true, ticks: { precision: 0 } } } },
      });
    } else if (type === "trend") {
      // Grade trajectory: y axis is the DR grade index 0..4
      const gradeNames = ["No DR", "Mild", "Moderate", "Severe", "Proliferative"];
      new Chart(el, {
        type: "line",
        data: { labels: labels, datasets: [{ data: values, borderColor: fundus, stepped: true, pointRadius: 4, pointBackgroundColor: fundus }] },
        options: {
          plugins: { legend: { display: false } },
          scales: { y: { min: 0, max: 4, ticks: { stepSize: 1, callback: (v) => gradeNames[v] || v } } },
        },
      });
    }
  });

  // ---- Retinal image previews on the screening upload form
  document.querySelectorAll("input[type=file][data-preview]").forEach(function (input) {
    input.addEventListener("change", function () {
      const img = document.getElementById(input.dataset.preview);
      if (!img) return;
      const file = input.files && input.files[0];
      if (file && file.type.startsWith("image/")) {
        img.src = URL.createObjectURL(file);
        img.style.display = "block";
      } else {
        img.style.display = "none";
      }
    });
  });

  // ---- Print buttons for reports
  document.querySelectorAll("[data-print]").forEach(function (btn) {
    btn.addEventListener("click", function () { window.print(); });
  });

  // ---- Confirmation guards on destructive forms
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });
})();

/* ---- Auto-submitting selects (e.g. doctor availability in the sidebar) --- */
(function () {
  "use strict";
  document.querySelectorAll("select[data-autosubmit]").forEach(function (sel) {
    sel.addEventListener("change", function () {
      if (sel.form) sel.form.submit();
    });
  });
})();

/* ------------------------------------------------------------------------ *
 * Screening input modes: upload / live camera / edge device
 * Tab switching for [data-modes] containers.
 * ------------------------------------------------------------------------ */
(function () {
  "use strict";
  document.querySelectorAll("[data-modes]").forEach(function (wrap) {
    const tabs = wrap.querySelectorAll("[data-mode-tab]");
    const panels = wrap.querySelectorAll("[data-mode-panel]");
    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        const target = tab.dataset.modeTab;
        tabs.forEach((t) => t.classList.toggle("active", t === tab));
        panels.forEach(function (p) {
          p.hidden = p.dataset.modePanel !== target;
        });
        // Stop the camera when leaving the camera panel.
        if (target !== "camera" && window.__pcareStopCameras) {
          window.__pcareStopCameras();
        }
      });
    });
  });
})();

/* ------------------------------------------------------------------------ *
 * Live camera capture for retinal images.
 * A [data-camera] block contains: <video>, a capture <button>, a retake
 * <button>, a preview <img>, and a hidden <input type=file> that receives the
 * captured frame as a Blob so the normal multipart form submit carries it.
 * Front/back switching via [data-flip] (hidden automatically on laptops with
 * only one camera).
 * ------------------------------------------------------------------------ */
(function () {
  "use strict";
  const cameras = document.querySelectorAll("[data-camera]");
  if (!cameras.length) return;

  const streams = [];
  window.__pcareStopCameras = function () {
    streams.forEach(function (s) {
      try { s.getTracks().forEach((t) => t.stop()); } catch (e) {}
    });
    streams.length = 0;
    cameras.forEach((c) => c.removeAttribute("data-live"));
  };

  // How many distinct video inputs does this device have? Determines whether
  // the front/back flip button is meaningful (laptops usually have one).
  let videoInputCount = 1;
  if (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {
    navigator.mediaDevices.enumerateDevices().then(function (devices) {
      videoInputCount = devices.filter((d) => d.kind === "videoinput").length;
      cameras.forEach(function (cam) {
        const flip = cam.querySelector("[data-flip]");
        if (flip && videoInputCount < 2) flip.hidden = true;
      });
    }).catch(function () {});
  }

  function setupCamera(cam) {
    const video = cam.querySelector("video");
    const shot = cam.querySelector("[data-shoot]");
    const retake = cam.querySelector("[data-retake]");
    const flip = cam.querySelector("[data-flip]");
    const preview = cam.querySelector("img[data-shot-preview]");
    const fileInput = document.getElementById(cam.dataset.camera);
    const err = cam.querySelector("[data-cam-error]");
    let facing = "environment";
    let stream = null;

    function stop() {
      if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
    }

    async function tryGet(constraints) {
      return navigator.mediaDevices.getUserMedia(constraints);
    }

    async function start() {
      stop();
      if (err) err.hidden = true;
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        showError("This browser does not expose a camera API. Use the Upload tab, "
                  + "or open the app over HTTPS / on localhost.");
        return;
      }
      // Use facingMode as a *preference* (ideal), not a hard requirement, so
      // laptops with only a user-facing camera still return a live stream
      // instead of failing or going black.
      const attempts = [
        { video: { facingMode: { ideal: facing } }, audio: false },
        { video: true, audio: false },
      ];
      let lastErr = null;
      for (const constraints of attempts) {
        try {
          stream = await tryGet(constraints);
          break;
        } catch (e) { lastErr = e; }
      }
      if (!stream) {
        showError("Could not access the camera (" +
                  (lastErr && (lastErr.name || lastErr.message) || "unknown") +
                  "). Check the browser's camera permission, close other apps "
                  + "using the camera, or use the Upload tab.");
        return;
      }
      streams.push(stream);
      video.srcObject = stream;
      video.setAttribute("playsinline", "");
      video.muted = true;
      video.hidden = false;
      preview.hidden = true;
      shot.hidden = false;
      retake.hidden = true;
      cam.setAttribute("data-live", "1");
      // Explicitly play; some browsers leave the stream paused (black frame)
      // until play() is called, especially after a hidden->visible transition.
      try { await video.play(); } catch (e) {}
    }

    function showError(msg) {
      if (err) { err.hidden = false; err.textContent = msg; }
    }

    cam._start = start;   // exposed so tab-switching can (re)start it
    cam._stop = stop;

    if (flip) {
      flip.addEventListener("click", function () {
        facing = facing === "environment" ? "user" : "environment";
        start();
      });
    }

    shot.addEventListener("click", function () {
      if (!video.videoWidth) return;
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      canvas.toBlob(function (blob) {
        preview.src = URL.createObjectURL(blob);
        preview.hidden = false;
        video.hidden = true;
        shot.hidden = true;
        retake.hidden = false;
        const dt = new DataTransfer();
        dt.items.add(new File([blob], "capture.jpg", { type: "image/jpeg" }));
        fileInput.files = dt.files;
        stop();
        cam.removeAttribute("data-live");
      }, "image/jpeg", 0.92);
    });

    retake.addEventListener("click", function () {
      preview.removeAttribute("src");
      preview.hidden = true;
      fileInput.value = "";
      start();
    });
  }

  cameras.forEach(setupCamera);

  // Start cameras when the camera panel is shown. If the New Screening page has
  // no tab UI (camera panel always visible), start immediately.
  function startVisibleCameras() {
    cameras.forEach(function (cam) {
      const panel = cam.closest("[data-mode-panel]");
      const visible = !panel || !panel.hidden;
      const alreadyShot = cam.querySelector("img[data-shot-preview]").src;
      if (visible && !cam.hasAttribute("data-live") && !alreadyShot && cam._start) {
        cam._start();
      }
    });
  }

  // Hook the mode tabs: when "camera" is chosen, (re)start; otherwise stop.
  document.querySelectorAll('[data-mode-tab="camera"]').forEach(function (tab) {
    tab.addEventListener("click", function () {
      // let the panel become visible first
      setTimeout(startVisibleCameras, 30);
    });
  });

  // If the camera panel is visible on load, start now.
  startVisibleCameras();

  window.addEventListener("pagehide", window.__pcareStopCameras);
})();
