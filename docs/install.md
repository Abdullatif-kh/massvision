# Installation

New to this? Follow the [step-by-step guide](../README.md#build-one-step-by-step) instead. This page is the reference, with every other way to install and run it.

## 1. Install the firmware

### From the browser

You need Chrome or Edge on a computer and a USB **data** cable (many cables only charge).

1. Open **Developer > Install** in [the online demo](https://abdullatif-kh.github.io/massvision/app/#developer/install) or on your own server.
2. Plug in the **scale board** (ESP32-WROOM-32), press Install next to it, and choose the board in the list Chrome opens.
3. Wait for "Done", about a minute. Do the same with the **camera board** (ESP32-S3). It has two USB ports: use the one marked UART or COM.

The page checks which chip it is talking to, so the wrong firmware is never written. Calibration and pairing are kept.

![The install page](images/app-install.webp)

| Problem | Solution |
|---|---|
| The list is empty | Another cable or port. Windows may need the CP210x or CH343 driver |
| "The board did not answer" | Hold BOOT, press Install, let go when the bar moves |
| "This is an ESP32-S3" | You plugged in the other board |

### From the command line

```bash
pip install esptool
cd web/firmware
esptool --chip esp32   write-flash 0x1000 scale-bootloader.bin 0x8000 scale-partitions.bin 0xe000 scale-boot.bin 0x10000 scale-app.bin
esptool --chip esp32s3 write-flash 0x0 camera-bootloader.bin 0x8000 camera-partitions.bin 0x10000 camera-app.bin 0x810000 camera-start.bin
```

### From source

Scale board, with `arduino-cli` and the libraries HX711, Adafruit ST7735, Adafruit GFX and ArduinoJson:

```bash
arduino-cli compile --fqbn esp32:esp32:esp32:PartitionScheme=min_spiffs firmware/massvision_scale
```

Camera board, with ESP-IDF 5.4.2:

```bash
cd firmware/camera && idf.py set-target esp32s3 && idf.py build flash
```

## 2. Link, pair and calibrate

In **Developer > Install**, step 2, give both boards the same radio key: press the camera board's button with that board plugged in, then the scale board's. From then on they accept only encrypted messages from each other. If one board is replaced or erased, link both again.

Pairing needs a server (next section). In **Developer > Install**, enter a name, the Wi-Fi (2.4 GHz only) and the server's address, connect the scale board and press **Connect and pair**. The Wi-Fi password goes to the scale through the cable and is not sent to the server. The camera board needs no pairing.

Then, in **Developer > Weight**: empty the platform and set zero, put something of known weight on it (a sealed 1 kg bag of rice will do) and calibrate.

## 3. Updates and backups

### Update the scale over Wi-Fi

The cable is needed once. From version 2.2.0 on, updates come through the air: update the server (`git pull`, then start it again), open **Developer > Updates** and press **Update this scale**. It takes one to three minutes per scale, which cannot sell during that time. The page shows when it is done.

An interrupted update does no harm. Each board has two places for its firmware. The new one is written next to the running one, compared with its SHA-256 and only then started. If it cannot reach the server, the board returns to the old one by itself. The camera board gets the Wi-Fi password from the scale board over the encrypted radio link, so link the two boards first.

![The Updates tab](images/app-updates.webp)

Scales from before 2.2.0 say "Needs the cable once": install both boards as described above. The camera's memory is divided in a new way, and that cannot be changed through the air.

### Backup and restore

**Shop > Backup > Download backup** gives you one file with products, sales, receipts, staff, scales, connections and your own model. The photos you took for teaching are added if you tick the box. The file holds everything about your shop, so keep it private.

To move to another computer, start the server there, create an account and choose **Restore**. The page first shows what is in the file and what it replaces. The scales go on working without new pairing, as long as the server keeps its address.

The server also makes a copy by itself every day and keeps the last seven. They help after a mistake. Against a broken disk only a file somewhere else helps.

## 4. Run a server

### On a laptop

Python 3.12 or newer, SQLite, no setup:

```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
```

Pair the scale with the laptop's address in your network, such as `http://192.168.1.20:8000`, not `localhost`.

### In the cloud with Docker

Docker is optional. It packs the server, a Postgres database and HTTPS so that one command starts all three on a rented machine. For a laptop, use the way above.

On any machine with Docker and a domain that points to it:

```bash
cd deploy
cp .env.example .env      # fill in the password, setup code and domain
docker compose --profile https up -d
```

This starts the server, Postgres, and Caddy, which fetches the HTTPS certificate by itself. Open your domain and create the owner account with the setup code.

### On Render

`render.yaml` describes the server and its database: in Render choose **New > Blueprint** and this repository. The setup code is generated and shown under the service's environment variables. Free plans are fine for trying it, but read their limits first: a free database may be deleted after a while.

### As a gateway

Create a token in the cloud server under **Developer > Install**, put its two lines in `deploy/.env` on the shop's computer, and run:

```bash
cd deploy
docker compose -f docker-compose.gateway.yml up -d
```

Pair the scales with the gateway's address instead of the cloud's.

### Settings

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | Postgres address. Empty: SQLite in the data folder |
| `MASSVISION_DATA_DIR` | Where SQLite and logs go. Default `data/` |
| `MASSVISION_SETUP_CODE` | Asked when the owner account is created |
| `MASSVISION_UPSTREAM_URL`, `_TOKEN`, `_SECONDS` | Gateway mode, and how often it syncs (10 s) |
| `MASSVISION_MODEL_SHA256` | Accept another model than the one in this repository |

Run **one** process: the live state of the scales is in memory.

## Tests

```bash
cd backend && pip install -r requirements-dev.txt && python -m pytest
```

They start a server with a pretend scale that speaks the real protocol. Set `TEST_DATABASE_URL` to run the same tests on Postgres.
