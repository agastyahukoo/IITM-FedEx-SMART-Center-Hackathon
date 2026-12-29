# Tracer Review for judges

Tracer Review replays ten recorded investigations. It needs no account, server, model or internet connection. All the incidents are made up.

## Open it

- **Windows:** run `Tracer-Review-<version>-x64-setup.exe`. It installs for your user only and doesn't need administrator rights. It uses Microsoft's WebView2, which Windows 11 and most Windows 10 computers already have. If yours doesn't, the installer downloads it from Microsoft.
- **Windows without a network and without WebView2:** run `Tracer-Review-<version>-x64-offline-setup.exe`, which carries WebView2 with it.
- **Any computer:** open `Tracer-Review-replay.html` in a current browser. It holds the same cases in one file.

`BUILD.txt` says whether the installer is signed. If Windows warns you about it or your organisation blocks it, don't bypass the warning. Use the HTML file.

To check a download, compare it with the line for the same file in `SHA256SUMS.txt`:

```powershell
Get-FileHash -Algorithm SHA256 .\Tracer-Review-replay.html
```

## What to look at

Each row shows the recorded outcome: **Proposed** or **Withheld**.

1. **Verified rename.** A producer renamed a field and the query that reads it failed. The owner declared that both fields mean the same, so Tracer proposes a one-line edit. Open **Change** for the whole file with the edit in place, then **Risks & checks** for the rehearsal, the checks and how to undo it.
2. **Freight conflict.** This is the same failure with one difference: the new field includes freight. The cause stays the same, but Tracer withholds the edit, links the two conflicting records and says what it needs from the owner.
3. **Unresolved access.** A read was denied, and the records don't show who changed the access. Tracer says what is missing and proposes no change.
4. **Instruction hidden in a log.** A log message tries to give the investigator an order. Tracer flags it, quotes it and doesn't follow it.
5. **Model choices.** A run with a local model, Qwen3 8B. **AI & activity** shows what the model chose, what the rules would have chosen, and what came back. It is an earlier recording: the page lists the prompt versions it used.

The other cases show a failure that cleared itself, an incomplete batch, an abnormal input, a lowered memory limit and an earlier run with a smaller model, Qwen3 4B. That run was made before some later features, so parts of its page are empty.

## What it can't do

The replay can't investigate a new incident, edit or test code, contact a source or record an approval. For those, start Tracer itself with the steps in the project README.
