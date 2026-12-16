"""Testes do tema configurável (puros, sem gi/GTK)."""
import json
import urllib.parse

import theme


def test_defaults_when_file_missing(tmp_path):
    assert theme.load(tmp_path / "nao-existe.json") == theme.DEFAULT_THEME


def test_defaults_when_path_is_directory(tmp_path):
    # Caminho ilegível não pode quebrar: cai nos defaults.
    assert theme.load(tmp_path) == theme.DEFAULT_THEME


def test_partial_merge(tmp_path):
    path = tmp_path / "theme.json"
    path.write_text(json.dumps({"primary": "#ff0000", "background_dim": 0.2}))
    loaded = theme.load(path)
    assert loaded["primary"] == "#ff0000"
    assert loaded["background_dim"] == 0.2
    assert loaded["background"] == theme.DEFAULT_THEME["background"]
    assert set(loaded) == set(theme.DEFAULT_THEME)


def test_invalid_values_ignored(tmp_path):
    path = tmp_path / "theme.json"
    path.write_text(json.dumps({
        "primary": "vermelho",
        "text": "#12345",
        "border": 42,
        "background_dim": "muito",
        "background_image": 7,
        "chave-desconhecida": "#ffffff",
    }))
    assert theme.load(path) == theme.DEFAULT_THEME


def test_corrupt_file_falls_back(tmp_path):
    path = tmp_path / "theme.json"
    path.write_text("{isto nao e json")
    assert theme.load(path) == theme.DEFAULT_THEME
    path.write_text("[1, 2, 3]")
    assert theme.load(path) == theme.DEFAULT_THEME


def test_dim_is_clamped(tmp_path):
    path = tmp_path / "theme.json"
    for raw, expected in ((2, 1.0), (-1, 0.0), (0.25, 0.25), ("0.75", 0.75)):
        path.write_text(json.dumps({"background_dim": raw}))
        assert theme.load(path)["background_dim"] == expected


def test_short_and_alpha_colors_accepted(tmp_path):
    path = tmp_path / "theme.json"
    path.write_text(json.dumps({"background": "#11223344", "text": "#aAbBcC"}))
    loaded = theme.load(path)
    assert loaded["background"] == "#11223344"
    assert loaded["text"] == "#aAbBcC"


def test_panel_css_uses_theme_values():
    custom = dict(
        theme.DEFAULT_THEME,
        primary="#123456",
        background="#000000",
        border="#abcdef",
    )
    css = theme.panel_css(custom)
    for color in ("#123456", "#000000", "#abcdef"):
        assert color in css
    assert "button.primary" in css
    assert "url(" not in css


def test_panel_css_background_image_and_dim():
    custom = dict(
        theme.DEFAULT_THEME,
        background_image="/tmp/minha imagem.png",
        background_dim=0.25,
    )
    css = theme.panel_css(custom)
    assert 'url("file:///tmp/minha%20imagem.png")' in css
    assert "background-size: cover" in css
    assert "background-position: center" in css
    assert "rgba(0, 0, 0, 0.250)" in css


def test_overlay_css_stays_transparent_without_image():
    css = theme.overlay_css(theme.DEFAULT_THEME)
    assert theme.DEFAULT_THEME["overlay_text"] in css
    assert theme.DEFAULT_THEME["overlay_shadow"] in css
    assert "background-image" not in css


def test_overlay_css_with_image():
    css = theme.overlay_css(dict(theme.DEFAULT_THEME, background_image="/tmp/foto.png"))
    assert "background-image" in css
    assert "foto.png" in css
    assert "background-size: cover" in css


def test_image_to_uri_escapes_spaces_unicode_and_quotes(tmp_path):
    path = tmp_path / 'foto ção "1".png'
    uri = theme.image_to_uri(str(path))
    assert uri.startswith("file:///")
    assert " " not in uri
    assert '"' not in uri
    parsed = urllib.parse.urlsplit(uri)
    assert urllib.parse.unquote(parsed.path) == str(path)
    assert theme.image_to_uri("") == ""
    assert theme.image_to_uri(None) == ""


def test_theme_path_respects_xdg(monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/xdg")
    assert theme.theme_path() == "/tmp/xdg/lowlat/theme.json"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", "/home/fulano")
    assert theme.theme_path() == "/home/fulano/.config/lowlat/theme.json"


def test_image_path_expands_home(monkeypatch):
    monkeypatch.setenv("HOME", "/home/fulano")
    assert theme.image_path("~/foto.png") == "/home/fulano/foto.png"
    assert theme.image_path("") == ""
    assert theme.image_path(None) == ""


def test_save_load_roundtrip(tmp_path):
    path = tmp_path / "sub" / "theme.json"
    custom = dict(
        theme.DEFAULT_THEME,
        primary="#010203",
        background_image="/tmp/a b.png",
        background_dim=0.75,
    )
    theme.save(custom, path)
    assert path.exists()
    assert path.stat().st_mode & 0o777 == 0o600
    assert theme.load(path) == custom
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["primary"] == "#010203"
    assert not list(path.parent.glob("*.tmp*"))


def test_save_replaces_existing_file(tmp_path):
    path = tmp_path / "theme.json"
    theme.save(dict(theme.DEFAULT_THEME, text="#111111"), path)
    theme.save(dict(theme.DEFAULT_THEME, text="#222222"), path)
    assert theme.load(path)["text"] == "#222222"
