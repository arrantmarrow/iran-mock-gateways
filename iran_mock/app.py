"""Mock server for Iranian payment gateways (Zarinpal v4, Zibal) and SMS (Kavenegar).

One process, one port. Point the base URL of your gateway client at it.
Everything is in memory; /__mock/reset clears it.
"""
import asyncio
import html
import itertools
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


S = State()


def _service(path: str) -> Optional[str]:
    if path.startswith("/pg/"):
        return "zarinpal"
    parts = [p for p in path.split("/") if p]
    if len(parts) == 2 and parts[0] == "v1" and parts[1] in ("request", "verify"):
        return "zibal"
    if len(parts) >= 3 and parts[0] == "v1":
        return "kavenegar"
    return None


@app.middleware("http")
async def inject_faults(request: Request, call_next):
    svc = _service(request.url.path)
    if svc and request.method == "POST":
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
    """{"service": "zarinpal|zibal|kavenegar|*", "action": "http500|delay", "seconds": 5, "times": 1}"""
    b = await _body(request)
    f = dict(service=b.get("service", "*"), action=b.get("action", "http500"),
             seconds=float(b.get("seconds", 5)), times=int(b["times"]) if b.get("times") is not None else None)
    S.faults.append(f)
    return f


@app.delete("/__mock/faults")
async def clear_faults():
    S.faults.clear()
    return {"ok": True}
