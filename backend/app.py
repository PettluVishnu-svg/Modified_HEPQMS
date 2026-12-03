from pathlib import Path

from flask import Flask, request

def create_app(testing=False, initialize_database=True) -> Flask:
    """
    Flask application factory.
    Args:
        testing: If True, uses test DB pool and skips seed data.
    """
    project_root = Path(__file__).resolve().parent.parent
    app = Flask(
        __name__,
        template_folder=str(project_root / "frontend" / "templates"),
        static_folder=str(project_root / "frontend" / "static"),
        static_url_path="/static"
    )

    @app.after_request
    def _disable_api_response_caching(response):
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    from backend.config import Config
    secret_key = Config.TEST_SECRET_KEY if testing else Config.SECRET_KEY
    if not secret_key:
        required_key = "TEST_FLASK_SECRET_KEY" if testing else "FLASK_SECRET_KEY"
        raise RuntimeError(
            f"{required_key} must be configured before starting the application."
        )
    app.secret_key = secret_key

    if not testing and not Config.AUTH_COOKIE_SECURE:
        raise RuntimeError(
            "AUTH_COOKIE_SECURE must be true for every non-testing application."
        )

    app.config.update(
        AUTH_COOKIE_NAME=Config.AUTH_COOKIE_NAME,
        AUTH_COOKIE_HTTPONLY=Config.AUTH_COOKIE_HTTPONLY,
        AUTH_COOKIE_SECURE=False if testing else True,
        AUTH_COOKIE_SAMESITE=Config.AUTH_COOKIE_SAMESITE,
        AUTH_COOKIE_PATH=Config.AUTH_COOKIE_PATH,
        AUTH_COOKIE_MAX_AGE=Config.AUTH_COOKIE_MAX_AGE,
        AUTH_CSRF_MAX_AGE=Config.AUTH_CSRF_MAX_AGE,
    )

    if initialize_database:
        # Initialize DB pool. Migrations are deliberately not run at startup.
        from backend.database.connection import init_pool, init_test_pool, execute_schema
        if testing:
            init_test_pool()
        else:
            init_pool()
        execute_schema()

    # Rebuild in-memory heap from DB
    if not testing and initialize_database:
        from backend.services.patient_service import rebuild_heap
        rebuild_heap()

    # Register blueprints
    from backend.routes.patient_routes import patient_bp
    from backend.routes.health_routes  import health_bp
    from backend.routes.auth_routes import auth_bp
    from backend.routes.admin_routes import admin_bp
    app.register_blueprint(patient_bp, url_prefix="/api")
    app.register_blueprint(health_bp,  url_prefix="/api")
    app.register_blueprint(auth_bp, url_prefix="/api")
    app.register_blueprint(admin_bp, url_prefix="/api")

    # Serve frontend
    from flask import render_template
    @app.route("/")
    def index():
        return render_template("index.html")

    # Global error handlers
    @app.errorhandler(404)
    def not_found(e):
        from flask import jsonify
        return jsonify({"error": "Endpoint not found"}), 404

    @app.errorhandler(405)
    def method_not_allowed(e):
        from flask import jsonify
        return jsonify({"error": "Method not allowed"}), 405

    @app.errorhandler(500)
    def internal_error(e):
        from flask import jsonify
        return jsonify({"error": "Internal server error"}), 500

    return app
