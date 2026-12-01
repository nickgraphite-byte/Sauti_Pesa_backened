from flask import Flask, request, jsonify
import os
app = Flask(__name__)

@app.route("/")
def home():
    return "Sauti Pesa backend is live!"

@app.route("/health")
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
