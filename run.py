"""Development entry point. In production use gunicorn:
    gunicorn -w 4 -b 0.0.0.0:8000 "app:create_app()"
"""
from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
