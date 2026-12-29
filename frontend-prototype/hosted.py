"""WSGI entry point for the online SureCare research demo."""

import os
from collections import deque
from hmac import compare_digest
from threading import Lock
from time import monotonic

from flask import Flask, Response, abort, jsonify, request, send_from_directory

from server import (
    API_ROUTES,
    DEFAULT_MODEL,
    FRONTEND,
    LLM,
    MAX_REQUEST_BYTES,
    RECHECKS,
    RequestError,
    ResearchWorkspace,
    dispatch_api,
    public_model_error,
)

MODEL_ROUTES = {"/api/chat", "/api/report"}
HOUR = 60 * 60
DAY = 24 * HOUR
HOURLY_REQUEST_LIMIT = 30
DAILY_REQUEST_LIMIT = 120


def create_app(llm_factory=LLM):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Set GEMINI_API_KEY in the hosting service before starting SureCare.")
    password = os.environ.get("SURECARE_DEMO_PASSWORD", "").encode()
    workspace = ResearchWorkspace(configured_key=key, llm_factory=llm_factory, hosted=True)
    model_requests = deque()
    request_lock = Lock()
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES

    @app.before_request
    def require_demo_access():
        if not password or request.endpoint == "health":
            return None
        auth = request.authorization
        if auth and auth.type == "basic" and auth.username == "surecare":
            if compare_digest((auth.password or "").encode(), password):
                return None
        return Response(
            "Enter the SureCare demo password.",
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="SureCare demo", charset="UTF-8"'},
        )

    @app.after_request
    def protect_responses(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/healthz")
    def health():
        return jsonify(status="ok")

    @app.get("/api/status")
    def status():
        return jsonify(backend="available", model=DEFAULT_MODEL, rechecks=RECHECKS)

    @app.errorhandler(413)
    def request_too_large(_error):
        return jsonify(error="The request is too large."), 413

    @app.post("/api/<endpoint>")
    def api(endpoint):
        route = f"/api/{endpoint}"
        if route not in API_ROUTES:
            return jsonify(error="Endpoint not found."), 404
        if not request.is_json:
            return jsonify(error="Expected a JSON request."), 415
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Expected a JSON object."), 400
        if route in MODEL_ROUTES:
            with request_lock:
                now = monotonic()
                while model_requests and model_requests[0] <= now - DAY:
                    model_requests.popleft()
                if len(model_requests) >= DAILY_REQUEST_LIMIT or sum(
                    timestamp > now - HOUR for timestamp in model_requests
                ) >= HOURLY_REQUEST_LIMIT:
                    return jsonify(error="The shared demo has reached its usage limit. Try again later."), 429
                model_requests.append(now)
        try:
            payload, status_code = dispatch_api(workspace, route, data)
        except RequestError as error:
            return jsonify(error=str(error), code=error.code), error.status
        except Exception as error:
            return jsonify(error=public_model_error(error, hosted=True)), 502
        return jsonify(payload), status_code

    @app.get("/")
    @app.get("/<path:filename>")
    def frontend(filename="index.html"):
        if filename in {"index.html", "script.js", "style.css"}:
            return send_from_directory(FRONTEND, filename)
        if filename.startswith("assets/"):
            return send_from_directory(FRONTEND / "assets", filename.removeprefix("assets/"))
        abort(404)

    return app
