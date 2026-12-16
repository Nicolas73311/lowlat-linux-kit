#!/usr/bin/env python3
"""Tema configurável do painel e do overlay do lowlat.

Lógica pura: este módulo não importa `gi`, então pode ser testado sem GTK.
O painel e o overlay carregam o mesmo `theme.json`
(`$XDG_CONFIG_HOME/lowlat/theme.json` ou `~/.config/lowlat/theme.json`) e
aplicam o CSS gerado aqui como override por cima do CSS base, via
`Gtk.CssProvider`.

Os defaults são exatamente as cores do CSS atual do painel
(`desktop_app.py`) e do overlay (`chat_overlay.py`): sem customização o
visual não muda.
"""
import json
import os
import pathlib
import re

# Chaves de cor aceitas: #RRGGBB ou #RRGGBBAA.
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")

# Ordem aqui é a ordem exibida na UI de personalização.
DEFAULT_THEME = {
    # Painel
    "background": "#141418",
    "surface": "#1d1d24",
    "surface_alt": "#17171d",
    "header": "#1a1a20",
    "border": "#2a2a34",
    "text": "#ececf1",
    "muted": "#93939f",
    "primary": "#8b5cf6",
    "primary_text": "#ffffff",
    "positive": "#6ee7a0",
    "negative": "#f09a9a",
    "warning": "#f5c451",
    # Overlay de chat
    "overlay_text": "#ffffff",
    "overlay_shadow": "#000000",
    # Imagem de fundo (vazio = só a cor) e camada de escurecimento (0..1)
    "background_image": "",
    "background_dim": 0.5,
}

COLOR_KEYS = tuple(
    key for key, value in DEFAULT_THEME.items()
    if isinstance(value, str) and value.startswith("#")
)


def theme_path(environ=None):
    """Caminho do theme.json: XDG_CONFIG_HOME tem precedência sobre ~/.config."""
    environ = os.environ if environ is None else environ
    home = environ.get("HOME") or os.path.expanduser("~")
    config_home = environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return os.path.join(config_home, "lowlat", "theme.json")


def _is_color(value):
    return isinstance(value, str) and bool(_HEX_RE.match(value))


def _css_color(value):
    """Cor validada como valor que o GTK 3 entende.

    #RRGGBB passa igual; #RRGGBBAA vira rgba(r, g, b, a), pois o GTK 3
    rejeita hex de 8 dígitos ("Junk at end of value for color"). Valor
    inválido cai no fundo padrão em vez de gerar CSS quebrado.
    """
    if not _is_color(value):
        value = DEFAULT_THEME["background"]
    if len(value) == 9:
        red = int(value[1:3], 16)
        green = int(value[3:5], 16)
        blue = int(value[5:7], 16)
        alpha = int(value[7:9], 16) / 255
        return f"rgba({red}, {green}, {blue}, {alpha:.3f})"
    return value


def _clamp_dim(value):
    """0..1 como float; None quando o valor não é um número utilizável."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return min(1.0, max(0.0, number))


def _normalize(data):
    """Merge com os defaults, validando cor, imagem e escurecimento.

    Arquivo parcial é permitido; chaves desconhecidas e valores inválidos
    são ignorados sem quebrar.
    """
    result = dict(DEFAULT_THEME)
    if not isinstance(data, dict):
        return result
    for key, value in data.items():
        if key in COLOR_KEYS:
            if _is_color(value):
                result[key] = value
        elif key == "background_image":
            if isinstance(value, str):
                result[key] = value.strip()
        elif key == "background_dim":
            dim = _clamp_dim(value)
            if dim is not None:
                result[key] = dim
    return result


def load(path=None):
    """Lê o tema do disco; ausente, ilegível ou corrompido devolve os defaults."""
    path = theme_path() if path is None else path
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return dict(DEFAULT_THEME)
    return _normalize(data)


def save(theme, path=None):
    """Grava o tema de forma atômica (tmp + os.replace), modo 600.

    Cria o diretório se faltar. Levanta OSError se não conseguir gravar;
    a UI decide o que mostrar. Retorna o dicionário normalizado gravado.
    """
    path = theme_path() if path is None else path
    data = _normalize(theme)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        # O_EXCL + modo 600: o arquivo temporário nunca fica legível por
        # outros usuários, nem na janela entre criar e renomear.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return data


def image_path(path):
    """Caminho absoluto da imagem (expande ~); '' quando não há caminho."""
    if not isinstance(path, str) or not path.strip():
        return ""
    return os.path.abspath(os.path.expanduser(path))


def image_readable(path):
    """True se a imagem existe e pode ser lida (mesma regra em painel/overlay)."""
    resolved = image_path(path)
    return bool(resolved) and os.path.isfile(resolved) and os.access(resolved, os.R_OK)


def image_to_uri(path):
    """Caminho -> URI `file://` percent-encoded, seguro dentro de url("...").

    Espaços, acentos, aspas e demais caracteres especiais viram %XX, como
    o CSS exige. Caminho vazio devolve string vazia.
    """
    absolute = image_path(path)
    if not absolute:
        return ""
    return pathlib.Path(absolute).as_uri()


def _image_rule(selector, theme):
    """Regra opcional de imagem de fundo com a camada de escurecimento."""
    uri = image_to_uri(theme.get("background_image", ""))
    if not uri:
        return ""
    dim = theme.get("background_dim", DEFAULT_THEME["background_dim"])
    shade = f"rgba(0, 0, 0, {float(dim):.3f})"
    return (
        f"{selector} {{\n"
        f"  background-image: linear-gradient({shade}, {shade}), url(\"{uri}\");\n"
        "  background-size: cover;\n"
        "  background-position: center;\n"
        "  background-repeat: no-repeat;\n"
        "}\n"
    )


def panel_css(theme=None):
    """CSS de override do painel (aplicado por cima do CSS base).

    Só redefine propriedades cujo valor default já é o do CSS base, então
    com os defaults o visual é idêntico ao atual.
    """
    t = _normalize(theme or {})
    c = {key: _css_color(t[key]) for key in COLOR_KEYS}
    rules = [
        "/* lowlat: override de tema (painel) */",
        f"window {{ background-color: {c['background']}; color: {c['text']}; }}",
        f"headerbar {{ background-color: {c['header']}; }}",
        f".card {{ background-color: {c['surface']}; border-color: {c['border']}; }}",
        f".metric {{ background-color: {c['surface_alt']}; }}",
        f".chat-scroll {{ background-color: {c['surface_alt']}; border-color: {c['border']}; }}",
        f"textview.chat-view, textview.chat-view text {{ background-color: {c['surface_alt']}; }}",
        f"entry, spinbutton, combobox button {{ background-color: {c['surface_alt']}; }}",
        f".muted {{ color: {c['muted']}; }}",
        f"button.primary {{ background-color: {c['primary']}; border-color: {c['primary']}; color: {c['primary_text']}; }}",
        f"button.toggle:checked {{ background-color: {c['primary']}; border-color: {c['primary']}; color: {c['primary_text']}; }}",
        f".pill-on {{ color: {c['positive']}; }}",
        f".pill-warn {{ color: {c['warning']}; }}",
        f"button.danger {{ color: {c['negative']}; }}",
    ]
    image = _image_rule("window", t)
    if image:
        rules.append(image.rstrip("\n"))
    return "\n".join(rules) + "\n"


def overlay_css(theme=None):
    """CSS de override do overlay de chat.

    Sem imagem o overlay continua 100% transparente (só texto e contorno);
    com imagem, a janela ganha a imagem cobrindo a área e a camada de
    escurecimento, mantendo o texto legível.
    """
    t = _normalize(theme or {})
    c = {key: _css_color(t[key]) for key in COLOR_KEYS}
    shadow = c["overlay_shadow"]
    rules = [
        "/* lowlat: override de tema (overlay) */",
        (
            f"label.chat-overlay {{ color: {c['overlay_text']}; "
            f"text-shadow: 2px 0 0 {shadow}, -2px 0 0 {shadow}, "
            f"0 2px 0 {shadow}, 0 -2px 0 {shadow}, "
            f"1px 1px 0 {shadow}, -1px -1px 0 {shadow}, "
            f"1px -1px 0 {shadow}, -1px 1px 0 {shadow}; }}"
        ),
    ]
    image = _image_rule("window, window.background", t)
    if image:
        rules.append(image.rstrip("\n"))
    return "\n".join(rules) + "\n"
