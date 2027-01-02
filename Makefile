.PHONY: images scan rehearse-production upgrade-check load lab lab-start lab-break lab-truth lab-check doctor smoke blind robust submission handover challenge-foreign setup up up-setup down run local import samples run-all test eval challenge holdout compare-model model-check model-proof browser-review validate demo lint validate-playbooks fixtures ui-fixture live live-sources live-demo stack alert

BUNDLE ?= golden_documented
API ?= http://localhost:8080/api/v1
USER_NAME ?= $(or $(SMOKE_USER),reviewer)
USER_PASS ?= $(or $(SMOKE_PASSWORD),change-me-now)

doctor:
	uv run python -m eval.doctor

smoke:
	uv run python -m eval.smoke --bundle $(BUNDLE) --user $(USER_NAME) --password $(USER_PASS)

setup:
	uv sync
	cd ui && npm ci --no-audit --no-fund

COMPOSE = docker compose $(if $(CPU),-f compose.yaml -f compose.cpu.yaml,)

up:
	mkdir -p runs/imports
	$(COMPOSE) --profile setup run --rm model-prep
	$(COMPOSE) up --build -d
	@echo "Tracer is starting at http://localhost:8080"

up-setup:
	EVAL_LOCK=false $(COMPOSE) up --build -d
	@echo "Tracer is starting at http://localhost:8080 with first-run setup. Sign in as admin."

down:
	$(COMPOSE) down

run:
	uv run python -m eval.run_bundle --api $(API) --user $(USER_NAME) --password $(USER_PASS) --bundle $(BUNDLE) $(if $(RESOURCE),--resource $(RESOURCE),)

live:
	uv run python -m eval.run_live $(SOURCES) $(ALERT)

live-sources:
	rm -rf runs/sources/zephyr-prod && mkdir -p runs/sources
	cp -r eval/cases/golden_documented runs/sources/zephyr-prod && rm runs/sources/zephyr-prod/manifest.json

live-demo: live-sources
	uv run python -m eval.run_live runs/sources eval/live_example/alert.json

demo: live-sources
	cd ui && npm run -s build
	uv run python -m eval.stack eval/live_example/alert.json --milestone $(or $(MILESTONE),2) --sources runs/sources --output runs/demo/$$(date +%Y%m%dT%H%M%S) --keep

stack: live-sources
	uv run python -m eval.stack eval/live_example/alert.json --milestone $(or $(MILESTONE),2) --sources runs/sources --output runs/stack/$$(date +%Y%m%dT%H%M%S)

lab:
	cd ui && npm run -s build
	uv run python -m eval.lab_live --milestone $(or $(MILESTONE),2) $(if $(WITH_MODEL),--model,)

lab-start:
	uv run python -m testplatform.lab start

lab-break:
	uv run python -m testplatform.lab break $(if $(FAULT),--fault $(FAULT),) $(if $(PART),--component $(PART),) $(if $(HIDE),--hide $(HIDE),)

lab-truth:
	uv run python -m testplatform.lab truth

lab-check:
	uv run python -m eval.lab --first-seed $(or $(SEED),1000)

alert:
	uv run python -m tools.send_alert $(ALERT) --api $(API)

local:
	uv run python -m eval.run_local $(BUNDLE) $(if $(RESOURCE),--resource $(RESOURCE),) $(if $(TEXT),--text "$(TEXT)",) --milestone $(or $(MILESTONE),2) $(if $(WITH_MODEL),--model local,)

import:
	uv run python -m tracer.ingest $(BUNDLE) $(OUT)

samples:
	@test -d local_samples || { echo "local_samples/ not present"; exit 1; }
	for d in local_samples/*/; do uv run python -m eval.run_local "$$d" || exit 1; done

run-all:
	uv run python -m eval.run_bundle --api $(API) --user $(USER_NAME) --password $(USER_PASS) --all

test:
	uv run pytest -q
	cd ui && npm test

eval:
	uv run python -m eval.run_eval

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	cd ui && npm run typecheck

validate-playbooks:
	uv run python -m tracer.playbooks playbooks

fixtures:
	uv run python -m eval.generator.scenarios

blind:
	uv run python -m eval.run_blind --suite bundles --database tracer_blind --output runs/blind
	uv run python -m eval.run_blind --suite folders --database tracer_blind_two --output runs/blind2
	uv run python -m eval.run_blind --suite exports --database tracer_blind_three --output runs/blind3
	uv run python -m eval.run_blind --suite handover --database tracer_blind_four --output runs/blind4
	uv run python -m eval.run_blind --suite tools --database tracer_blind_five --output runs/blind5
	uv run python -m eval.run_blind --suite kit --database tracer_blind_six --output runs/blind6
	uv run python -m eval.run_blind --suite kit2 --database tracer_blind_seven --output runs/blind7
	uv run python -m eval.run_blind --suite field --database tracer_blind_eight --output runs/blind8
	uv run python -m eval.run_blind --suite unseen --database tracer_blind_nine --output runs/blind9

robust:
	uv run python -m eval.robustness --count 240

challenge:
	uv run python -m eval.run_challenge --details

validate:
	uv run python -m eval.validate $(or $(EXPORTS),runs/submission runs/browser/exports)

browser-review:
	cd ui && npm run -s build
	uv run python -m eval.browser_review

model-check:
	uv run python -m eval.model_mode

model-proof:
	uv run python -m eval.model_proof --repeats 3

compare-model:
	uv run python -m eval.compare_model $(if $(MODEL_URL),--url $(MODEL_URL),) $(if $(MODEL),--model $(MODEL),)

holdout:
	uv run python -m eval.run_challenge --suite holdout

challenge-foreign:
	uv run python -m eval.run_challenge --foreign --details --database tracer_foreign

submission:
	uv run python -m eval.submission --milestone 1 $(if $(WITH_MODEL),--with-model,)
	uv run python -m eval.submission --milestone 2 $(if $(WITH_MODEL),--with-model,)

handover:
	uv run python -m eval.handover

ui-fixture:
	uv run python -m eval.ui_fixture

challenge-fixtures:
	uv run python -m eval.challenge.cases

RELEASE ?= release
RELEASE_IMAGES = $(foreach n,app operations database ingress model-front proxy,tracer-$(n):$(RELEASE))

images:
	docker build --target service -t tracer-app:$(RELEASE) .
	docker build --target operations -t tracer-operations:$(RELEASE) .
	docker build --target database -t tracer-database:$(RELEASE) docker/production
	docker build --target ingress -t tracer-ingress:$(RELEASE) docker/production
	docker build --target model-front -t tracer-model-front:$(RELEASE) docker/production
	docker build -t tracer-proxy:$(RELEASE) docker/proxy

scan:
	tools/scan.sh runs/production/scan $(RELEASE_IMAGES)

rehearse-production:
	uv run python -m eval.production --release $(RELEASE) --output runs/production/rehearsal.json

upgrade-check:
	uv run python -m eval.upgrade_check

load:
	uv run python -m eval.load $(SCENARIOS)
