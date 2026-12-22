# Changelog

One version number covers the server, the web app and the firmware of both boards. It follows [Semantic Versioning](https://semver.org):

| Number | Changes when | You have to |
|---|---|---|
| **2**.1.0 major | An older scale or server stops working with the new one, or stored data must be converted by hand | Read the notes before updating |
| 2.**1**.0 minor | Something is added, and everything old keeps working | Update when you like |
| 2.1.**0** patch | Something is repaired | Update |

New entries go under **Unreleased** until the next release. How to make a release is in [CONTRIBUTING.md](CONTRIBUTING.md#making-a-release).

## [Unreleased]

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

[Unreleased]: https://github.com/Abdullatif-kh/massvision/compare/v2.1.0...HEAD
[2.1.0]: https://github.com/Abdullatif-kh/massvision/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/Abdullatif-kh/massvision/releases/tag/v2.0.0
