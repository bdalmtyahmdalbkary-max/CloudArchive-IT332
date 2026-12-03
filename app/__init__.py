"""CloudArchive Flask application factory.

Flask and the route modules are imported *inside* the factory rather than at
module import time. That keeps ``app.settings`` importable in an environment
without Flask (or boto3, or requests), which is what lets
``scripts/validate_deployment.py`` prove that a production environment is
rejected without depending on the web stack being installed.
"""

import os


def create_app(config=None):
    from flask import Flask, jsonify, render_template, request

    from app.config import Config
    from app.distributed import leader_manager
    from app.distributed.heartbeat import heartbeat_service
    from app.distributed.node import node_state
    from app.routes.documents import documents_bp
    from app.routes.monitoring import monitoring_bp
    from app.routes.upload import upload_bp
    from app.utils.logger import setup_logging

    config = config or Config

    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.from_object(config)
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH

    setup_logging()
    logger = app.logger

    problems = config.validate()
    for problem in problems:
        logger.warning("CONFIG: %s", problem)
    app.config["CONFIG_PROBLEMS"] = problems

    # Production must not start on a placeholder token or an unusable bucket:
    # those fail silently later, during the demonstration.
    if config.is_production() and problems:
        raise RuntimeError(
            "Refusing to start in production with configuration problems:\n  - "
            + "\n  - ".join(problems)
        )

    # One process, many threads. Election state lives in this process's memory,
    # so a second worker would hold a contradicting view of the cluster.
    node_state.init(
        node_id=config.NODE_ID,
        priority=config.NODE_PRIORITY,
        peers=config.PEERS,
        peer_priorities=config.PEER_PRIORITIES,
    )
    node_state.log_message(
        "BOOT", config.NODE_ID, "*", f"priority {config.NODE_PRIORITY} online"
    )

    app.register_blueprint(upload_bp)
    app.register_blueprint(documents_bp)
    app.register_blueprint(monitoring_bp)

    # --- pages ---------------------------------------------------------

    @app.get("/")
    def page_dashboard():
        return render_template(
            "dashboard.html",
            node_id=config.NODE_ID,
            categories=config.CATEGORIES,
            max_upload_mb=config.MAX_CONTENT_LENGTH // (1024 * 1024),
        )

    @app.get("/documents")
    def page_documents():
        return render_template(
            "documents.html",
            node_id=config.NODE_ID,
            categories=config.CATEGORIES,
            max_upload_mb=config.MAX_CONTENT_LENGTH // (1024 * 1024),
        )

    @app.get("/documents/<doc_id>")
    def page_document_detail(doc_id: str):
        return render_template(
            "document.html", node_id=config.NODE_ID, doc_id=doc_id, categories=config.CATEGORIES
        )

    @app.get("/monitoring")
    def page_monitoring():
        return render_template("monitoring.html", node_id=config.NODE_ID)

    # --- errors --------------------------------------------------------

    @app.errorhandler(413)
    def too_large(_error):
        limit_mb = config.MAX_CONTENT_LENGTH // (1024 * 1024)
        # The official /upload endpoint reports every invalid request as 400,
        # so the oversized case is normalised there instead of leaking 413.
        official = request.path == "/upload"
        return (
            jsonify(
                {
                    "success": False,
                    "error": "payload_too_large",
                    "code": "file_too_large",
                    "message": f"File exceeds the {limit_mb} MB limit.",
                }
            ),
            400 if official else 413,
        )

    @app.errorhandler(404)
    def not_found(_error):
        if request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json":
            return jsonify({"success": False, "error": "not_found", "message": "Unknown endpoint."}), 404
        return render_template("404.html"), 404

    @app.errorhandler(405)
    def method_not_allowed(_error):
        return (
            jsonify({"success": False, "error": "method_not_allowed", "message": "Wrong method."}),
            405,
        )

    @app.errorhandler(500)
    def server_error(error):
        # Log the exception type only: boto messages can contain bucket names.
        logger.error("Unhandled error: %s", type(error).__name__)
        return (
            jsonify(
                {
                    "success": False,
                    "error": "internal_error",
                    "message": "Unexpected server error.",
                }
            ),
            500,
        )

    # --- cross-cutting -------------------------------------------------

    @app.before_request
    def count_request():
        # Every API call is counted for the monitoring page; page loads are not,
        # so the number reflects real work rather than dashboard polling. The
        # official /upload endpoint is an API surface too, even without the prefix.
        if request.path.startswith("/api/") or request.path == "/upload":
            node_state.count_request()

    @app.after_request
    def identify_response(response):
        # Lets the load-balancing demo and the monitoring page prove which
        # container answered. Never carries a credential.
        response.headers["X-Served-By"] = config.NODE_ID
        response.headers["X-Node-Priority"] = str(config.NODE_PRIORITY)
        return response

    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        heartbeat_service.start()

    return app