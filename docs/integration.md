# Connect your sales program

The scale does not replace your cashier or accounting program. It works with it. Three ways, from the simplest to the most automatic. You can use one of them or all three together.

| | You need | Prices | Sales |
|---|---|---|---|
| [1. Barcode on the label](#1-barcode-on-the-label) | A program that reads scale barcodes. Most do | | The cashier scans the label |
| [2. Price file](#2-price-file) | A program that exports a list, or Excel | Change many at once | |
| [3. API and webhook](#3-api-and-webhook) | A program with an API, or someone who can add a few lines | By themselves, on every scale | By themselves, within seconds |

In the app, all of it is in one place: **Shop > Your sales program**.

![Connecting a sales program](images/app-connect.webp)

## One number joins both programs

Every product in your program has a number. Enter the same number on the **Products** page under "Number in your sales program", or bring them all with the price file. From then on both programs mean the same tomato, whatever each of them calls it.

## 1. Barcode on the label

The label carries an EAN-13 barcode with the product and the price in it:

```text
21  00101  00244  1
│   │      │      └ check digit
│   │      └ price: 2.44 SAR, in halalas
│   └ product number 101
└ always 21: an item weighed in the shop
```

Tell your program how to read it. The setting is usually called *scale barcode*, *weighted barcode* or *price-embedded barcode*:

| Setting | Value |
|---|---|
| Starts with | `21` |
| Product number | 5 digits, positions 3 to 7 |
| Price | 5 digits, positions 8 to 12, two of them decimals |

For this way the product number has 1 to 5 digits, and one item costs at most 999.99.

**Odoo:** under Barcode Nomenclatures, add a rule of the type *Priced Product* with the pattern `21.....{NNNDD}`, and put it above the standard rule that uses 21 for weights.

## 2. Price file

**Products > Price list file.** Download the list, change it in Excel or Google Sheets, save it as CSV and choose it again. Or choose the list your own program exports.

- The first row holds the titles. The app understands the usual ones in English and Arabic, such as *Code*, *Name*, *Price* and *Stock*.
- Only the columns you want to change are needed, plus a code or a name to find the product.
- A new row with a name and a price adds a product.
- You see every change, old price next to new price, **before** anything is saved.

## 3. API and webhook

Create a connection in the app. You get an address and a key, and a finished message to forward to the support of your program. The key is shown once.

```bash
curl https://your-server.example/api/v1 -H "Authorization: Bearer mv_…"
```

```json
{"ok": true, "shop": "Green Corner", "connection": "Odoo", "may_change_prices": true}
```

If your program only knows API-key headers, send `X-API-Key: mv_…` instead. Your own server describes every field at `/api/docs`.

### Prices: your program to the scales

One product:

```bash
curl -X PUT https://your-server.example/api/v1/products/101 \
  -H "Authorization: Bearer mv_…" -H "Content-Type: application/json" \
  -d '{"price_per_kg": "6.50"}'
```

Many, up to 500 in one call:

```bash
curl -X PUT https://your-server.example/api/v1/products \
  -H "Authorization: Bearer mv_…" -H "Content-Type: application/json" \
  -d '{"products": [{"code": "101", "name": "Banana", "price_per_kg": "6.50", "stock_kg": 40},
                    {"code": "102", "name": "Mango",  "price_per_kg": "12.00"}]}'
```

```json
{"changed": 1, "added": 1, "same": 0, "refused": 0, "products": [{"code": "101", "result": "changed", "old_price": "7.00", "new_price": "6.50", "…": "…"}]}
```

- The new price counts for the next item on every scale. Nobody opens the scale's app.
- Products are found by `code`. An unknown code with a name and a price is added.
- Sending the same list again changes nothing, so a program may simply send everything every hour.
- One wrong line does not stop the others. It comes back as `refused` with the `problem` in words.

### Sales: the scales to your program

Enter the address of your program in the connection. Every change is sent there as a `POST` within seconds:

```json
{
  "type": "sale.saved",
  "timestamp": "2027-01-14T16:20:05Z",
  "data": {
    "id": "sale-5f1c0a77-1", "product_code": "101", "product_id": "banana", "product_name": "Banana",
    "weight_g": 348, "weight_kg": "0.348", "price_per_kg": "6.50", "total": "2.26", "currency": "SAR",
    "sold_at": "2027-01-14T16:20:01Z", "chosen_by": "camera", "scale": "scale-01", "receipt_id": null
  }
}
```

| `type` | When | `data` |
|---|---|---|
| `sale.saved` | A new sale, **or a corrected one** with the same `id` | The sale as it is now |
| `sale.removed` | The owner removed it | Only the `id` |
| `receipt.paid` | A customer paid | Number, payment, total and all its `sales` |
| `product.saved` | A product changed in the MassVision app | The product as it is now |
| `test` | The button **Save and test** | An example sale. Answer 200 and store nothing |

**The one rule: store by `id`.** If the id is new, add it. If you have it, replace it. Then corrections, repeats and late sales from an offline scale all come out right by themselves.

Answer with any 2xx code within 10 seconds. If your program is off, the sales wait and are sent again, first after 5 seconds, then at growing intervals of up to 10 minutes. They arrive in order. The app shows how many are waiting and why. If your program answers "this message is wrong" (such as 400 or 422) eight times, that single message is skipped and noted in the log, so the others can pass.

**Checking the sender.** Each message is signed as described by [Standard Webhooks](https://www.standardwebhooks.com), so ready-made libraries exist for most languages. The secret is under **For the developer > Copy the signing secret**.

Python, without any library:

```python
import base64, hashlib, hmac, json, time
from http.server import BaseHTTPRequestHandler, HTTPServer

SECRET = "whsec_…"
sales = {}                                      # use your database here

class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        stamp = self.headers["webhook-timestamp"]
        signed = f"{self.headers['webhook-id']}.{stamp}.".encode() + body
        key = base64.b64decode(SECRET.removeprefix("whsec_"))
        right = "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
        fresh = abs(time.time() - int(stamp)) < 300
        if not (fresh and hmac.compare_digest(right, self.headers["webhook-signature"])):
            return self.answer(401)
        message = json.loads(body)
        if message["type"] == "sale.saved":
            sales[message["data"]["id"]] = message["data"]       # add or replace
        elif message["type"] == "sale.removed":
            sales.pop(message["data"]["id"], None)
        self.answer(200)

    def answer(self, code):
        self.send_response(code)
        self.end_headers()

HTTPServer(("", 9000), Receiver).serve_forever()
```

PHP:

```php
<?php
$secret = 'whsec_…';
$body   = file_get_contents('php://input');
$id     = $_SERVER['HTTP_WEBHOOK_ID'];
$stamp  = $_SERVER['HTTP_WEBHOOK_TIMESTAMP'];
$key    = base64_decode(substr($secret, 6));
$right  = 'v1,' . base64_encode(hash_hmac('sha256', "$id.$stamp.$body", $key, true));
if (abs(time() - (int)$stamp) > 300 || !hash_equals($right, $_SERVER['HTTP_WEBHOOK_SIGNATURE'])) {
    http_response_code(401);
    exit;
}
$message = json_decode($body, true);
$sale    = $message['data'];
if ($message['type'] === 'sale.saved') {
    // INSERT … ON DUPLICATE KEY UPDATE, with $sale['id'] as the key
} elseif ($message['type'] === 'sale.removed') {
    // DELETE … WHERE id = $sale['id']
}
```

### Your program cannot receive messages?

A program behind a shop router often cannot. Then let it ask instead, as often as you like:

```bash
curl "https://your-server.example/api/v1/changes?after=0" -H "Authorization: Bearer mv_…"
```

```json
{"changes": [{"type": "sale.saved", "timestamp": "…", "data": {"…": "…"}}], "next": 57, "more": false}
```

Remember `next` and send it as `after` the next time. If `more` is true, ask again at once. The changes are the same as above and are kept for 90 days, from the moment the connection was made.

`GET /api/v1/sales?since=2027-01-31T00:00:00Z&until=…` lists the sales of a period, `GET /api/v1/receipts/{id}` one receipt, and `GET /api/v1/products` all products.

## Safety

- The server stores only a hash of the key. If a key got into the wrong hands, **New key** ends the old one at once.
- A key opens products, sales and receipts. It cannot reach accounts, scales, backups or settings.
- Untick "This program may change products and prices" for a program that should only read, such as a report.
- Messages go to HTTPS addresses. Plain HTTP is allowed only inside your own network.
- With a [gateway](architecture.md#the-gateway), connect the program to the cloud server: it owns the prices and knows every sale.
