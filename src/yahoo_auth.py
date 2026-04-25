from __future__ import annotations

import base64
import json
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests


AUTH_URL = "https://api.login.yahoo.com/oauth2/request_auth"
TOKEN_URL = "https://api.login.yahoo.com/oauth2/get_token"


class YahooAuthError(RuntimeError):
    pass


class YahooAuth:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str, token_path: Path):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.token_path = token_path
        self._state = None

    def build_authorization_url(self) -> str:
        self._state = secrets.token_hex(16)
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "language": "en-us",
            "state": self._state,
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def parse_code_from_callback_url(self, callback_url: str) -> str:
        parsed = urlparse(callback_url.strip())
        params = parse_qs(parsed.query)
        code = params.get("code", [None])[0]
        if not code:
            raise YahooAuthError("Could not find ?code= in callback URL.")
        state = params.get("state", [None])[0]
        if self._state and state and state != self._state:
            raise YahooAuthError("OAuth state mismatch. Try authorization again.")
        return code

    def _auth_header(self) -> dict[str, str]:
        token = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        encoded = base64.b64encode(token).decode("utf-8")
        return {"Authorization": f"Basic {encoded}"}

    def exchange_code_for_tokens(self, code: str) -> dict[str, Any]:
        data = {
            "grant_type": "authorization_code",
            "redirect_uri": self.redirect_uri,
            "code": code,
        }
        response = requests.post(TOKEN_URL, data=data, headers=self._auth_header(), timeout=30)
        if response.status_code != 200:
            raise YahooAuthError(f"Token exchange failed ({response.status_code}): {response.text}")
        payload = response.json()
        payload["created_at"] = int(time.time())
        self.save_tokens(payload)
        return payload

    def refresh_tokens(self, refresh_token: str) -> dict[str, Any]:
        data = {
            "grant_type": "refresh_token",
            "redirect_uri": self.redirect_uri,
            "refresh_token": refresh_token,
        }
        response = requests.post(TOKEN_URL, data=data, headers=self._auth_header(), timeout=30)
        if response.status_code != 200:
            raise YahooAuthError(f"Token refresh failed ({response.status_code}): {response.text}")
        payload = response.json()
        payload["created_at"] = int(time.time())
        self.save_tokens(payload)
        return payload

    def load_tokens(self) -> dict[str, Any] | None:
        if not self.token_path.exists():
            return None
        return json.loads(self.token_path.read_text())

    def save_tokens(self, tokens: dict[str, Any]) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(json.dumps(tokens, indent=2))

    @staticmethod
    def is_expired(tokens: dict[str, Any], buffer_seconds: int = 120) -> bool:
        expires_in = int(tokens.get("expires_in", 0))
        created_at = int(tokens.get("created_at", 0))
        return int(time.time()) >= (created_at + expires_in - buffer_seconds)
