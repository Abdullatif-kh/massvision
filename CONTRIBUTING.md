# Contributing

Thank you for looking here. Every improvement is welcome: a corrected sentence, a translation, photos of a new fruit, a different case, or a question that shows us where the guide is unclear. You do not need the hardware for most of it.

## Where to start

- **Ask or report:** [open an issue](https://github.com/Abdullatif-kh/massvision/issues). For a problem with a scale, add the text from **Developer > Logs**, without your Wi-Fi name.
- **Try it on your hardware:** tell us which boards you used and what was different.
- **Recommendations:** the list in the [README](README.md#recommendations) is our own list of what is worth doing next.
- **Another language:** the Arabic texts are one list in [`web/js/i18n.js`](web/js/i18n.js). A new language is a list like it.

For something large, open an issue first, so that nobody works for nothing.

## Run it

```bash
cd backend
pip install -r requirements-dev.txt
python -m uvicorn app.main:app --port 8000
```

`http://localhost:8000` is the app, and `http://localhost:8000/?demo` the simulated scale. The web app is plain JavaScript without a build step: edit a file and reload.

The website is in `site/`. `python tools/build_site.py --serve` puts it together and shows it on `http://localhost:8090`. Each page is written once for both languages, as `[[English||Arabic]]`.

## Send a change

1. Fork the repository and create a branch: `git switch -c short-name-of-the-change`.
2. Change one thing per pull request.
3. Run the checks:

   ```bash
   cd backend && python -m pytest && cd ..
   python tools/version.py
   ```

4. Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md). Leave the version number alone: it changes only with a release. The pull request asks which number your change would need, and [VERSIONING.md](VERSIONING.md) has the conditions with examples.
5. Open the pull request and say what changes for the person using it. For the app, add a screenshot. For firmware, say whether you ran it on a real board.

GitHub runs the same checks, plus the tests on Postgres, a Docker start and the test of the encrypted radio link.

Three things to keep in mind: new text on a page needs its Arabic line in `i18n.js`; `secure_link.h` exists twice, once for each board, and both copies must be identical; and never commit Wi-Fi names, passwords, tokens or photos with people in them.

## Making a release

For maintainers. [VERSIONING.md](VERSIONING.md) says which number is right.

1. `python tools/version.py minor` (or `patch`, or `major`) writes the next number into the server and both firmwares. The steps below take 2.2.0 as the example.
2. The firmware carries the number too, so build both boards ([from source](docs/install.md#from-source)) and copy the files to `web/firmware/`.
3. In `CHANGELOG.md`, rename **Unreleased** to `[2.2.0] - date`, add a new empty **Unreleased**, and update the links at the bottom.
4. `python tools/version.py` must say "everything agrees". Commit and push.
5. `git tag v2.2.0 && git push origin v2.2.0`. GitHub then publishes the release with the notes from the changelog and the firmware files.
