# Releasing Tracer Review

These steps are for the owner. Nothing here is automated, and no script in this repository creates a tag or a release.

1. On Windows, run the [PowerShell script](README.md#build-the-installer) on the commit you want to release.
2. If you have a code-signing certificate, sign the installer on your own computer and collect the files again. Otherwise say that it's unsigned.
3. Work through the [checks on a clean Windows computer](README.md#check-on-a-windows-computer).
4. Draft a release on GitHub with a `vX.Y.Z` tag on that same commit. Attach the files from `desktop/release/`, fill in the description below, and save it as a draft.

## Description template

Replace every bracket with a value you have checked.

> Tracer Review [version] for Windows x64 lets you inspect recorded synthetic investigations offline. Start with **Verified rename** and open the contract evidence. Then open **Freight conflict** to see why the same fix is withheld. The viewer can't investigate new signals or record approvals. For those, use [live demo or setup link].
>
> Tested on [Windows version and build]. Installers: [sizes], [signed by … or unsigned]. Check the download against `SHA256SUMS.txt`. If your device blocks the installer, open `Tracer-Review-replay.html` in a browser instead. Source revision [commit].

## Three-minute demo

Start the lab with the command in the [README](../README.md#try-the-demo). In a second terminal, prepare the two folders in step 3 with the commands in the [guide](../docs/GUIDE.md#declaring-that-a-renamed-field-means-the-same).

| Time | Show |
|---|---|
| 0:00–0:40 | Type `break rename_field booking-api` and open the new incident. Point out the severity, the first failed component and one cited record. |
| 0:40–1:20 | Open **Risks & checks**: the one-line edit, who it affects, what the rehearsal does and doesn't test, and how to undo it. |
| 1:20–2:00 | Open the two prepared reports side by side. One definition differs. The cause is the same, and the second one proposes no edit and asks the owner for a mapping. |
| 2:00–2:35 | Open a model run and its **AI & activity** tab: what the model chose, what came back and what the rules would have done. Say that it's a recording, how long it took, and that the [measured runs](../docs/enterprise/operations.md#with-the-model) include ties. |
| 2:35–3:00 | Record an approval on the first incident. Then show `sources_unchanged` in the output of `make browser-review`, which hashes every source file before and after the same kind of approval. Finish with the offline viewer. |
