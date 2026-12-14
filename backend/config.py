"""Runtime configuration (pydantic-settings; env vars and `.env`)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO = Path(__file__).resolve().parent.parent


def default_data_dir() -> Path:
    """Where files live when ``DATA_DIR`` is not set: the repo's ``data/`` for an
    install that already keeps files there (nothing is moved), else this
    computer's usual place for an app's own files, outside the code."""
    legacy = REPO / "data"
    try:
        if legacy.is_dir() and any(legacy.iterdir()):
            return legacy
    except OSError:
        pass
    return app_data_dir()


def app_data_dir() -> Path:
    """This computer's usual place for an app's own files, outside the code."""
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "second-self"
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "second-self"
    return Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "second-self"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://sn:sn@localhost:5432/second_nature"

    # LLM defaults. A tenant's `settings.llm` + `secrets.llm_api_key` override
    # these per tenant (see backend/llm.py:get_llm). APP_ENV=test forces "fake".
    llm_provider: Literal["fake", "openai_compat"] = "fake"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""

    # Fail closed: an unset APP_ENV is production (a server: sign-in by email).
    # "local" is a person's own install on this computer or network
    # (scripts/start.sh): name-only start on this computer, links for everyone
    # else, none of dev's shortcuts. `make dev` sets "dev"; the test suite "test".
    app_env: Literal["dev", "test", "local", "prod"] = "prod"
    # Allow a tenant's LLM base_url to point at loopback/private hosts (local
    # model servers). Unset: on in dev/test, off in prod. Link-local/metadata
    # addresses stay refused either way.
    allow_local_llm: bool | None = None
    # Let the owner run a model through a vendor's official CLI that the
    # OPERATOR installed and signed into with their own plan (backend/llm_cli/).
    # The login belongs to the machine, not to a tenant. Unset: on in dev/test,
    # off in prod. PLAN_CLI_TIMEOUT bounds one call (seconds).
    allow_plan_cli: bool | None = None
    plan_cli_timeout: int = 180
    # Name-only start: a person on THIS machine (loopback) creates the workspace
    # with a name alone; the sign-in address is generated. Only ever on in
    # dev/test/local (0 turns it off there); in prod signup always needs an email.
    local_owner: bool | None = None
    # Local display names for the plumbing demo workspace (backend/seed.py).
    # Empty = the generic defaults. Read when the tenant is first created.
    plumbing_org: str = ""
    plumbing_owner: str = ""
    # Where files are kept (one folder per workspace). Unset: see default_data_dir.
    # Always held as an absolute path. One line in .env moves it: DATA_DIR=/path.
    data_dir: str = Field(default="", validate_default=True)
    # Where stored files live (backend/storage.py). "local" = DATA_DIR/<tenant>/.
    storage: Literal["local"] = "local"
    worker_inline: bool = True
    # Tasks the worker runs at once (each on its own thread and connection).
    # Steps of one plan still go one at a time, in order.
    worker_concurrency: int = 3
    stale_minutes: int = 10
    # Gateway stays off the public internet unless deliberately changed.
    bind_host: str = "127.0.0.1"
    # The port the server itself listens on (scripts/start.sh); links name it
    # when they follow where it runs (backend/reach.py).
    port: int = 8000
    # Reverse proxies in front of the server (comma-separated IPs or CIDRs, e.g. the
    # compose network the TLS proxy sits on). Only these, and loopback, are trusted
    # to say who is asking in ``X-Forwarded-For``; anyone else's header is ignored.
    trusted_proxies: str = ""
    public_url: str = "http://localhost:5173"
    # The same web app by this machine's numeric network address, when
    # PUBLIC_URL is a network name (<name>.local). Join links use it: many
    # devices cannot look up a .local name, and every device can open a number.
    public_url_address: str = ""

    session_ttl_days: int = 30
    magic_link_ttl_minutes: int = 15
    # Join links (backend/auth.py): an owner's invite for a new member, and a
    # person's own link that signs their account in on another device. Both
    # are single use. PUBLIC_URL must be an address the other device can reach.
    invite_ttl_days: int = 7
    device_link_ttl_minutes: int = 15
    # The desktop app (backend/desktop_app.py): how long the tie a download
    # carries stays usable (single use). Builds live in DATA_DIR/apps/<kind>/.
    app_tie_minutes: int = 60
    # Sign-in link delivery (backend/auth_delivery.py). No SMTP_URL = the link
    # is logged. smtp://user:pass@host:587 (STARTTLS) or smtps://…:465.
    smtp_url: str = ""
    smtp_from: str = ""
    # 1 = also send the link to the person's linked Telegram chat / iMessage handle.
    magic_link_via_channel: bool = False
    # Shown on the sign-in page and its link preview ("Sign in to <name>").
    instance_name: str = ""
    # Serve the built web app (web/dist) from the API process when present.
    web_dist: str = "web/dist"

    # Dropped files (POST /api/files/upload): per request, per file, whole request.
    upload_max_files: int = 500
    upload_max_file_mb: int = 200
    upload_max_total_mb: int = 1000
    # Linked folders (backend/folder_links.py): files one linked folder may hold
    # here, and MB in all. A file is capped at UPLOAD_MAX_FILE_MB; one pass brings
    # in at most UPLOAD_MAX_FILES files / UPLOAD_MAX_TOTAL_MB, the rest next pass.
    link_max_files: int = 5000
    link_max_total_mb: int = 5000
    # Git sources (backend/git_sources.py): a repository the host pulls itself,
    # when added and then when work in its project starts (never on a clock).
    # One fetch is cut off after GIT_TIMEOUT_S or once its clone passes
    # GIT_MAX_MB. Same file limits as a linked folder.
    git_timeout_s: int = 300
    git_max_mb: int = 1000
    # Server folders a workspace may link (read-only), comma-separated absolute paths.
    # Empty = the "point at a folder" door is closed. `make dev` sets ./workspace.
    workspace_roots: str = ""
    workspace_scan_max_files: int = 5000
    workspace_scan_max_depth: int = 8
    workspace_read_max_kb: int = 256

    # Talk to the queue (docs/voice.md). Speech-to-text through an OpenAI-
    # compatible transcription endpoint ({STT_BASE_URL}/audio/transcriptions);
    # unset = the browser's own recognition. Same URL rules as LLM endpoints
    # (ALLOW_LOCAL_LLM admits a local speech server). Audio is never stored.
    stt_base_url: str = ""
    stt_model: str = ""
    stt_api_key: str = ""
    stt_max_mb: int = 25
    stt_timeout_s: float = 30.0
    # Bound on one routing call to the copilot_ai model (it must feel instant).
    copilot_timeout_s: float = 8.0

    @field_validator("data_dir", mode="after")
    @classmethod
    def _data_dir(cls, v: str) -> str:
        path = Path(v.strip()).expanduser() if v.strip() else default_data_dir()
        return str(path.resolve())

    @field_validator("worker_concurrency", mode="after")
    @classmethod
    def _at_least_one(cls, v: int) -> int:
        return max(1, v)

    @property
    def is_dev(self) -> bool:
        return self.app_env in ("dev", "test")

    @property
    def is_own_computer(self) -> bool:
        """dev, test, or a person's own install: the operator is the person at it."""
        return self.app_env != "prod"

    @property
    def local_llm_allowed(self) -> bool:
        return self.is_own_computer if self.allow_local_llm is None else self.allow_local_llm

    @property
    def plan_cli_allowed(self) -> bool:
        return self.is_own_computer if self.allow_plan_cli is None else self.allow_plan_cli

    @property
    def local_owner_allowed(self) -> bool:
        return self.is_own_computer and self.local_owner is not False

    @property
    def trusted_proxy_list(self) -> list[str]:
        return [p.strip() for p in self.trusted_proxies.split(",") if p.strip()]

    @property
    def workspace_root_list(self) -> list[str]:
        return [p.strip() for p in self.workspace_roots.split(",") if p.strip()]


settings = Settings()
