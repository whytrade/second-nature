"""/api/settings/plans — Log in to a plan, from the machine the app runs on.

* ``GET /settings/plans`` → ``{here, plans: [{key, provider, state, link,
  models}]}`` (``llm_cli.login.plans`` + ``key_signin.rows``). Owner only,
  ``ALLOW_PLAN_CLI`` on. Polled by the page (no streaming) and cheap: the
  clients' own local login checks (cached), any sign-in under way and the
  workspace's own settings; never a model call. Asking keeps a sign-in under
  way alive (``login.ABANDON_S``).
* ``POST /settings/plans/{key}/login`` → the same, after starting Log in for
  that client (set up when missing → its own sign-in → one check call). Only
  from the machine the server runs on (``auth.is_this_machine``, the rule the
  name-only start uses): the client's sign-in opens that machine's browser.
  Elsewhere ``here`` is false, Log in is refused and ``link`` is never sent.
  For a sign-in for a key (``key_signin``) the answer also carries ``go``: the
  provider's authorize page, where the browser goes next.
* ``GET /settings/plans/{key}/callback?code&state`` — where that provider
  sends the browser back. The key is stored and the workspace switched
  (``key_signin.complete``); then 303 to Connections (or onboarding). A
  sign-in that does not match this session, was used or expired changes
  nothing: the row stays Log in.
* When the check answers, the workspace that pressed Log in is switched to
  that plan with its strongest listed model (``provider: cli``), and the check
  is recorded as ``connection_test`` (plan, cost 0).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import db, key_signin, llm_cli
from ..auth import current_session, is_this_machine, token_from_request
from ..llm import record_usage
from ..llm_cli import login
from ..session import Session
from .settings import TEST_APP, plan_gate, save_llm_settings

log = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["settings"])


def _view(request: Request, session: Session) -> dict:
    here = is_this_machine(request)
    rows = login.plans() + key_signin.rows(session)
    if not here:
        for r in rows:
            r["link"] = None
    return {"here": here, "plans": rows}


def _saver(session: Session) -> login.OnAnswer:
    def save(key: str, model: str, result) -> None:
        with db.tenant_conn(session) as conn:
            save_llm_settings(conn, {"provider": "cli", "cli": key, "default_model": model})
            if result is not None:
                record_usage(conn, TEST_APP, result)

    return save


@router.get("/plans")
def get_plans(request: Request, session: Session = Depends(current_session)) -> dict:
    plan_gate(session)
    login.touch()
    return _view(request, session)


@router.post("/plans/{key}/login")
def post_login(key: str, request: Request, session: Session = Depends(current_session)) -> dict:
    plan_gate(session)
    by_key = key in key_signin.providers()
    if key not in llm_cli.ADAPTERS and not by_key:
        raise HTTPException(status_code=404, detail="not found")
    if not is_this_machine(request):
        raise HTTPException(status_code=403, detail="log in on the computer the server runs on")
    if by_key:
        try:
            go = key_signin.start(key, session, token_from_request(request))
        except key_signin.SignInError as e:
            raise HTTPException(status_code=403, detail=str(e)) from None
        return {**_view(request, session), "go": go}
    login.start(key, on_answer=_saver(session))
    return _view(request, session)


_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


@router.get("/plans/{key}/callback")
def get_callback(
    key: str,
    request: Request,
    code: str = "",
    state: str = "",
    session: Session = Depends(current_session),
) -> RedirectResponse:
    plan_gate(session)
    if key not in key_signin.providers():
        raise HTTPException(status_code=404, detail="not found")
    try:
        key_signin.complete(
            key, state=state, code=code, session=session, token=token_from_request(request)
        )
    except key_signin.SignInError as e:
        log.warning("sign-in for a key to %s did not finish: %s", key, e)
    with db.tenant_conn(session) as conn:
        row = db.query_one(
            conn, "SELECT onboarded_at FROM tenants WHERE id = %s", (conn.tenant_id,)
        )
    back = "/settings/connections" if row and row["onboarded_at"] else "/welcome"
    return RedirectResponse(back, status_code=303, headers=_NO_STORE)
