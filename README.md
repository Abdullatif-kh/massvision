# MassVision

**A produce scale that sees what you weigh.** Put a fruit on it and in about a second it knows what it is, weighs it and shows the price. There is no list to search. The neural network runs on the scale itself, on an ESP32-S3, and the owner follows every sale from any network.

### [Try it in your browser](https://abdullatif-kh.github.io/massvision/)

No hardware needed: the page simulates the ESP32, and the model, the photos and the sales behind it are real.

![MassVision: the scale that sees what you weigh](docs/images/cover.webp)

## The problem

In many shops the weight is only half the job. Someone still has to find "tomato" in a long list before the price can be calculated. That is slow, and a wrong pick is a wrong price. Supermarket chains can already buy camera scales. We wanted to know whether a small shop could have one built from two ESP32 boards, a load cell and a cardboard box.

MassVision started as the course project of *Internet of Things* (CIT 3413). This repository is the finished open-source version: firmware, model, dataset, server and web app.

![The scale from four sides](docs/images/angles.webp)

The box is cardboard on purpose. A printed case would have cost more than the electronics inside, so the visual identity (lime, ink and the three-bar mark) went on printed paper instead.

## What happens when you put down a tomato

1. The load cell bends by a hair. The **scale board** reads it ten times a second and locks the weight once it is steady, after about 0.7 s.
2. While the weight is still settling, the scale board has already told the **camera board** to wake its sensor. The two talk by radio (ESP-NOW): no wires, no router.
3. The camera takes a picture and an INT8 MobileNetV2 names the item in 292 ms, on the chip.
4. The answer counts only if it is at least 70% sure and clearly ahead of the second guess. Otherwise the scale says "Not sure" instead of guessing.
5. The price appears on the scale, and the sale goes to the server over HTTPS. With no internet the scale keeps selling from its saved prices and delivers the sales later.

![The scale's own screen in eight situations](docs/images/screens.webp)

## The web app

![The station: photo, weight, label and the current customer](docs/images/app-station.webp)

| For the shop | |
|---|---|
| **Station** | Live weight and photo, price label, one-tap correction, a basket per customer, cash or card, tax receipt with QR code, a second screen for the customer |
| **Sales** | Revenue, best sellers and busiest hours for any period, compared with the period before. CSV export, receipts, removing a wrong sale |
| **Products** | Prices, stock with low-stock warnings, own products. A new price reaches the scale by itself |
| **Shop** | Shop details for the receipt, staff accounts: a cashier sells, only the owner changes prices |

Everything technical sits in a single **Developer** window: board health and temperature, weight signal and calibration, camera area, model results, firmware installation and logs.

![The sales page](docs/images/app-sales.webp)

It is a phone app too, with its own layout and not a squeezed desktop page:

![Station, receipt, sales and products on a phone](docs/images/app-phone.webp)

## Architecture: edge, fog, cloud

![Edge to cloud, and edge to fog to cloud](docs/images/arch.webp)

**The edge does what only the edge can do.** The scale weighs, looks and decides, then sends a short text: `{"label": "tomato", "confidence": 0.97, …}`. It does not send a photo for every item, so it works on a weak connection and nobody's kitchen counter is streamed to a server. Prices, accounts, statistics and storage all live on the server.

**A gateway (fog) is optional.** It is the same server program on a small computer in the shop, useful from the second scale on. The scales get their answers from inside the building, it merges their sales, and it passes only the changes to the cloud every ten seconds. Pull out the internet cable and the shop goes on selling.

**Why a REST API over HTTPS?** The scale always starts the conversation, so it works behind any router with no port to open. Its messages are small and seconds apart, which is where MQTT's permanent connection and extra broker would earn nothing. HTTPS passes every firewall, and the same API serves the web app. Commands to the scale travel in the answer to its next report. [The full comparison, protocol and failure cases](docs/architecture.md) are in the architecture guide.

## The model

| | |
|---|---|
| Network | MobileNetV2 (width 0.35), 128 × 128 input, INT8, 649 KB |
| Knows | apple, banana, cucumber, orange, tomato, and **other**: anything that is not one of them |
| Speed | 292 ms on the ESP32-S3, about 0.4 s from request to answer with a warm camera |
| Photos it never saw | 166 of 167 correct, none sold as the wrong item |
| Weight | within 1 g of the final reading (median) after 0.7 s |

A public 36-class model came first and called every banana on our tray a pineapple: it had learned from clean studio pictures. What fixed it was **our own photos from our own camera**, the "other" class, and a strict rule for accepting an answer. The score is optimistic, because the test photos come from the same sessions as the training photos. [How the model works, how it was trained and how it was measured](docs/model.md) says what that number is worth.

The dataset is in [`dataset/`](dataset/): 751 training photos and 37 taken later, checked one by one. Photos showing a hand or a parcel label were left out for privacy.

## Build one

**Parts**

| Part | What it does |
|---|---|
| ESP32-S3 N16R8 CAM board with OV5640 camera | Takes the picture and runs the model |
| ESP32-WROOM-32 board (NodeMCU ESP-32S) | Weight, price, screen, Wi-Fi |
| 10 kg load cell with HX711 module and platform plates | The weight |
| 1.8" TFT screen, ST7735S, 128 × 160, SPI | The scale's display |
| Breadboard (MB-102) and Dupont jumper wires | Connections |
| 5.1 Ω resistor | In line with the screen's backlight |
| microSD card, in the slot on the screen or in a small SPI module | Optional: a permanent record of sales |
| Two USB data cables and a power bank or charger | Power and installation |
| Clear bowl, flexible arm, cardboard box | The body |

**Steps**

1. Wire it: [hardware guide](docs/hardware.md), 12 short connections plus the four wires of the load cell.
2. Install the firmware from Chrome: open **Developer > Install** [in the demo](https://abdullatif-kh.github.io/massvision/#developer/install) or on your own server, plug in a board, press Install. No Arduino or ESP-IDF needed. [Installation guide](docs/install.md)
3. Start a server, on a laptop or in the cloud:

```bash
git clone https://github.com/Abdullatif-kh/massvision.git
cd massvision/backend
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
```

Open http://localhost:8000, create the owner account, then pair the scale under **Developer > Install**. For a public server with Postgres and HTTPS, see [the server section](docs/install.md#3-run-a-server) (Docker Compose or Render).

## Limitations

Things we saw while using it, and what would fix them:

- **Recognition is not instant.** The model alone needs 292 ms. If the camera is cold, the whole answer takes 1.7 s, and most of that is the sensor starting and finding its exposure, not the network. Keeping the camera on would fix that part, but the board already runs at 56 to 67 °C.
- **The scale reads slowly.** The HX711 module comes set to 10 readings a second, and four steady readings are needed before the weight locks. This is the largest wait in a normal sale. The chip can do 80 a second by changing one pad on the module, which we did not do.
- **Weak joints make the weight jump.** The wires on our HX711 came loosely attached and had to be fixed before readings were steady.
- **A small world.** 894 photos, one camera, one bowl, similar light, and only 35 of an apple. One kind of item at a time. Fruit in a closed plastic tray is refused.
- **Not tested on hardware yet:** the new HTTPS firmware and browser installer are built and checked, but were written after the scale was taken apart. The memory-card log was never checked end to end.
- **Security that is still open:** the radio link between the boards is not encrypted, and the Wi-Fi password is readable by anyone who can plug a cable into the scale. [Details](docs/architecture.md#security)

## Repository

```text
backend/    FastAPI server: API, database, accounts, gateway mode, 50 tests
web/        The web app, the online demo and the ready-built firmware (no build step)
firmware/   Scale board (Arduino) and camera board (ESP-IDF, TensorFlow Lite Micro)
model/      Training, comparison and results
dataset/    The photos
docs/       Architecture, hardware, installation, model
```

## Team

| | |
|---|---|
| **Abdullatif Al-Khanbashi** | IoT hardware |
| **Moayad Bahashwan** | Machine learning and computer vision |
| **Abdulkarim Aljandabi** | Application and data analysis |

Supervised by Dr. Safi Faizullah.

## License

[MIT](LICENSE). Fruit icons: [Noto Emoji](web/assets/fruit/NOTICE.txt) (Apache 2.0). Typeface: Archivo (OFL). Browser flashing: [esptool-js](web/vendor/esptool-LICENSE.txt) (Apache 2.0).
