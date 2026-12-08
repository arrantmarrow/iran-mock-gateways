import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from iran_mock.app import S, app

c = TestClient(app, follow_redirects=False)
MERCHANT = "11111111-2222-3333-4444-555555555555"


@pytest.fixture(autouse=True)
def clean():
    c.post("/__mock/reset")
    c.post("/__mock/config", json={"auto": "manual"})
    yield


def zp_create(amount=50000):
    r = c.post("/pg/v4/payment/request.json", json={"merchant_id": MERCHANT, "amount": amount,
                                                      "callback_url": "https://shop.test/cb?order=7", "description": "x"})
    return r.json()["data"]["authority"]


def zp_verify(auth, amount=50000):
    return c.post("/pg/v4/payment/verify.json", json={"merchant_id": MERCHANT, "amount": amount, "authority": auth}).json()


def test_zarinpal_happy_path_and_double_verify():
    a = zp_create()
    assert len(a) == 36 and a.startswith("A")
    r = c.get(f"/pg/StartPay/{a}")
    assert r.status_code == 200 and "پرداخت موفق" in r.text
    r = c.get(f"/__mock/bank/{a}/ok")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.status_code == 302 and q["Status"] == ["OK"] and q["Authority"] == [a] and q["order"] == ["7"]
    v1 = zp_verify(a)
    assert v1["data"]["code"] == 100 and v1["errors"] == []
    v2 = zp_verify(a)
    assert v2["data"]["code"] == 101 and v2["data"]["ref_id"] == v1["data"]["ref_id"]


def test_zarinpal_errors():
    a = zp_create()
    assert zp_verify(a)["errors"]["code"] == -51          # not paid yet
    c.get(f"/__mock/bank/{a}/ok")
    assert zp_verify(a, 999)["errors"]["code"] == -50     # amount mismatch
    assert zp_verify("A" + "0" * 35)["errors"]["code"] == -54
    bad = c.post("/pg/v4/payment/request.json", json={"merchant_id": MERCHANT, "amount": 10, "callback_url": "https://x"}).json()
    assert bad["errors"]["code"] == -9


def test_zarinpal_cancel_gives_nok():
    a = zp_create()
    loc = c.get(f"/__mock/bank/{a}/cancel").headers["location"]
    assert parse_qs(urlparse(loc).query)["Status"] == ["NOK"]
    assert zp_verify(a)["errors"]["code"] == -51


def test_zibal_flow_uses_rial_and_codes():
    r = c.post("/v1/request", json={"merchant": "zibal", "amount": 500000, "callbackUrl": "https://shop.test/cb", "orderId": "ORD1"}).json()
    assert r["result"] == 100
    t = r["trackId"]
    loc = c.get(f"/__mock/bank/{t}/ok").headers["location"]
    q = parse_qs(urlparse(loc).query)
    assert q["success"] == ["1"] and q["trackId"] == [str(t)] and q["orderId"] == ["ORD1"]
    v = c.post("/v1/verify", json={"merchant": "zibal", "trackId": t}).json()
    assert v["result"] == 100 and v["amount"] == 500000
    assert c.post("/v1/verify", json={"merchant": "zibal", "trackId": t}).json()["result"] == 201
    assert c.post("/v1/verify", json={"merchant": "zibal", "trackId": 1}).json()["result"] == 203


def test_auto_mode_redirects_without_clicking():
    c.post("/__mock/config", json={"auto": "ok"})
    a = zp_create()
    r = c.get(f"/pg/StartPay/{a}")
    assert r.status_code == 302 and "Status=OK" in r.headers["location"]
    assert zp_verify(a)["data"]["code"] == 100


def test_api_only_pay_helper():
    a = zp_create()
    r = c.post(f"/__mock/payments/{a}/pay").json()
    assert r["status"] == "paid" and "Status=OK" in r["callback_url"]


def test_kavenegar_send_and_otp_helper():
    r = c.post("/v1/KEY/sms/send.json", data={"receptor": "09121234567", "message": "کد ورود شما: ۴۸۲۹۱۷"}).json()
    assert r["return"]["status"] == 200 and r["entries"][0]["receptor"] == "09121234567"
    last = c.get("/__mock/sms/last", params={"receptor": "09121234567"}).json()
    assert last["code"] == "482917"


def test_kavenegar_lookup_and_validation():
    r = c.post("/v1/KEY/verify/lookup.json", data={"receptor": "09120000000", "token": "5555", "template": "login"}).json()
    assert r["return"]["status"] == 200
    assert c.get("/__mock/sms/last").json()["code"] == "5555"
    bad = c.post("/v1/KEY/sms/send.json", data={"receptor": "0912"}).json()
    assert bad["return"]["status"] == 400


def test_fault_injection_once_then_normal():
    c.post("/__mock/faults", json={"service": "zarinpal", "action": "http500", "times": 1})
    assert c.post("/pg/v4/payment/request.json", json={}).status_code == 500
    assert c.post("/pg/v4/payment/request.json", json={"merchant_id": MERCHANT, "amount": 5000, "callback_url": "https://x"}).status_code == 200
    # other services unaffected
    c.post("/__mock/faults", json={"service": "zarinpal", "action": "http500"})
    assert c.post("/v1/request", json={"merchant": "zibal", "amount": 5000, "callbackUrl": "https://x"}).status_code == 200
    c.delete("/__mock/faults")


def test_fault_delay():
    c.post("/__mock/faults", json={"service": "kavenegar", "action": "delay", "seconds": 0.3, "times": 1})
    t = time.time()
    c.post("/v1/KEY/sms/send.json", data={"receptor": "0912", "message": "x"})
    assert time.time() - t >= 0.3


def test_reset_clears_state():
    zp_create()
    c.post("/v1/KEY/sms/send.json", data={"receptor": "0912", "message": "x"})
    c.post("/__mock/reset")
    assert c.get("/__mock/payments").json() == [] and c.get("/__mock/sms").json() == []
