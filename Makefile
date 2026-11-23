.PHONY: start dev db db-test migrate seed api web test lint e2e sim sim-charts desktop desktop-windows desktop-linux desktop-dev desktop-test

start:          ## run it on this computer, nothing to set: prints the address to open (scripts/start.sh)
	scripts/start.sh

dev:            ## developers: db up -> migrate -> seed -> api + web, hot reload (Ctrl-C stops both)
	scripts/dev.sh

db:             ## dev Postgres on :5432 (docker compose, else local cluster)
	scripts/dev.sh db

db-test:        ## test Postgres on :5433
	scripts/dev.sh db-test

migrate:
	uv run alembic upgrade head

seed:
	uv run python -m backend.seed

# Dev targets run with APP_ENV=dev unless the shell or .env sets it (the app
# itself defaults to prod: an unconfigured deploy fails closed).
DEV_APP_ENV = $(or $(APP_ENV),$(shell sed -n 's/^APP_ENV=//p' .env 2>/dev/null),dev)

DEV_WORKSPACE = $(or $(WORKSPACE_ROOTS),$(shell sed -n 's/^WORKSPACE_ROOTS=//p' .env 2>/dev/null),$(CURDIR)/workspace)

api:
	@mkdir -p workspace
	APP_ENV=$(DEV_APP_ENV) WORKSPACE_ROOTS=$(DEV_WORKSPACE) uv run uvicorn backend.main:app --host $${BIND_HOST:-127.0.0.1} --port 8000 --reload --reload-dir backend

web:
	cd web && npm run dev

test:
	uv run pytest -q

lint:
	uv run ruff check .

e2e:            ## real stack + browser (test db :5433, ffmpeg, web/node_modules)
	uv run pytest tests/e2e -m e2e -v

sim:            ## learning simulation, every owner x 60 rounds (test db :5433, ffmpeg; fake model)
	SIM_CHARTS=1 uv run pytest tests/sim -m sim -q -s

sim-charts:     ## same run through the CLI: report table + docs/sim/<owner>.svg
	uv run python -m tests.sim.run --owner all --rounds 60 --chart

desktop:        ## the desktop app for this computer, offered from DATA_DIR/apps/<kind>/ (desktop/)
	scripts/desktop.sh

desktop-windows: ## the Windows installer, cross-built here (x86_64-pc-windows-gnu, mingw-w64, nsis)
	scripts/desktop.sh windows

desktop-linux:  ## on Linux: AppImage + .deb
	scripts/desktop.sh linux

desktop-dev:    ## the desktop app in debug against the running dev server
	cd desktop && ([ -d node_modules ] || npm install --no-audit --no-fund) && npx tauri dev --no-watch

desktop-test:   ## the desktop app's own tests (path safety, origins, the tie)
	cd desktop/src-tauri && cargo test
