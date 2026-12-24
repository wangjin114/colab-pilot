"""Multi-account Google Colab OAuth adapter backed by OS keyring and google-colab-cli."""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from importlib import resources
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin

import keyring
import requests
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from colab_cli.auth import (
    LEGACY_TOKEN_PATH,
    PUBLIC_SCOPES,
    REMOTE_REDIRECT_URI,
    _get_token_from_keyring,
)
from colab_cli.client import (
    ACCEPT_JSON_HEADER,
    COLAB_CLIENT_AGENT_HEADER,
    Client,
    Prod,
    TUN_ENDPOINT,
    XSSI_PREFIX,
    shape_display_label,
)
from colab_cli.state import StateStore

from settings import (
    MAX_ACCOUNT_LABEL_LEN,
    account_sessions_path,
    ensure_account_entry,
    get_active_account_id,
    load_settings,
    normalize_account_id,
    resolve_account_id,
    update_settings,
)

logger = logging.getLogger("colab-pilot.auth")

MULTI_KEYRING_SERVICE = "colab-pilot-accounts"

_auth_lock = threading.Lock()
_account_locks_guard = threading.Lock()
_account_locks: dict[str, threading.Lock] = {}
_pending_flow: Optional[InstalledAppFlow] = None
_pending_label: str = ""
_email_cache: dict[str, str] = {}


def _get_account_lock(account_id: str) -> threading.Lock:
    key = normalize_account_id(account_id) or "default"
    with _account_locks_guard:
        lock = _account_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _account_locks[key] = lock
        return lock


def _read_account_token(account_id: str) -> Optional[str]:
    key = normalize_account_id(account_id)
    if not key:
        return None
    try:
        return keyring.get_password(MULTI_KEYRING_SERVICE, key)
    except Exception as exc:
        logger.warning("Failed reading keyring token for %s: %s", key, exc)
        return None


def _write_account_token(account_id: str, token_json: str) -> None:
    key = normalize_account_id(account_id)
    if not key:
        raise ValueError("account_id 不能为空")
    keyring.set_password(MULTI_KEYRING_SERVICE, key, token_json)


def _delete_account_token(account_id: str) -> None:
    key = normalize_account_id(account_id)
    if not key:
        return
    try:
        keyring.delete_password(MULTI_KEYRING_SERVICE, key)
    except Exception:
        pass


def open_state_store(account_id: Optional[str] = None) -> StateStore:
    """Open per-account StateStore after creating parent directory (Windows SQLite lock safe)."""
    path = account_sessions_path(account_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    return StateStore(str(path))


def _copy_legacy_sessions_if_present(account_id: str) -> None:
    src = Path.home() / ".config" / "colab-cli" / "sessions.json"
    dst = account_sessions_path(account_id)
    if not src.exists() or dst.exists():
        return
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    except OSError:
        pass


def load_oauth_client_config() -> dict[str, Any]:
    override_path = os.path.expanduser("~/.colab-cli-oauth-config.json")
    if os.path.exists(override_path):
        with open(override_path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    config_res = resources.files("colab_cli").joinpath("oauth_config.json")
    if config_res.is_file():
        return json.loads(config_res.read_text(encoding="utf-8"))
    raise FileNotFoundError("未找到 google-colab-cli OAuth 客户端配置")


def get_user_email(creds: Credentials) -> Optional[str]:
    token = creds.token or ""
    prefix = token[:24]
    if prefix:
        with _auth_lock:
            cached = _email_cache.get(prefix)
            if cached:
                return cached
    try:
        resp = requests.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
        if resp.ok:
            email = str(resp.json().get("email") or "").strip()
            if email:
                if prefix:
                    with _auth_lock:
                        if len(_email_cache) > 64:
                            _email_cache.clear()
                        _email_cache[prefix] = email
                return email
    except requests.RequestException:
        pass
    return None


def _try_migrate_legacy_account() -> tuple[Optional[Credentials], Optional[str], Optional[str]]:
    """One-time seamless import of existing google-colab-cli credentials into multi-account keyring."""
    creds: Optional[Credentials] = None
    try:
        raw = _get_token_from_keyring()
        if raw:
            creds = Credentials.from_authorized_user_info(json.loads(raw), PUBLIC_SCOPES)
    except Exception:
        pass

    if creds is None and os.path.exists(LEGACY_TOKEN_PATH):
        try:
            creds = Credentials.from_authorized_user_file(LEGACY_TOKEN_PATH, PUBLIC_SCOPES)
        except Exception:
            pass

    if creds is None:
        return None, None, None

    if not creds.valid:
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as exc:
                return None, f"历史授权已过期，请重新登录 ({exc})", None
        else:
            return None, "历史授权无效，请重新登录 Google Colab", None

    email = get_user_email(creds) or "default"
    aid = normalize_account_id(email)
    try:
        _write_account_token(aid, creds.to_json())
    except Exception as exc:
        logger.warning("Failed writing migrated token: %s", exc)
        return creds, None, aid

    def _register(s: dict[str, Any]) -> None:
        ensure_account_entry(s, aid, email=email)
        s["active_account"] = aid
        s["legacy_account_migrated"] = True

    update_settings(_register)
    _copy_legacy_sessions_if_present(aid)
    return creds, None, aid


def load_credentials_for_account(
    account: str = "",
) -> tuple[Optional[Credentials], Optional[str], Optional[str]]:
    settings = load_settings()
    accounts = settings.get("accounts") or {}
    has_accounts = isinstance(accounts, dict) and len(accounts) > 0

    req_acc = normalize_account_id(account)
    if req_acc and not (not has_accounts and req_acc == "default"):
        try:
            aid = resolve_account_id(settings, account, strict=True)
        except ValueError as exc:
            return None, str(exc), None
    else:
        if not has_accounts:
            if not settings.get("legacy_account_migrated"):
                return _try_migrate_legacy_account()
            return None, None, None
        aid = get_active_account_id(settings)

    if not aid:
        return None, None, None

    with _get_account_lock(aid):
        token_json = _read_account_token(aid)
        if not token_json:
            return None, f"账号 {aid} 的本地凭据已丢失，请重新授权", aid
        try:
            creds = Credentials.from_authorized_user_info(json.loads(token_json), PUBLIC_SCOPES)
        except Exception:
            return None, f"账号 {aid} 凭据损坏，请重新授权", aid

        if not creds.valid:
            if creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                    _write_account_token(aid, creds.to_json())
                except Exception as exc:
                    return None, f"账号 {aid} 授权已过期，请重新登录 ({exc})", aid
            else:
                return None, f"账号 {aid} 授权无效，请重新登录", aid
        return creds, None, aid


def create_colab_client(creds: Credentials) -> tuple[AuthorizedSession, Client]:
    session = AuthorizedSession(creds)
    return session, Client(Prod(), session)


def fetch_raw_ccu_info(session: AuthorizedSession, timeout: float = 10.0) -> dict[str, Any]:
    env = Prod()
    url = urljoin(env.domain, f"{TUN_ENDPOINT}/ccu-info")
    resp = session.get(
        url,
        params={"authuser": "0"},
        headers={
            ACCEPT_JSON_HEADER["key"]: ACCEPT_JSON_HEADER["value"],
            COLAB_CLIENT_AGENT_HEADER["key"]: COLAB_CLIENT_AGENT_HEADER["value"],
        },
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.reason}")
    text = resp.text
    if text.startswith(XSSI_PREFIX):
        text = text[len(XSSI_PREFIX):]
    return json.loads(text)


def begin_oauth_flow(label: str = "") -> str:
    global _pending_flow, _pending_label
    client_config = load_oauth_client_config()
    flow = InstalledAppFlow.from_client_config(client_config, PUBLIC_SCOPES)
    flow.redirect_uri = REMOTE_REDIRECT_URI
    auth_url, _ = flow.authorization_url(prompt="select_account consent", token_usage="remote")
    with _auth_lock:
        _pending_flow = flow
        _pending_label = (label or "").strip()[:MAX_ACCOUNT_LABEL_LEN]
    return auth_url


def complete_oauth_flow(code: str, label: str = "") -> dict[str, Any]:
    global _pending_flow, _pending_label
    cleaned = (code or "").strip()
    if not cleaned:
        raise ValueError("授权码不能为空")
    with _auth_lock:
        flow = _pending_flow
        eff_label = ((label or "").strip() or _pending_label)[:MAX_ACCOUNT_LABEL_LEN]
    if flow is None:
        raise RuntimeError("尚未发起授权流程，请先点击「打开 Google 授权页」")

    flow.fetch_token(code=cleaned)
    creds = flow.credentials
    email = get_user_email(creds) or "default"
    aid = normalize_account_id(email)
    _write_account_token(aid, creds.to_json())

    def _register(s: dict[str, Any]) -> None:
        ensure_account_entry(s, aid, email=email, label=eff_label)
        s["active_account"] = aid
        s["legacy_account_migrated"] = True

    update_settings(_register)
    with _auth_lock:
        _pending_flow = None
        _pending_label = ""
    return {"ok": True, "account_id": aid, "email": email, "label": eff_label}


def switch_account(account: str) -> dict[str, Any]:
    def _mutate(s: dict[str, Any]) -> str:
        aid = resolve_account_id(s, account, strict=True)
        if not aid:
            raise ValueError(f"未找到账号：{account}")
        s["active_account"] = aid
        return aid

    updated, aid = update_settings(_mutate)
    info = (updated.get("accounts") or {}).get(aid) or {}
    return {"ok": True, "account_id": aid, "email": info.get("email") or aid, "label": info.get("label") or ""}


def rename_account(account: str, label: str) -> dict[str, Any]:
    clean_label = (label or "").strip()[:MAX_ACCOUNT_LABEL_LEN]

    def _mutate(s: dict[str, Any]) -> str:
        aid = resolve_account_id(s, account, strict=True)
        if not aid:
            raise ValueError(f"未找到账号：{account}")
        bucket = ensure_account_entry(s, aid)
        bucket["label"] = clean_label
        return aid

    _, aid = update_settings(_mutate)
    return {"ok": True, "account_id": aid, "label": clean_label}


def sign_out(account: str = "") -> dict[str, Any]:
    def _mutate(s: dict[str, Any]) -> Optional[str]:
        aid = resolve_account_id(s, account, strict=bool((account or "").strip()))
        if not aid:
            return None
        accounts = s.get("accounts") or {}
        accounts.pop(aid, None)
        s["legacy_account_migrated"] = True
        if s.get("active_account") == aid:
            s["active_account"] = next(iter(accounts.keys()), None)
        return aid

    updated, removed_aid = update_settings(_mutate)
    if removed_aid:
        _delete_account_token(removed_aid)
        sess_file = account_sessions_path(removed_aid)
        if sess_file.exists():
            try:
                sess_file.unlink()
            except OSError:
                pass
    return {"ok": True, "removed_account": removed_aid, "active_account": updated.get("active_account")}


__all__ = [
    "Client",
    "Prod",
    "StateStore",
    "shape_display_label",
    "open_state_store",
    "load_credentials_for_account",
    "get_user_email",
    "fetch_raw_ccu_info",
    "create_colab_client",
    "begin_oauth_flow",
    "complete_oauth_flow",
    "switch_account",
    "rename_account",
    "sign_out",
]
