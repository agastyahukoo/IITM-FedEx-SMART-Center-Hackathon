# Model manager and first-run onboarding

This section extends the architecture specification. It adds a way for an administrator to choose, download, test and activate the local model from the browser, with recommendations based on the machine. Everything in the original specification still holds: Tracer is read-only, the gateway catalogue is closed, and the worker and gateway never reach the internet.

## 1. Modes

| Mode | When | What the user sees |
| --- | --- | --- |
| Evaluation (locked) | `TRACER_EVAL_LOCK=true` and `TRACER_MODEL__DIGEST` is set. This is the default of `make up` | No onboarding. The model manager is read-only with a "Locked for evaluation" badge. Every change request is rejected by the server (HTTP 423) |
| Setup | `EVAL_LOCK=false` (`make up-setup`), or no digest is set | First sign-in as the administrator opens the onboarding wizard until it is completed |
| Offline | `TRACER_OFFLINE=true` | Downloads and catalogue search are disabled and the UI says why. Installed models can still be tested and activated |

`Settings.locked` is `eval_lock and bool(model.digest)`. A flag without a digest, or a digest without the flag, is not locked.

## 2. Roles

- `admin`: opens onboarding and the model manager, changes the model, creates the first reviewer. An administrator can start runs but cannot decide reviews.
- `reviewer`: reads the active model (header chip tooltip and a read-only page). Cannot open the manager.
- `evaluator`: unchanged.

Every state-changing request needs the session cookie, the CSRF token and the admin role (`require_admin`). Reads need only the admin role (`require_admin_reader`). The server checks the lock (`require_unlocked`, 423) and offline mode (`require_online`, 409) on every route; the UI hides controls but is never the only check.

## 3. Components

```
browser -> api (control network) -> models service (modelctl network) -> ollama
                                         |                                 |
                                         +--- fetch network ---> proxy <---+--> internet allowlist
```

- `tracer-models` (`tracer/manager`, port 8090) is a small FastAPI service. Every route needs the `x-tracer-internal` token that only the api and this service hold. It has GPU access with the `utility` capability only, so `nvidia-smi` works but no compute is possible. It mounts the Ollama volume read-only to measure free disk.
- The api proxies a fixed list of routes for admin sessions (`tracer/api/routes_models.py`). It has no network path to ollama.
- `proxy` is tinyproxy with `FilterDefaultDeny Yes` and a hostname allowlist (`docker/proxy/allowlist.txt`): the Ollama registry and its blob host, `huggingface.co`, `*.hf.co` and the Hugging Face CDN. Only `ollama` has `HTTPS_PROXY`. The models service uses an explicit `manager.search_proxy` setting for catalogue-search metadata only.
- The worker and gateway are on internal networks that contain neither the proxy nor an open network. `tests/test_compose.py` asserts this, and that only ollama sets a proxy variable.

## 4. Hardware probe

`GET /hardware` reports CPU model and cores, total and free RAM, free disk on the model volume, and GPUs from `nvidia-smi --query-gpu=name,memory.total,memory.free`. Statuses: `nvidia`, `none`, `driver_unavailable`, `apple_silicon`, `arm_no_gpu`, `unreadable`, each with a plain-language note. Parsing is tested against recorded outputs (`tests/data/nvidia_smi_outputs.json`), including no GPU, a missing driver, two GPUs and names containing commas.

## 5. Catalogue and fit

`config/model_catalog.toml` lists name, family, parameters, quantisation, download size, context length, licence and licence link, a quality score, KV-cache cost per token, minimum and recommended memory, structured-output support and notes. It is validated at start (`tracer/manager/catalog.py`). Every licence is shown in the UI.

Fit estimate: `size * 1.2 + kv_cache(num_ctx)`.

| Result | Rule |
| --- | --- |
| Runs on GPU | estimate fits the free VRAM of the best GPU |
| Runs on CPU, slower | estimate fits free RAM |
| Won't fit | neither |

A model also needs `size * 1.05` of free disk to be offered for download. Each result carries a one-line explanation. Models are ranked by fit, then quality, then size. The three onboarding cards are the top fit ("Best for this machine"), the smaller fitting model ("Faster") and the higher-quality fitting model ("Higher quality").

## 6. Browse (Advanced)

Off by default. Searches the public Ollama library and Hugging Face GGUF repositories. Hugging Face models are pulled through ollama as `hf.co/<repo>:<quant>`. Every result is labelled "Not verified by Tracer", has no licence data and must pass verification like any other model. Disabled when offline.

## 7. Download

`POST /downloads` starts one pull through the ollama API. Progress streams over Server-Sent Events (`GET /downloads/{id}/events`): bytes, percent, smoothed speed, time left. Only one download runs at a time. `POST /downloads/{id}/cancel` stops it. Progress is held by the models service, so a reload resumes by reading `GET /downloads`.

## 8. Verification and activation

`POST /verifications` runs three checks and records the result with the model digest (`model_verifications`, immutable):

1. The model responds to a prompt.
2. A structured-output request returns JSON that validates against Tracer's diagnostician schema.
3. The digest and the Ollama version are recorded. Tokens per second are measured from the structured call.

`POST /active` is refused (409) unless the latest verification for that exact name and current digest passed. A re-pulled model with a new digest must be tested again. The active model cannot be deleted.

Activation inserts an immutable `model_profiles` row (name, digest, Ollama version, speed, family, licence, verifier) and moves the `active_model` pointer. The worker reads the active profile when it claims a run, pins it to `runs.model_profile_id`, and records the exact model name, digest and Ollama version in the run declaration as before. Changing the active model never affects a run that already started. If the digest ollama reports no longer matches the profile, the run is degraded instead of using an unrecorded model.

Optional sample run: the model card and the last onboarding step queue the golden sample incident through the normal run path. Tracer does not compare the answer with the expected one from product code; expected answers stay in `eval/answers` and `make eval`.

## 9. Onboarding wizard

Seven steps: Welcome (with administrator sign-in), System check, Choose a model, Download, Verify, Create the first reviewer, Done. One decision per step, a step indicator, Back and Continue. Progress is stored in `setup_state`, so a refresh resumes at the same step, and a running download is picked up again. `GET /setup/status` is public and returns `eval_locked`, `offline` and `needs_setup`. Completion (`POST /setup/complete`) needs an active model.

## 10. Settings > Models

Active-model card (name, short digest, speed, verified date, licence) and tabs Installed, Recommended and Browse. Cards show a monogram tile (letter and family colour, no logos), fit badge, size, licence and the actions Download, Test, Set active and Delete (with confirmation). Loading, empty, error, offline and locked states are all designed. The header chip shows the active model to everyone and links admins to the manager.

## 11. Accessibility

Native radios for the model choice, Radix primitives for dialogs, tabs, switch and progress, visible focus rings, focus moved to each step heading, status always shown as icon plus text, `prefers-reduced-motion` respected. Checked at 1366x768 and 390x844 in the Playwright tests.

## 12. Tests

- Python: `test_manager_probe`, `test_manager_fit`, `test_manager_catalog`, `test_manager_service`, `test_api_models` (admin-only, CSRF, lock, offline, proxy and SSE relay, setup flow), `test_model_profiles` (worker reads and pins the active profile), `test_compose` (network isolation).
- Browser (`ui/e2e`, `npm run e2e`): complete onboarding against a fake model service, refresh and resume, failed verification, set a model active from the manager, delete, browse, offline, reviewer read-only, and the locked view including server-side 423 on every change.

## 12.1 Known limits

- The proxy allowlist includes the blob and CDN hosts the registries redirect to. They could not be tested from the build environment and may need adjusting; the UI reports a refused download with a plain message.
- The GPU probe, ollama, the proxy and Docker Compose were not run during development.
