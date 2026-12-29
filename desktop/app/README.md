# Tracer for Windows

This is the whole of Tracer as a Windows app for one person: sign-in, setup, live incidents, the code editor and decisions. It needs no Docker and no administrator rights, and once installed it works without a network. [Tracer Review](../README.md) is a different, much smaller app that only replays recorded cases.

## Use it

Extract the zip and run the installer. The last step of the installation creates the database and loads every part once, so that the first start doesn't have to. Then:

1. Create the administrator account and follow the setup. An AI model is optional: to use one, install [Ollama](https://ollama.com) and pick a model during setup, or later under **Models**. Tracer starts Ollama if it is installed but not running. You can also connect Claude, OpenAI or Ollama Cloud with an API key under **Models > Online**.
2. Add a reviewer and run the sample incident.
3. Sign in as the reviewer. Choose **Demo > Break the demo parcel hub** and watch Tracer find the cause.
4. Choose **File > Add a folder of exports** to investigate your own files. They appear under **Recorded cases**.

Everything stays in `%LOCALAPPDATA%\org.tracer.desktop`. The uninstaller asks whether to delete it. If a start fails, the `logs` folder there says why.

## How it works

The window is a small [Tauri](https://tauri.app) program. It starts `launcher.py`, which runs a private PostgreSQL and Tracer's four services on free ports of `127.0.0.1`, then shows Tracer's own page. Closing the window stops all of it.

- The page opens as soon as the database and the web service answer. The gateway, the investigation worker and the language model that masks personal data load behind it. An incident that arrives earlier waits for them.

- The page gets no access to Windows: the window has no commands for it to call, and it shows only its own address. The title bar is part of the page. Its buttons open addresses under `/window/`, which the window recognises, acts on and never opens. The list is fixed: move, minimise, maximise, close, retry a failed start, open the data folder, ask for an import folder, and break or repair the demo.
- Passwords and tokens are random for each computer and kept in the user's profile.
- The first account can only be made from the window, with a token that changes at every start and stops working once an account exists.
- An online model is off until you connect one. Its key is encrypted on your computer, and **Settings > Connections** shows and stops every outside connection.
- Investigations stay read-only, and approving still applies nothing.

It's meant for one person on one computer. For a team, use the [production setup](../../docs/enterprise/README.md).

## Build it

You need Node.js 22, [Rust](https://rustup.rs), [uv](https://docs.astral.sh/uv/) and Python 3.12. On Windows, also install the Visual Studio build tools with "Desktop development with C++". On Linux, install MinGW-w64 and NSIS and add the Rust target `x86_64-pc-windows-gnu`.

```bash
python desktop/app/build.py
```

```bash
python desktop/app/package.py
```

The first command collects Python, PostgreSQL and Tracer into `payload/`. The second builds the installer and puts it in `release/Tracer-<version>-windows.zip`. Compressing takes about 15 minutes. Nearly half of the size is the language model that masks personal data.

The installer is unsigned. To sign it, use Authenticode on your own computer and zip it again.

## Test it

```bash
node desktop/app/e2e/walk.mjs
```

On Windows, this starts the app's own database and services in a new folder and uses them in a browser: first account, setup, sample incident, a live failure, an added folder, a tested draft, a decision, and a restart. It needs the packages in `ui/` and a Playwright browser. `cargo test` in `src-tauri/` checks the window's own rules.

So far this has only been run on Linux, with the Windows programs under Wine 11, including from a folder with a space and accents in its name. The window has been tried on Linux, not on Windows. Before you hand out a build, also do this on a real Windows 10 or 11 computer:

1. Install it from the zip as a user without administrator rights, then open it from the Start menu.
2. Do the four steps under [Use it](#use-it).
3. Save a patch and an export, and open the report.
4. Close the window. Check in Task Manager that no `Tracer`, `python` or `postgres` process is left.
5. Open it again and sign in. Then uninstall it.
