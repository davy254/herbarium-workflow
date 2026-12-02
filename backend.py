from flask import Flask, request, jsonify
from flask_cors import CORS
import requests
import os

app = Flask(__name__)
CORS(app, origins=[
    "http://localhost:5500",           # for local development
    "https://davy254.github.io"   # for live frontend
])

API_KEY = "sk-mr-ef491305ef0308717e6249b95666e2c57865e85c07f21a4534c32fa3ee7b9ebf"
API_URL = "https://api.mulerouter.ai/vendors/openai/v1/chat/completions"

@app.route('/api/chat', methods=['POST'])
def proxy_chat():
    data = request.json
    headers = {
        'Authorization': f'Bearer {API_KEY}',
        'Content-Type': 'application/json'
    }
    
    # Debug: Show what model is being requested
    print(f"\n--- Sending request to MuleRouter ---")
    print(f"Model requested: {data.get('model')}")
    
    # Forward the request to MuleRouter
    response = requests.post(API_URL, json=data, headers=headers)
    
    # Debug: Print exactly what MuleRouter returned
    print(f"MuleRouter Status Code: {response.status_code}")
    print(f"MuleRouter Raw Response: {response.text[:500]}") 
    print("---------------------------------------\n")
    
    # Try to parse the response as JSON
    try:
        return jsonify(response.json()), response.status_code
    except requests.exceptions.JSONDecodeError:
        # If MuleRouter returned HTML or plain text instead of JSON, catch it!
        print("❌ ERROR: MuleRouter did not return valid JSON!")
        return jsonify({
            "error": "Invalid response from MuleRouter",
            "status_code": response.status_code,
            "details": response.text
        }), response.status_code

@app.route('/api/health')
def health():
    try:
        # your DB check here
        return {'status': 'ok'}, 200
    except Exception as e:
        return {'status': 'error', 'detail': str(e)}, 503   

if __name__ == '__main__':
    print("✅ Backend server running on port 5000")
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)
    
