# MassVision

**A produce scale that sees what you weigh.** Put a fruit on it and in about a second it knows what it is, weighs it and shows the price. There is no list to search. The neural network runs on the scale itself, on an ESP32-S3, and the owner follows every sale from any network.

### [Try it in your browser](https://abdullatif-kh.github.io/massvision/try/)

No hardware needed. Choose an item, and the real model recognises it from a real photo. More about the scale is on the [website](https://abdullatif-kh.github.io/massvision/).

![MassVision: the scale that sees what you weigh](docs/images/cover.webp)

**Want one?** [Build one, step by step](#build-one-step-by-step) starts from zero. You do not need to know anything about electronics or IoT.

## What you get

Build it, and this is what stands on your counter:

| | |
|---|---|
| **Put it down, read the price** | The scale recognises the item, weighs it and shows name, price and total in about a second. No buttons, no list |
| **It says "Not sure"** | A doubtful answer is never sold. You choose the item with one tap |
| **It sells without internet** | Prices are kept on the scale. Sales made offline are delivered when the connection is back |
| **Everything a counter needs** | Price label with barcode, a basket per customer, cash or card, tax receipt with QR code, a second screen for the customer |
| **Your shop on your phone** | Live sales, prices, offers, stock warnings and staff accounts, from any network, in English and Arabic |
| **Works with your sales program** | Every sale appears in your cashier or accounting program, and a price changed there is on all scales at once: by barcode, by price file or through the [API](docs/integration.md) |
| **Advice from your own sales** | What to buy and how much, what runs out and on which day, what sells better or worse, when your customers come |
| **Teach it a new fruit** | The app guides you photo by photo: with and without a bag, turned, moved, in low and bright light. Then you train the model on your fruit |
| **Updates over Wi-Fi** | One button updates both boards and the model. No cable, no opening the box |
| **Backup and restore** | One file holds the whole shop. A copy is also made every day by itself |
| **Private by design** | Photos are analysed on the chip, the two boards talk over an encrypted link, and the data stays on your own server |
| **One scale or many** | Start with one. A gateway in the shop joins several and keeps them going when the internet is down |

## The problem

In many shops the weight is only half the job. Someone still has to find "tomato" in a long list before the price can be calculated. That is slow, and a wrong pick is a wrong price. Supermarket chains can already buy camera scales. We wanted to know whether a small shop could have one built from two ESP32 boards, a load cell and a cardboard box.

It was the project of our **Internet of Things (IoT)** course. We set ourselves a challenge: no laptop hidden under the table and no cloud doing the thinking. The camera, the neural network and the scale all had to run on **ESP32** boards, chips made for light switches and sensors. This repository is the finished open-source version: firmware, model, dataset, server and web app, in English and Arabic.

![The scale from four sides](docs/images/angles.webp)

The box is cardboard on purpose. A printed case would have cost more than the electronics inside, so the visual identity (lime, ink and the three-bar mark) went on printed paper instead.

## What happens when you put down a tomato

1. The load cell bends by a hair. The **scale board** reads it ten times a second and locks the weight once it is steady, after about 0.7 s.
2. While the weight is still settling, the scale board has already told the **camera board** to wake its sensor. The two talk by encrypted radio (ESP-NOW): no wires, no router.
3. The camera takes a picture and an INT8 MobileNetV2 names the item in 292 ms, on the chip.
4. The answer counts only if it is at least 70% sure and clearly ahead of the second guess. Otherwise the scale says "Not sure" instead of guessing.
5. The price appears on the scale, and the sale goes to the server over HTTPS. With no internet the scale keeps selling from its saved prices and delivers the sales later.

![The scale's own screen in eight situations](docs/images/screens.webp)

## The web app

![The station: photo, weight, label and the current customer](docs/images/app-station.webp)

| For the shop | |
|---|---|
| **Station** | Live weight and photo, price label, one-tap correction, a basket per customer, cash or card, tax receipt with QR code, a second screen for the customer |
| **Sales report** | Revenue, best sellers and busiest hours for any period, compared with the period before. CSV export, receipts, removing a wrong sale |
| **Sales advice** | A shopping list for the next days, what runs out and when, what rises or falls, the busiest day and hours |
| **Products** | Prices, stock with low-stock warnings, own products, and a price list file for changing many at once. A new price reaches the scale by itself |
| **Shop** | Shop details for the receipt, staff accounts (a cashier sells, only the owner changes prices), the link to your sales program, backup and restore |

The button in the header switches the whole app between **English and Arabic**, right-to-left layout included.

![The station in Arabic](docs/images/app-arabic.webp)

Everything technical sits in a single **Developer** window: board health and temperature, weight signal and calibration, camera area, teaching the model, updates over Wi-Fi, installation and logs.

**Advice, not only charts.** A chart says what happened. A shopkeeper at five in the morning wants to know what to buy. The advice page works that out from the shop's own sales, day of the week included, and says how far off it was last week, so you know how much to trust it.

![Advice: what to buy, what runs out, what sells better](docs/images/app-advice.webp)

**It works with the program you already have.** A shop has a cashier or accounting program and will not type every sale twice. So the price you change there is on every scale with the next item, and every sale arrives there within seconds. If the program is off, the sales wait. There is a way for every shop: a barcode the till can scan, a price file from Excel, or an [API with ready examples](docs/integration.md).

![Three ways to connect a sales program](docs/images/app-connect.webp)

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

The times and weights were measured on the finished scale in November 2026.

A public 36-class model came first and called every banana on our tray a pineapple: it had learned from clean studio pictures. What fixed it was **our own photos from our own camera**, the "other" class, and a strict rule for accepting an answer. The score is optimistic, because the test photos come from the same sessions as the training photos. [How the model works, how it was trained and how it was measured](docs/model.md) says what that number is worth.

### Teach it a new fruit

Your shop sells mangoes? Teach the camera. **Developer > Model** leads you through it, and you need no programming:

1. **Choose the item**, or add a new one.
2. **Take 40 photos on your scale**, about ten minutes. The app says what to do for each one: on its own, turned, near the edge, several together, **in a bag**, in **low light**, in **bright light**, other pieces. After each photo it tells you whether it is good or too dark, too bright or blurred.
3. **Train.** Give the photos to a [free training page](https://colab.research.google.com/github/Abdullatif-kh/massvision/blob/main/model/train.ipynb) and press *Run all*, or run one command on your own computer. About 20 minutes.
4. **Send the new model to the scale** with one button, over Wi-Fi.

![The app says what to photograph next](docs/images/app-teach.webp)

Why so many situations? A model only recognises what it has seen. Our own cucumbers were unknown when they lay the other way, until we showed it that too. [The full guide](docs/model.md#teach-it-a-new-fruit) explains every situation and why it is there.

The dataset is in [`dataset/`](dataset/): 751 training photos and 37 taken later, checked one by one. Photos showing a hand or a parcel label were left out for privacy.

## Build one, step by step

Never touched a circuit? You are in the right place. We will take you with us through the whole project in the order we built it: ten steps, one thing at a time. Every wire is listed, you write no code, and each step ends with a check, so you know it works before you go on. Take a free afternoon for it.

### What you need

| Part | What it does |
|---|---|
| ESP32-S3 N16R8 CAM board with OV5640 camera | The **camera board**: takes the picture and runs the neural network |
| ESP32-WROOM-32 board (NodeMCU ESP-32S) | The **scale board**: reads the weight, draws the screen, uses the Wi-Fi |
| 10 kg load cell with HX711 module and two round plates | The weighing part |
| 1.8" TFT screen, ST7735S, 128 × 160, SPI | Shows the item and the price |
| Breadboard (MB-102) and Dupont jumper wires | Connect everything by pushing wires into holes |
| 5.1 Ω resistor | Goes in line with the screen's light |
| Two USB **data** cables, and a charger or power bank with two ports | Power, and installing the software |
| Clear bowl, flexible arm (such as a phone or lamp holder), cardboard box | The body |
| microSD card and small SPI module | Optional: a second record of the sales |

Choose modules whose metal pins are already attached. You also need a computer with **Chrome or Edge**, and 2.4 GHz Wi-Fi.

**Five words you will meet**

| Word | Meaning |
|---|---|
| ESP32 | A computer the size of a biscuit, with Wi-Fi. It runs one program, called **firmware** |
| GPIO | A numbered pin of the ESP32. The number is printed next to it (sometimes as `D32` or `P32`) |
| 3V3 and GND | The plus (3.3 volts) and the minus. Every module needs both |
| Load cell | A metal bar that bends a hair under weight and turns that into a tiny voltage |
| HX711 | Turns this tiny voltage into a number the ESP32 can read |

### Step 1: Put the weighing part together

<img src="docs/images/step-load-cell.webp" width="560" alt="A metal load cell between two clear round plates">

Screw the metal bar between the two plates: one end to the lower plate, the other end to the upper plate. The middle of the bar must hang free, because that is the part that bends. If there is an arrow on the end of the bar, it points down.

**Check:** press gently on the upper plate. It must not touch anything except the bar.

### Step 2: Wire the scale board

Leave the USB cable **unplugged** while you wire. This diagram is the whole circuit. Each coloured line is one jumper wire:

![Wiring diagram: load cell, HX711, scale board, screen and optional microSD](docs/images/wiring.webp)

**How to read it.** The black box in the middle is the scale board. On its left is the weighing part, on its right the screen. To make a connection, find the name on the module, find the name on the other end of the line, and join the two with a wire. The colours only help you follow the lines: any wire will do. The camera board, in green, has no wires at all.

**How a breadboard works.** The five holes of a short row are connected inside, so two wires in the same row touch each other. The long lines marked + and − at the edge are connected along their length. Several modules need 3V3 and GND, but the ESP32 has only a few of those pins, so run one wire from 3V3 to the + line and one from GND to the − line, and feed every module from there. On the MB-102 these lines are cut in the middle: bridge the gap with a short wire, or stay on one half.

**a) The four thin wires of the load cell**, to the HX711:

| Wire | HX711 |
|---|---|
| Red | E+ |
| Black | E− |
| White | A− |
| Green | A+ |

**b) The HX711**, to the scale board:

| HX711 | Scale board | Purpose |
|---|---|---|
| VCC | 3V3 | Power |
| GND | GND | Power |
| DT | GPIO 32 | The reading |
| SCK | GPIO 33 | Asks for the next reading |

**c) The screen**, to the scale board:

| Screen | Scale board | Purpose |
|---|---|---|
| LED | 3V3, **through the 5.1 Ω resistor** | The light behind the picture |
| SCK | GPIO 18 | Keeps the data in time |
| SDA | GPIO 23 | The picture itself |
| A0 | GPIO 26 | Tells commands from picture data |
| RESET | GPIO 25 | Restarts the screen |
| CS | GPIO 27 | "This message is for the screen" |
| GND | GND | Power |
| VCC | 3V3 | Power |

> [!WARNING]
> Read VCC and GND on the screen twice. They are the last two pins, and swapping them destroys the screen. Never connect 5 V to a numbered pin.

It will look like this, and that is normal:

<img src="docs/images/step-breadboard.webp" width="560" alt="Our breadboard with coloured jumper wires, a memory card module and the resistor">

**Check:** go through the tables once more with your finger on each wire. Then pull each of the four load cell wires very lightly. Ours were loose, and the weight jumped until we fixed them. The memory card is in the [hardware guide](docs/hardware.md); leave it for later.

### Step 3: Install the firmware

No programming tools needed. The web page writes the finished program to the board.

1. Open **[Developer > Install](https://abdullatif-kh.github.io/massvision/app/#developer/install)** in Chrome or Edge.
2. Plug the **scale board** into the computer and press **Install** next to "Scale board". Chrome shows a list: choose the entry that appeared when you plugged it in (often "CP210x", "CH340" or "USB Serial").
3. Wait about a minute for "Done", then unplug it.
4. Do the same with the **camera board**. It has two USB ports: use the one marked **UART** or **COM**.

You cannot mix them up: the page checks which board it is talking to.

![The Install page with its four steps](docs/images/app-install.webp)

**Check:** the small screen shows the MassVision logo.

| Problem | Solution |
|---|---|
| The list is empty | Try another cable: many only charge. Windows may need the CP210x or CH343 driver |
| "The board did not answer" | Hold the button **BOOT** on the board, press Install, let go when the bar moves |

### Step 4: Link the two boards

The boards talk to each other by radio. On the same page, under **Link the two boards**, plug in the camera board and press its button, then do the same with the scale board. Both now share a secret key made in your browser, so nobody nearby can read or fake their messages. The key is not stored anywhere else. If you ever replace one board, link both again.

**Check:** the page says "Linked".

### Step 5: Put it in the box and mount the camera above

<img src="docs/images/step-box.webp" width="49%" alt="Inside the box: breadboard, scale board and the weighing part on a small plastic box"> <img src="docs/images/step-camera.webp" width="49%" alt="The camera board on a flexible arm, looking down">

1. Cut a round hole in the lid, a little wider than the upper plate, and a window for the screen.
2. Stand the weighing part on something firm (we used a small plastic box) so that the upper plate sits just above the lid. It must not rub against the cardboard.
3. Fix the flexible arm inside the box so that a heavy base keeps it steady, and lead it out through a hole.
4. Fasten the **camera board to the end of the arm, with the lens looking straight down** at the middle of the plate. Tie its USB cable along the arm.
5. Put the clear bowl on the plate.
6. Power both boards from the charger, each with its own cable.

You will set the exact height in Step 8, when you can see the picture. Leave the camera board in open air: it gets warm, 56 to 67 °C, and that is normal.

**Check:** press the bowl lightly and let go. It moves freely and touches nothing.

### Step 6: Start the server

The server keeps your prices and sales and shows the web app. Any computer can run it. Install [Python](https://www.python.org/downloads/) 3.12 or newer (on Windows, tick "Add Python to PATH") and [Git](https://git-scm.com/downloads), open a terminal, and enter these lines one after the other:

```bash
git clone https://github.com/Abdullatif-kh/massvision.git
cd massvision/backend
pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
```

If Windows asks whether Python may use the network, allow it for private networks. Leave the terminal open: closing it stops the server. Now open **http://localhost:8000** and create your account.

Next, find this computer's address in your network, because the scale needs it. On Windows enter `ipconfig` in a second terminal and look for "IPv4 Address"; on a Mac, `ipconfig getifaddr en0`. It looks like `192.168.1.20`.

**Check:** open `http://192.168.1.20:8000` (with your address) on a phone in the same Wi-Fi. You see the same page.

### Step 7: Connect the scale to your Wi-Fi

1. At **http://localhost:8000**, on the computer that runs the server, open **Developer > Install** and go to "Connect the scale to Wi-Fi and the server".
2. Fill in a name such as "Counter 1", your Wi-Fi name and password, and the server address from Step 6, such as `http://192.168.1.20:8000`. Not `localhost`: for the scale, that word means the scale itself.
3. Plug in the scale board and press the button. The password goes through the cable, not to the server.

**Check:** the light in the page's header turns green, and **Developer > Boards** shows both boards and the word "encrypted".

### Step 8: Aim the camera and calibrate the weight

**Camera.** Open **Developer > Camera** and press **Take a photo**. Raise, lower or turn the camera until the rim of the bowl just touches the top and bottom of the picture and the bowl is in the middle. The model learned from pictures like this, so this step decides how well it recognises things.

**Weight.** Open **Developer > Weight**:

1. Take everything off except the bowl and press **Tare**. That is zero.
2. Put on something whose weight you know, 200 g or more. A sealed 1 kg bag of rice is fine.
3. Enter its weight in grams and press **Calibrate**.

**Check:** weigh something else you know. It should be within a gram or two.

### Step 9: Set your prices

Open **Products** and set the price per kilogram. A few seconds later the scale knows it too. In **Shop**, enter the name for your receipts.

### Step 10: Sell your first tomato

Put a tomato in the bowl. In about a second the scale shows its name, weight and price, and the sale appears on the **Station** page. Choose cash or card, and you have a receipt.

![The station: photo, weight, label and the current customer](docs/images/app-station.webp)

**You built an IoT device.** It senses, thinks, talks to a server and keeps working when the internet does not. If something is odd, the [hardware guide](docs/hardware.md#if-something-is-odd) lists what went wrong for us and how we fixed it. If you are stuck, [open an issue](https://github.com/Abdullatif-kh/massvision/issues): a question is welcome there.

### Later: keep it up to date

The cable was needed once. When a new version is out, update the server, open **Developer > Updates** and press **Update this scale**. Both boards and the model come over Wi-Fi in one to three minutes. If the power goes off in the middle, the scale simply goes on with the old version. And press **Shop > Download backup** now and then: that one file brings the whole shop back on any computer. [How both work](docs/install.md#3-updates-and-backups)

### Later: reach it from anywhere

On your laptop the server works inside your own Wi-Fi. To follow sales from anywhere, put it on a rented server. That is what the folder [`deploy/`](deploy/) is for. It contains **Docker** files: Docker packs the server, its database and HTTPS into one bundle that starts with a single command on any machine. **You do not need Docker to build or use the scale.** The [installation guide](docs/install.md#in-the-cloud-with-docker) shows how, and also covers Render and the gateway.

## Limitations

What we ran into while using it:

- **Recognition is not instant.** The model alone needs 292 ms. If the camera is cold, the whole answer takes 1.7 s, most of it the sensor starting and finding its exposure. Keeping the camera on would fix that part, but the board already runs at 56 to 67 °C.
- **The scale reads slowly.** The HX711 module comes set to 10 readings a second, and four steady readings are needed before the weight locks. This is the largest wait in a normal sale.
- **The ESP32 sets the ceiling.** The network has to be small, sees only 128 × 128 pixels, and names one kind of item at a time.
- **A small world.** The model we ship learned from 894 photos: one camera, one bowl, similar light, and only 35 of an apple. Fruit in a closed plastic tray is refused. Your own photos make it fit your shop: [teach it](#teach-it-a-new-fruit).
- **Someone who opens the box and reads the chip can find the Wi-Fi password.** This is how an ESP32 comes from the factory. Use a guest Wi-Fi, and erase the scale before giving it away. [How, and how to close it completely](docs/architecture.md#security)

## Recommendations

What we would do next, or advise you to do:

- **Take a stronger board if your budget allows.** The ESP32 was the challenge, and it was also the limit. An **ESP32-P4** has a much faster processor with a proper camera connection (it needs a second chip for Wi-Fi). A **Grove Vision AI V2** module has a processor made for neural networks and works next to an ESP32. A **Raspberry Pi 5** with its camera is a full computer, and the easiest to develop for.
- **Then take a stronger model.** With that room, use a larger input picture and a wider network, or an object detector, which can find several items in one bowl.
- **Set the HX711 to 80 readings a second.** The chip can do it by changing one pad on the module. It is the cheapest way to a faster sale, though single readings become noisier.
- **Collect more photos before anything else.** At least 100 of each item, in several shops, lights and bowls. Better photos helped us more than any change to the network. The app guides you in **Developer > Model**.
- **Give the camera its own light and a rigid arm.** A constant picture makes recognition easier, and a flexible arm moves when someone bumps into it.

## Versions and contributing

**Contributions are welcome**, from a corrected sentence to a new board. [CONTRIBUTING.md](CONTRIBUTING.md) shows how to run the project and send a change, and suggests where to start.

Versions follow the worldwide standard, [Semantic Versioning](https://semver.org). The change decides which number goes up:

| From 2.1.4 to | Condition |
|---|---|
| **3**.0.0 MAJOR | Something that worked before stops working, or the user must do something by hand |
| 2.**2**.0 MINOR | Something new, and everything old keeps working |
| 2.1.**5** PATCH | A repair, nothing new |

[VERSIONING.md](VERSIONING.md) has the exact conditions, examples, and what to do if you publish **your own edition**. [CHANGELOG.md](CHANGELOG.md) says what changed in each version, and [Releases](https://github.com/Abdullatif-kh/massvision/releases) has the files.

## Repository

```text
backend/    FastAPI server: API, database, accounts, gateway mode, tests
web/        The web app, its demo and the ready-built firmware (no build step)
site/       The website and its "Try the scale" page
firmware/   Scale board (Arduino) and camera board (ESP-IDF, TensorFlow Lite Micro)
model/      Training (computer or browser), comparison and results
dataset/    The photos
docs/       Architecture, hardware, installation, model, connecting a sales program
deploy/     Optional: Docker files for a public server or a gateway
tools/      Version number, a test for the sales estimate, exports for the web app
```

## Team

| | |
|---|---|
| **Abdullatif Al-Khanbashi** | Application and IoT hardware |
| **Moayad Bahashwan** | Machine learning and computer vision |
| **Abdulkarim Aljandabi** | Data analysis |

## License

[MIT](LICENSE). Fruit icons: [Noto Emoji](web/assets/fruit/NOTICE.txt) (Apache 2.0). Typefaces: [IBM Plex](web/assets/fonts/plex-OFL.txt) and, on receipts, [Cousine](web/assets/fonts/receipt-OFL.txt) (OFL). Browser flashing: [esptool-js](web/vendor/esptool-LICENSE.txt) (Apache 2.0).
