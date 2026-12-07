from flask import Flask, request, jsonify
from flask_cors import CORS
import requests
import os

try:  # local development convenience: read .env if python-dotenv is installed
    from dotenv import load_dotenv
    load_dotenv(override=True)   
except ImportError:
    pass

from werkzeug.exceptions import HTTPException

from auth import authenticate
from auth_routes import bp as auth_bp
from specimens_routes import bp as specimens_bp
from export_routes import bp as exports_bp
from db import database_configured, db_ping

app = Flask(__name__)

DEFAULT_ORIGINS = "http://localhost:5500,http://localhost:8000,https://davy254.github.io"
ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get("CORS_ORIGINS", DEFAULT_ORIGINS).split(",") if o.strip()
]
CORS(app, origins=ALLOWED_ORIGINS, allow_headers=["Content-Type", "Authorization"],
     methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"])
app.register_blueprint(auth_bp)
app.register_blueprint(specimens_bp)
app.register_blueprint(exports_bp)

# Secrets live in environment variables (Render dashboard / local .env), never in the repo.
API_KEY = os.environ.get("MULE_API_KEY")  
API_URL = "https://api.mulerouter.ai/vendors/openai/v1/chat/completions"

# Set REQUIRE_LOGIN_FOR_CHAT=false ONLY while the old front end (no login screen) is
# still deployed. Remove that setting once Step 4 is live.
CHAT_REQUIRES_LOGIN = os.environ.get("REQUIRE_LOGIN_FOR_CHAT", "true").strip().lower() != "false"


@app.errorhandler(Exception)
def handle_error(e):
    """Always answer with JSON, so the front end never has to parse an HTML error page."""
    if isinstance(e, HTTPException):
        return jsonify({"error": e.description}), e.code
    app.logger.exception("Unhandled error")
    return jsonify({"error": "Server error"}), 500


@app.route('/api/health', methods=['GET'])
def health():
    """Quick check for Render and for us: is the API up, and can it reach Neon?"""
    db_state = None
    if database_configured():
        db_state = db_ping()
    return jsonify({
        "ok": True,
        "db": db_state,
        "auth_ready": len(os.environ.get("JWT_SECRET", "")) >= 32,
        "chat_requires_login": CHAT_REQUIRES_LOGIN,
    })


@app.route('/api/chat', methods=['POST'])
def proxy_chat():
    if CHAT_REQUIRES_LOGIN:
        user, err = authenticate()
        if err:
            return err
        app.logger.info("Chat request from %s", user["email"])

    if not API_KEY:
        return jsonify({"error": "Server is missing MULE_API_KEY"}), 500

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON body"}), 400

    headers = {
        'Authorization': f'Bearer {API_KEY}',
        'Content-Type': 'application/json'
    }

    app.logger.info("LLM request: model=%s", data.get('model'))

    try:
        response = requests.post(API_URL, json=data, headers=headers, timeout=120)
    except requests.exceptions.RequestException as e:
        app.logger.error("MuleRouter request failed: %s", e)
        return jsonify({"error": "Could not reach the model provider"}), 502

    app.logger.info("MuleRouter status: %s", response.status_code)

    try:
        return jsonify(response.json()), response.status_code
    except requests.exceptions.JSONDecodeError:
        # Provider returned HTML or plain text instead of JSON.
        app.logger.error("MuleRouter did not return valid JSON (status %s)", response.status_code)
        return jsonify({
            "error": "Invalid response from MuleRouter",
            "status_code": response.status_code,
            "details": response.text[:500]
        }), response.status_code


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print(f"✅ Backend server running on port {port}")
    print("MULE_API_KEY:", (API_KEY or "NOT SET")[:10] + "...")   
    app.run(host='0.0.0.0', port=port)