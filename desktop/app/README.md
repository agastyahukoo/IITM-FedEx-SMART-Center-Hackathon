# Tracer for the desktop

This is the whole of Tracer as an app for one person, on Windows 10 or 11 and on Macs with Apple silicon and macOS 12 or later: sign-in, setup, live incidents, the code editor and decisions. It needs no Docker and no administrator rights, and once installed it works without a network. [Tracer Review](../README.md) is a different, much smaller app that only replays recorded cases.

## Use it

On Windows, extract the zip and run the installer. Its last step creates the database and loads every part once, so that the first start doesn't have to. On a Mac, open the disk image, drag Tracer to Applications and follow `README.txt` for the first start. Then:

1. Create the administrator account and choose an AI, or **Rules only**. The [guide](../../docs/GUIDE.md#choosing-an-ai) compares the choices. [Ollama](https://ollama.com), which downloads and runs models, is part of the app.
2. Add a reviewer and run the sample incident.
3. Sign in as the reviewer. Click your name at the bottom left, choose **Break the demo parcel hub** (on a Mac it is in the **Demo** menu) and watch Tracer find the cause.
4. Choose **Add a folder of exports** in the same menu (on a Mac in the **File** menu) to investigate your own files. They appear under **Recorded cases**.

Everything stays in `%LOCALAPPDATA%\org.tracer.desktop` on Windows and in `~/Library/Application Support/org.tracer.desktop` on a Mac. The Windows uninstaller asks whether to delete it. If a start fails, the `logs` folder there says why.

## How it works

The window is a small [Tauri](https://tauri.app) program. It starts `launcher.py`, which runs a private PostgreSQL and Tracer's four services on free ports of `127.0.0.1`, then shows Tracer's own page. Closing the window, or quitting on a Mac, stops all of it.

- The page opens as soon as the database and the web service answer. The gateway, the investigation worker and the language model that masks personal data load behind it. An incident that arrives earlier waits for them.

- The window is small during setup and grows once when you enter the app. On a Mac it has the usual buttons and a menu bar. On Windows the buttons to minimise, maximise and close sit in the top row of the page.
- The page gets no access to the computer: the window has no commands for it to call, and it shows only its own address. Its buttons open addresses under `/window/`, which the window recognises, acts on and never opens. The list is fixed: move, minimise, maximise, close, retry a failed start, open the data folder, ask for an import folder, break or repair the demo, resize the interface, and show a notification. A link never opens a second window.
- Ollama comes with the app. If you have installed your own, Tracer uses that one instead, with the models it already holds. On Windows the app's copy reaches graphics cards through Vulkan. Ollama's CUDA files, which are faster on NVIDIA cards, add 1.8 GB, so they are left out. To get them, install Ollama from its site.
- Notifications come from Windows or macOS itself. The page asks for them through the same kind of address, with a title and one line of text.
- Passwords and tokens are random for each computer and kept in the user's profile.
- The first account can only be made from the window, with a token that changes at every start and stops working once an account exists.
- An online model is off until you connect one. Its key is encrypted on your computer, and **Settings > Network** shows and stops every outside connection.
- Investigations stay read-only, and approving still applies nothing.

It's meant for one person on one computer. For a team, use the [production setup](../../docs/enterprise/README.md).

## Build it

You need Node.js 22, [Rust](https://rustup.rs), [uv](https://docs.astral.sh/uv/) and Python 3.12. On Windows, also install the Visual Studio build tools with "Desktop development with C++". To build the Windows app on Linux, install MinGW-w64 and NSIS and add the Rust target `x86_64-pc-windows-gnu`. The Mac app needs a Mac with Apple silicon and the Xcode command line tools.

```bash
python desktop/app/build.py --for windows
```

```bash
python desktop/app/package.py
```

For the Mac, use `--for macos` in the first command. The first command collects Python, PostgreSQL and Tracer into `payload/`. The second builds the installer, or the Mac app in a disk image, and puts it in `release/Tracer-<version>-<system>.zip`. Compressing takes about 15 minutes. Nearly half of the size is the language model that masks personal data.

The **desktop app** workflow builds both on GitHub. It only starts by hand, because it uses your Actions minutes.

The Windows installer is unsigned. To sign it, use Authenticode on your own computer and zip it again. The Mac app is signed for the computer that runs it only, so macOS asks before the first start. With an Apple Developer ID, set `TRACER_SIGNING_IDENTITY` before packaging, then notarise the disk image with `xcrun notarytool`.

## Test it

```bash
node desktop/app/e2e/walk.mjs
```

On Windows or a Mac, this starts the app's own database and services in a new folder and uses them in a browser: first account, setup, sample incident, a live failure, an added folder, a tested draft, a decision, and a restart. It needs the packages in `ui/` and a Playwright browser. `cargo test` in `src-tauri/` checks the window's own rules.

The walk passes on Linux, and with the Windows programs under Wine 11. Nobody has run it on a real Windows computer or a Mac yet. The window has been tried on Linux, not on Windows or a Mac: for the Mac, its code was only checked by the compiler and its files were collected, and nobody has built or opened the app. Before you hand out a build, also do this on a real Windows 10 or 11 computer, and the same on a Mac:

1. Install it from the zip as a user without administrator rights, then open it from the Start menu.
2. Do the four steps under [Use it](#use-it).
3. Save a patch and an export, and open the report.
4. Close the window. Check in Task Manager that no `Tracer`, `python` or `postgres` process is left.
5. Open it again and sign in. Then uninstall it.
