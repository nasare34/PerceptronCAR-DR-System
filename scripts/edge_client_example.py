"""Example edge-device client.

Simulates a smartphone attached to an ophthalmoscope sending both fundus
images straight to the platform for grading.

    python scripts/edge_client_example.py \
        --url http://127.0.0.1:5000 \
        --key pcare_XXXX... \
        --patient ABC123DEF456 \
        --left left_eye.jpg --right right_eye.jpg
"""
import argparse
import requests


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--key", required=True, help="Device API key from the admin panel")
    ap.add_argument("--patient", required=True, help="Patient code")
    ap.add_argument("--left", required=True)
    ap.add_argument("--right", required=True)
    args = ap.parse_args()

    headers = {"Authorization": f"Bearer {args.key}"}
    with open(args.left, "rb") as lf, open(args.right, "rb") as rf:
        resp = requests.post(
            args.url.rstrip("/") + "/api/v1/edge/screenings",
            headers=headers,
            data={"patient_code": args.patient},
            files={"left_image": ("left.jpg", lf, "image/jpeg"),
                   "right_image": ("right.jpg", rf, "image/jpeg")},
            timeout=120,
        )
    print(resp.status_code)
    print(resp.json())


if __name__ == "__main__":
    main()
