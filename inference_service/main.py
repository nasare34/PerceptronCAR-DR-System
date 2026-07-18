"""PerceptronCare inference microservice.

Serves the diabetic-retinopathy Keras model behind a small FastAPI app so the
Flask web workers (and edge relays) can stay lightweight. Run with:

    export MODEL_PATH=/path/to/retina_weights.hdf5
    uvicorn inference_service.main:app --host 0.0.0.0 --port 8001

Then point the Flask app at it:

    export MODEL_MODE=remote
    export INFERENCE_URL=http://127.0.0.1:8001

POST /predict?heatmap=1 additionally returns a Grad-CAM overlay (base64 PNG)
highlighting the retinal regions the model weighted most for its prediction.
"""
import base64
import io
import os

import numpy as np
from fastapi import FastAPI, File, HTTPException, UploadFile
from PIL import Image

CLASS_LABELS = ["Mild", "Moderate", "No_DR", "Proliferate_DR", "Severe"]
INPUT_SIZE = (256, 256)
MODEL_PATH = os.environ.get("MODEL_PATH", "retina_weights.hdf5")

app = FastAPI(title="PerceptronCare Inference", version="1.1.0")
_model = None


def get_model():
    global _model
    if _model is None:
        from tensorflow.keras.models import load_model
        if not os.path.exists(MODEL_PATH):
            raise RuntimeError(f"Model file not found at {MODEL_PATH}")
        _model = load_model(MODEL_PATH)
    return _model


def _find_last_conv_layer(model):
    for layer in reversed(model.layers):
        try:
            shape = layer.output.shape
        except AttributeError:
            continue
        if len(shape) == 4:
            return layer.name
    return None


def _grad_cam(model, img_array, pred_index):
    import tensorflow as tf

    conv_name = _find_last_conv_layer(model)
    if conv_name is None:
        return None
    grad_model = tf.keras.models.Model(
        model.inputs, [model.get_layer(conv_name).output, model.output])
    with tf.GradientTape() as tape:
        conv_out, preds = grad_model(img_array)
        class_channel = preds[:, pred_index]
    grads = tape.gradient(class_channel, conv_out)
    pooled = tf.reduce_mean(grads, axis=(0, 1, 2))
    heatmap = tf.squeeze(conv_out[0] @ pooled[..., tf.newaxis])
    heatmap = tf.maximum(heatmap, 0) / (tf.reduce_max(heatmap) + 1e-8)
    return heatmap.numpy()


def _render_overlay(base_img, heatmap, alpha=0.45):
    hm = np.uint8(255 * heatmap)
    hm_img = Image.fromarray(hm).resize(INPUT_SIZE, Image.BILINEAR)
    hm_arr = np.array(hm_img, dtype=np.float32) / 255.0
    r = np.clip(1.5 * hm_arr - 0.25, 0, 1)
    g = np.clip(1.5 * hm_arr - 0.55, 0, 1)
    b = np.clip(0.9 - 1.2 * hm_arr, 0, 1)
    colour = np.stack([r, g, b], axis=-1)
    base_arr = np.array(base_img, dtype=np.float32) / 255.0
    mask = (hm_arr[..., None] > 0.15)
    blended = np.where(mask, (1 - alpha) * base_arr + alpha * colour, base_arr)
    return Image.fromarray(np.uint8(255 * np.clip(blended, 0, 1)))


@app.get("/health")
def health():
    return {"ok": True, "model_loaded": _model is not None}


@app.post("/predict")
async def predict(image: UploadFile = File(...), heatmap: int = 0):
    data = await image.read()
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB").resize(INPUT_SIZE)
    except Exception:
        raise HTTPException(status_code=400, detail="File is not a readable image.")

    arr = np.expand_dims(np.array(img, dtype=np.float32) / 255.0, axis=0)
    try:
        model = get_model()
        probs = model.predict(arr, verbose=0)[0]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Inference error: {e}")

    idx = int(np.argmax(probs))
    result = {
        "grade": CLASS_LABELS[idx],
        "confidences": {l: round(float(p), 4) for l, p in zip(CLASS_LABELS, probs)},
        "heatmap_png_b64": None,
    }

    if heatmap:
        try:
            hm = _grad_cam(model, arr, idx)
            if hm is not None:
                overlay = _render_overlay(img, hm)
                buf = io.BytesIO()
                overlay.save(buf, format="PNG")
                result["heatmap_png_b64"] = base64.b64encode(buf.getvalue()).decode()
        except Exception:
            pass  # explainability is best-effort; grading still succeeds

    return result
