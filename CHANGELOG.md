# Changelog

One version number covers the server, the web app and the firmware of both boards. It follows [Semantic Versioning](https://semver.org). [VERSIONING.md](VERSIONING.md) has the conditions for each number.

New entries go under **Unreleased** until the next release. How to make a release is in [CONTRIBUTING.md](CONTRIBUTING.md#making-a-release).

## [Unreleased]

### Added
- **A website for the scale**, in English and Arabic: pictures first, few words, and what it does at a glance.
- **Try the scale** on a page of its own: choose an item or use your own photo, switch the internet off, and see the receipt print.
- **One bar on every page**: Home, Try it, Station, Sales, Products, Shop and Developer. The first page also shows a picture of each part of the app.

### Changed
- The website has its own address: [massvision.abdullatifkh.com](https://massvision.abdullatifkh.com/). The GitHub address keeps working, and the installation guide does not depend on the new one.
- **A new logo**: the same three bars, now cut from one cone, with a wider and heavier name. It is on the website, the app, the labels, the icons and the screen of the scale. A scale shows it after its next firmware update.
- The photos of the device show the new logo on the box. It was added to the pictures: our own box still wears the first print.
- New typeface everywhere, larger text and stronger contrast. Labels and receipts look like thermal prints.
- Black is now the main colour, on the website and in the app. Lime only marks what matters: the main button, the live number and the page you are on.
- The first page shows the device, large, on plain black: nothing behind it.
- After an update, a browser no longer shows the new page with the old styles: every page asks for its files with their version.
- Sizes follow both the width and the height of the window: every part of the first page fits on one screen, on a phone, a laptop or a large screen.
- Shorter explanations in Shop, Connect and Developer.
- The demo is marked with a small "Demo" next to the name instead of a strip across the top, and no longer has its own panel of switches.
- The demo of the shop app moved to [/app/](https://massvision.abdullatifkh.com/app/). Old links still arrive.

### Fixed
- On small phones the app could be pushed sideways, and the language button left the screen on the smallest ones.
- The demo could sell an item a moment before its weight had settled, so the label and the basket differed by a few grams.

## [2.2.0] - 2026-12-22

### Added
- **Connect your sales program.** An API for prices and products, a signed message for every sale, correction and receipt, and a page that explains three ways, the simplest being the barcode on the label. Guide: [docs/integration.md](docs/integration.md).
- **Price list file:** download, change in Excel, load again, and see every change before it is saved.
- **Sales advice:** what to buy, what runs out and when, what sells better or worse, busiest day and hours.
- **Teach the camera a new fruit:** the app says what to photograph in eight situations and checks each photo. Training runs in the browser or with one command, and the new model goes to the scale without building firmware.
- **Updates over Wi-Fi** for both boards and the model, checked with SHA-256, with a way back to the old firmware.
- **Backup and restore** of the whole shop in one file, and an automatic copy every day.
- Clear conditions for choosing a version number, with examples, and a tool that refuses a wrong one.

### Changed
- The camera's memory is divided in a new way, to make room for updates and for a model of your own.
- After an update the browser no longer mixes old and new files of the page.

**Install both boards once more with the cable** (Developer > Install) to get the new firmware. Calibration, pairing and the link between the boards are kept, and from then on updates come over Wi-Fi. A scale that stays on 2.1.0 goes on working with the new server.

## [2.1.0] - 2026-12-22

### Added
- The whole web app in Arabic, with a right-to-left layout and a button to switch.
- Developer > Install guides you through adding a scale in four steps. Links to it are in the scale list, on the Shop page and in the demo.
- Encrypted radio (AES-256-GCM) between the two boards, set up in the browser with **Link the two boards**. Boards that are not linked keep working as before.
- The README is now a complete building guide for beginners.
- This changelog, one shared version number and automatic releases.

### Changed
- The Docker files moved to `deploy/`. If you use them, run the commands there and move your `.env` with them.

### Security
- The scale now also checks the dates of the server's HTTPS certificate.

To get the new firmware, install it on both boards from Developer > Install, then link them. Calibration and pairing are kept.

## [2.0.0] - 2026-12-22

First public release: the course project rebuilt as an open-source product. Web app for the shop, server with a REST API over HTTPS, optional gateway, offline sales, installation from the browser, the dataset and an online demo.

[Unreleased]: https://github.com/Abdullatif-kh/massvision/compare/v2.2.0...HEAD
[2.2.0]: https://github.com/Abdullatif-kh/massvision/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/Abdullatif-kh/massvision/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/Abdullatif-kh/massvision/releases/tag/v2.0.0
