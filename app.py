
import base64
import os
import re
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}}, allow_headers=["Content-Type", "Authorization", "Accept"])

# In-memory store updated ONLY by real Daraja STK requests & callbacks (no fake/demo balances)
STK_TRANSACTIONS = {}
USER_BALANCES = {}


def get_env(*names, default=""):
    for name in names:
        val = (os.environ.get(name) or "").strip()
        if val:
            return val
    return default


def normalize_kenyan_phone_254(raw_phone: str):
    digits = re.sub(r"\D", "", str(raw_phone or ""))
    if re.fullmatch(r"254[17]\d{8}", digits):
        return digits
    if re.fullmatch(r"0[17]\d{8}", digits):
        return f"254{digits[1:]}"
    if re.fullmatch(r"[17]\d{8}", digits):
        return f"254{digits}"
    return None


def daraja_eat_timestamp():
    eat = timezone(timedelta(hours=3))
    return datetime.now(eat).strftime("%Y%m%d%H%M%S")


def get_daraja_config():
    env = get_env("DARAJA_ENV", "MPESA_ENV", default="production").lower()
    base_url = (
        "https://api.safaricom.co.ke"
        if env == "production"
        else "https://production.safaricom.co.ke"
    )
    return {
        "env": env,
        "base_url": base_url,
        "consumer_key": get_env("DARAJA_CONSUMER_KEY", "MPESA_CONSUMER_KEY"),
        "consumer_secret": get_env("DARAJA_CONSUMER_SECRET", "MPESA_CONSUMER_SECRET"),
        "shortcode": get_env("DARAJA_SHORTCODE", "MPESA_SHORTCODE", "BUSINESS_SHORT_CODE"),
        "passkey": get_env("DARAJA_PASSKEY", "MPESA_PASSKEY"),
        "callback_url": get_env(
            "DARAJA_CALLBACK_URL",
            "MPESA_CALLBACK_URL",
            "CALLBACK_URL",
            default="https://sauti-pesa-backened.onrender.com/api/daraja/callback",
        ),
        "transaction_type": get_env(
            "DARAJA_TRANSACTION_TYPE",
            default="CustomerPayBillOnline",
        ),
    }


def fetch_daraja_access_token(cfg):
    token_url = f"{cfg['base_url']}/oauth/v1/generate?grant_type=client_credentials"
    resp = requests.get(
        token_url,
        auth=(cfg["consumer_key"], cfg["consumer_secret"]),
        timeout=20,
    )
    data = resp.json() if resp.content else {}
    if not resp.ok or not data.get("access_token"):
        err = data.get("errorMessage") or data.get("error") or f"OAuth HTTP {resp.status_code}"
        raise RuntimeError(f"Daraja OAuth failed: {err}")
    return data["access_token"]


@app.get("/health")
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/api/stk-push", methods=["POST", "OPTIONS"])
def stk_push():
    if request.method == "OPTIONS":
        return ("", 204)

    body = request.get_json(silent=True) or {}

    # Never accept PIN fields on payment endpoints
    if any(k in body for k in ("pin", "mpesaPin", "sautiPin")):
        return jsonify({"ok": False, "error": "PIN must never be transmitted to payment APIs."}), 400

    raw_phone = body.get("phone") or body.get("phoneNumber") or ""
    phone_254 = normalize_kenyan_phone_254(raw_phone)
          try:
        amount = int(float(body.get("amount") or 0))
    except (TypeError, ValueError):
        amount = 0
    recipient_raw = str(body.get("recipient") or body.get("till") or body.get("tillNumber") or body.get("accountReference") or "")
    recipient = re.sub(r"\D", "", recipient_raw) = str(body.get("recipient") or body.get("till") or body.get("tillNumber") or body.get("accountReference") or "")
    recipient = re.sub(r"\D", "", recipient_raw)

    if not phone_254 or amount < 1 or amount > 500000:
        return jsonify({
            "ok": False,
            "error": "Valid Kenyan phone number (254...) and amount (1 - 500,000 KES) are required.",
        }), 400

    cfg = get_daraja_config()   
    party_b = recipient if recipient else cfg["shortcode"]
    txn_type = "CustomerBuyGoodsOnline" if recipient and recipient != cfg["shortcode"] else cfg["transaction_type"]
    missing = [
        k for k in ("consumer_key", "consumer_secret", "shortcode", "passkey")
        if not cfg[k]
    ]
    if missing:
        return jsonify({
            "ok": False,
            "error": (
                "Missing Safaricom Daraja environment variables on Render: "
                + ", ".join(missing)
            ),
        }), 503

    try:
        access_token = fetch_daraja_access_token(cfg)
        timestamp = daraja_eat_timestamp()
        password_raw = f"{cfg['shortcode']}{cfg['passkey']}{timestamp}".encode("utf-8")
        password = base64.b64encode(password_raw).decode("utf-8")

        stk_payload = {
            "BusinessShortCode": cfg["shortcode"],
            "Password": password,
            "Timestamp": timestamp,
            "TransactionType": txn_type,
            "Amount": amount,
            "PartyA": phone_254,
           "PartyB":party_b,            "CallBackURL": cfg["callback_url"],
            "AccountReference": str(body.get("accountReference") or "SautiPesa")[:12],
            "TransactionDesc": str(body.get("description") or "Sauti Pesa Payment")[:13],
        }

        daraja_resp = requests.post(
            f"{cfg['base_url']}/mpesa/stkpush/v1/processrequest",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json=stk_payload,
            timeout=25,
        )
        daraja_data = daraja_resp.json() if daraja_resp.content else {}

        if not daraja_resp.ok or str(daraja_data.get("ResponseCode", "")) != "0":
            err_msg = (
                daraja_data.get("errorMessage")
                or daraja_data.get("ResponseDescription")
                or f"Daraja STK Push failed (HTTP {daraja_resp.status_code})."
            )
            return jsonify({
                "ok": False,
                "error": err_msg,
                **daraja_data,
            }), (daraja_resp.status_code if daraja_resp.status_code >= 400 else 502)

        checkout_id = daraja_data.get("CheckoutRequestID")
        if checkout_id:
            STK_TRANSACTIONS[checkout_id] = {
                "id": checkout_id,
                "checkoutRequestId": checkout_id,
                "merchantRequestId": daraja_data.get("MerchantRequestID"),
                "phone": phone_254,
                "amount": amount,
                "status": "PENDING",
                "createdAt": datetime.now(timezone.utc).isoformat(),
            }

        return jsonify({
            "ok": True,
            "phone": phone_254,
            "amount": amount,
            **daraja_data,
        }), 200

    except requests.RequestException as exc:
        return jsonify({"ok": False, "error": f"Daraja network error: {str(exc)}"}), 502
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.post("/api/daraja/callback")
def daraja_callback():
    payload = request.get_json(silent=True) or {}
    stk_cb = (payload.get("Body") or {}).get("stkCallback") or {}
    checkout_id = stk_cb.get("CheckoutRequestID")
    result_code = stk_cb.get("ResultCode")
    result_desc = stk_cb.get("ResultDesc")

    if checkout_id:
        record = STK_TRANSACTIONS.get(checkout_id, {"id": checkout_id, "checkoutRequestId": checkout_id})
        record["ResultCode"] = result_code
        record["ResultDesc"] = result_desc

        if str(result_code) == "0":
            record["status"] = "COMPLETED"
            items = ((stk_cb.get("CallbackMetadata") or {}).get("Item")) or []
            meta = {item.get("Name"): item.get("Value") for item in items if isinstance(item, dict)}
            if meta.get("MpesaReceiptNumber"):
                record["mpesaReceiptNumber"] = meta["MpesaReceiptNumber"]
            phone = normalize_kenyan_phone_254(meta.get("PhoneNumber") or record.get("phone") or "")
            amt = float(meta.get("Amount") or record.get("amount") or 0)
            if phone and amt > 0:
                USER_BALANCES[phone] = round(USER_BALANCES.get(phone, 0.0) + amt, 2)
                record["balanceAfter"] = USER_BALANCES[phone]
        elif str(result_code) == "1032":
            record["status"] = "CANCELLED"
        else:
            record["status"] = "FAILED"

        STK_TRANSACTIONS[checkout_id] = record

    return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200


@app.get("/api/stk-status/<checkout_id>")
def stk_status(checkout_id):
    if checkout_id in STK_TRANSACTIONS and STK_TRANSACTIONS[checkout_id].get("status") != "PENDING":
        return jsonify(STK_TRANSACTIONS[checkout_id]), 200

    cfg = get_daraja_config()
    if all(cfg[k] for k in ("consumer_key", "consumer_secret", "shortcode", "passkey")):
        try:
            access_token = fetch_daraja_access_token(cfg)
            timestamp = daraja_eat_timestamp()
            password = base64.b64encode(
                f"{cfg['shortcode']}{cfg['passkey']}{timestamp}".encode("utf-8")
            ).decode("utf-8")
            q_resp = requests.post(
                f"{cfg['base_url']}/mpesa/stkpushquery/v1/query",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json={
                    "BusinessShortCode": cfg["shortcode"],
                    "Password": password,
                    "Timestamp": timestamp,
                    "CheckoutRequestID": checkout_id,
                },
                timeout=20,
            )
            q_data = q_resp.json() if q_resp.content else {}
            return jsonify(q_data), q_resp.status_code
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    if checkout_id in STK_TRANSACTIONS:
        return jsonify(STK_TRANSACTIONS[checkout_id]), 200
    return jsonify({"ok": False, "error": "CheckoutRequestID not found."}), 404


@app.get("/api/balance")
@app.get("/balance")
def get_balance():
    phone_254 = normalize_kenyan_phone_254(request.args.get("phone", ""))
    bal = USER_BALANCES.get(phone_254, 0.0) if phone_254 else 0.0
    return jsonify({"ok": True, "balance": bal, "currency": "KES", "phone": phone_254}), 200


@app.get("/api/transactions")
@app.get("/transactions")
def get_transactions():
    phone_254 = normalize_kenyan_phone_254(request.args.get("phone", ""))
    rows = list(STK_TRANSACTIONS.values())
    if phone_254:
        rows = [r for r in rows if r.get("phone") == phone_254]
    rows.sort(key=lambda r: r.get("createdAt", ""), reverse=True)
    return jsonify({"ok": True, "transactions": rows}), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
