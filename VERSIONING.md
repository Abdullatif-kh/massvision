# Which version number is right?

MassVision follows the worldwide standard, [Semantic Versioning 2.0.0](https://semver.org). A version has three numbers, `MAJOR.MINOR.PATCH`, and the change decides which one goes up. How much work it was does not matter.

## The three questions

Look at everything that changed since the last release and ask in this order. **Stop at the first yes.**

| | Question | If yes | From 2.1.4 to |
|---|---|---|---|
| 1 | Does something that worked before stop working, or must the user do something by hand to keep it working? | **MAJOR** | `3.0.0` |
| 2 | Can people do something new, or is something marked as going away? | **MINOR** | `2.2.0` |
| 3 | Is something repaired, faster or clearer, with nothing new to learn? | **PATCH** | `2.1.5` |
| | None of them: only documentation, tests or comments | No release needed | `2.1.4` |

One release has one number, and the biggest change in it decides. Ten repairs and one new feature are a MINOR.

## What counts as "worked before"

These are the promises MassVision makes. Breaking any of them is a MAJOR:

- **Scale and server:** the requests under `/api/device/` and `/api/gateway/`. A scale with older firmware must go on selling with a newer server of the same MAJOR.
- **The two boards:** the radio messages between the camera board and the scale board.
- **The REST API** the web app and other programs use.
- **Stored data:** the database, and the calibration and pairing in the scale. A new table or column that is added automatically is fine. Data that must be converted by hand is not.
- **The wiring:** the pins in the wiring diagram.
- **Settings:** the names of the `MASSVISION_…` variables and their meaning.

Everything else is internal and may change in any version: the layout of the pages, the folders of this repository, function names.

## Examples from this project

| Change | Number |
|---|---|
| The screen's CS wire moves from GPIO 27 to GPIO 14 | MAJOR |
| An API field is renamed from `weight_g` to `weight` | MAJOR |
| Boards that are not linked are refused from now on | MAJOR |
| Linking becomes possible, and boards that are not linked keep working | MINOR |
| The app gets a third language | MINOR |
| The model learns lemons, and knows the other products as well as before | MINOR |
| A retrained model with the same products and fewer mistakes | PATCH |
| The total was rounded wrongly | PATCH |
| A security hole is closed and nothing else changes | PATCH |
| A spelling mistake in the README | No release |

## Rules that always apply

1. A number goes up **by one**, and the numbers to its right return to zero: after `2.1.4` comes `2.1.5`, `2.2.0` or `3.0.0`, never `2.4.0`.
2. They are whole numbers, not decimals: after `2.9.0` comes `2.10.0`.
3. **A published version is never changed.** If it has a mistake, publish the next PATCH.
4. The server, the app and both firmwares carry the same number, even if only one of them changed.
5. Every version has an entry in [CHANGELOG.md](CHANGELOG.md). A MAJOR also says what the user must do.
6. **Not sure between two?** Take the bigger one. A number that is too big costs nothing, one that is too small breaks somebody's scale.

## Test versions

To let others try something before it is finished, add `-rc.1` ("release candidate") to the number it will have: `2.2.0-rc.1`, then `2.2.0-rc.2`, and finally `2.2.0`. GitHub marks these as pre-releases.

## If you develop your own version

- **You send the change to us** (a pull request): do not touch the number. Say in the pull request which question you answered with yes. We set the number when we release.
- **You publish your own edition:** take the number your change would get, and add your name: `2.2.0-sara.1`, then `2.2.0-sara.2`. Everyone sees what it is based on, and it can never be confused with an official version.
- **It has become a different product:** give it its own name and start at `1.0.0`. The MIT license allows it. Keep the license text.

## Let the tool do it

```bash
python tools/version.py patch           # 2.1.4 -> 2.1.5
python tools/version.py minor           # 2.1.4 -> 2.2.0
python tools/version.py major           # 2.1.4 -> 3.0.0
python tools/version.py 2.2.0-rc.1      # a test version
python tools/version.py                 # check that every file agrees
```

It writes the number everywhere and refuses one that breaks the rules above. GitHub runs the check on every change. The remaining steps are in [Making a release](CONTRIBUTING.md#making-a-release).
