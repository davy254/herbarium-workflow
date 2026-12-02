from flask import Flask, request, jsonify
from flask_cors import CORS
import requests
import os

try:  # local development convenience: read .env if python-dotenv is installed
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from db import database_configured, db_ping

app = Flask(__name__)

DEFAULT_ORIGINS = "http://localhost:5500,http://localhost:8000,https://davy254.github.io"
ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get("CORS_ORIGINS", DEFAULT_ORIGINS).split(",") if o.strip()
]
CORS(app, origins=ALLOWED_ORIGINS, allow_headers=["Content-Type", "Authorization"])

# Secrets live in environment variables (Render dashboard / local .env), never in the repo.
API_KEY = os.environ.get("MULE_API_KEY")
API_URL = "https://api.mulerouter.ai/vendors/openai/v1/chat/completions"


@app.route('/api/health', methods=['GET'])
def health():
    """Quick check for Render and for us: is the API up, and can it reach Neon?"""
    db_state = None
    if database_configured():
        db_state = db_ping()
    return jsonify({"ok": True, "db": db_state})


@app.route('/api/chat', methods=['POST'])
def proxy_chat():
    # NOTE: still open to anyone for now; Step 2 puts it behind login.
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
    app.run(host='0.0.0.0', port=port)
