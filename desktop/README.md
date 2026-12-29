# Tracer Review for Windows

An optional viewer that replays recorded investigations without a network. It uses the review page in `ui/` as it is, so a change to that page also reaches the viewer. You don't need anything in this folder to work on Tracer.

## Work on it

Install Node.js 22, then run these from the repository root. They need no Rust.

```bash
npm ci --prefix ui
```

```bash
npm ci --prefix desktop
```

```bash
npm run dev --prefix desktop
```

```bash
npm run test --prefix desktop
```

The tests check the case library, build the window and the single HTML file, and open every case in a browser. They fail if the page asks for anything outside itself, or if an approval gets through.

## Build the installer

On Windows 10 or 11, install Node.js 22, [Rust](https://rustup.rs) and the Visual Studio build tools with "Desktop development with C++". Then run:

```powershell
./desktop/scripts/build-windows.ps1 -InstallBrowser
```

The **windows viewer** workflow runs the same script on GitHub. It only starts by hand, because it uses your Actions minutes. The files are written to `desktop/release/`:

| File | What it is |
|---|---|
| `Tracer-Review-<version>-x64-setup.exe` | the installer, about 2 MB; it downloads Microsoft's WebView2 only if the computer lacks it |
| `Tracer-Review-<version>-x64-offline-setup.exe` | the same app with WebView2 inside, about 290 MB, for computers without it and without a network |
| `Tracer-Review-replay.html` | the same cases in one file, for any browser |
| `BUILD.txt` | version, source revision and whether the installers are signed |
| `JUDGES.md` | how to open it and what to look at |
| `SHA256SUMS.txt` | checksums of the files above |

The workflow has no signing keys, so its installers are unsigned. To sign them, sign the files in `desktop/installers/` with Authenticode on your own computer. Then run `node desktop/scripts/collect-release.mjs` again so that the checksums and `BUILD.txt` match the signed files.

You can also build a trial copy on Linux with Rust, MinGW-w64 and NSIS. It uses a different compiler, so build the copy you hand out on Windows:

```bash
npm run build:ui --prefix desktop && node desktop/scripts/build-installers.mjs x86_64-pc-windows-gnu
```

## Link to a live Tracer

Set `TRACER_LIVE_ORIGIN` while building, for example to `https://tracer.example.com`. The viewer then shows **Open live Tracer**, which opens that one address in the browser. The address has to be HTTPS with a host name, not an IP address, and no path or user name. It is fixed at build time and can't come from a case. Without it, the button isn't shown.

## Record the cases again

This needs the Python setup and a disposable PostgreSQL server, like the tests.

```bash
uv run python -m eval.replay_library
```

The **Model choices** case is kept as it is, because it needs a verified local model. To record it again, add `--model`.

`cases/index.json` holds the schema version, source commit, model and checksum for every case. `npm run verify:cases --prefix desktop` refuses a library with a changed file, a missing citation, an edit on withheld advice, or anything that looks like a secret.

## How it stays offline

- The page answers its own requests from the recorded cases. Every other request, socket, window and link is refused in the page.
- The content security policy allows no outside address, and the window can't leave its own page, open another or download a file.
- The native side has two commands: one says whether a live address was built in, and the other opens it. There is no file, shell or HTTP access.

## Check on a Windows computer

A build isn't ready to hand out until someone has done this on a clean Windows 10 or 11 computer with the network off:

1. Compare the checksum, install without administrator rights, and start it from the Start menu.
2. Open all ten cases and every tab. The **Offline replay** strip stays visible.
3. Resize the window, set display scaling to 150% and 200%, and use the keyboard only.
4. Watch the app in Resource Monitor and confirm that it makes no connection to another computer.
5. Uninstall it, and confirm that the app and its Start menu entry are gone.
