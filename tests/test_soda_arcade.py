"""Testes do PoC Soda Arcade, sem rede e sem keyring real."""

import json
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DOCS = Path(__file__).resolve().parents[1] / "docs" / "SODA-ARCADE.md"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import soda_arcade_publish as soda  # noqa: E402

PEER = "A" * 27
SECRET = "deadbeef"
LINK = "https://parsec.gg/g/%s/%s/" % (PEER, SECRET)


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers, body=b""):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
            }
        )
        if not self.responses:
            raise AssertionError("chamada HTTP inesperada")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def http_response(status, payload=None, raw=None):
    if raw is None:
        raw = json.dumps(payload if payload is not None else {}).encode("utf-8")
    return soda.HttpResponse(status=status, body=raw, headers={})


def make_client(responses):
    fake = FakeTransport(responses)
    client = soda.SodaClient(
        client_id="cid-123",
        client_secret="csecret-456",
        transport=fake,
    )
    return client, fake


# --- credenciais ----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["...", "<...>", "<id>", " <client-id> ", "CLIENT-ID", "your-client-id", "changeme", "TODO"],
)
def test_placeholder_client_id_rejected(monkeypatch, value):
    monkeypatch.setenv("SODA_CLIENT_ID", value)
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-real-456")
    with pytest.raises(soda.SodaError, match="parece placeholder"):
        soda.resolve_client_credentials()


@pytest.mark.parametrize(
    "value",
    ["...", "<id>", "<client-secret>", " client-secret ", "Your-Client-Secret", "changeme", "todo"],
)
def test_placeholder_client_secret_rejected(monkeypatch, value):
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-real-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", value)
    with pytest.raises(soda.SodaError, match="parece placeholder"):
        soda.resolve_client_credentials()


def test_real_credentials_containing_placeholder_substrings_are_accepted(monkeypatch):
    monkeypatch.setenv("SODA_CLIENT_ID", "my-client-id-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "client-secret-prod-456")
    assert soda.resolve_client_credentials() == (
        "my-client-id-123",
        "client-secret-prod-456",
    )


class _TTY:
    def isatty(self):
        return True


def _clear_soda_env(monkeypatch):
    for name in ("SODA_TOKEN", "SODA_CLIENT_ID", "SODA_CLIENT_SECRET", "SODA_EMAIL"):
        monkeypatch.delenv(name, raising=False)


def test_prompted_client_id_placeholder_rejected_before_network(
    monkeypatch, capsys
):
    _clear_soda_env(monkeypatch)
    monkeypatch.setattr(soda, "keyring_lookup", lambda key: None)
    monkeypatch.setattr(soda.sys, "stdin", _TTY())
    monkeypatch.setattr("builtins.input", lambda prompt="": "...")
    monkeypatch.setattr(
        soda,
        "HttpTransport",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("placeholder no prompt nao pode chamar a rede")
        ),
    )

    rc = soda.main(["login", "--no-store"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "parece placeholder" in captured.err
    assert "Traceback" not in captured.err


def test_prompted_client_secret_placeholder_rejected_before_network(
    monkeypatch, capsys
):
    _clear_soda_env(monkeypatch)
    monkeypatch.setattr(soda, "keyring_lookup", lambda key: None)
    monkeypatch.setattr(soda.sys, "stdin", _TTY())
    monkeypatch.setattr("builtins.input", lambda prompt="": "cid-123")
    monkeypatch.setattr(
        soda.getpass, "getpass", lambda prompt="": "<client-secret>"
    )
    monkeypatch.setattr(
        soda,
        "HttpTransport",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("placeholder no prompt nao pode chamar a rede")
        ),
    )

    rc = soda.main(["login", "--no-store"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "parece placeholder" in captured.err
    assert "Traceback" not in captured.err


# --- link -----------------------------------------------------------------


def test_parse_share_link_normalizes():
    for raw in (
        LINK,
        LINK.rstrip("/"),
        "  " + LINK + "  ",
        "https://www.parsec.gg/g/%s/%s" % (PEER, SECRET),
    ):
        parsed = soda.parse_share_link(raw)
        assert parsed == soda.ShareLink(link=LINK, peer_id=PEER, secret=SECRET)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "http://parsec.gg/g/%s/%s/" % (PEER, SECRET),
        "https://example.com/g/%s/%s/" % (PEER, SECRET),
        "https://parsec.gg/g/%s/" % PEER,
        "https://parsec.gg/g/%s/%s/extra" % (PEER, SECRET),
        "https://parsec.gg/g/short/%s/" % SECRET,
        "https://parsec.gg/g/%s/%s/?x=1" % (PEER, SECRET),
        "https://parsec.gg/g/%s/%s/#frag" % (PEER, SECRET),
        "https://user:pass@parsec.gg/g/%s/%s/" % (PEER, SECRET),
        "https://parsec.gg:443/g/%s/%s/" % (PEER, SECRET),
        "not a link",
    ],
)
def test_parse_share_link_rejects_invalid(raw):
    with pytest.raises(soda.SodaError):
        soda.parse_share_link(raw)


# --- body -----------------------------------------------------------------


def test_build_room_payload_complete_defaults():
    body = soda.build_room_payload(LINK)
    assert body == {
        "type": "parsec",
        "link": LINK,
        "peer_id": PEER,
        "secret": SECRET,
        "country": "US",
        "game": "lowlat",
        "guest_limit": 4,
        "details": "",
        "stream_url": "",
        "rep": 70,
        "theme": "default",
        "preview_type": "auto",
        "is_mature": False,
    }
    assert isinstance(body["guest_limit"], int)
    assert isinstance(body["rep"], int)
    assert isinstance(body["is_mature"], bool)


def test_build_room_payload_overrides():
    body = soda.build_room_payload(
        LINK.rstrip("/"),
        country="BR",
        game="smash",
        guest_limit=2,
        details="sala de teste",
        stream_url="https://example.com/live",
        rep=90,
        theme="dark",
        preview_type="snapshot",
        is_mature=True,
    )
    assert body["country"] == "BR"
    assert body["game"] == "smash"
    assert body["guest_limit"] == 2
    assert body["details"] == "sala de teste"
    assert body["stream_url"] == "https://example.com/live"
    assert body["rep"] == 90
    assert body["theme"] == "dark"
    assert body["preview_type"] == "snapshot"
    assert body["is_mature"] is True
    assert "artwork_id" not in body


def test_artwork_id_only_with_custom_preview():
    base = soda.build_room_payload(LINK, preview_type="auto", artwork_id="art-1")
    assert "artwork_id" not in base

    custom = soda.build_room_payload(
        LINK, preview_type="custom", artwork_id="art-1"
    )
    assert custom["artwork_id"] == "art-1"

    custom_without = soda.build_room_payload(LINK, preview_type="custom")
    assert "artwork_id" not in custom_without


def test_build_room_payload_rejects_bad_preview():
    with pytest.raises(soda.SodaError):
        soda.build_room_payload(LINK, preview_type="video")


def test_build_v2_room_payload_complete():
    body = soda.build_v2_room_payload(
        LINK,
        name="Sala do lowlat",
        game="Street Fighter",
        tags=["Fighting", "Competitive"],
        description="Sessão aberta",
        user_limit=4,
    )
    assert body == {
        "id": None,
        "type": "parsec",
        "name": "Sala do lowlat",
        "image": "",
        "password": "",
        "is_private": False,
        "is_mature": False,
        "user_limit": 4,
        "meta": {
            "game": {"name": "Street Fighter"},
            "info": {
                "tags": ["Fighting", "Competitive"],
                "description": "Sessão aberta",
            },
            "parsec": {"link": LINK},
        },
        "settings": {},
    }
    assert body["meta"]["parsec"] == {"link": LINK}


def test_build_v2_room_payload_minimal():
    body = soda.build_v2_room_payload(LINK, name="abc", game="")
    assert body["name"] == "abc"
    assert body["user_limit"] == 4
    assert body["meta"] == {"info": {}, "parsec": {"link": LINK}}


@pytest.mark.parametrize(
    "options",
    [
        {"name": ""},
        {"name": "ab"},
        {"name": "a" * 51},
        {"name": "   "},
        {"name": "Sala", "game": "g" * 51},
        {"name": "Sala", "tags": ["a", "b", "c", "d", "e", "f"]},
        {"name": "Sala", "description": "x" * 501},
        {"name": "Sala", "user_limit": 0},
        {"name": "Sala", "user_limit": 21},
    ],
)
def test_build_v2_room_payload_validations(options):
    with pytest.raises(soda.SodaError):
        soda.build_v2_room_payload(LINK, **options)


def test_parse_tags_trims_and_rejects_more_than_five():
    assert soda.parse_tags(" Fighting, Competitive ,, ") == [
        "Fighting",
        "Competitive",
    ]
    assert soda.parse_tags(None) == []
    with pytest.raises(soda.SodaError):
        soda.parse_tags("1,2,3,4,5,6")


def test_select_api_version_auto_and_forced():
    assert soda.select_api_version("auto") == "v1"
    assert soda.select_api_version("auto", name="Sala") == "v2"
    assert (
        soda.select_api_version("auto", name="Sala", tags_provided=True) == "v2"
    )
    assert soda.select_api_version("v1") == "v1"
    assert soda.select_api_version("v2", name="Sala") == "v2"

    with pytest.raises(soda.SodaError, match="exige --name"):
        soda.select_api_version("auto", tags_provided=True)
    with pytest.raises(soda.SodaError, match="nao aceita"):
        soda.select_api_version("v1", name="Sala")
    with pytest.raises(soda.SodaError, match="nao aceita"):
        soda.select_api_version("v1", tags_provided=True)
    with pytest.raises(soda.SodaError, match="exige --name"):
        soda.select_api_version("v2")
    with pytest.raises(soda.SodaError, match="nao aceita"):
        soda.select_api_version("auto", user_limit=4)


# --- login ----------------------------------------------------------------


def test_login_data_envelope_and_headers():
    payload = {
        "ok": True,
        "token": "tok-top-ignored",
        "data": {"token": "tok-123", "user": {"name": "Nico"}},
    }
    client, fake = make_client([http_response(200, payload)])
    result = client.login(email="a@b.c", password="pw", code="123456")

    assert result.token == "tok-123"
    assert result.user_name == "Nico"

    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://soda-arcade.com/api/login"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["headers"]["User-Agent"] == "SmashSoda"
    assert call["headers"]["X-Client-Id"] == "cid-123"
    assert call["headers"]["X-Client-Secret"] == "csecret-456"
    assert "Authorization" not in call["headers"]
    body = json.loads(call["body"].decode("utf-8"))
    assert body == {
        "email": "a@b.c",
        "password": "pw",
        "code": "123456",
        "remember_me": True,
    }
    assert call["body"] == json.dumps(
        body, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def test_login_top_level_token_and_empty_code():
    payload = {"token": "tok-top", "user": {"name": "Ana"}}
    client, fake = make_client([http_response(200, payload)])
    result = client.login(email="a@b.c", password="pw")

    assert result.token == "tok-top"
    assert result.user_name == "Ana"
    body = json.loads(fake.calls[0]["body"].decode("utf-8"))
    assert body["code"] == ""


def test_login_without_token_raises():
    client, _ = make_client([http_response(200, {"data": {"user": {"name": "X"}}})])
    with pytest.raises(soda.SodaError, match="sem token"):
        client.login(email="a@b.c", password="pw")


# --- create / close / me --------------------------------------------------


def test_create_room_headers_body_and_id():
    client, fake = make_client([http_response(200, {"data": {"id": 42}})])
    room_id, payload = client.create_room(token="tok-123", link=LINK)

    assert room_id == 42
    assert payload == {"data": {"id": 42}}
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://soda-arcade.com/api/room/create/smash"
    assert call["headers"]["Authorization"] == "Bearer tok-123"
    assert call["headers"]["User-Agent"] == "SmashSoda"
    assert call["headers"]["X-Client-Id"] == "cid-123"
    assert call["headers"]["X-Client-Secret"] == "csecret-456"
    assert call["headers"]["Content-Type"] == "application/json"
    assert json.loads(call["body"].decode("utf-8")) == soda.build_room_payload(LINK)


def test_create_room_accepts_nested_room_id():
    client, _ = make_client([http_response(200, {"data": {"room": {"id": 7}}})])
    room_id, _ = client.create_room(token="tok", link=LINK)
    assert room_id == 7


def test_create_room_accepts_prebuilt_body_without_rebuilding():
    client, fake = make_client([http_response(200, {"data": {"id": 8}})])
    body = soda.build_room_payload(LINK, theme="custom-theme")
    room_id, _ = client.create_room(token="tok", body=body)
    assert room_id == 8
    assert json.loads(fake.calls[0]["body"].decode("utf-8")) == body


def test_close_sends_empty_body_with_auth():
    client, fake = make_client([http_response(200, {"ok": True})])
    payload = client.close_room(token="tok-123")

    assert payload == {"ok": True}
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://soda-arcade.com/api/room/close"
    assert call["body"] == b""
    assert call["headers"]["Content-Length"] == "0"
    assert call["headers"]["Authorization"] == "Bearer tok-123"
    assert call["headers"]["User-Agent"] == "SmashSoda"
    assert call["headers"]["X-Client-Id"] == "cid-123"
    assert call["headers"]["X-Client-Secret"] == "csecret-456"


def test_me_uses_v2_endpoint_and_get():
    client, fake = make_client([http_response(200, {"data": {"user": {"id": 1}}})])
    client.me(token="tok-123")

    call = fake.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://soda-arcade.com/api/v2/auth/me"
    assert call["body"] is None
    assert call["headers"]["Authorization"] == "Bearer tok-123"


def test_create_room_v2_headers_body_and_data_id():
    client, fake = make_client(
        [http_response(200, {"ok": True, "data": {"id": 17}, "error": None})]
    )
    body = soda.build_v2_room_payload(
        LINK, name="Sala do lowlat", tags=["Fighting"]
    )
    room_id, _ = client.create_room_v2(token="tok-123", body=body)

    assert room_id == 17
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://soda-arcade.com/api/v2/room"
    assert call["headers"]["Authorization"] == "Bearer tok-123"
    assert call["headers"]["X-Client-Id"] == "cid-123"
    assert call["headers"]["X-Client-Secret"] == "csecret-456"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["headers"]["Accept"] == "application/json, text/plain, */*"
    assert call["headers"]["User-Agent"] == "SmashSoda"
    assert json.loads(call["body"].decode("utf-8")) == body


def test_create_room_v2_reads_data_data_id():
    client, _ = make_client(
        [http_response(200, {"ok": True, "data": {"data": {"id": 18}}})]
    )
    body = soda.build_v2_room_payload(LINK, name="Sala do lowlat")
    room_id, _ = client.create_room_v2(token="tok", body=body)
    assert room_id == 18


def test_delete_room_v2_uses_delete_without_body():
    client, fake = make_client([http_response(200, {"ok": True})])
    client.delete_room_v2(token="tok-123", room_id=42)

    call = fake.calls[0]
    assert call["method"] == "DELETE"
    assert call["url"] == "https://soda-arcade.com/api/v2/room/42"
    assert call["body"] is None
    assert call["headers"]["Authorization"] == "Bearer tok-123"
    assert call["headers"]["Accept"] == "application/json, text/plain, */*"
    assert call["headers"]["X-Client-Id"] == "cid-123"
    assert call["headers"]["X-Client-Secret"] == "csecret-456"


def test_delete_room_v2_rejects_bad_id():
    client, _ = make_client([])
    with pytest.raises(soda.SodaError, match="id v2 invalido"):
        client.delete_room_v2(token="tok", room_id=0)


# --- errors ---------------------------------------------------------------


def test_error_403_hosting_terms():
    client, _ = make_client(
        [http_response(403, {"error": "hosting_terms_required"})]
    )
    with pytest.raises(soda.SodaError) as info:
        client.create_room(token="tok", link=LINK)
    assert info.value.status == 403
    assert "termos de hospedagem" in str(info.value)


def test_error_428_onboarding():
    client, _ = make_client(
        [http_response(428, {"message": "onboarding required"})]
    )
    with pytest.raises(soda.SodaError) as info:
        client.create_room(token="tok", link=LINK)
    assert info.value.status == 428
    assert "onboarding" in str(info.value)
    assert "nao aceita termos automaticamente" in str(info.value)


def test_error_429_rate_limit():
    client, _ = make_client(
        [http_response(429, {"message": "Too Many Attempts"})]
    )
    with pytest.raises(soda.SodaError) as info:
        client.create_room(token="tok", link=LINK)
    assert info.value.status == 429
    assert "429" in str(info.value)
    assert "Aguarde" in str(info.value)


def test_error_flattens_errors_object():
    body = {
        "message": "dados invalidos",
        "errors": {
            "link": ["link invalido"],
            "secret": ["segredo invalido"],
        },
    }
    client, _ = make_client([http_response(422, body)])
    with pytest.raises(soda.SodaError) as info:
        client.create_room(token="tok", link=LINK)
    text = str(info.value)
    assert "dados invalidos" in text
    assert "link invalido" in text
    assert "segredo invalido" in text


def test_error_does_not_leak_token_or_client_secret():
    body = {"message": "rejeitado tok-secret client-secret"}
    client, _ = make_client([http_response(403, body)])
    with pytest.raises(soda.SodaError) as info:
        client.close_room(token="tok-secret")
    text = str(info.value)
    assert "tok-secret" not in text
    assert "csecret-456" not in text
    assert "***" in text


def test_login_error_redacts_password():
    body = {"message": "senha super-pw invalida"}
    client, _ = make_client([http_response(401, body)])
    with pytest.raises(soda.SodaError) as info:
        client.login(email="a@b.c", password="super-pw")
    text = str(info.value)
    assert info.value.status == 401
    assert "super-pw" not in text
    assert "***" in text


def test_create_room_error_redacts_secret_from_link():
    body = {"message": "link invalido: %s" % LINK}
    client, _ = make_client([http_response(422, body)])
    with pytest.raises(soda.SodaError) as info:
        client.create_room(
            token="tok", link=LINK, extra_secrets=(SECRET,)
        )
    text = str(info.value)
    assert SECRET not in text
    assert "***" in text


# --- state v2 -------------------------------------------------------------


def test_room_state_file_is_0600_and_has_only_api_id_name(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = soda.save_room_state(42, "Sala do lowlat")

    assert path == tmp_path / "state" / "lowlat" / "soda-arcade-room.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"api": "v2", "id": 42, "name": "Sala do lowlat"}
    text = path.read_text(encoding="utf-8")
    assert "token" not in text
    assert "secret" not in text
    assert soda.load_room_state() == data


def test_load_room_state_missing_is_none(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert soda.load_room_state() is None


def test_save_room_state_fixes_existing_dir_mode(monkeypatch, tmp_path):
    state_home = tmp_path / "state"
    state_dir = state_home / "lowlat"
    state_dir.mkdir(parents=True)
    state_dir.chmod(0o755)
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))

    path = soda.save_room_state(42, "Sala", api="v2")

    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_and_load_v1_state(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    path = soda.save_room_state(7, "", api="v1")

    assert soda.load_room_state() == {"api": "v1", "id": 7, "name": ""}
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "api": "v1",
        "id": 7,
        "name": "",
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"id": 0},
        {"id": -1},
        {"data": {"id": "0"}},
        {"data": {"room": {"id": -7}}},
        {"id": "abc"},
        {"id": True},
    ],
)
def test_extract_room_id_rejects_invalid_or_non_positive(payload):
    assert soda.extract_room_id(payload) is None


def test_extract_room_id_normalizes_positive_string():
    assert soda.extract_room_id({"data": {"id": "42"}}) == 42


# --- CLI ------------------------------------------------------------------


def test_dry_run_never_calls_network(monkeypatch, capsys):
    monkeypatch.setenv("SODA_TOKEN", "tok-dry")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    class BoomTransport:
        def __init__(self, *args, **kwargs):
            raise AssertionError("dry-run nao pode criar transporte")

        def request(self, *args, **kwargs):
            raise AssertionError("dry-run nao pode chamar a rede")

    monkeypatch.setattr(soda, "HttpTransport", BoomTransport)

    rc = soda.main(["publish", "--link", LINK, "--dry-run"])
    captured = capsys.readouterr()

    assert rc == 0
    assert "POST https://soda-arcade.com/api/room/create/smash" in captured.out
    assert "Authorization: Bearer ***" in captured.out
    assert "X-Client-Secret: ***" in captured.out
    assert '"peer_id": "%s"' % PEER in captured.out
    # Segredo mascarado por padrao, inclusive dentro do link.
    assert SECRET not in captured.out
    assert '"secret": "***"' in captured.out
    assert "https://parsec.gg/g/%s/***/" % PEER in captured.out
    # Content-Length acompanha o JSON compacto do envio, nao o body indentado.
    expected = len(soda.encode_json_body(soda.build_room_payload(LINK)))
    assert "Content-Length: %d" % expected in captured.out
    assert "tok-dry" not in captured.out
    assert "csecret-456" not in captured.out


def test_dry_run_show_secret_opt_in(monkeypatch, capsys):
    monkeypatch.setenv("SODA_TOKEN", "tok-dry")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    rc = soda.main(["publish", "--link", LINK, "--dry-run", "--show-secret"])
    captured = capsys.readouterr()

    assert rc == 0
    assert '"secret": "%s"' % SECRET in captured.out
    assert LINK in captured.out
    assert "use --show-secret" not in captured.out


def test_dry_run_v2_endpoint_headers_and_masked_link(monkeypatch, capsys):
    monkeypatch.setenv("SODA_TOKEN", "tok-dry")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    rc = soda.main(
        [
            "publish",
            "--link",
            LINK,
            "--name",
            "Sala do lowlat",
            "--category",
            "Fighting,Competitive",
            "--game",
            "Street Fighter",
            "--details",
            "Sessão aberta",
            "--dry-run",
        ]
    )
    captured = capsys.readouterr()

    assert rc == 0
    assert "POST https://soda-arcade.com/api/v2/room" in captured.out
    assert "Accept: application/json, text/plain, */*" in captured.out
    assert '"name": "Sala do lowlat"' in captured.out
    assert '"Fighting"' in captured.out
    assert '"Competitive"' in captured.out
    assert '"description": "Sessão aberta"' in captured.out
    assert "https://parsec.gg/g/%s/***/" % PEER in captured.out
    assert SECRET not in captured.out
    assert '"secret"' not in captured.out
    body = soda.build_v2_room_payload(
        LINK,
        name="Sala do lowlat",
        game="Street Fighter",
        tags=["Fighting", "Competitive"],
        description="Sessão aberta",
    )
    assert "Content-Length: %d" % len(soda.encode_json_body(body)) in captured.out


def test_publish_v1_with_name_is_clear_error(monkeypatch, capsys):
    rc = soda.main(
        ["publish", "--link", LINK, "--name", "Sala", "--api", "v1", "--dry-run"]
    )
    captured = capsys.readouterr()

    assert rc == 1
    assert "--api v1 nao aceita --name" in captured.err


def test_publish_v2_requires_name(monkeypatch, capsys):
    rc = soda.main(["publish", "--link", LINK, "--api", "v2", "--dry-run"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "exige --name" in captured.err


@pytest.mark.parametrize(
    "flag",
    [
        ["--country", "BR"],
        ["--stream-url", "https://example.test/s"],
        ["--rep", "10"],
        ["--theme", "custom"],
        ["--preview-type", "snapshot"],
        ["--artwork-id", "7"],
    ],
)
def test_publish_v2_rejects_explicit_v1_only_flags(monkeypatch, capsys, flag):
    rc = soda.main(
        ["publish", "--link", LINK, "--name", "Sala", "--dry-run"] + flag
    )
    captured = capsys.readouterr()

    assert rc == 1
    assert "v2 nao usa" in captured.err


def test_publish_v1_defaults_still_apply(monkeypatch, capsys):
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    rc = soda.main(["publish", "--link", LINK, "--dry-run"])
    captured = capsys.readouterr()

    assert rc == 0
    assert '"country": "US"' in captured.out
    assert '"theme": "default"' in captured.out
    assert '"preview_type": "auto"' in captured.out
    assert '"rep": 70' in captured.out


def test_publish_empty_tags_does_not_force_v2(monkeypatch, capsys):
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    rc = soda.main(["publish", "--link", LINK, "--tags", " , ", "--dry-run"])
    captured = capsys.readouterr()

    assert rc == 0
    assert "https://soda-arcade.com/api/room/create/smash" in captured.out
    assert "/v2/room" not in captured.out


def test_publish_v2_error_redacts_secret_from_link(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    fake = FakeTransport(
        [http_response(422, {"message": "link invalido: %s" % LINK})]
    )
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(["publish", "--link", LINK, "--name", "Sala"])
    captured = capsys.readouterr()

    assert rc == 1
    assert SECRET not in captured.err
    assert "***" in captured.err
    assert soda.load_room_state() is None


def test_publish_response_id_zero_is_error(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    fake = FakeTransport([http_response(200, {"data": {"id": 0}})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(["publish", "--link", LINK])
    captured = capsys.readouterr()

    assert rc == 1
    assert "sem id de sala" in captured.err
    assert captured.out.strip() == ""
    assert soda.load_room_state() is None


def test_publish_v2_saves_state(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    fake = FakeTransport([http_response(200, {"ok": True, "data": {"id": 42}})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(
        ["publish", "--link", LINK, "--name", "Sala do lowlat", "--tags", "Fighting"]
    )
    captured = capsys.readouterr()

    assert rc == 0
    assert captured.out.strip() == "42"
    assert fake.calls[0]["url"] == "https://soda-arcade.com/api/v2/room"
    body = json.loads(fake.calls[0]["body"].decode("utf-8"))
    assert body["name"] == "Sala do lowlat"
    assert body["meta"]["info"]["tags"] == ["Fighting"]
    assert soda.load_room_state() == {
        "api": "v2",
        "id": 42,
        "name": "Sala do lowlat",
    }


def test_publish_v1_refuses_when_v2_is_tracked_then_close_v2(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    fake = FakeTransport(
        [
            http_response(200, {"ok": True, "data": {"id": 42}}),
            http_response(200, {"ok": True}),
        ]
    )
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    assert soda.main(["publish", "--link", LINK, "--name", "Sala"]) == 0
    capsys.readouterr()

    rc = soda.main(["publish", "--link", LINK])
    captured = capsys.readouterr()
    assert rc == 1
    assert "ha uma sala rastreada" in captured.err
    assert "--force" in captured.err
    assert len(fake.calls) == 1
    assert soda.load_room_state() == {
        "api": "v2",
        "id": 42,
        "name": "Sala",
    }

    assert soda.main(["close"]) == 0
    captured = capsys.readouterr()
    assert len(fake.calls) == 2
    assert fake.calls[1]["method"] == "DELETE"
    assert fake.calls[1]["url"] == "https://soda-arcade.com/api/v2/room/42"
    assert soda.load_room_state() is None
    assert "sala v2 fechada" in captured.out


def test_publish_force_overwrites_tracked_state(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    soda.save_room_state(42, "Antiga")

    fake = FakeTransport([http_response(200, {"data": {"id": 43}})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(["publish", "--link", LINK, "--force"])
    captured = capsys.readouterr()

    assert rc == 0
    assert "aviso: sobrescrevendo" in captured.err
    assert soda.load_room_state() == {"api": "v1", "id": 43, "name": ""}


def test_publish_v1_saves_state_and_close_uses_v1(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    fake = FakeTransport(
        [http_response(200, {"data": {"id": 7}}), http_response(200, {"ok": True})]
    )
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    assert soda.main(["publish", "--link", LINK]) == 0
    assert soda.load_room_state() == {"api": "v1", "id": 7, "name": ""}

    assert soda.main(["close"]) == 0
    call = fake.calls[1]
    assert call["method"] == "POST"
    assert call["url"] == "https://soda-arcade.com/api/room/close"
    assert call["body"] == b""
    assert soda.load_room_state() is None


def test_close_uses_v2_state_and_removes_it(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    soda.save_room_state(42, "Sala do lowlat")

    fake = FakeTransport([http_response(200, {"ok": True})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(["close"])
    captured = capsys.readouterr()

    assert rc == 0
    call = fake.calls[0]
    assert call["method"] == "DELETE"
    assert call["url"] == "https://soda-arcade.com/api/v2/room/42"
    assert call["body"] is None
    assert call["headers"]["Accept"] == "application/json, text/plain, */*"
    assert call["headers"]["Authorization"] == "Bearer tok"
    assert "42" in captured.out
    assert soda.load_room_state() is None


def test_close_explicit_v2_id(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    soda.save_room_state(99, "Sala do lowlat")

    fake = FakeTransport([http_response(200, {"ok": True})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(["close", "--id", "99"])
    assert rc == 0
    assert fake.calls[0]["method"] == "DELETE"
    assert fake.calls[0]["url"] == "https://soda-arcade.com/api/v2/room/99"
    assert soda.load_room_state() is None


def test_close_falls_back_to_v1_without_state(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("SODA_TOKEN", "tok")
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")

    fake = FakeTransport([http_response(200, {"ok": True})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(["close"])
    assert rc == 0
    assert fake.calls[0]["method"] == "POST"
    assert fake.calls[0]["url"] == "https://soda-arcade.com/api/room/close"
    assert fake.calls[0]["body"] == b""


def test_login_non_tty_password_has_clean_error(monkeypatch, capsys):
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    monkeypatch.setenv("SODA_EMAIL", "a@b.c")

    class NoTTY:
        def isatty(self):
            return False

    monkeypatch.setattr(soda.sys, "stdin", NoTTY())
    monkeypatch.setattr(
        soda,
        "HttpTransport",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("login nao deve chamar a rede sem senha")
        ),
    )

    rc = soda.main(["login", "--no-store"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "Senha Soda Arcade" in captured.err
    assert "nao e interativa" in captured.err
    assert "Traceback" not in captured.err


def test_login_cli_no_store_prints_token_without_password(monkeypatch, capsys):
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    monkeypatch.setenv("SODA_EMAIL", "a@b.c")
    monkeypatch.setattr(soda.getpass, "getpass", lambda prompt="": "pw")

    class TTY:
        def isatty(self):
            return True

    monkeypatch.setattr(soda.sys, "stdin", TTY())

    fake = FakeTransport([http_response(200, {"data": {"token": "tok-cli"}})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)
    monkeypatch.setattr(
        soda,
        "keyring_store",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("--no-store nao pode gravar no keyring")
        ),
    )

    rc = soda.main(["login", "--no-store"])
    captured = capsys.readouterr()

    assert rc == 0
    assert "tok-cli" in captured.out
    assert "pw" not in captured.out
    assert "csecret-456" not in captured.out
    body = json.loads(fake.calls[0]["body"].decode("utf-8"))
    assert body["password"] == "pw"


def test_login_placeholder_rejected_before_network(monkeypatch, capsys):
    monkeypatch.setenv("SODA_CLIENT_ID", "...")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    monkeypatch.setenv("SODA_EMAIL", "a@b.c")
    monkeypatch.setattr(
        soda,
        "HttpTransport",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("placeholder nao pode chamar a rede")
        ),
    )

    rc = soda.main(["login", "--no-store"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "parece placeholder" in captured.err
    assert "client app registrado" in captured.err
    assert "Traceback" not in captured.err


def test_login_debug_redacts_secrets_and_shows_status(monkeypatch, capsys):
    monkeypatch.setenv("SODA_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SODA_CLIENT_SECRET", "csecret-456")
    monkeypatch.setenv("SODA_EMAIL", "a@b.c")
    monkeypatch.setattr(soda.getpass, "getpass", lambda prompt="": "rev-pw-789")

    class TTY:
        def isatty(self):
            return True

    monkeypatch.setattr(soda.sys, "stdin", TTY())

    body = {
        "message": (
            "invalid code 654321 client cid-123 secret csecret-456 "
            "password rev-pw-789"
        )
    }
    fake = FakeTransport([http_response(401, body)])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    rc = soda.main(
        ["login", "--no-store", "--debug", "--code", "654321"]
    )
    captured = capsys.readouterr()

    assert rc == 1
    assert "[debug] POST https://soda-arcade.com/api/login" in captured.err
    assert "[debug] status: 401" in captured.err
    assert "client-id=env" in captured.err
    assert "client-secret=env" in captured.err
    assert "email=env" in captured.err
    assert "password=prompt" in captured.err
    assert "corpo redigido" in captured.err
    assert "***" in captured.err
    assert "cid-123" not in captured.err
    assert "csecret-456" not in captured.err
    assert "rev-pw-789" not in captured.err
    assert "654321" not in captured.err
    error_lines = [
        line for line in captured.err.splitlines() if line.startswith("erro:")
    ]
    assert len(error_lines) == 1
    assert "HTTP 401" in error_lines[0]
    assert "654321" not in error_lines[0]
    assert "cid-123" not in error_lines[0]
    assert "csecret-456" not in error_lines[0]


def test_logout_removes_all_keyring_keys(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(soda.shutil, "which", lambda name: "/usr/bin/secret-tool")
    monkeypatch.setattr(soda, "keyring_delete", lambda key: calls.append(key))

    rc = soda.main(["logout"])
    captured = capsys.readouterr()

    assert rc == 0
    assert calls == ["token", "client-id", "client-secret", "email"]
    assert "token, client-id, client-secret, email" in captured.out


def test_logout_keep_client_removes_only_token_and_email(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(soda.shutil, "which", lambda name: "/usr/bin/secret-tool")
    monkeypatch.setattr(soda, "keyring_delete", lambda key: calls.append(key))

    rc = soda.main(["logout", "--keep-client"])
    captured = capsys.readouterr()

    assert rc == 0
    assert calls == ["token", "email"]
    assert "token, email" in captured.out


def test_logout_missing_secret_tool_has_clean_error(monkeypatch, capsys):
    monkeypatch.setattr(soda.shutil, "which", lambda name: None)

    rc = soda.main(["logout"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "secret-tool nao encontrado" in captured.err
    assert "Traceback" not in captured.err


class _SecretToolResult:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _stub_secret_tool(monkeypatch, *, missing=(), failures=None):
    calls = []
    failures = failures or {}

    def fake_run(command, **kwargs):
        key = command[-1]
        calls.append(key)
        if key in failures:
            return _SecretToolResult(2, "", failures[key])
        if key in missing:
            return _SecretToolResult(1, "", "")
        return _SecretToolResult(0, "", "")

    monkeypatch.setattr(soda.shutil, "which", lambda name: "/usr/bin/secret-tool")
    monkeypatch.setattr(soda.subprocess, "run", fake_run)
    return calls


def test_logout_with_absent_keys_is_idempotent(monkeypatch, capsys):
    _clear_soda_env(monkeypatch)
    calls = _stub_secret_tool(
        monkeypatch,
        missing=("token", "client-id", "client-secret", "email"),
    )

    rc = soda.main(["logout"])
    captured = capsys.readouterr()

    assert rc == 0
    assert calls == ["token", "client-id", "client-secret", "email"]
    assert "credenciais removidas" in captured.out


def test_logout_keep_client_then_full_removes_client_keys(monkeypatch, capsys):
    _clear_soda_env(monkeypatch)
    calls = _stub_secret_tool(
        monkeypatch,
        missing=("token", "client-id", "client-secret", "email"),
    )

    assert soda.main(["logout", "--keep-client"]) == 0
    assert calls == ["token", "email"]

    calls.clear()
    assert soda.main(["logout"]) == 0
    assert calls == ["token", "client-id", "client-secret", "email"]


def test_logout_partial_keyring_continues_after_absent_keys(monkeypatch, capsys):
    _clear_soda_env(monkeypatch)
    calls = _stub_secret_tool(monkeypatch, missing=("token", "email"))

    rc = soda.main(["logout"])
    captured = capsys.readouterr()

    assert rc == 0
    assert calls == ["token", "client-id", "client-secret", "email"]
    assert "credenciais removidas" in captured.out


def test_logout_real_keyring_error_names_key(monkeypatch, capsys):
    _clear_soda_env(monkeypatch)
    _stub_secret_tool(monkeypatch, failures={"client-id": "db error"})

    rc = soda.main(["logout"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "client-id" in captured.err
    assert "db error" in captured.err
    assert "Traceback" not in captured.err


def test_logout_then_login_replaces_old_keyring_credentials(monkeypatch, capsys):
    store = {
        "token": "old-token",
        "client-id": "old-id",
        "client-secret": "old-secret",
        "email": "old@example.test",
    }
    monkeypatch.setattr(soda, "keyring_lookup", lambda key: store.get(key))
    monkeypatch.setattr(
        soda, "keyring_store", lambda key, value: store.__setitem__(key, value)
    )
    monkeypatch.setattr(soda, "keyring_delete", lambda key: store.pop(key, None))
    monkeypatch.setattr(soda.shutil, "which", lambda name: "/usr/bin/secret-tool")
    for name in ("SODA_TOKEN", "SODA_CLIENT_ID", "SODA_CLIENT_SECRET", "SODA_EMAIL"):
        monkeypatch.delenv(name, raising=False)

    assert soda.main(["logout"]) == 0
    assert store == {}

    monkeypatch.setattr(
        "builtins.input",
        lambda prompt="": "new-id"
        if "Client ID" in prompt
        else "new@example.test",
    )
    monkeypatch.setattr(
        soda.getpass,
        "getpass",
        lambda prompt="": "new-secret" if "secret" in prompt else "new-pw",
    )

    class TTY:
        def isatty(self):
            return True

    monkeypatch.setattr(soda.sys, "stdin", TTY())
    fake = FakeTransport([http_response(200, {"data": {"token": "new-token"}})])
    monkeypatch.setattr(soda, "HttpTransport", lambda *a, **k: fake)

    assert soda.main(["login"]) == 0
    assert store == {
        "token": "new-token",
        "client-id": "new-id",
        "client-secret": "new-secret",
        "email": "new@example.test",
    }


def test_docs_do_not_use_literal_ellipsis_credentials():
    text = DOCS.read_text(encoding="utf-8")
    assert "SODA_CLIENT_ID='...'" not in text
    assert "SODA_CLIENT_SECRET='...'" not in text
    assert "SODA_TOKEN='...'" not in text
