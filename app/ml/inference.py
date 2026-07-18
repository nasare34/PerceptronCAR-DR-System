"""Diabetic-retinopathy inference with visual explainability.

Two modes, selected with the MODEL_MODE config value:

  local   Load retina_weights.hdf5 with TensorFlow inside the Flask process.
  remote  POST the image to the FastAPI inference microservice
          (inference_service/main.py) - recommended in production so the
          web workers stay lightweight.

The public API:

    predict(image_path) -> {"grade": str, "confidences": {label: float}}

    predict_with_heatmap(image_path, heatmap_abs_path, heatmap_rel_path)
        -> {"grade": str, "confidences": {...}, "heatmap": <rel path or None>}

`heatmap` is a Grad-CAM overlay that highlights the retinal regions the model
weighted most heavily for its prediction - a lesion-localisation aid for the
reviewing clinician. It is a screening aid, not a segmentation of pathology.
"""
import os

import numpy as np
import requests
from flask import current_app
from PIL import Image

CLASS_LABELS = ["Mild", "Moderate", "No_DR", "Proliferate_DR", "Severe"]
INPUT_SIZE = (256, 256)

_model = None


def _preprocess(image_path):
    img = Image.open(image_path).convert("RGB").resize(INPUT_SIZE)
    arr = np.array(img, dtype=np.float32) / 255.0
    return np.expand_dims(arr, axis=0)


def _load_local_model():
    global _model
    if _model is None:
        from tensorflow.keras.models import load_model  # deferred import
        path = current_app.config["MODEL_PATH"]
        if not os.path.exists(path):
            raise RuntimeError(
                f"Model file not found at {path}. Place retina_weights.hdf5 "
                "there or set MODEL_PATH."
            )
        _model = load_model(path)
    return _model


def _predict_local(image_path):
    model = _load_local_model()
    probs = model.predict(_preprocess(image_path), verbose=0)[0]
    return _to_result(probs)


def _predict_remote(image_path, want_heatmap=False):
    url = current_app.config["INFERENCE_URL"].rstrip("/") + "/predict"
    if want_heatmap:
        url += "?heatmap=1"
    with open(image_path, "rb") as f:
        resp = requests.post(url, files={"image": ("retina.jpg", f, "image/jpeg")},
                             timeout=60)
    resp.raise_for_status()
    data = resp.json()
    return {"grade": data["grade"], "confidences": data["confidences"],
            "heatmap_png_b64": data.get("heatmap_png_b64")}


def _to_result(probs):
    confidences = {label: round(float(p), 4) for label, p in zip(CLASS_LABELS, probs)}
    grade = CLASS_LABELS[int(np.argmax(probs))]
    return {"grade": grade, "confidences": confidences}


def predict(image_path):
    """Run DR grading on a single fundus image."""
    if current_app.config["MODEL_MODE"] == "remote":
        return _predict_remote(image_path)
    return _predict_local(image_path)


# ---------------------------------------------------------------------------
# Grad-CAM explainability
# ---------------------------------------------------------------------------
def _find_last_conv_layer(model):
    """Return the name of the last 4-D (conv) output layer in the model."""
    for layer in reversed(model.layers):
        try:
            shape = layer.output.shape
        except AttributeError:
            continue
        if len(shape) == 4:
            return layer.name
    return None


def _grad_cam(model, img_array, pred_index=None):
    """Compute a Grad-CAM heatmap (values 0..1) for the given input."""
    import tensorflow as tf

    conv_name = _find_last_conv_layer(model)
    if conv_name is None:
        return None

    grad_model = tf.keras.models.Model(
        model.inputs, [model.get_layer(conv_name).output, model.output]
    )
    with tf.GradientTape() as tape:
        conv_out, preds = grad_model(img_array)
        if pred_index is None:
            pred_index = int(tf.argmax(preds[0]))
        class_channel = preds[:, pred_index]

    grads = tape.gradient(class_channel, conv_out)
    pooled = tf.reduce_mean(grads, axis=(0, 1, 2))
    conv_out = conv_out[0]
    heatmap = conv_out @ pooled[..., tf.newaxis]
    heatmap = tf.squeeze(heatmap)
    heatmap = tf.maximum(heatmap, 0) / (tf.reduce_max(heatmap) + 1e-8)
    return heatmap.numpy()


def _render_overlay(image_path, heatmap, out_path, alpha=0.45):
    """Blend a heatmap over the original fundus image and save it."""
    base = Image.open(image_path).convert("RGB").resize(INPUT_SIZE)
    hm = np.uint8(255 * heatmap)
    hm_img = Image.fromarray(hm).resize(INPUT_SIZE, Image.BILINEAR)
    hm_arr = np.array(hm_img, dtype=np.float32) / 255.0

    # Simple "jet-like" colour map without extra dependencies:
    # low -> blue, high -> hot red/yellow.
    r = np.clip(1.5 * hm_arr - 0.25, 0, 1)
    g = np.clip(1.5 * hm_arr - 0.55, 0, 1)
    b = np.clip(0.9 - 1.2 * hm_arr, 0, 1)
    colour = np.stack([r, g, b], axis=-1)

    base_arr = np.array(base, dtype=np.float32) / 255.0
    mask = (hm_arr[..., None] > 0.15)   # only blend where the model is active
    blended = np.where(mask, (1 - alpha) * base_arr + alpha * colour, base_arr)
    out = Image.fromarray(np.uint8(255 * np.clip(blended, 0, 1)))

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    out.save(out_path)
    return True


def predict_with_heatmap(image_path, heatmap_abs_path, heatmap_rel_path):
    """Predict and, in local mode, also save a Grad-CAM overlay.

    Returns {"grade", "confidences", "heatmap"} where heatmap is the relative
    path (for /media) or None if an overlay could not be produced (remote mode,
    or the model architecture doesn't expose a conv layer).
    """
    if current_app.config["MODEL_MODE"] == "remote":
        result = _predict_remote(image_path, want_heatmap=True)
        result["heatmap"] = None
        b64 = result.pop("heatmap_png_b64", None)
        if b64:
            try:
                import base64
                os.makedirs(os.path.dirname(heatmap_abs_path), exist_ok=True)
                with open(heatmap_abs_path, "wb") as f:
                    f.write(base64.b64decode(b64))
                result["heatmap"] = heatmap_rel_path
            except Exception:
                current_app.logger.exception("Could not save remote heatmap")
        return result

    model = _load_local_model()
    arr = _preprocess(image_path)
    probs = model.predict(arr, verbose=0)[0]
    result = _to_result(probs)
    result["heatmap"] = None

    try:
        heatmap = _grad_cam(model, arr, pred_index=int(np.argmax(probs)))
        if heatmap is not None:
            _render_overlay(image_path, heatmap, heatmap_abs_path)
            result["heatmap"] = heatmap_rel_path
    except Exception:
        current_app.logger.exception(
            "Grad-CAM generation failed; continuing without overlay")

    return result
