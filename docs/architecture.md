# Architecture

![Edge to cloud, and edge to fog to cloud](images/arch.webp)

## Layers

| Layer | Here | Does |
|---|---|---|
| Things | Load cell with HX711, OV5640 camera, chip temperature, Wi-Fi signal | Measure |
| **Edge** | Two ESP32 boards in the scale | Lock the weight, recognise the item, show the price, keep selling when alone |
| Network | ESP-NOW between the boards, Wi-Fi with HTTPS to the server | Carry short messages |
| **Fog** (optional) | A gateway: a small computer in the shop | Answer several scales locally, merge their sales, hold them while the internet is down |
| **Cloud** | FastAPI with Postgres | Prices, accounts, statistics, history of all shops |
| Application | Web app on phone or computer | What people see |

Two boards and not one, so that image work never delays the weight reading. The ESP32-S3 has the 8 MB of PSRAM a camera and a neural network need. The plain ESP32 only has to read a sensor and draw a small screen.

## What runs where, and why

| Task | Where | Because |
|---|---|---|
| Recognition | Edge | A photo is 5 KB or more for each try, the answer under 1 KB. No waiting for a network, and photos stay in the shop |
| Weight lock | Edge | Needs every reading within milliseconds |
| Is the answer good enough? | Server, or the edge when alone | One rule, changeable without flashing |
| Prices, total of the sale | Cloud, with a copy on the scale | One place decides, and the copy keeps the shop open |
| Statistics, receipts, accounts | Cloud | The owner is not in the shop |
| Training | A laptop | Hours of work, done rarely |

The server never waits for the scale and the scale never does the server's work.

## Why REST over HTTPS

| | REST over HTTPS | MQTT | WebSocket |
|---|---|---|---|
| Extra service to run | None | A broker | None |
| Connection | Reused while it lasts, opened again when needed | Must stay open | Must stay open |
| Through shop and phone networks | Always (port 443) | Often blocked | Usually |
| Server to device | In the answer to the next report | Immediate | Immediate |
| Best at | Small messages with pauses between them | Very many devices, constant streams | Live screens |
| Same API for the web app | Yes | No | Partly |

A scale sends something under 1 KB once a second while in use, and much less when idle. Every message wants an answer (what is the price?), which is precisely a request and a response. MQTT becomes the better choice with thousands of devices on one server, or battery-powered sensors. That is not a shop.

The one cost of HTTPS on an ESP32 is the handshake: more than a second. The firmware therefore keeps one connection open and reuses it, and the server is started with `--timeout-keep-alive 75` so it does not hang up in the pauses.

**LoRaWAN** was considered for the link between the boards and rejected: it is made for kilometres at very low data rates, and our boards sit in the same scale. **ESP-NOW** answers in 3 to 8 ms and needs no router, which also avoids phone hotspots that stop devices from talking to each other.

## One sale, message by message

```mermaid
sequenceDiagram
    participant C as Camera board
    participant S as Scale board
    participant V as Server
    S->>C: WARM (weight is changing)
    S->>S: weight locked
    S->>C: SNAP
    C->>C: photo, model
    C->>S: RES tomato 97%
    S->>V: POST /api/device/scale/recognition
    V-->>S: name, price, total
    S->>S: show the price
    Note over V: sale stored, visible in the app
```

All requests the scale makes, with `Authorization: Bearer <its token>`:

| Request | When | Answer |
|---|---|---|
| `POST /api/device/scale` | Every 0.4 s while the weight changes, slower when idle | What to show, settings, a command if one is waiting, and how long to wait until the next report |
| `POST /api/device/scale/recognition` | The camera has an answer | Accepted, try again, or refused with the reason |
| `GET /api/device/products` | Every two minutes | Price list for offline use |
| `POST /api/device/scale/offline` | The connection is back | Which stored sales have arrived |
| `GET /api/device/update/{ticket}` | An update was ordered in the app | The file, for the scale board or the camera board |
| `POST …/shot`, `…/snapshot`, `…/cmd-result` | Test photos and commands from the app | |

Each recognition carries the SHA-256 of the model that made it, and the server refuses any other model. A forgotten board with an unknown model cannot quietly sell the wrong thing. The rest of the API is documented by the server itself at `/api/docs`.

## An update, message by message

```mermaid
sequenceDiagram
    participant C as Camera board
    participant S as Scale board
    participant V as Server
    V-->>S: update: kind, size, SHA-256, ticket (in the answer to a report)
    S->>C: the same, with the Wi-Fi details, encrypted
    C->>V: GET the file with the ticket
    C->>C: write it to the free place, compare the SHA-256
    C->>C: restart with the new one
    C->>S: I am back, my version is …
    S->>V: done
```

The camera board joins the Wi-Fi only for the download. The scale board updates itself the same way, before the camera board. A ticket opens one file for 15 minutes. The new firmware must reach its partner once before it counts as good, otherwise the start program returns to the old one.

A model of your own lies in a separate part of the camera's memory, next to the firmware. A new firmware does not erase it, and a new model needs no new firmware.

## The sales program

The shop's cashier or accounting program can be connected in both directions. [The guide](integration.md) has the details. Three decisions behind it:

- **Every change is told as the latest state of one thing**, with an id that stays the same. A program that stores by id cannot count a sale twice, even after a correction, a repeat or a day offline.
- **Changes are numbered in the same database transaction as the sale.** If the server stops at any moment, a sale is either stored and waiting to be sent, or not stored at all.
- **The program may be told or may ask.** Webhooks are faster, but many shop programs sit behind a router and cannot receive anything.

## Advice from sales

The estimate for a day is a weighted average of the past days, in which the same weekday and recent weeks count more. Nothing is learned in advance, so it works from the second week on. The page checks itself: it repeats the estimate for the last seven days with only the data known then, and shows how far off it was. It is computed in the browser from hourly totals ([`forecast.js`](../web/js/forecast.js)).

## When something fails

| Failure | What happens |
|---|---|
| Internet down, no gateway | The scale uses its saved prices and the same acceptance rule, keeps about 60 sales in flash, and sends them later. A sale sent twice is stored once |
| Internet down, with gateway | The shop notices nothing. Changed sales wait in the gateway's `outbox` table |
| Camera board off | The app says so and the item is chosen by hand |
| The model is not sure | "Not sure" with the reason (too dark, low match). The seller picks the item |
| The sales program is off | Sales wait on the server and are sent in order when it answers again |
| An update is interrupted | The old firmware or model goes on running |
| The server's disk breaks | Restore a [backup](install.md#backup-and-restore) on another computer |
| A sale is wrong | The seller corrects the item, the owner can remove the sale. Gateway and cloud follow |

## The gateway

The gateway is not another program. It is this server with two settings:

```bash
MASSVISION_UPSTREAM_URL=https://scale.example.com
MASSVISION_UPSTREAM_TOKEN=…        # from Developer > Install > Create a gateway token
```

Every ten seconds it sends one request, `POST /api/gateway/sync`, with new, changed and removed sales and one status line per scale. The answer brings the prices, because the cloud owns them. Scale names get the gateway's name in front, so two shops can both have a `counter-1`.

It is worth it with two or more scales, or with unreliable internet. With one scale and a normal connection it is one more machine to look after: use the direct way.

## Security

- Passwords: PBKDF2-SHA256 with 250,000 rounds and a salt, and a limit on failed attempts.
- Every scale and gateway has a token of its own, revoked by removing the device. The database holds only hashes of tokens.
- The firmware sends its token over plain HTTP only to private addresses (a gateway or laptop). Anything public must be HTTPS.
- A public server asks for a setup code before the first account can be created.
- Photos are kept only for refused or test shots, when the owner takes them for teaching, and when the owner turns collection on.
- A connected sales program has a key of its own that opens products, sales and receipts only. Messages to it are signed. They go to HTTPS addresses, or to plain HTTP inside the own network.
- An update is downloaded with a ticket, checked with SHA-256 from the scale's own HTTPS connection, and the Wi-Fi password reaches the camera board only over the encrypted link.

- **The radio between the boards is encrypted** with AES-256-GCM once they are linked (**Developer > Install**, step 2). The browser makes a random key and gives it to both boards over the cable. Each message carries a counter, and after a restart the boards prove to each other that they are live, so a recorded message cannot be played again. ESP-NOW has an encryption of its own, but it does not cover the broadcasts the boards use to find each other on a new Wi-Fi channel. The code is one file, [`secure_link.h`](../firmware/massvision_scale/secure_link.h), tested on a computer by [`secure_link_test.cpp`](../firmware/test/secure_link_test.cpp). Boards that were never linked still work and say "not encrypted" in the app.
- **Certificates are checked completely**: issuer, name and dates. The scale gets the time from the internet and remembers it, so an expired certificate is refused even right after a start.

What remains is physical access. An ESP32 stores its settings readable, as it comes from the factory: someone who can open the box and read the chip finds the Wi-Fi password, the scale's token and the radio key. What to do about it:

1. Put the scale in a guest Wi-Fi of its own. The password is then worth little.
2. If a scale is lost, remove it under **Shop > Scales**. Its token stops working at once.
3. Before giving a scale away, connect it by cable and send `wifi:forget` at 115200 baud (for example in the Arduino serial monitor). It erases the networks, the token and the radio key.
4. To close it completely, turn on the ESP32's own [flash encryption](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/security/flash-encryption.html). We leave this to you on purpose: it burns fuses inside the chip, **cannot be undone**, and ends installing from the browser.

## Limits of the design

The live state of the scales is kept in memory, so the server runs as **one process**. That is plenty for shops (a scale is one small request a second), but it does not spread over several machines. To grow beyond that, the live state would move to something like Redis.
