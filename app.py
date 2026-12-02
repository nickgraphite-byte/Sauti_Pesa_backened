
import os
import random
import string
import threading
import time
from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

# Thread-safe in-memory test wallet store (Demo / Test data only - no real M-Pesa)
_lock = threading.Lock()
_wallets = {}
_transactions = []

DEFAULT_TEST_BALANCE = 5000


def _generate_code(prefix="SP"):
    chars = string.ascii_uppercase + string.digits
    suffix = "".join(random.choices(chars, k=8))
    return f"{prefix}{suffix}"


def _get_phone_key():
    data = request.get_json(silent=True) or {}
    raw_phone = (
        request.args.get("phone")
        or data.get("fromPhone")
        or data.get("phone")
        or "+254700000000"
    )
    return str(raw_phone).strip() or "+254700000000"


def _get_or_create_wallet(phone):
    if phone not in _wallets:
        _wallets[phone] = {
            "name": f"Test User ({phone[-4:]})",
            "phone": phone,
            "balance": DEFAULT_TEST_BALANCE,
        }
    return _wallets[phone]


def _has_forbidden_fields(data):
    forbidden = {"balance", "newBalance", "balanceAfter", "pin", "mpesaPin", "sautiPin"}
    return any(field in data for field in forbidden)


@app.route("/", methods=["GET"])
def index():
    return "Sauti Pesa backend is live!", 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/balance", methods=["GET"])
def get_balance():
    phone = _get_phone_key()
    with _lock:
        wallet = _get_or_create_wallet(phone)
        return jsonify({
            "ok": True,
            "balance": wallet["balance"],
            "currency": "KES",
            "phone": wallet["phone"],
            "wallet": {
                "name": wallet["name"],
                "phone": wallet["phone"],
                "balance": wallet["balance"],
            },
            "mode": "demo",
            "message": "Demo Mode - No real money moves.",
        }), 200


@app.route("/send", methods=["POST"])
def send_money():
    data = request.get_json(silent=True) or {}
    if _has_forbidden_fields(data):
        return jsonify({
            "ok": False,
            "error": "Rejected: Balance and PIN fields cannot be sent by the client.",
        }), 400

    phone = _get_phone_key()
    recipient = str(data.get("recipient") or data.get("toName") or "Test Recipient").strip()
    to_phone = str(data.get("toPhone") or "+254711000000").strip()

    try:
        amount = round(float(data.get("amount", 0)), 2)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid amount."}), 400

    if amount <= 0 or amount > 500000:
        return jsonify({"ok": False, "error": "Amount must be between 1 and 500,000 KES."}), 400

    with _lock:
        wallet = _get_or_create_wallet(phone)
        if amount > wallet["balance"]:
            return jsonify({
                "ok": False,
                "status": "Failed",
                "error": f"Insufficient test balance (KES {wallet['balance']}).",
            }), 400

        wallet["balance"] = round(wallet["balance"] - amount, 2)
        tx_code = _generate_code("SP")
        tx_id = f"tx_{int(time.time() * 1000)}_{random.randint(100, 999)}"
        receipt = f"TEST-{tx_code}"
        msg = (
            f"Demo Confirmed: Sent KES {amount:g} to {recipient} ({to_phone}). "
            f"Demo Mode - No fees charged. New test balance: KES {wallet['balance']:g}."
        )

        tx_record = {
            "transactionId": tx_id,
            "type": str(data.get("type") or "SEND"),
            "fromPhone": phone,
            "toPhone": to_phone,
            "recipient": recipient,
            "amount": amount,
            "fee": 0,
            "totalPaid": amount,
            "balanceAfter": wallet["balance"],
            "code": tx_code,
            "receiptNumber": receipt,
            "status": "Completed",
            "mode": "demo",
        }
        _transactions.insert(0, tx_record)

        return jsonify({
            "ok": True,
            **tx_record,
            "balance": wallet["balance"],
            "confirmationMessage": msg,
        }), 200


@app.route("/withdraw", methods=["POST"])
def withdraw_money():
    data = request.get_json(silent=True) or {}
    if _has_forbidden_fields(data):
        return jsonify({
            "ok": False,
            "error": "Rejected: Balance and PIN fields cannot be sent by the client.",
        }), 400

    phone = _get_phone_key()
    recipient = str(data.get("recipient") or "Agent 245810").strip()
    agent_code = str(data.get("agentCode") or data.get("accountNumber") or random.randint(1000, 9999))

    try:
        amount = round(float(data.get("amount", 0)), 2)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid withdrawal amount."}), 400

    if amount <= 0 or amount > 500000:
        return jsonify({"ok": False, "error": "Amount must be between 1 and 500,000 KES."}), 400

    with _lock:
        wallet = _get_or_create_wallet(phone)
        if amount > wallet["balance"]:
            return jsonify({
                "ok": False,
                "status": "Failed",
                "error": f"Insufficient test balance (KES {wallet['balance']}).",
            }), 400

        wallet["balance"] = round(wallet["balance"] - amount, 2)
        tx_code = _generate_code("WD")
        tx_id = f"tx_{int(time.time() * 1000)}_{random.randint(100, 999)}"
        receipt = f"TEST-{tx_code}"
        msg = (
            f"Demo Withdraw Ready: KES {amount:g} at {recipient}. "
            f"Agent Code: {agent_code}. New test balance: KES {wallet['balance']:g}."
        )

        tx_record = {
            "transactionId": tx_id,
            "type": "WITHDRAW",
            "fromPhone": phone,
            "recipient": recipient,
            "agentCode": agent_code,
            "amount": amount,
            "fee": 0,
            "totalPaid": amount,
            "balanceAfter": wallet["balance"],
            "code": tx_code,
            "receiptNumber": receipt,
            "status": "Completed",
            "mode": "demo",
        }
        _transactions.insert(0, tx_record)

        return jsonify({
            "ok": True,
            **tx_record,
            "balance": wallet["balance"],
            "confirmationMessage": msg,
        }), 200


@app.route("/deposit", methods=["POST"])
def deposit_money():
    data = request.get_json(silent=True) or {}
    if _has_forbidden_fields(data):
        return jsonify({
            "ok": False,
            "error": "Rejected: Balance and PIN fields cannot be sent by the client.",
        }), 400

    phone = _get_phone_key()

    try:
        amount = round(float(data.get("amount", 0)), 2)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid deposit amount."}), 400

    if amount <= 0 or amount > 500000:
        return jsonify({"ok": False, "error": "Amount must be between 1 and 500,000 KES."}), 400

    with _lock:
        wallet = _get_or_create_wallet(phone)
        wallet["balance"] = round(wallet["balance"] + amount, 2)
        tx_code = _generate_code("DP")
        tx_id = f"tx_{int(time.time() * 1000)}_{random.randint(100, 999)}"
        receipt = f"TEST-{tx_code}"
        msg = (
            f"Demo Deposit Confirmed: Added KES {amount:g} to {phone}. "
            f"New test balance: KES {wallet['balance']:g}."
        )

        tx_record = {
            "transactionId": tx_id,
            "type": "DEPOSIT",
            "fromPhone": phone,
            "recipient": "Cash Deposit (Test)",
            "amount": amount,
            "fee": 0,
            "totalPaid": amount,
            "balanceAfter": wallet["balance"],
            "code": tx_code,
            "receiptNumber": receipt,
            "status": "Completed",
            "mode": "demo",
        }
        _transactions.insert(0, tx_record)

        return jsonify({
            "ok": True,
            **tx_record,
            "balance": wallet["balance"],
            "confirmationMessage": msg,
        }), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
