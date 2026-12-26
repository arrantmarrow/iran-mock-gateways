"""Mock server for Iranian payment gateways (Zarinpal v4, Zibal) and SMS (Kavenegar, Faraz SMS).

One process, one port. Point the base URL of your gateway client at it.
Everything is in memory; /__mock/reset clears it.
"""
import asyncio
import html
import itertools
import json
import os
import re
import secrets
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

app = FastAPI(title="iran-mock-gateways", docs_url="/__mock/docs", openapi_url="/__mock/openapi.json")

MIN_AMOUNT_TOMAN = 1000  # Zarinpal rejects less than 1,000 Toman


class State:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.payments: Dict[str, Dict[str, Any]] = {}
        self.sms: List[Dict[str, Any]] = []
        self.faults: List[Dict[str, Any]] = []
        self.auto = os.environ.get("MOCK_AUTO", "manual")  # manual | ok | fail
        self._track = itertools.count(4000000001)
        self._msg = itertools.count(100000001)
        self._ref = itertools.count(90000001)
        self._faraz_send = itertools.count(6976329)
        self.faraz_balance_amount = 100000
        self.faraz_sms_rate = 200
        self.faraz_idempotency: Dict[str, Dict[str, Any]] = {}


S = State()


def _service(path: str) -> Optional[str]:
    if path.startswith("/pg/"):
        return "zarinpal"
    parts = [p for p in path.split("/") if p]
    if len(parts) == 2 and parts[0] == "v1" and parts[1] in ("request", "verify"):
        return "zibal"
    if len(parts) >= 3 and parts[0] == "v1":
        return "kavenegar"
    if len(parts) >= 3 and parts[0] == "ws" and parts[1] == "v1":
        return "farazsms"
    return None


@app.middleware("http")
async def inject_faults(request: Request, call_next):
    svc = _service(request.url.path)
    if svc and (request.method == "POST" or (svc == "farazsms" and request.method == "GET")):
        for f in list(S.faults):
            if f["service"] in (svc, "*"):
                if f["times"] is not None:
                    f["times"] -= 1
                    if f["times"] <= 0:
                        S.faults.remove(f)
                if f["action"] == "delay":
                    await asyncio.sleep(f["seconds"])
                    break
                return JSONResponse({"error": "injected fault"}, status_code=500)
    return await call_next(request)


async def _body(request: Request) -> Dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    ctype = request.headers.get("content-type", "")
    if "json" in ctype or raw.lstrip()[:1] in (b"{", b"["):
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return dict(parse_qsl(raw.decode("utf-8", "replace")))


def _with_query(url: str, params: Dict[str, Any]) -> str:
    u = urlparse(url)
    q = parse_qsl(u.query) + [(k, str(v)) for k, v in params.items()]
    return urlunparse(u._replace(query=urlencode(q)))


# ---------------------------------------------------------------- Zarinpal v4

def _zp_error(code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse({"data": [], "errors": {"code": code, "message": message, "validations": []}}, status_code=status)


@app.post("/pg/v4/payment/request.json")
async def zp_request(request: Request):
    b = await _body(request)
    merchant = str(b.get("merchant_id", ""))
    try:
        amount = int(b.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0
    cb = str(b.get("callback_url", ""))
    if not merchant or not cb or amount < MIN_AMOUNT_TOMAN:
        return _zp_error(-9, "Validation error", 200)
    authority = "A" + "".join(secrets.choice("0123456789") for _ in range(35))
    S.payments[authority] = dict(provider="zarinpal", id=authority, merchant=merchant, amount=amount,
                                 callback=cb, description=b.get("description", ""), status="pending",
                                 verified=False, ref_id=None, created=int(time.time()))
    return {"data": {"code": 100, "message": "Success", "authority": authority, "fee_type": "Merchant", "fee": 0}, "errors": []}


@app.post("/pg/v4/payment/verify.json")
async def zp_verify(request: Request):
    b = await _body(request)
    p = S.payments.get(str(b.get("authority", "")))
    if not p or p["provider"] != "zarinpal" or p["merchant"] != str(b.get("merchant_id", "")):
        return _zp_error(-54, "Invalid authority")
    if p["status"] != "paid":
        return _zp_error(-51, "Payment failed")
    try:
        amount = int(b.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0
    if amount != p["amount"]:
        return _zp_error(-50, "Amount mismatch")
    again = p["verified"]
    p["verified"] = True
    return {"data": {"code": 101 if again else 100, "message": "Verified" if again else "Paid", "card_hash": "1EBE3EBEBE35C7EC0F8D6EE4F2F859107A87822CA179BC9528767EA7B5489B69",
                     "card_pan": "603799******7997", "ref_id": p["ref_id"], "fee_type": "Merchant", "fee": 0}, "errors": []}


@app.get("/pg/StartPay/{authority}")
async def zp_start(authority: str):
    p = S.payments.get(authority)
    if not p:
        return HTMLResponse("<h1>Invalid authority</h1>", status_code=404)
    return _bank_entry(p)


# ---------------------------------------------------------------------- Zibal

@app.post("/v1/request")
async def zibal_request(request: Request):
    b = await _body(request)
    merchant = str(b.get("merchant", ""))
    cb = str(b.get("callbackUrl", ""))
    try:
        amount = int(b.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0
    if not merchant:
        return {"result": 102, "message": "merchant یافت نشد."}
    if not cb:
        return {"result": 105, "message": "callbackUrl نامعتبر است."}
    if amount < 1000:
        return {"result": 105, "message": "amount مبلغ بایستی بزرگتر از 1,000 ریال باشد."}
    track = next(S._track)
    S.payments[str(track)] = dict(provider="zibal", id=str(track), merchant=merchant, amount=amount, callback=cb,
                                  description=b.get("description", ""), order_id=b.get("orderId", ""), status="pending",
                                  verified=False, ref_id=None, created=int(time.time()))
    return {"trackId": track, "result": 100, "message": "success", "payLink": f"/start/{track}"}


@app.post("/v1/verify")
async def zibal_verify(request: Request):
    b = await _body(request)
    p = S.payments.get(str(b.get("trackId", "")))
    if not p or p["provider"] != "zibal" or p["merchant"] != str(b.get("merchant", "")):
        return {"result": 203, "message": "trackId نامعتبر می‌باشد."}
    if p["status"] != "paid":
        return {"result": 202, "message": "سفارش پرداخت نشده یا ناموفق بوده است."}
    again = p["verified"]
    p["verified"] = True
    return {"paidAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "amount": p["amount"], "result": 201 if again else 100, "status": 1,
            "refNumber": p["ref_id"], "description": p["description"], "cardNumber": "62198619****1234",
            "orderId": p.get("order_id", ""), "message": "success"}


@app.get("/start/{track_id}")
async def zibal_start(track_id: str):
    p = S.payments.get(track_id)
    if not p or p["provider"] != "zibal":
        return HTMLResponse("<h1>Invalid trackId</h1>", status_code=404)
    return _bank_entry(p)


# -------------------------------------------------------------- bank page (fake)

def _finish(p: Dict[str, Any], outcome: str) -> RedirectResponse:
    """outcome: ok | cancel | fail. Marks the payment and redirects to the merchant callback."""
    if p["status"] == "pending":
        p["status"] = "paid" if outcome == "ok" else "failed"
        if outcome == "ok":
            p["ref_id"] = next(S._ref)
    if p["provider"] == "zarinpal":
        params = {"Authority": p["id"], "Status": "OK" if p["status"] == "paid" else "NOK"}
    else:
        params = {"success": 1 if p["status"] == "paid" else 0, "status": 2 if p["status"] == "paid" else 3, "trackId": p["id"]}
        if p.get("order_id"):
            params["orderId"] = p["order_id"]
    return RedirectResponse(_with_query(p["callback"], params), status_code=302)


def _bank_entry(p: Dict[str, Any]):
    if S.auto in ("ok", "fail"):
        return _finish(p, "ok" if S.auto == "ok" else "fail")
    esc = html.escape
    page = f"""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><title>درگاه آزمایشی</title>
<style>body{{font-family:Tahoma,sans-serif;max-width:420px;margin:60px auto;padding:0 16px}}
a{{display:block;margin:10px 0;padding:14px;border-radius:10px;text-align:center;text-decoration:none;color:#fff}}
.ok{{background:#0f9d8a}}.cancel{{background:#6b7c8f}}.fail{{background:#e5484d}}</style>
<h2>درگاه پرداخت آزمایشی</h2>
<p>سرویس: {esc(p['provider'])} — مبلغ: {p['amount']:,}<br><small>این صفحه ساختگی است؛ پولی جابه‌جا نمی‌شود.</small></p>
<a id="pay-ok" class="ok" href="/__mock/bank/{esc(p['id'])}/ok">پرداخت موفق</a>
<a id="pay-cancel" class="cancel" href="/__mock/bank/{esc(p['id'])}/cancel">انصراف</a>
<a id="pay-fail" class="fail" href="/__mock/bank/{esc(p['id'])}/fail">پرداخت ناموفق</a></html>"""
    return HTMLResponse(page)


@app.get("/__mock/bank/{pid}/{outcome}")
async def bank_action(pid: str, outcome: str):
    p = S.payments.get(pid)
    if not p or outcome not in ("ok", "cancel", "fail"):
        return HTMLResponse("not found", status_code=404)
    return _finish(p, outcome)


# ------------------------------------------------------------------- Kavenegar

def _kv(status: int, message: str, entries: Optional[list] = None, http: int = 200) -> JSONResponse:
    return JSONResponse({"return": {"status": status, "message": message}, "entries": entries}, status_code=http)


def _extract_code(text: str) -> Optional[str]:
    m = re.search(r"(?<!\d)(\d{4,8})(?!\d)", text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")))
    return m.group(1) if m else None


def _store_sms(kind: str, receptor: str, message: str, sender: str, extra: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(messageid=next(S._msg), kind=kind, receptor=receptor, message=message, sender=sender,
                date=int(time.time()), code=_extract_code(message), status=1, statustext="در صف ارسال", cost=120, **extra)
    S.sms.append(item)
    return item


def _entry(i: Dict[str, Any]) -> Dict[str, Any]:
    return {k: i[k] for k in ("messageid", "message", "status", "statustext", "sender", "receptor", "date", "cost")}


@app.post("/v1/{api_key}/sms/send.json")
async def kv_send(api_key: str, request: Request):
    b = await _body(request)
    receptors = [r.strip() for r in str(b.get("receptor", "")).split(",") if r.strip()]
    message = str(b.get("message", ""))
    if not receptors or not message:
        return _kv(400, "پارامتر‌ها ناقص هستند", None, 200)
    out = [_entry(_store_sms("send", r, message, str(b.get("sender", "")), {})) for r in receptors]
    return _kv(200, "تایید شد", out)


@app.post("/v1/{api_key}/verify/lookup.json")
async def kv_lookup(api_key: str, request: Request):
    b = await _body(request)
    receptor, template, token = str(b.get("receptor", "")), str(b.get("template", "")), str(b.get("token", ""))
    if not receptor or not template or not token:
        return _kv(400, "پارامتر‌ها ناقص هستند", None, 200)
    tokens = {k: str(b[k]) for k in ("token", "token2", "token3", "token10", "token20") if k in b}
    text = f"[{template}] " + " ".join(tokens.values())
    item = _store_sms("lookup", receptor, text, "", dict(template=template, tokens=tokens))
    item["code"] = _extract_code(token) or token
    return _kv(200, "تایید شد", [_entry(item)])


# ------------------------------------------------------------------ Faraz SMS
# Official REST API: https://api.farazsms.com  (docs: https://docs.farazsms.com)

_FARAZ_PHONE = re.compile(r"^09\d{9}$")
_FARAZ_LINE = re.compile(r"^[0-9]+$")
_FARAZ_FORMATS = ("english", "persian")


def _faraz_ok(data: Any, message: str = "") -> JSONResponse:
    return JSONResponse({"status": "success", "message": message, "data": data}, status_code=200)


def _faraz_err(message: str, status: int, data: Any = None) -> JSONResponse:
    return JSONResponse({"status": "error", "message": message, "data": data}, status_code=status)


def _faraz_unauthorized() -> JSONResponse:
    return _faraz_err("Unauthorized", 401, None)


def _faraz_validation(errors: Dict[str, List[str]]) -> JSONResponse:
    first = next(iter(errors.values()))[0]
    return _faraz_err(first, 422, errors)


def _faraz_api_key(request: Request) -> Optional[str]:
    key = request.headers.get("api-key")
    return key.strip() if key and key.strip() else None


def _faraz_idempotency_key(request: Request) -> Optional[str]:
    key = request.headers.get("idempotency-key")
    return key.strip() if key and key.strip() else None


def _faraz_replay(request: Request) -> Optional[JSONResponse]:
    key = _faraz_idempotency_key(request)
    cached = S.faraz_idempotency.get(key) if key else None
    if not cached:
        return None
    return JSONResponse(cached["body"], status_code=cached["status"])


def _faraz_remember(request: Request, response: JSONResponse) -> JSONResponse:
    key = _faraz_idempotency_key(request)
    if key and key not in S.faraz_idempotency:
        S.faraz_idempotency[key] = {"status": response.status_code, "body": json.loads(response.body)}
    return response


def _faraz_attrs(raw: Any) -> Dict[str, str]:
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        out: Dict[str, str] = {}
        for item in raw:
            if isinstance(item, dict):
                out.update({str(k): str(v) for k, v in item.items()})
        return out
    return {}


def _faraz_debit(count: int) -> None:
    cost = S.faraz_sms_rate * count
    S.faraz_balance_amount = max(0, S.faraz_balance_amount - cost)


def _faraz_send_result(kind: str, schedule: Any = None) -> Dict[str, Any]:
    return {"id": next(S._faraz_send), "type": kind, "status": "in-queue", "metadata": {}, "schedule": schedule}


@app.post("/ws/v1/sms/simple")
async def faraz_simple(request: Request):
    if not _faraz_api_key(request):
        return _faraz_unauthorized()
    replay = _faraz_replay(request)
    if replay:
        return replay
    b = await _body(request)
    errors: Dict[str, List[str]] = {}
    text = str(b.get("text", "")).strip()
    line = str(b.get("line_number", "")).strip()
    fmt = str(b.get("number_format", "")).strip()
    recipients = b.get("recipients")
    if not text:
        errors["text"] = ["The text field is required."]
    if not line:
        errors["line_number"] = ["The line_number field is required."]
    elif not _FARAZ_LINE.match(line):
        errors["line_number"] = ["The line_number format is invalid."]
    if fmt not in _FARAZ_FORMATS:
        errors["number_format"] = ["The number_format field must be english or persian."]
    if not isinstance(recipients, list) or not recipients:
        errors["recipients"] = ["The recipients field is required."]
        cleaned: List[str] = []
    else:
        cleaned = [str(r).strip() for r in recipients]
        if any(not _FARAZ_PHONE.match(r) for r in cleaned):
            errors["recipients"] = ["Each recipient must be a mobile number like 09120000000."]
    if errors:
        return _faraz_remember(request, _faraz_validation(errors))
    schedule = b.get("schedule")
    result = _faraz_send_result("simple", schedule if schedule else None)
    for receptor in cleaned:
        _store_sms("farazsms-simple", receptor, text, line, dict(provider="farazsms", send_id=result["id"]))
    _faraz_debit(len(cleaned))
    return _faraz_remember(request, _faraz_ok(result))


@app.post("/ws/v1/sms/pattern")
async def faraz_pattern(request: Request):
    if not _faraz_api_key(request):
        return _faraz_unauthorized()
    replay = _faraz_replay(request)
    if replay:
        return replay
    b = await _body(request)
    errors: Dict[str, List[str]] = {}
    code = str(b.get("code", "")).strip()
    recipient = str(b.get("recipient", "")).strip()
    line = str(b.get("line_number", "")).strip()
    fmt = str(b.get("number_format", "")).strip()
    attrs = _faraz_attrs(b.get("attributes"))
    if not code:
        errors["code"] = ["The code field is required."]
    if not recipient:
        errors["recipient"] = ["The recipient field is required."]
    elif not _FARAZ_PHONE.match(recipient):
        errors["recipient"] = ["The recipient must be a mobile number like 09120000000."]
    if not line:
        errors["line_number"] = ["The line_number field is required."]
    elif not _FARAZ_LINE.match(line):
        errors["line_number"] = ["The line_number format is invalid."]
    if fmt not in _FARAZ_FORMATS:
        errors["number_format"] = ["The number_format field must be english or persian."]
    if errors:
        return _faraz_remember(request, _faraz_validation(errors))
    text = f"[{code}] " + " ".join(attrs.values()) if attrs else f"[{code}]"
    result = _faraz_send_result("pattern")
    item = _store_sms("farazsms-pattern", recipient, text, line,
                      dict(provider="farazsms", send_id=result["id"], pattern=code, attributes=attrs))
    for value in attrs.values():
        extracted = _extract_code(value)
        if extracted:
            item["code"] = extracted
            break
    _faraz_debit(1)
    return _faraz_remember(request, _faraz_ok(result))


@app.get("/ws/v1/account/balance")
async def faraz_balance(request: Request):
    if not _faraz_api_key(request):
        return _faraz_unauthorized()
    amount = S.faraz_balance_amount
    rate = S.faraz_sms_rate
    count = amount // rate if rate else 0
    return _faraz_ok({
        "balanceAmount": amount,
        "balanceCount": count,
        "details": [{"count": count, "rate": rate, "amount": amount}],
    }, message=None)


# --------------------------------------------------------------- control API

@app.get("/__mock/health")
async def health():
    return {"ok": True, "auto": S.auto}


@app.post("/__mock/reset")
async def reset():
    auto = S.auto
    S.reset()
    S.auto = auto
    return {"ok": True}


@app.post("/__mock/config")
async def config(request: Request):
    b = await _body(request)
    if b.get("auto") in ("manual", "ok", "fail"):
        S.auto = b["auto"]
    return {"auto": S.auto}


@app.get("/__mock/payments")
async def payments():
    return list(S.payments.values())


@app.get("/__mock/payments/{pid}")
async def payment(pid: str):
    p = S.payments.get(pid)
    return p if p else JSONResponse({"error": "not found"}, status_code=404)


@app.post("/__mock/payments/{pid}/{action}")
async def payment_action(pid: str, action: str):
    """Mark a payment paid/failed without a browser (for API-only tests). The callback URL is returned, not followed."""
    p = S.payments.get(pid)
    if not p or action not in ("pay", "fail"):
        return JSONResponse({"error": "not found"}, status_code=404)
    resp = _finish(p, "ok" if action == "pay" else "fail")
    return {"status": p["status"], "callback_url": resp.headers["location"]}


@app.get("/__mock/sms")
async def sms_list(receptor: Optional[str] = None):
    return [m for m in S.sms if not receptor or m["receptor"] == receptor]


@app.get("/__mock/sms/last")
async def sms_last(receptor: Optional[str] = None):
    items = [m for m in S.sms if not receptor or m["receptor"] == receptor]
    return items[-1] if items else JSONResponse({"error": "no sms"}, status_code=404)


@app.post("/__mock/faults")
async def add_fault(request: Request):
    """{"service": "zarinpal|zibal|kavenegar|farazsms|*", "action": "http500|delay", "seconds": 5, "times": 1}"""
    b = await _body(request)
    f = dict(service=b.get("service", "*"), action=b.get("action", "http500"),
             seconds=float(b.get("seconds", 5)), times=int(b["times"]) if b.get("times") is not None else None)
    S.faults.append(f)
    return f


@app.delete("/__mock/faults")
async def clear_faults():
    S.faults.clear()
    return {"ok": True}
