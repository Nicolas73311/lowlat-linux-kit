"""Testes do card Soda Arcade, sem GTK, rede ou keyring real."""

import json

import pytest

import soda_arcade_panel as panel
import soda_arcade_publish as soda

PEER = "A" * 27
SECRET = "deadbeef"
LINK = "https://parsec.gg/g/%s/%s/" % (PEER, SECRET)


class FakeTransport:
    """Mesmo transporte falso usado nos testes do script; nada de urlopen."""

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
        return self.responses.pop(0)


def form(**overrides):
    values = {
        "name": "Sala do lowlat",
        "game": "Street Fighter",
        "tags": "Fighting, Competitive",
        "user_limit": 4,
        "description": "Sessão aberta",
    }
    values.update(overrides)
    return values


def test_validate_form_normalizes_fields():
    result = panel.validate_form(**form(name="  Sala do lowlat  ", user_limit="7"))
    assert result == {
        "name": "Sala do lowlat",
        "game": "Street Fighter",
        "tags": ["Fighting", "Competitive"],
        "user_limit": 7,
        "description": "Sessão aberta",
    }


def test_validate_form_name_bounds():
    for bad in ("", "  ", "ab", "x" * 51):
        with pytest.raises(soda.SodaError):
            panel.validate_form(**form(name=bad))
    assert panel.validate_form(**form(name="abc"))["name"] == "abc"
    assert panel.validate_form(**form(name="x" * 50))["name"] == "x" * 50


def test_validate_form_tags_limit_and_optional_empty():
    assert panel.validate_form(**form(tags=""))["tags"] == []
    assert panel.validate_form(**form(tags=" Fighting , "))["tags"] == ["Fighting"]
    with pytest.raises(soda.SodaError):
        panel.validate_form(**form(tags="a,b,c,d,e,f"))


def test_validate_form_guest_limit_and_description():
    for bad in (0, 21, "x", None):
        with pytest.raises(soda.SodaError):
            panel.validate_form(**form(user_limit=bad))
    for good in (1, 20, "3"):
        assert panel.validate_form(**form(user_limit=good))["user_limit"] == int(good)
    with pytest.raises(soda.SodaError):
        panel.validate_form(**form(description="x" * 501))


def test_publish_ready_requires_share_and_valid_name():
    assert panel.publish_ready(LINK, True, "Sala") is True
    assert panel.publish_ready("", True, "Sala") is False
    assert panel.publish_ready(LINK, False, "Sala") is False
    assert panel.publish_ready(LINK, True, " ab ") is False
    assert panel.publish_ready(LINK, True, "x" * 51) is False


def test_publish_blocker_without_link_share_or_room():
    assert "Nenhum link" in panel.publish_blocker("", True, None)
    assert "desligado" in panel.publish_blocker(LINK, False, None)
    assert panel.publish_blocker(LINK, True, None) is None
    tracked = {"api": "v2", "id": 42, "name": "Sala"}
    message = panel.publish_blocker(LINK, True, tracked)
    assert "v2 id 42" in message and "Encerrar" in message


def test_format_status_not_connected_and_connected():
    offline = panel.format_status(False)
    assert offline["headline"] == "Não conectado"
    assert offline["pill_class"] == "pill-off"

    online = panel.format_status(True, share_enabled=True)
    assert online["headline"] == "Conectado"
    assert online["pill_class"] == "pill-on"

    disabled = panel.format_status(True, share_enabled=False)
    assert "Compartilhamento desligado" in disabled["detail"]


def test_format_status_published_room_and_warnings():
    room = {"api": "v2", "id": 42, "name": "Sala do lowlat"}
    published = panel.format_status(True, room=room, share_enabled=True)
    assert published["headline"] == "Sala publicada"
    assert published["pill_class"] == "pill-live"
    assert "Sala do lowlat" in published["detail"]
    assert "id 42" in published["detail"]

    no_share = panel.format_status(True, room=room, share_enabled=False)
    assert "Encerrar continua disponível" in no_share["detail"]

    expired = panel.format_status(True, room=room, share_enabled=True, expired=True)
    assert "sessão expirada" in expired["detail"]

    logged_out = panel.format_status(False, room=room, share_enabled=True)
    assert "não conectado" in logged_out["detail"]


def test_format_status_expired_and_busy():
    expired = panel.format_status(False, expired=True)
    assert expired["headline"] == "Sessão expirada"
    assert expired["pill_class"] == "pill-warn"
    assert "token não foi apagado" in expired["detail"]

    busy = panel.format_status(True, share_enabled=True, busy="Publicando...")
    assert busy["detail"].startswith("Publicando...")


def test_build_v2_from_form_uses_script_payload():
    values = panel.validate_form(**form())
    body = panel.build_v2_from_form(LINK, values)
    assert body["type"] == "parsec"
    assert body["name"] == "Sala do lowlat"
    assert body["user_limit"] == 4
    assert body["meta"]["game"] == {"name": "Street Fighter"}
    assert body["meta"]["info"]["tags"] == ["Fighting", "Competitive"]
    assert body["meta"]["info"]["description"] == "Sessão aberta"
    assert body["meta"]["parsec"] == {"link": LINK}


def test_create_room_v2_with_panel_body_uses_fake_transport():
    transport = FakeTransport(
        [
            soda.HttpResponse(
                status=200,
                body=json.dumps({"data": {"id": 42}}).encode("utf-8"),
                headers={},
            )
        ]
    )
    client = soda.SodaClient(
        client_id="cid-123", client_secret="csecret-456", transport=transport
    )
    body = panel.build_v2_from_form(LINK, panel.validate_form(**form()))
    room_id, _ = client.create_room_v2(
        token="tok-789", body=body, extra_secrets=(SECRET,)
    )
    assert room_id == 42
    call = transport.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/v2/room")
    assert call["headers"]["Authorization"] == "Bearer tok-789"
    assert json.loads(call["body"])["name"] == "Sala do lowlat"


def test_auth_error_detection_and_redaction():
    assert panel.is_auth_error(soda.SodaError("x", status=401)) is True
    assert panel.is_auth_error(soda.SodaError("x", status=403)) is False
    assert panel.is_auth_error(RuntimeError("401")) is False

    error = soda.SodaError("token abc e secret deadbeef", status=401)
    text = panel.error_text(error, ("abc", SECRET))
    assert "abc" not in text and SECRET not in text
    assert "HTTP 401" in text and "***" in text
