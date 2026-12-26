# iran-mock-gateways

سرور ساختگی برای درگاه‌های پرداخت و پیامک ایرانی، مخصوص تست خودکار. یک فرایند، یک پورت، بدون وابستگی به زبان پروژه‌ی شما (Laravel، Django، Node، هر چیزی که HTTP بزند).

| سرویس | آدرس‌هایی که شبیه‌سازی می‌شود |
|---|---|
| زرین‌پال v4 | `POST /pg/v4/payment/request.json`، `POST /pg/v4/payment/verify.json`، `GET /pg/StartPay/{authority}` |
| زیبال | `POST /v1/request`، `POST /v1/verify`، `GET /start/{trackId}` |
| کاوه‌نگار | `POST /v1/{key}/sms/send.json`، `POST /v1/{key}/verify/lookup.json` |
| فراز اس‌ام‌اس | `POST /ws/v1/sms/simple`، `POST /ws/v1/sms/pattern`، `GET /ws/v1/account/balance` |

چرا؟ تست پرداخت و ورود با کد پیامکی معمولاً دستی است، چون درگاه واقعی پول و حساب می‌خواهد و پیامک واقعی کند و هزینه‌دار است. با این سرور:
- صفحه‌ی بانک ساختگی دارید که «پرداخت موفق / انصراف / ناموفق» دارد (یا خودکار تصمیم می‌گیرد).
- پیامک‌هایی که برنامه‌تان می‌فرستد را با یک درخواست می‌خوانید و **کد تأیید** را برمی‌دارید (برای تست E2E ورود با OTP).
- خطا و کندی درگاه را عمداً می‌سازید تا رفتار برنامه‌تان را ببینید.

## اجرا

```bash
pip install .            # یا: docker build -t iran-mock . && docker run -p 8025:8025 iran-mock
iran-mock --port 8025
```

سپس آدرس پایه‌ی درگاه را در محیط تست به `http://127.0.0.1:8025` تغییر دهید (مثلاً در `.env` تست). مسیرها همان مسیرهای واقعی‌اند.

## یک پرداخت کامل

```python
import requests
M = "http://127.0.0.1:8025"
r = requests.post(f"{M}/pg/v4/payment/request.json", json={
    "merchant_id": "11111111-2222-3333-4444-555555555555", "amount": 50000,
    "callback_url": "https://shop.test/callback", "description": "سفارش ۷"}).json()
authority = r["data"]["authority"]
# مرورگر کاربر: GET {M}/pg/StartPay/{authority} ← صفحه‌ی ساختگی بانک ← «پرداخت موفق»
# ← ریدایرکت به https://shop.test/callback?Authority=...&Status=OK
# سرور شما verify می‌زند:
v = requests.post(f"{M}/pg/v4/payment/verify.json", json={
    "merchant_id": "11111111-2222-3333-4444-555555555555", "amount": 50000, "authority": authority}).json()
assert v["data"]["code"] == 100          # بار دوم: 101
```

بدون مرورگر (تست API): `POST /__mock/payments/{authority}/pay` وضعیت را «پرداخت‌شده» می‌کند و آدرس callback را برمی‌گرداند. یا حالت خودکار: `POST /__mock/config {"auto": "ok"}` ← `StartPay` مستقیم ریدایرکت می‌کند. در Playwright هم دکمه‌ها `#pay-ok`، `#pay-cancel` و `#pay-fail` هستند.

## خواندن کد پیامکی (OTP)

```python
requests.get(f"{M}/__mock/sms/last", params={"receptor": "09121234567"}).json()["code"]  # "482917"
```
`code` اولین دنباله‌ی ۴ تا ۸ رقمی متن است (ارقام فارسی هم تبدیل می‌شود)؛ برای `verify/lookup` مقدار `token` است. فهرست همه‌ی پیامک‌ها: `GET /__mock/sms`.

## فراز اس‌ام‌اس

آدرس واقعی API: `https://api.farazsms.com` — مستندات: `https://docs.farazsms.com` — سایت: `https://farazsms.com`. در تست، همان مسیرها را روی این سرور صدا بزنید و هدر `Api-Key` را بفرستید (`Content-Type` و `Accept`: `application/json`). هر کلید غیرخالی پذیرفته می‌شود.

```python
H = {"Api-Key": "test-key", "Accept": "application/json"}
requests.post(f"{M}/ws/v1/sms/simple", headers=H, json={
    "text": "کد ورود شما: ۴۸۲۹۱۷", "recipients": ["09121234567"],
    "line_number": "90008361", "number_format": "english"})
requests.post(f"{M}/ws/v1/sms/pattern", headers=H, json={
    "code": "login", "attributes": {"var1": "482917"}, "recipient": "09121234567",
    "line_number": "90008361", "number_format": "english"})
requests.get(f"{M}/ws/v1/account/balance", headers=H).json()["data"]["balanceAmount"]
```

پاسخ موفق ارسال: `{"status": "success", "message": "", "data": {"id": ..., "type": "simple"|"pattern", "status": "in-queue", ...}}`. بدون `Api-Key` پاسخ `401` با `message: Unauthorized` است. ورودی ناقص `422` برمی‌گردد. موجودی اولیه ۱۰۰٬۰۰۰ تومان است و هر گیرنده ۲۰۰ تومان کم می‌کند. پیامک‌ها مثل کاوه‌نگار در `GET /__mock/sms` و `GET /__mock/sms/last` دیده می‌شوند.

## خطا و کندی

```bash
curl -X POST :8025/__mock/faults -H 'content-type: application/json' \
  -d '{"service":"zarinpal","action":"http500","times":1}'      # یک بار خطای ۵۰۰
curl -X POST :8025/__mock/faults -H 'content-type: application/json' \
  -d '{"service":"kavenegar","action":"delay","seconds":5}'     # هر درخواست ۵ ثانیه کند
curl -X POST :8025/__mock/faults -H 'content-type: application/json' \
  -d '{"service":"farazsms","action":"http500","times":1}'      # یک بار خطای ۵۰۰ برای فراز اس‌ام‌اس
curl -X DELETE :8025/__mock/faults
```
`POST /__mock/reset` همه‌ی پرداخت‌ها و پیامک‌ها را پاک می‌کند (بین تست‌ها صدا بزنید). مستندات همه‌ی endpointهای کنترلی: `/__mock/docs`.

کدهای نتیجه‌ی شبیه‌سازی‌شده: زرین‌پال `100` موفق، `101` تأییدشده‌ی قبلی، `-9` ورودی نامعتبر (مثلاً مبلغ زیر ۱۰۰۰ تومان)، `-50` مبلغ نامطابق، `-51` پرداخت ناموفق، `-54` authority نامعتبر. زیبال (مبلغ به **ریال**) `100`، `201` تأییدشده‌ی قبلی، `202` پرداخت‌نشده، `203` trackId نامعتبر.

## کلاینت آماده

اگر با PHP کار می‌کنید، پکیج [iran-pay](https://github.com/arrantmarrow/iran-pay) کلاینت زرین‌پال، زیبال، کاوه‌نگار و SMS.ir دارد و راهنمای وصل‌کردنش به این سرور در README آن هست.

## چه چیزی تست شده، چه چیزی نه

- تست‌های خودکار (`tests/`) زرین‌پال، زیبال، کاوه‌نگار و فراز اس‌ام‌اس را پوشش می‌دهند.
- کلاینت‌های زرین‌پال، زیبال و کاوه‌نگار از پکیج [iran-pay](https://github.com/arrantmarrow/iran-pay) (PHP) روی یک سرور واقعی با این مدل اجرا شدند و ۸ بررسی قبول شد.
- **ولی:** هر دو را یک نفر از روی مستندات عمومی نوشته؛ توافق این دو، اثبات تطابق با درگاه واقعی نیست. با زرین‌پال، زیبال، کاوه‌نگار و فراز اس‌ام‌اس واقعی هیچ‌کدام امتحان نشده‌اند.
- شکل پاسخ‌ها و کدها از مستندات عمومی است و ممکن است در جزئیات (وضعیت HTTP خطاها، فیلدهای اضافه) با سرویس واقعی فرق کند. خطاهای کسب‌وکاری زرین‌پال، زیبال و کاوه‌نگار با HTTP 200 برمی‌گردند؛ فراز اس‌ام‌اس برای نبودن `Api-Key` مقدار `401` و برای ورودی نامعتبر `422` می‌دهد.
- شکل پاسخ فراز اس‌ام‌اس از مستندات عمومی `https://docs.farazsms.com` است (`Api-Key`، ارسال ساده، ارسال پترن، موجودی).
- هنوز نیست: استرداد وجه، پرداخت چندمرحله‌ای/تسهیم، `sms.ir`، سایر درگاه‌ها (آی‌دی‌پی، پی‌پینگ، ...). اگر ناهماهنگی با سرویس واقعی دیدید، issue با نمونه‌ی درخواست و پاسخ واقعی بزنید.

## مجوز
MIT
