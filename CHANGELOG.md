# Changes

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- **AI of your choice.** llama.cpp, vLLM, LM Studio and other servers that speak the OpenAI chat format, and your own Claude Code or Codex, next to Ollama and API keys. Docker files start llama.cpp and vLLM.
- **Leads.** Where the rules find no cause, a model can suggest what to look at next, with the records behind it.
- **Questions.** Ask about an incident and get a reply that cites its records. Without a model, Tracer finds the closest records.
- **Allowed domains.** Administrators choose which hosts Tracer may reach. Everything else is refused.
- **Notifications** to Slack, Microsoft Teams and signed webhooks.
- **Connected tools.** Personal read-only tokens and a Model Context Protocol address for coding assistants.
- **Ollama is part of the desktop app**, so a model can be downloaded and run without installing anything else.
- **Eject** gives the memory of a loaded model back.
- **Notifications from Windows and macOS** when a report is ready or a model has arrived.
- **Appearance:** accent colour, background, interface size, text size, corners and animations.
- **Setup demo** shows the first setup again without changing anything.
- **A Mac app**, with its own title bar and menus, next to the Windows app. It has to be built on a Mac.
- Learning of the days and hours on which a job runs.
- Several copies of the API can share one database.
- Licence, security policy, contribution guide, and forms for issues and pull requests.

### Changed

- A new look: black and dark grey, one typeface, and one blue for the chosen place and the main button. Each page has one top row with its name and its buttons. In the Windows app, minimise, maximise and close are part of that row, and the File and Demo menus moved under your name at the bottom left.
- The sidebar lists recent incidents and folds to a strip of icons with Ctrl+B. On a Mac, ⌘B hides it.
- The first start opens with an animated welcome.
- One setup window takes you from the first account to an AI and a reviewer, and then opens the app.
- The model page works like a store: search, get, use. The search has filters for the library, the size and what runs on this computer, and shows each model's versions beside the list.
- Claude and OpenAI are one entry each, with your own plan or an API key.
- The incident page shows the cause, the change and what to settle first. Everything else is one step away.
- The model is asked only where the rules leave something open, so most runs no longer wait for it.
- Tracer checks a job's own changes, its retries and its schedule before it blames the input.
- Exports in the native format of the BigQuery Jobs API, `.conf.before` files and dbt results inside an Airflow task are understood.
- An edited query shows whether it returns more rows or fewer, and a memory failure is linked to the changed setting.

### Fixed

- The account that ran a BigQuery job was dropped.
- A role removed on a whole project was not tied to a denial on a table inside it.
- A retry that wrote the rows of a failed attempt again was missed when the failed attempt came first.
- "No incident" was possible although the records showed a large drop or logged errors.
- The incident page was wider than a phone.
- Shift and a click on a link opened a second window of the app.
- The size of each model version in the Ollama library was missing.
- A failure on one screen no longer leaves the window empty.

## 1.0.0

The first release: the five stages, nine failure types, the review page, the production profile, the Windows app and the offline viewer.
