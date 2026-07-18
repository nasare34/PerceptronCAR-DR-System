import os

from flask import Flask, redirect, render_template, send_from_directory, url_for, abort
from flask_login import current_user, login_required

from config import Config
from .extensions import db, login_manager, csrf, limiter
from .security import apply_security_headers


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    # --- extensions ---------------------------------------------------------
    db.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message_category = "warning"

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    # --- blueprints -----------------------------------------------------------
    from .auth.routes import auth_bp
    from .healthworker.routes import hw_bp
    from .doctor.routes import doctor_bp
    from .admin.routes import admin_bp
    from .edge_api.routes import edge_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(hw_bp, url_prefix="/screener")
    app.register_blueprint(doctor_bp, url_prefix="/doctor")
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(edge_bp, url_prefix="/api/v1/edge")
    csrf.exempt(edge_bp)  # edge devices authenticate with API keys, not sessions

    # --- global hooks -----------------------------------------------------------
    app.after_request(apply_security_headers)

    @app.context_processor
    def inject_globals():
        from .models import GRADE_META
        return {"GRADE_META": GRADE_META}

    # Also expose as a Jinja global so macros imported *without* context
    # (e.g. shared/_macros.html) can use it.
    from .models import AVAILABILITY_META, GRADE_META
    app.jinja_env.globals["GRADE_META"] = GRADE_META
    app.jinja_env.globals["AVAILABILITY_META"] = AVAILABILITY_META

    # --- root & media routes -----------------------------------------------------
    @app.route("/")
    def index():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        return redirect(url_for(f"{_home_endpoint(current_user.role)}"))

    @app.route("/media/<path:relpath>")
    @login_required
    def media(relpath):
        # Retinal images are PHI: only authenticated clinical users may view them.
        if not current_user.is_approved:
            abort(403)
        return send_from_directory(app.config["UPLOAD_FOLDER"], relpath)

    # --- error pages -----------------------------------------------------------
    @app.errorhandler(401)
    def unauthorized(_e):
        return redirect(url_for("auth.login"))

    @app.errorhandler(403)
    def forbidden(_e):
        return render_template("shared/error.html", code=403,
                               message="You don't have permission to open this page."), 403

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("shared/error.html", code=404,
                               message="That page doesn't exist."), 404

    @app.errorhandler(429)
    def too_many(_e):
        return render_template("shared/error.html", code=429,
                               message="Too many requests. Wait a moment and try again."), 429

    with app.app_context():
        db.create_all()
        _sqlite_auto_migrate()

    return app


def _sqlite_auto_migrate():
    """Add columns introduced after v1 to existing SQLite databases.

    create_all() only creates missing *tables*; existing tables keep their old
    shape. This keeps early databases working without a migration tool.
    """
    from sqlalchemy import inspect, text

    if not db.engine.url.drivername.startswith("sqlite"):
        return
    new_columns = {
        "users": {"availability": "VARCHAR(20) DEFAULT 'available'",
                  "profile_image": "VARCHAR(255)"},
        "patients": {"country": "VARCHAR(80)"},
        "screenings": {"left_heatmap": "VARCHAR(255)",
                       "right_heatmap": "VARCHAR(255)"},
    }
    insp = inspect(db.engine)
    with db.engine.connect() as con:
        for table, cols in new_columns.items():
            if table not in insp.get_table_names():
                continue
            existing = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in existing:
                    con.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        con.commit()


def _home_endpoint(role):
    return {
        "healthworker": "healthworker.dashboard",
        "doctor": "doctor.dashboard",
        "admin": "admin.dashboard",
    }[role]
