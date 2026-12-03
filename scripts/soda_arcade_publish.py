#!/usr/bin/env python3
"""Publica um link Parsec do lowlat como sala no Soda Arcade.

PoC isolado, sem dependencias externas. A API do Soda Arcade nao e oficial;
o contrato abaixo foi observado no cliente Smash Soda (MIT) e pode mudar.

O script nunca le ou copia credenciais de binarios: o client id/secret sao
fornecidos pelo usuario via ambiente ou prompt, e o token fica no keyring
(secret-tool) ou em SODA_TOKEN. A senha nunca e gravada.
"""

from __future__ import annotations

import argparse
import copy
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

BASE_URL = "https://soda-arcade.com/api"
USER_AGENT = "SmashSoda"
KEYRING_SERVICE = "lowlat-soda-arcade"
DEFAULT_TIMEOUT = 30
V2_ACCEPT = "application/json, text/plain, */*"
STATE_APP_DIR = "lowlat"
STATE_FILE = "soda-arcade-room.json"
MAX_TAGS = 5
DEBUG_BODY_LIMIT = 2000

_PARSE_ORIGIN_HOSTS = {"parsec.gg", "www.parsec.gg"}
_LINK_PATH_RE = re.compile(r"^/g/([A-Za-z0-9_-]{8,64})/([A-Za-z0-9]{4,64})/?$")
_PREVIEW_TYPES = ("auto", "snapshot", "custom")
_API_VERSIONS = ("auto", "v1", "v2")
_PLACEHOLDER_CREDENTIALS = {
    "...",
    "<...>",
    "<id>",
    "<client-id>",
    "<client-secret>",
    "client-id",
    "client-secret",
    "your-client-id",
    "your-client-secret",
    "changeme",
    "todo",
}


class SodaError(Exception):
    """Erro de configuracao, transporte ou resposta da API."""

    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.payload = payload

    def __str__(self) -> str:
        if self.status:
            return "HTTP %s: %s" % (self.status, self.message)
        return self.message


class KeyringError(SodaError):
    """secret-tool ausente ou falhou."""


@dataclass(frozen=True)
class ShareLink:
    link: str
    peer_id: str
    secret: str


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    headers: Mapping[str, str]


@dataclass(frozen=True)
class LoginResult:
    token: str
    user_name: Optional[str]
    payload: Mapping[str, Any]


def _redact(text: str, secrets: Sequence[Optional[str]]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def parse_share_link(raw: str) -> ShareLink:
    """Valida e normaliza https://parsec.gg/g/<peer>/<secret>/."""
    if not isinstance(raw, str):
        raise SodaError("link invalido: esperado texto")
    raw = raw.strip()
    if not raw:
        raise SodaError("link invalido: vazio")

    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise SodaError("link invalido: %s" % exc) from None

    if parts.scheme.lower() != "https":
        raise SodaError("link invalido: use https://parsec.gg/g/<peer>/<secret>/")
    if parts.username is not None or parts.password is not None:
        raise SodaError("link invalido: nao inclua usuario/senha na URL")
    try:
        port = parts.port
    except ValueError:
        raise SodaError("link invalido: porta invalida") from None
    if port is not None:
        raise SodaError("link invalido: nao use porta explicita")
    if (parts.hostname or "").lower() not in _PARSE_ORIGIN_HOSTS:
        raise SodaError("link invalido: host deve ser parsec.gg")
    if parts.query or parts.fragment:
        raise SodaError("link invalido: remova query string e fragmento")

    match = _LINK_PATH_RE.match(parts.path)
    if not match:
        raise SodaError("link invalido: formato esperado /g/<peer>/<secret>/")
    peer_id, secret = match.groups()
    link = "https://parsec.gg/g/%s/%s/" % (peer_id, secret)
    return ShareLink(link=link, peer_id=peer_id, secret=secret)


def build_room_payload(
    share: Any,
    *,
    country: str = "US",
    game: str = "lowlat",
    guest_limit: int = 4,
    details: str = "",
    stream_url: str = "",
    rep: int = 70,
    theme: str = "default",
    preview_type: str = "auto",
    is_mature: bool = False,
    artwork_id: Optional[str] = None,
) -> dict[str, Any]:
    """Monta o body completo de /room/create/smash."""
    parsed = share if isinstance(share, ShareLink) else parse_share_link(str(share))

    if preview_type not in _PREVIEW_TYPES:
        raise SodaError(
            "preview_type invalido: use %s" % ", ".join(_PREVIEW_TYPES)
        )
    try:
        guest_limit = int(guest_limit)
        rep = int(rep)
    except (TypeError, ValueError):
        raise SodaError("guest_limit e rep devem ser inteiros") from None

    body: dict[str, Any] = {
        "type": "parsec",
        "link": parsed.link,
        "peer_id": parsed.peer_id,
        "secret": parsed.secret,
        "country": str(country),
        "game": str(game),
        "guest_limit": guest_limit,
        "details": str(details),
        "stream_url": str(stream_url),
        "rep": rep,
        "theme": str(theme),
        "preview_type": preview_type,
        "is_mature": bool(is_mature),
    }
    # A API so aceita artwork_id junto de preview_type=custom.
    if preview_type == "custom" and artwork_id:
        body["artwork_id"] = str(artwork_id)
    return body


def parse_tags(raw: Any) -> list[str]:
    """Aceita 'Fighting, Competitive' (ou lista) e devolve tags limpas."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        parts = [raw]
    tags: list[str] = []
    for part in parts:
        value = str(part).strip()
        if value:
            tags.append(value)
    if len(tags) > MAX_TAGS:
        raise SodaError(
            "tags: maximo de %d itens (categoria vira meta.info.tags)" % MAX_TAGS
        )
    return tags


def _clean_text(
    value: Any,
    field: str,
    *,
    min_len: int = 0,
    max_len: Optional[int] = None,
    required: bool = False,
) -> str:
    text = "" if value is None else str(value).strip()
    if required and not text:
        raise SodaError("%s obrigatorio" % field)
    if text and len(text) < min_len:
        raise SodaError("%s deve ter entre %d e %d caracteres" % (field, min_len, max_len or 0))
    if max_len is not None and len(text) > max_len:
        raise SodaError("%s deve ter no maximo %d caracteres" % (field, max_len))
    return text


def build_v2_room_payload(
    share: Any,
    *,
    name: Any,
    game: Any = "lowlat",
    tags: Any = None,
    description: Any = "",
    user_limit: Any = 4,
    is_private: bool = False,
    is_mature: bool = False,
) -> dict[str, Any]:
    """Monta o body do POST /v2/room para type=parsec."""
    parsed = share if isinstance(share, ShareLink) else parse_share_link(str(share))
    name = _clean_text(name, "name", min_len=3, max_len=50, required=True)
    game = _clean_text(game, "game", max_len=50)
    description = _clean_text(description, "details/description", max_len=500)
    tags = parse_tags(tags)

    try:
        user_limit = int(user_limit)
    except (TypeError, ValueError):
        raise SodaError("user_limit deve ser inteiro") from None
    if not 1 <= user_limit <= 20:
        raise SodaError("user_limit deve ficar entre 1 e 20")

    meta: dict[str, Any] = {}
    if game:
        meta["game"] = {"name": game}
    info: dict[str, Any] = {}
    if tags:
        info["tags"] = tags
    if description:
        info["description"] = description
    meta["info"] = info
    # O servidor/modelo deriva id e secret; meta.parsec so leva o link.
    meta["parsec"] = {"link": parsed.link}

    return {
        "id": None,
        "type": "parsec",
        "name": name,
        "image": "",
        "password": "",
        "is_private": bool(is_private),
        "is_mature": bool(is_mature),
        "user_limit": user_limit,
        "meta": meta,
        "settings": {},
    }


def select_api_version(
    api: str,
    *,
    name: Optional[str] = None,
    tags_provided: bool = False,
    user_limit: Optional[int] = None,
    private: bool = False,
) -> str:
    """Escolhe v1/v2 e rejeita flags v2 quando v1 foi forcado."""
    if api not in _API_VERSIONS:
        raise SodaError("api invalida: use auto, v1 ou v2")
    wants_v2 = bool(name) or tags_provided
    if api == "auto":
        version = "v2" if wants_v2 else "v1"
    else:
        version = api

    if version == "v1":
        v2_only = []
        if name:
            v2_only.append("--name")
        if tags_provided:
            v2_only.append("--tags/--category")
        if user_limit is not None:
            v2_only.append("--user-limit")
        if private:
            v2_only.append("--private")
        if v2_only:
            raise SodaError(
                "--api v1 nao aceita %s; use --api v2 (ou --api auto) "
                "e informe --name" % ", ".join(v2_only)
            )
    elif not name:
        raise SodaError("--api v2 exige --name (3 a 50 caracteres)")

    return version


def client_headers(
    client_id: str,
    client_secret: str,
    *,
    token: Optional[str] = None,
    accept: bool = False,
) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-Client-Id": client_id,
        "X-Client-Secret": client_secret,
    }
    if accept:
        headers["Accept"] = V2_ACCEPT
    if token:
        headers["Authorization"] = "Bearer %s" % token
    return headers


def build_login_body(email: str, password: str, code: str = "") -> dict[str, Any]:
    return {
        "email": email,
        "password": password,
        "code": code or "",
        "remember_me": True,
    }


def _as_mapping(value: Any) -> Optional[Mapping[str, Any]]:
    return value if isinstance(value, Mapping) else None


def _envelope_data(payload: Any) -> Mapping[str, Any]:
    """Devolve o objeto util, aceitando resposta direta ou {ok,data}."""
    obj = _as_mapping(payload)
    if obj is None:
        return {}
    data = _as_mapping(obj.get("data"))
    if data is not None:
        return data
    return obj


def extract_token(payload: Any) -> Optional[str]:
    for candidate in (_envelope_data(payload), payload):
        obj = _as_mapping(candidate)
        if obj is None:
            continue
        token = obj.get("token")
        if isinstance(token, str) and token.strip():
            return token.strip()
    return None


def extract_user_name(payload: Any) -> Optional[str]:
    data = _envelope_data(payload)
    for obj in (data, _as_mapping(data.get("user")), _as_mapping(payload)):
        if obj is None:
            continue
        user = _as_mapping(obj.get("user"))
        if user is not None:
            obj = user
        name = obj.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def _flatten_error_value(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        text = value.strip()
        if text:
            found.append(text)
    elif isinstance(value, Mapping):
        for key in ("message", "msg", "key", "detail"):
            if key in value:
                found.extend(_flatten_error_value(value[key]))
        if not found:
            for item in value.values():
                found.extend(_flatten_error_value(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(_flatten_error_value(item))
    return found


def extract_error_message(payload: Any) -> str:
    """Extrai message/error/errors sem despejar o payload inteiro."""
    obj = _as_mapping(payload)
    if obj is None:
        return ""
    messages: list[str] = []
    for key in ("message", "error", "errors"):
        if key in obj:
            messages.extend(_flatten_error_value(obj[key]))
    data = _as_mapping(obj.get("data"))
    if data is not None:
        for key in ("message", "error", "errors"):
            if key in data:
                messages.extend(_flatten_error_value(data[key]))
    unique: list[str] = []
    for message in messages:
        if message not in unique:
            unique.append(message)
    return "; ".join(unique)[:800]


def _decode_json(body: bytes) -> Any:
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


def encode_json_body(payload: Mapping[str, Any]) -> bytes:
    """Serializacao usada no envio real (compacta, UTF-8)."""
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def raise_for_response(response: HttpResponse, *, secrets: Sequence[Optional[str]] = ()) -> Any:
    payload = _decode_json(response.body)
    if 200 <= response.status < 300:
        obj = _as_mapping(payload)
        if obj is not None and obj.get("ok") is False:
            message = extract_error_message(payload) or "a API recusou a requisicao"
            raise SodaError(_redact(message, secrets), status=response.status, payload=payload)
        return payload

    api_message = _redact(extract_error_message(payload), secrets)
    if response.status == 428:
        detail = api_message or "onboarding pendente"
        raise SodaError(
            "onboarding incompleto (%s). Conclua o onboarding no app/site do "
            "Soda Arcade; o script nao aceita termos automaticamente." % detail,
            status=428,
            payload=payload,
        )
    if response.status == 403:
        if "hosting_terms_required" in json.dumps(payload, default=str).lower() or (
            "hosting" in api_message.lower() and "term" in api_message.lower()
        ):
            raise SodaError(
                "termos de hospedagem nao aceitos (%s). Aceite-os manualmente "
                "no app/site do Soda Arcade." % (api_message or "hosting_terms_required"),
                status=403,
                payload=payload,
            )
        raise SodaError(
            "acesso negado%s" % (": %s" % api_message if api_message else " (missing_scope?)"),
            status=403,
            payload=payload,
        )
    if response.status == 429:
        raise SodaError(
            "limite de requisicoes (HTTP 429). Aguarde antes de tentar de novo%s"
            % (": %s" % api_message if api_message else ""),
            status=429,
            payload=payload,
        )
    if response.status == 401:
        raise SodaError(
            "token invalido ou expirado%s. Rode login de novo."
            % (": %s" % api_message if api_message else ""),
            status=401,
            payload=payload,
        )
    if api_message:
        raise SodaError(api_message, status=response.status, payload=payload)
    raise SodaError("resposta HTTP inesperada", status=response.status, payload=payload)


class HttpTransport:
    """Transporte real; os testes injetam um substituto sem rede."""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.timeout = timeout

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: Optional[bytes] = b"",
    ) -> HttpResponse:
        data = None if body is None else body
        request = Request(url, data=data, headers=dict(headers), method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return HttpResponse(
                    status=int(response.status),
                    body=response.read(),
                    headers=dict(response.headers.items()),
                )
        except HTTPError as exc:
            return HttpResponse(
                status=int(exc.code),
                body=exc.read(),
                headers=dict(exc.headers.items()) if exc.headers else {},
            )
        except URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise SodaError("falha de rede: %s" % reason) from None
        except OSError as exc:
            raise SodaError("falha de rede: %s" % exc) from None


class SodaClient:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        transport: Optional[HttpTransport] = None,
        base_url: str = BASE_URL,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.transport = transport or HttpTransport()
        self.base_url = base_url.rstrip("/")

    def _url(self, path: str) -> str:
        return self.base_url + "/" + path.lstrip("/")

    def _secrets(self, token: Optional[str] = None) -> Sequence[Optional[str]]:
        return (token, self.client_secret)

    def _post_json(
        self,
        path: str,
        payload: Mapping[str, Any],
        *,
        token: Optional[str] = None,
        extra_secrets: Sequence[Optional[str]] = (),
        accept: bool = False,
    ) -> Any:
        body = encode_json_body(payload)
        headers = client_headers(
            self.client_id, self.client_secret, token=token, accept=accept
        )
        response = self.transport.request("POST", self._url(path), headers, body)
        secrets = tuple(self._secrets(token)) + tuple(extra_secrets)
        return raise_for_response(response, secrets=secrets)

    def _post_empty(self, path: str, *, token: str) -> Any:
        headers = client_headers(self.client_id, self.client_secret, token=token)
        headers["Content-Length"] = "0"
        response = self.transport.request("POST", self._url(path), headers, b"")
        return raise_for_response(response, secrets=self._secrets(token))

    def _delete(self, path: str, *, token: str) -> Any:
        headers = client_headers(
            self.client_id, self.client_secret, token=token, accept=True
        )
        response = self.transport.request("DELETE", self._url(path), headers, None)
        return raise_for_response(response, secrets=self._secrets(token))

    def _get(self, path: str, *, token: str) -> Any:
        headers = client_headers(self.client_id, self.client_secret, token=token)
        response = self.transport.request("GET", self._url(path), headers, None)
        return raise_for_response(response, secrets=self._secrets(token))

    def login(
        self,
        *,
        email: str,
        password: str,
        code: str = "",
    ) -> LoginResult:
        payload = self._post_json(
            "/login",
            build_login_body(email, password, code),
            extra_secrets=tuple(
                secret for secret in (password, code, self.client_id) if secret
            ),
        )
        token = extract_token(payload)
        if not token:
            raise SodaError("login sem token na resposta", payload=payload)
        return LoginResult(
            token=token,
            user_name=extract_user_name(payload),
            payload=_as_mapping(payload) or {},
        )

    def create_room(
        self,
        *,
        token: str,
        link: Any = None,
        body: Optional[Mapping[str, Any]] = None,
        extra_secrets: Sequence[Optional[str]] = (),
        **options: Any,
    ) -> tuple[Any, Any]:
        if body is not None:
            if link is not None or options:
                raise SodaError("informe link ou body, nao ambos")
            payload = body
        else:
            if link is None:
                raise SodaError("link ausente")
            payload = build_room_payload(link, **options)
        response = self._post_json(
            "/room/create/smash",
            payload,
            token=token,
            extra_secrets=extra_secrets,
        )
        room_id = extract_room_id(response)
        return room_id, response

    def close_room(self, *, token: str) -> Any:
        return self._post_empty("/room/close", token=token)

    def create_room_v2(
        self,
        *,
        token: str,
        body: Mapping[str, Any],
        extra_secrets: Sequence[Optional[str]] = (),
    ) -> tuple[Any, Any]:
        response = self._post_json(
            "/v2/room", body, token=token, accept=True, extra_secrets=extra_secrets
        )
        room_id = extract_room_id(response)
        return room_id, response

    def delete_room_v2(self, *, token: str, room_id: Any) -> Any:
        try:
            room_id_int = int(room_id)
        except (TypeError, ValueError):
            raise SodaError("id v2 invalido") from None
        if room_id_int <= 0:
            raise SodaError("id v2 invalido")
        return self._delete("/v2/room/%d" % room_id_int, token=token)

    def me(self, *, token: str) -> Any:
        return self._get("/v2/auth/me", token=token)


def extract_room_id(payload: Any) -> Any:
    """Procura o id em respostas diretas, {data:...} ou {data:{room:...}}."""
    def scalar_id(value: Any) -> Optional[Any]:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if value > 0 else None
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not text:
            return None
        try:
            parsed = int(text)
        except ValueError:
            # Ids da API sao numericos; strings nao numericas nao sao id.
            return None
        return parsed if parsed > 0 else None

    obj = _as_mapping(payload)
    if obj is not None:
        for key in ("id", "room_id"):
            direct = scalar_id(obj.get(key))
            if direct is not None:
                return direct
        data = _as_mapping(obj.get("data"))
        if data is not None:
            found = extract_room_id(data)
            if found is not None:
                return found
        room = _as_mapping(obj.get("room"))
        if room is not None:
            found = extract_room_id(room)
            if found is not None:
                return found
    if isinstance(payload, list):
        for item in payload:
            found = extract_room_id(item)
            if found is not None:
                return found
    return None


def extract_room_id_or_raise(payload: Any) -> Any:
    room_id = extract_room_id(payload)
    if room_id is None:
        raise SodaError("resposta sem id de sala", payload=payload)
    return room_id


def _run_secret_tool(
    args: Sequence[str],
    *,
    stdin: Optional[str] = None,
    allow_not_found: bool = False,
) -> str:
    exe = shutil.which("secret-tool")
    if not exe:
        raise KeyringError(
            "secret-tool nao encontrado. Instale libsecret, use --no-store "
            "ou defina SODA_TOKEN no ambiente."
        )
    try:
        proc = subprocess.run(
            [exe, *args],
            input=stdin,
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise KeyringError("falha ao executar secret-tool: %s" % exc) from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        lowered = detail.lower()
        missing = (
            allow_not_found
            and proc.returncode == 1
            and (
                not detail
                or "not found" in lowered
                or "no such" in lowered
                or "no match" in lowered
            )
        )
        if missing:
            return ""
        raise KeyringError(
            "secret-tool falhou%s" % (": %s" % detail if detail else "")
        )
    return proc.stdout


def keyring_lookup(key: str) -> Optional[str]:
    exe = shutil.which("secret-tool")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "lookup", "service", KEYRING_SERVICE, "key", key],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def keyring_store(key: str, value: str) -> None:
    label = "%s (%s)" % (KEYRING_SERVICE, key)
    _run_secret_tool(
        ["store", "--label", label, "service", KEYRING_SERVICE, "key", key],
        stdin=value,
    )


def keyring_delete(key: str) -> None:
    try:
        _run_secret_tool(
            ["clear", "service", KEYRING_SERVICE, "key", key],
            allow_not_found=True,
        )
    except KeyringError as exc:
        raise KeyringError(
            "falha ao remover a chave %s do keyring: %s" % (key, exc)
        ) from None


def resolve_token() -> Optional[str]:
    token = os.environ.get("SODA_TOKEN", "").strip()
    if token:
        return token
    return keyring_lookup("token")


def _validated_credential(value: str) -> str:
    if value.strip().casefold() in _PLACEHOLDER_CREDENTIALS:
        raise SodaError(
            "SODA_CLIENT_ID/SECRET parece placeholder; use as credenciais "
            "do client app registrado no Soda Arcade"
        )
    return value


def _resolve_credential(env_name: str, key: str) -> tuple[Optional[str], Optional[str]]:
    env_value = os.environ.get(env_name, "").strip()
    if env_value:
        return _validated_credential(env_value), "env"
    keyring_value = keyring_lookup(key)
    if keyring_value:
        return _validated_credential(keyring_value), "keyring"
    return None, None


def _resolve_client_credentials_with_sources(
) -> tuple[
    Optional[str], Optional[str], Optional[str], Optional[str]
]:
    client_id, id_source = _resolve_credential("SODA_CLIENT_ID", "client-id")
    client_secret, secret_source = _resolve_credential(
        "SODA_CLIENT_SECRET", "client-secret"
    )
    return client_id, client_secret, id_source, secret_source


def resolve_client_credentials() -> tuple[Optional[str], Optional[str]]:
    client_id, client_secret, _, _ = _resolve_client_credentials_with_sources()
    return client_id, client_secret


def room_state_path() -> Path:
    """~/.local/state/lowlat/soda-arcade-room.json (ou $XDG_STATE_HOME)."""
    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state:
        base = Path(os.path.expanduser(xdg_state))
    else:
        base = Path.home() / ".local" / "state"
    return base / STATE_APP_DIR / STATE_FILE


def save_room_state(room_id: Any, name: str, *, api: str = "v2") -> Path:
    """Salva api/id/name da sala rastreada, com arquivo 0600."""
    if api not in ("v1", "v2"):
        raise SodaError("api invalida para o state: %s" % api)
    try:
        room_id_int = int(room_id)
    except (TypeError, ValueError):
        raise SodaError("id da sala invalido para o state") from None
    if room_id_int <= 0:
        raise SodaError("id da sala invalido para o state")

    path = room_state_path()
    data = json.dumps(
        {"api": api, "id": room_id_int, "name": str(name)},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # mkdir nao corrige um diretorio ja existente com modo permissivo.
        os.chmod(path.parent, 0o700)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
        os.chmod(path, 0o600)
    except OSError as exc:
        raise SodaError("nao foi possivel salvar o state da sala: %s" % exc) from None
    return path


def load_room_state() -> Optional[dict[str, Any]]:
    path = room_state_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SodaError("nao foi possivel ler o state da sala: %s" % exc) from None
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SodaError("state da sala invalido: %s" % path) from None
    api = data.get("api") if isinstance(data, Mapping) else None
    if api not in ("v1", "v2"):
        raise SodaError("state da sala invalido: %s" % path)
    try:
        room_id = int(data.get("id"))
    except (TypeError, ValueError):
        raise SodaError("state da sala sem id valido: %s" % path) from None
    if room_id <= 0:
        raise SodaError("state da sala sem id valido: %s" % path)
    return {"api": api, "id": room_id, "name": str(data.get("name", ""))}


def remove_room_state() -> None:
    try:
        room_state_path().unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SodaError("nao foi possivel remover o state da sala: %s" % exc) from None


def _prompt(label: str, *, secret: bool = False) -> str:
    if not sys.stdin.isatty():
        raise SodaError(
            "%s ausente e a entrada nao e interativa; defina a variavel de "
            "ambiente correspondente" % label
        )
    try:
        value = getpass.getpass(label + ": ") if secret else input(label + ": ")
    except EOFError:
        raise SodaError(
            "%s ausente e a entrada foi encerrada; defina a variavel de "
            "ambiente correspondente" % label
        ) from None
    # Senhas/client secrets sao preservados; campos comuns podem ter espacos.
    return value if secret else value.strip()


def _looks_like_2fa(message: str) -> bool:
    lowered = message.lower()
    return any(token in lowered for token in ("2fa", "two-factor", "second factor", "code"))


def _debug_http_error(
    exc: SodaError,
    *,
    method: str,
    url: str,
    secrets: Sequence[Optional[str]],
    origins: Sequence[tuple[str, Optional[str]]],
    out: Any = None,
) -> None:
    """Mostra detalhes redigidos de um erro HTTP; nunca imprime valores."""
    out = out or sys.stderr
    status = exc.status if exc.status is not None else "<sem status>"
    payload = exc.payload
    if payload is None:
        body = "<sem corpo>"
    elif isinstance(payload, (Mapping, list)):
        body = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    else:
        body = str(payload)
    body = _redact(body, secrets)
    if len(body) > DEBUG_BODY_LIMIT:
        body = body[:DEBUG_BODY_LIMIT] + "\n... (truncado em %d chars)" % DEBUG_BODY_LIMIT

    print("[debug] %s %s" % (method.upper(), url), file=out)
    print("[debug] status: %s" % status, file=out)
    print(
        "[debug] credenciais: %s"
        % ", ".join("%s=%s" % (name, source or "<ausente>") for name, source in origins),
        file=out,
    )
    print(
        "[debug] headers: X-Client-Id=***, X-Client-Secret=***, Authorization=***",
        file=out,
    )
    print("[debug] corpo redigido (max %d chars):" % DEBUG_BODY_LIMIT, file=out)
    print(body, file=out)


def cmd_login(args: argparse.Namespace) -> int:
    if not args.no_store and not shutil.which("secret-tool"):
        raise KeyringError(
            "secret-tool nao encontrado. Instale libsecret, use --no-store "
            "(token so nesta execucao) ou defina SODA_TOKEN no ambiente."
        )

    client_id, client_secret, id_source, secret_source = (
        _resolve_client_credentials_with_sources()
    )
    if not client_id:
        client_id = _validated_credential(
            _prompt("Client ID do app Soda Arcade")
        )
        id_source = "prompt"
    if not client_secret:
        client_secret = _validated_credential(
            _prompt("Client secret do app Soda Arcade", secret=True)
        )
        secret_source = "prompt"
    if not client_id or not client_secret:
        raise SodaError("client id/secret vazios")

    email = os.environ.get("SODA_EMAIL", "").strip()
    email_source = "env" if email else None
    if not email:
        email = _prompt("E-mail Soda Arcade")
        email_source = "prompt"
    password = _prompt("Senha Soda Arcade", secret=True)
    if not password:
        raise SodaError("senha vazia")

    client = SodaClient(client_id=client_id, client_secret=client_secret)
    code = (args.code or "").strip()

    def _login_debug(exc: SodaError) -> None:
        if not args.debug:
            return
        _debug_http_error(
            exc,
            method="POST",
            url=client._url("/login"),
            secrets=(
                password,
                client_secret,
                client_id,
                resolve_token(),
                code,
            ),
            origins=(
                ("client-id", id_source),
                ("client-secret", secret_source),
                ("email", email_source),
                ("password", "prompt"),
            ),
            out=sys.stderr,
        )

    try:
        result = client.login(email=email, password=password, code=code)
    except SodaError as exc:
        if (
            not code
            and exc.status in (400, 401, 403, 422)
            and _looks_like_2fa(str(exc))
            and sys.stdin.isatty()
        ):
            code = _prompt("Codigo 2FA").strip()
            try:
                result = client.login(email=email, password=password, code=code)
            except SodaError as retry_exc:
                _login_debug(retry_exc)
                raise
        else:
            _login_debug(exc)
            raise
    finally:
        password = ""

    if args.no_store:
        # Unico caso em que o token aparece na saida: o usuario pediu para nao
        # persistir. Ainda assim, oriente o uso via ambiente.
        print(result.token)
        print(
            "Token nao armazenado. Use SODA_TOKEN no ambiente para publish/close.",
            file=sys.stderr,
        )
        return 0

    try:
        keyring_store("token", result.token)
        keyring_store("client-id", client_id)
        keyring_store("client-secret", client_secret)
        keyring_store("email", email)
    except KeyringError as exc:
        raise KeyringError(
            "%s. O login funcionou, mas o token nao foi salvo; use --no-store "
            "ou SODA_TOKEN." % exc
        ) from None

    name = result.user_name or email
    print("login ok: %s (token no keyring %s)" % (name, KEYRING_SERVICE))
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    if not shutil.which("secret-tool"):
        raise KeyringError(
            "secret-tool nao encontrado. Instale libsecret para remover "
            "credenciais do keyring."
        )
    if args.keep_client:
        keys = ("token", "email")
    else:
        keys = ("token", "client-id", "client-secret", "email")
    for key in keys:
        keyring_delete(key)
    print("credenciais removidas do keyring: %s" % ", ".join(keys))
    env_overrides = [
        name
        for name in (
            "SODA_TOKEN",
            "SODA_CLIENT_ID",
            "SODA_CLIENT_SECRET",
            "SODA_EMAIL",
        )
        if os.environ.get(name, "").strip()
    ]
    if env_overrides:
        print(
            "aviso: variaveis de ambiente ainda definidas (%s); o keyring nao "
            "as remove" % ", ".join(env_overrides),
            file=sys.stderr,
        )
    return 0


def _redacted_headers(
    client_id: Optional[str],
    client_secret: Optional[str],
    token: Optional[str],
    *,
    accept: bool = False,
) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-Client-Id": "***" if client_id else "<ausente>",
        "X-Client-Secret": "***" if client_secret else "<ausente>",
        "Authorization": "Bearer ***" if token else "<ausente>",
    }
    if accept:
        headers["Accept"] = V2_ACCEPT
    return headers


def _mask_link(link: str) -> str:
    try:
        share = parse_share_link(link)
    except SodaError:
        return link
    return share.link.replace(share.secret, "***")


def _dry_run_body(body: Mapping[str, Any], *, show_secret: bool) -> dict[str, Any]:
    """Copia profunda do body para exibicao; mascara segredo(s) por padrao."""
    display = copy.deepcopy(dict(body))
    if show_secret:
        return display
    if "secret" in display:
        display["secret"] = "***"
    link = display.get("link")
    if isinstance(link, str):
        display["link"] = _mask_link(link)
    meta = _as_mapping(display.get("meta"))
    if meta is not None:
        parsec = _as_mapping(meta.get("parsec"))
        if parsec is not None:
            link = parsec.get("link")
            if isinstance(link, str):
                parsec["link"] = _mask_link(link)
    return display


def dry_run_publish(
    *,
    token: Optional[str],
    client_id: Optional[str],
    client_secret: Optional[str],
    body: Mapping[str, Any],
    method: str = "POST",
    path: str = "/room/create/smash",
    accept: bool = False,
    show_secret: bool = False,
    base_url: str = BASE_URL,
    out: Any = None,
) -> str:
    """Imprime a requisicao sem tocar na rede."""
    out = out or sys.stdout
    url = base_url.rstrip("/") + "/" + path.lstrip("/")
    headers = _redacted_headers(client_id, client_secret, token, accept=accept)
    # O request real usa JSON compacto; o Content-Length e sempre o do envio.
    content_length = len(encode_json_body(body))
    display = _dry_run_body(body, show_secret=show_secret)
    rendered = json.dumps(display, indent=2, ensure_ascii=False, sort_keys=True)
    print("%s %s" % (method.upper(), url), file=out)
    for key in sorted(headers):
        print("%s: %s" % (key, headers[key]), file=out)
    print("Content-Length: %d" % content_length, file=out)
    print("", file=out)
    print(rendered, file=out)
    if not show_secret:
        print(
            "\n(secret e link mascarados; use --show-secret para exibir)",
            file=out,
        )
    return url


def cmd_publish(args: argparse.Namespace) -> int:
    share = parse_share_link(args.link)
    tags = parse_tags(args.tags)
    version = select_api_version(
        args.api,
        name=args.name,
        tags_provided=bool(tags),
        user_limit=args.user_limit,
        private=args.private,
    )

    if version == "v2":
        v1_only = []
        if args.country is not None:
            v1_only.append("--country")
        if args.stream_url is not None:
            v1_only.append("--stream-url")
        if args.rep is not None:
            v1_only.append("--rep")
        if args.theme is not None:
            v1_only.append("--theme")
        if args.preview_type is not None:
            v1_only.append("--preview-type")
        if args.artwork_id is not None:
            v1_only.append("--artwork-id")
        if v1_only:
            raise SodaError(
                "v2 nao usa %s; remova essas flags ou publique no v1 "
                "(sem --name/--tags)" % ", ".join(v1_only)
            )

    if version == "v1":
        body = build_room_payload(
            share,
            country=args.country if args.country is not None else "US",
            game=args.game,
            guest_limit=args.guest_limit,
            details=args.details,
            stream_url=args.stream_url if args.stream_url is not None else "",
            rep=args.rep if args.rep is not None else 70,
            theme=args.theme if args.theme is not None else "default",
            preview_type=(
                args.preview_type if args.preview_type is not None else "auto"
            ),
            is_mature=args.is_mature,
            artwork_id=args.artwork_id,
        )
        path = "/room/create/smash"
        accept = False
    else:
        user_limit = args.user_limit if args.user_limit is not None else args.guest_limit
        body = build_v2_room_payload(
            share,
            name=args.name,
            game=args.game,
            tags=tags,
            description=args.details,
            user_limit=user_limit,
            is_private=args.private,
            is_mature=args.is_mature,
        )
        path = "/v2/room"
        accept = True

    token = resolve_token()
    client_id, client_secret = resolve_client_credentials()

    if args.dry_run:
        dry_run_publish(
            token=token,
            client_id=client_id,
            client_secret=client_secret,
            body=body,
            method="POST",
            path=path,
            accept=accept,
            show_secret=args.show_secret,
        )
        return 0

    tracked = load_room_state()
    if tracked is not None:
        if not args.force:
            raise SodaError(
                "ha uma sala rastreada (%s id %s); rode `close` antes de "
                "publicar outra ou use --force para sobrescrever"
                % (tracked["api"], tracked["id"])
            )
        print(
            "aviso: sobrescrevendo a sala rastreada (%s id %s) por --force"
            % (tracked["api"], tracked["id"]),
            file=sys.stderr,
        )

    if not token:
        raise SodaError(
            "token ausente; rode `login` ou defina SODA_TOKEN no ambiente"
        )
    if not client_id or not client_secret:
        raise SodaError(
            "client id/secret ausentes; rode `login` ou defina "
            "SODA_CLIENT_ID/SODA_CLIENT_SECRET"
        )

    client = SodaClient(client_id=client_id, client_secret=client_secret)
    extra_secrets = (share.secret,)
    if version == "v1":
        room_id, response = client.create_room(
            token=token, body=body, extra_secrets=extra_secrets
        )
    else:
        room_id, response = client.create_room_v2(
            token=token, body=body, extra_secrets=extra_secrets
        )
    if room_id is None:
        raise SodaError("resposta sem id de sala", payload=response)
    print(room_id)
    state_name = body.get("name", "") if version == "v2" else ""
    try:
        save_room_state(room_id, state_name, api=version)
    except SodaError as exc:
        raise SodaError(
            "sala %s %s criada, mas o state nao foi salvo: %s"
            % (version, room_id, exc)
        ) from None
    return 0


def _require_auth() -> tuple[str, str, str]:
    token = resolve_token()
    if not token:
        raise SodaError(
            "token ausente; rode `login` ou defina SODA_TOKEN no ambiente"
        )
    client_id, client_secret = resolve_client_credentials()
    if not client_id or not client_secret:
        raise SodaError(
            "client id/secret ausentes; rode `login` ou defina "
            "SODA_CLIENT_ID/SODA_CLIENT_SECRET"
        )
    return token, client_id, client_secret


def cmd_close(args: argparse.Namespace) -> int:
    token, client_id, client_secret = _require_auth()
    client = SodaClient(client_id=client_id, client_secret=client_secret)

    if args.id is not None:
        room_id = int(args.id)
        if room_id <= 0:
            raise SodaError("id v2 invalido para close")
        # `close --id` tambem limpa o state se ele apontar para a mesma sala.
        try:
            state = load_room_state()
        except SodaError:
            state = None
        client.delete_room_v2(token=token, room_id=room_id)
        if (
            state is not None
            and state["api"] == "v2"
            and state["id"] == room_id
        ):
            remove_room_state()
        print("sala v2 fechada: %d" % room_id)
        return 0

    state = load_room_state()
    if state is None:
        client.close_room(token=token)
        print("sala fechada")
        return 0

    if state["api"] == "v2":
        client.delete_room_v2(token=token, room_id=state["id"])
        remove_room_state()
        print("sala v2 fechada: %d" % state["id"])
        return 0

    client.close_room(token=token)
    remove_room_state()
    print("sala v1 fechada")
    return 0


def _account_fields(payload: Any) -> dict[str, Any]:
    data = _envelope_data(payload)
    user = _as_mapping(data.get("user")) or data
    fields: dict[str, Any] = {}
    for key in (
        "id",
        "name",
        "email",
        "onboarding_completed",
        "onboarding_required",
        "hosting_terms_accepted",
        "email_verified",
    ):
        if key in user:
            fields[key] = user[key]
    if not fields and isinstance(payload, Mapping):
        for key in ("onboarding_completed", "hosting_terms_accepted"):
            if key in payload:
                fields[key] = payload[key]
    return fields


def cmd_me(args: argparse.Namespace) -> int:
    token, client_id, client_secret = _require_auth()
    client = SodaClient(client_id=client_id, client_secret=client_secret)
    try:
        payload = client.me(token=token)
    except SodaError as exc:
        if exc.status == 428:
            print(
                "Onboarding pendente no Soda Arcade. Conclua no app/site; "
                "o script nao aceita termos automaticamente.",
                file=sys.stderr,
            )
            return 1
        if exc.status == 403:
            print(
                "Acesso a conta negado (%s). Verifique os escopos "
                "auth.session.read e os termos de hospedagem no app/site."
                % exc.message,
                file=sys.stderr,
            )
            return 1
        raise

    fields = _account_fields(payload)
    if not fields:
        print("conta acessivel, sem campos de perfil reconhecidos")
        return 0
    for key in (
        "id",
        "name",
        "email",
        "email_verified",
        "onboarding_completed",
        "onboarding_required",
        "hosting_terms_accepted",
    ):
        if key in fields:
            print("%s: %s" % (key, fields[key]))
    if fields.get("hosting_terms_accepted") is False:
        print(
            "Termos de hospedagem pendentes. Aceite manualmente no app/site "
            "do Soda Arcade.",
            file=sys.stderr,
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="soda_arcade_publish",
        description="Publica o link Parsec do lowlat como sala no Soda Arcade.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="autentica e guarda o token no keyring")
    login.add_argument("--code", default=None, help="codigo 2FA, se houver")
    login.add_argument(
        "--no-store",
        action="store_true",
        help="nao usa o keyring; imprime o token para usar via SODA_TOKEN",
    )
    login.add_argument(
        "--debug",
        action="store_true",
        help="em erro HTTP, mostra status e corpo redigido (sem segredos)",
    )
    login.set_defaults(func=cmd_login)

    logout = sub.add_parser("logout", help="remove credenciais do keyring")
    logout.add_argument(
        "--keep-client",
        action="store_true",
        help="remove so token/email; mantem client-id/client-secret",
    )
    logout.set_defaults(func=cmd_logout)

    publish = sub.add_parser("publish", help="cria a sala parsec")
    publish.add_argument("--link", required=True, help="https://parsec.gg/g/<peer>/<secret>/")
    publish.add_argument(
        "--api",
        choices=_API_VERSIONS,
        default="auto",
        help="auto: v2 se houver --name/--tags, senao v1",
    )
    publish.add_argument(
        "--name",
        default=None,
        help="nome publico da sala (v2, 3-50 caracteres)",
    )
    publish.add_argument(
        "--tags",
        "--category",
        default=None,
        dest="tags",
        metavar="A,B",
        help="tags da sala no v2 (categoria vira meta.info.tags, max. 5)",
    )
    publish.add_argument("--country", default=None)
    publish.add_argument("--game", default="lowlat")
    publish.add_argument("--guest-limit", type=int, default=4, dest="guest_limit")
    publish.add_argument(
        "--user-limit",
        type=int,
        default=None,
        dest="user_limit",
        help="limite v2 (1-20); se omitido, usa --guest-limit",
    )
    publish.add_argument("--details", default="")
    publish.add_argument("--stream-url", default=None, dest="stream_url")
    publish.add_argument("--rep", type=int, default=None)
    publish.add_argument("--theme", default=None)
    publish.add_argument(
        "--preview-type", default=None, choices=_PREVIEW_TYPES, dest="preview_type"
    )
    publish.add_argument("--artwork-id", default=None, dest="artwork_id")
    publish.add_argument(
        "--is-mature",
        "--mature",
        action="store_true",
        dest="is_mature",
        help="sala 18+ (v1 e v2)",
    )
    publish.add_argument(
        "--private",
        action="store_true",
        help="sala privada (somente v2)",
    )
    publish.add_argument(
        "--force",
        action="store_true",
        help="sobrescreve o state de uma sala rastreada",
    )
    publish.add_argument("--dry-run", action="store_true", dest="dry_run")
    publish.add_argument(
        "--show-secret",
        action="store_true",
        dest="show_secret",
        help="no dry-run, exibe o secret do link em claro",
    )
    publish.set_defaults(func=cmd_publish)

    close = sub.add_parser("close", help="fecha a sala ativa")
    close.add_argument(
        "--id",
        type=int,
        default=None,
        help="fecha a sala v2 com este id (sem ler o state)",
    )
    close.set_defaults(func=cmd_close)

    me = sub.add_parser("me", help="mostra conta, onboarding e termos")
    me.set_defaults(func=cmd_me)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except SodaError as exc:
        print("erro: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrompido", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
