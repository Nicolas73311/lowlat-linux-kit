#!/usr/bin/env python3
"""Painel de controle do lowlat no desktop.

Interface GTK independente (baseada no painel do Open-Parsec for Linux, MIT)
que fala diretamente com /run/lowlatd/session como um tray extra: status,
convidados, permissoes, aprovacao e latencias. Nao substitui o icone da bandeja.
"""
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import wave

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, GLib, Gio, Gdk

from host_channel import Channel
from soda_arcade_panel import SodaArcadeCard
import theme

DEVICES = (("gamepad", 0), ("keyboard", 1), ("mouse", 2))
DEVICE_NAMES = {"gamepad": "Gamepad", "keyboard": "Teclado", "mouse": "Mouse"}
THEME_LABELS = {
    "background": "Fundo da janela",
    "surface": "Cards",
    "surface_alt": "Campos e chat",
    "header": "Barra de título",
    "border": "Bordas",
    "text": "Texto",
    "muted": "Texto secundário",
    "primary": "Destaque",
    "primary_text": "Texto do destaque",
    "positive": "Positivo",
    "negative": "Negativo",
    "warning": "Atenção",
    "overlay_text": "Overlay: texto",
    "overlay_shadow": "Overlay: contorno",
}
BITRATES = (5, 10, 20, 50)
CHAT_MAX_LINES = 200
CHAT_ENTRY_LIMIT = 1000
CHAT_MAX_BYTES = 1023


def chat_fits(text):
    """O daemon recusa chat com mais de 1023 bytes UTF-8 (channel.rs, is_chat)."""
    return len(text.encode("utf-8")) <= CHAT_MAX_BYTES


CSS = b"""
window { background: #141418; color: #ececf1; }
headerbar { background: #1a1a20; border-bottom: 1px solid #292932; box-shadow: none; min-height: 46px; }
headerbar button { background: transparent; border: none; padding: 6px; }
headerbar button:hover { background: #26262f; }
.app-title { font-size: 16px; font-weight: 800; }
.muted { color: #93939f; font-size: 12px; }
.h2 { font-size: 11px; font-weight: 700; color: #8b8b98; }
.card { background: #1d1d24; border: 1px solid #2a2a34; border-radius: 14px; padding: 16px; }
.approval { background: #2a2314; border: 1px solid #6b5420; border-radius: 14px; padding: 16px; }
.approval-title { font-weight: 700; font-size: 14px; }
.pill { border-radius: 999px; padding: 2px 10px; font-size: 12px; font-weight: 700; }
.pill-on { background: #16351f; color: #6ee7a0; }
.pill-off { background: #26262f; color: #9aa4b2; }
.pill-warn { background: #3a2f14; color: #f5c451; }
.pill-live { background: #2b2145; color: #c4a7ff; }
button { background: #26262f; color: #e8e8ee; border: 1px solid #34343f; box-shadow: none; padding: 7px 14px; border-radius: 9px; font-weight: 600; }
button:hover { background: #2f2f3a; }
button:active { background: #383844; }
button.primary { background: #8b5cf6; border-color: #8b5cf6; color: #ffffff; }
button.primary:hover { background: #9a72f7; }
button.danger { background: transparent; border-color: #433033; color: #f09a9a; }
button.danger:hover { background: #33232a; }
button.toggle { border-radius: 9px; }
button.toggle:checked { background: #8b5cf6; border-color: #8b5cf6; color: #ffffff; }
.linked button { border-radius: 0; }
.linked button:first-child { border-radius: 9px 0 0 9px; }
.linked button:last-child { border-radius: 0 9px 9px 0; }
.metric { background: #17171d; border-radius: 10px; padding: 8px 10px; }
.metric-value { font-weight: 700; font-size: 15px; }
.metric-label { color: #8b8b98; font-size: 11px; }
.chat-scroll { background: #17171d; border: 1px solid #2a2a34; border-radius: 8px; }
textview.chat-view, textview.chat-view text { background: #17171d; color: #e6e6ec; font-family: monospace; font-size: 12px; }
.toast { background: #2a2a34; border: 1px solid #34343f; border-radius: 10px; padding: 10px 14px; }
.empty-icon { font-size: 34px; color: #4a4a58; }
switch { background: #26262f; }
entry, spinbutton, combobox button { background: #17171d; border: 1px solid #34343f; border-radius: 8px; color: #ececf1; }
"""


def format_elapsed(seconds):
    """Tempo decorrido em texto curto: `há HH:MM:SS`.

    A contagem é feita pelo painel: o daemon não publica o instante da
    conexão, então reiniciar o painel ou perder a conexão com o host zera
    o contador de cada convidado. Valores inválidos, `None`, `inf`/`nan`
    ou negativos caem no fallback sem números.
    """
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "há --:--:--"
    if not math.isfinite(value) or value < 0:
        return "há --:--:--"
    total = int(value)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"há {hours:02d}:{minutes:02d}:{secs:02d}"


def chat_stamp(ts):
    """Hora local da mensagem; texto de horário nunca vira markup."""
    try:
        return time.strftime("%H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "--:--"


def chat_line(message):
    """Uma linha do chat em texto puro: `[HH:MM] Nome: texto`."""
    if not isinstance(message, dict):
        return ""
    guest = message.get("guest")
    if guest is None:
        name = "Host"
    else:
        name = message.get("name")
        if not isinstance(name, str) or not name.strip():
            name = f"Convidado {guest}"
        name = name.replace("\r", " ").replace("\n", " ").strip()
    text = message.get("text")
    if not isinstance(text, str):
        text = ""
    # Uma mensagem é uma linha só; quebras vindas do peer não quebram o formato.
    text = text.replace("\r", " ").replace("\n", " ")
    return f"[{chat_stamp(message.get('ts'))}] {name}: {text}"


def chat_plan(messages, last_seq):
    """Decide como atualizar a lista a partir do ring do host.

    Retorna (modo, mensagens_novas, novo_ultimo_seq), com modo em
    unavailable/clear/keep/append/rebuild. O ring chega do mais antigo para o
    mais novo; `last_seq` é o último seq já mostrado pelo painel.
    """
    if not isinstance(messages, list):
        return ("unavailable", [], None)
    valid = [
        m for m in messages
        if isinstance(m, dict)
        and isinstance(m.get("seq"), int)
        and not isinstance(m.get("seq"), bool)
    ]
    if not valid:
        return ("clear", [], None)
    newest = valid[-1]["seq"]
    if last_seq is None:
        return ("rebuild", valid, newest)
    if newest == last_seq:
        return ("keep", [], last_seq)
    if newest < last_seq:
        return ("rebuild", valid, newest)
    fresh = [m for m in valid if m["seq"] > last_seq]
    # Um buraco (o ring descartou linhas que o painel não viu) pede reconstrução.
    if not fresh or fresh[0]["seq"] != last_seq + 1:
        return ("rebuild", valid, newest)
    return ("append", fresh, newest)


def approval_path():
    runtime = GLib.get_user_runtime_dir() or f"/run/user/{os.getuid()}"
    return os.path.join(runtime, "lowlat-approval.json")


def clear_approval_file():
    try:
        os.unlink(approval_path())
    except OSError:
        pass


def write_approval_file(ident, label):
    path = approval_path()
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w") as fh:
            json.dump({"id": ident, "label": label, "ts": time.time()}, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        pass


def local_sink():
    """Sink físico local para o alerta — nunca o LowlatSink virtual."""
    # Mesma resolução de audio/config.py: XDG_CONFIG_HOME tem precedência.
    config_home = os.environ.get(
        "XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")
    )
    env_file = os.path.join(config_home, "lowlat", "audio.env")
    config = {}
    try:
        with open(env_file) as fh:
            for line in fh:
                key, sep, value = line.strip().partition("=")
                if sep:
                    config[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    if config.get("LOWLAT_HARDWARE"):
        return config["LOWLAT_HARDWARE"]

    def output(*args):
        return subprocess.check_output(
            args, text=True, stderr=subprocess.DEVNULL, timeout=5
        )

    sinks, modules = [], []
    try:
        sinks = json.loads(output("pactl", "-f", "json", "list", "sinks"))
        modules = json.loads(output("pactl", "-f", "json", "list", "modules"))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass

    virtual = set()
    for module in modules:
        if module.get("name") == "module-null-sink":
            for part in str(module.get("argument", "")).split():
                if part.startswith("sink_name="):
                    virtual.add(part.split("=", 1)[1])

    def safe(name):
        name = (name or "").strip()
        return bool(name) and name not in virtual and "lowlat" not in name.lower()

    names = [s.get("name") for s in sinks if isinstance(s, dict)]
    analog = [n for n in names if safe(n) and "analog" in n.lower()]
    if analog:
        return analog[0]

    # O default só vale se não for o bus virtual usado durante a hospedagem.
    try:
        default = output("pactl", "get-default-sink").strip()
    except (OSError, subprocess.SubprocessError):
        default = ""
    if safe(default):
        return default

    # Último recurso: LOWLAT_SINK da config, desde que não seja o bus virtual.
    if safe(config.get("LOWLAT_SINK")):
        return config["LOWLAT_SINK"]
    return None


def ensure_approval_wav():
    """Bip de dois tons gerado localmente (880/1175 Hz, ~0,12 s cada)."""
    path = os.path.join(os.path.expanduser("~"), ".cache", "lowlat", "approval.wav")
    if os.path.exists(path):
        return path
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rate, duration = 44100, 0.12
        frames = []
        for freq in (880, 1175):
            count = int(rate * duration)
            for i in range(count):
                envelope = min(1.0, i / 200.0, (count - i) / 300.0)
                sample = math.sin(2 * math.pi * freq * i / rate) * envelope
                frames.append(struct.pack("<h", int(sample * 12000)))
        with wave.open(path, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(b"".join(frames))
        return path
    except (OSError, wave.Error):
        return None


class App(Gtk.Application):
    def __init__(self):
        super().__init__(
            application_id="com.lowlat.panel",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self.state = {}
        self.online = False
        self.rows = {}
        # id do convidado -> time.monotonic() da primeira vez visto conectado.
        # Vive só no painel: o daemon não manda timestamp de conexão.
        self.connected_since = {}
        self.guest_time_timer = None
        self.signature = None
        self.approval_seen = None
        self.link = ""
        self.background = "--background" in sys.argv
        self.toast_timer = None
        self.copy_timer = None
        self.chat_last_seq = None
        self.chat_supported = False
        self.chat_notice = None
        # Preferências do usuário: mesmo arquivo lido pelo overlay.
        self.theme = theme.load()
        self.connect("activate", self.activate_ui)

    # ---------- construcao ----------
    def activate_ui(self, *_):
        if hasattr(self, "window"):
            self.window.show_all()
            self.window.present()
            return

        self.hold()
        self.window = Gtk.ApplicationWindow(application=self, title="lowlat — controle")
        if hasattr(self.window, "set_focus_on_map"):
            self.window.set_focus_on_map(False)
        self.window.set_default_size(560, 700)
        self.window.set_size_request(460, 520)
        self.window.connect("delete-event", lambda w, e: (w.hide() or True))

        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.window.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        # O tema do usuário entra por cima do CSS base (prioridade USER).
        self.theme_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            self.window.get_screen(),
            self.theme_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_USER,
        )

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.window.add(outer)
        self.window.set_titlebar(self.build_header())

        self.stack = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            transition_duration=140,
        )
        outer.pack_start(self.stack, True, True, 0)

        self.host_page()
        self.guests_page()
        self.settings_page()

        # Um tick por segundo mantém os tempos de conexão legíveis.
        if self.guest_time_timer is None:
            self.guest_time_timer = GLib.timeout_add(1000, self.tick_guest_times)

        nav = Gtk.Box(spacing=0, margin_top=10, margin_bottom=12)
        nav.set_halign(Gtk.Align.CENTER)
        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self.stack)
        switcher.get_style_context().add_class("linked")
        nav.pack_start(switcher, False, False, 0)
        outer.pack_end(nav, False, False, 0)

        self.message = Gtk.Label(xalign=0, wrap=True)
        toast_box = Gtk.Box()
        toast_box.get_style_context().add_class("toast")
        toast_box.pack_start(self.message, True, True, 0)
        self.toast = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        self.toast.add(toast_box)
        holder = Gtk.Box(margin_start=16, margin_end=16)
        holder.pack_start(self.toast, True, True, 0)
        outer.pack_end(holder, False, False, 0)

        # Só agora o toast existe: apply_theme pode precisar avisar erro.
        self.apply_theme()

        self.channel = Channel(lambda online, state: GLib.idle_add(self.render, online, state))
        if not self.background:
            self.window.show_all()
        self.background = False

    def build_header(self):
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        titlebox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title = Gtk.Label(label="lowlat")
        title.get_style_context().add_class("app-title")
        titlebox.pack_start(title, False, False, 0)
        self.status_pill = Gtk.Label(label="off")
        self.status_pill.get_style_context().add_class("pill")
        self.status_pill.get_style_context().add_class("pill-off")
        titlebox.pack_start(self.status_pill, False, False, 0)
        header.set_custom_title(titlebox)

        refresh = Gtk.Button(label="↻")
        refresh.set_tooltip_text("Atualizar estado")
        refresh.connect("clicked", lambda *_: self.refresh())
        header.pack_end(refresh)

        quit_button = Gtk.Button(label="✕")
        quit_button.set_tooltip_text("Encerrar o host e o painel")
        quit_button.connect("clicked", lambda *_: self.quit_all())
        header.pack_end(quit_button)
        return header

    def page(self, name, key):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_start(20)
        box.set_margin_end(20)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        scroll.add(box)
        self.stack.add_titled(scroll, key, name)
        return box

    def card(self, parent, spacing=12, cls="card"):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
        box.get_style_context().add_class(cls)
        parent.pack_start(box, False, False, 0)
        return box

    def section(self, parent, text):
        lab = Gtk.Label(label=text, xalign=0)
        lab.get_style_context().add_class("h2")
        parent.pack_start(lab, False, False, 0)
        return lab

    def button(self, box, text, fn, cls=None, icon=None):
        b = Gtk.Button(label=text) if text else Gtk.Button()
        b.connect("clicked", lambda *_: fn())
        if cls:
            b.get_style_context().add_class(cls)
        box.pack_start(b, False, False, 0)
        return b

    def label(self, box, text, cls=None):
        lab = Gtk.Label(label=text, xalign=0, wrap=True, selectable=False)
        if cls:
            lab.get_style_context().add_class(cls)
        box.pack_start(lab, False, False, 0)
        return lab

    def tell(self, text):
        """Toast que some sozinho: não deixa a janela presa numa mensagem."""
        self.message.set_text(str(text))
        self.toast.set_reveal_child(True)
        if self.toast_timer is not None:
            GLib.source_remove(self.toast_timer)
        self.toast_timer = GLib.timeout_add_seconds(4, self.hide_toast)
        return False

    def hide_toast(self):
        self.toast_timer = None
        self.toast.set_reveal_child(False)
        return False

    def refresh(self):
        self.render(self.online, self.state)
        self.tell("Estado atualizado.")

    def quit_all(self):
        # A sala publicada no Soda Arcade NÃO é encerrada aqui: fechar o
        # painel não deve despublicar o link. As threads do card são daemon e
        # terminam junto com o processo; Encerrar é sempre explícito.
        # Todo caminho de saida devolve o audio ao sink fisico, inclusive este.
        if self.online:
            try:
                self.request({"shutdown": True})
            except (OSError, ValueError):
                pass
            self.audio("stop")
        self.quit()

    # ---------- pagina host ----------
    def host_page(self):
        box = self.page("Host", "host")

        card = self.card(box)
        head = Gtk.Box(spacing=10)
        self.status = Gtk.Label(label="Conectando ao host...", xalign=0)
        self.status.get_style_context().add_class("app-title")
        head.pack_start(self.status, False, False, 0)
        self.host_pill = Gtk.Label(label="—")
        self.host_pill.get_style_context().add_class("pill")
        self.host_pill.get_style_context().add_class("pill-off")
        head.pack_end(self.host_pill, False, False, 0)
        card.pack_start(head, False, False, 0)

        self.info = self.label(card, "", "muted")
        self.action = self.button(card, "Iniciar host", self.toggle_host, cls="primary")

        self.section(card, "BITRATE MÁXIMO")
        segmented = Gtk.Box(spacing=0)
        segmented.get_style_context().add_class("linked")
        self.bitrate_buttons = {}
        for n in BITRATES:
            b = Gtk.Button(label=f"{n}")
            b.set_tooltip_text(f"{n} Mbps")
            b.connect("clicked", lambda w, n=n: self.set_bitrate(n))
            segmented.pack_start(b, True, True, 0)
            self.bitrate_buttons[n] = b
        card.pack_start(segmented, False, False, 0)
        self.label(card, "Aplicado ao vivo, sem reiniciar o host.", "muted")

        self.approval_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.approval_box.get_style_context().add_class("approval")
        title = Gtk.Label(label="Pedido de conexão", xalign=0)
        title.get_style_context().add_class("approval-title")
        self.approval_box.pack_start(title, False, False, 0)
        self.approval_label = self.label(self.approval_box, "")
        self.label(self.approval_box, "O pedido expira em 30 segundos sem resposta.", "muted")
        row = Gtk.Box(spacing=8)
        self.button(row, "Permitir", lambda: self.decide(True), cls="primary")
        self.button(row, "Recusar", lambda: self.decide(False), cls="danger")
        self.approval_box.pack_start(row, False, False, 0)
        self.approval_box.hide()
        box.pack_start(self.approval_box, False, False, 0)

        summary_card = self.card(box)
        self.section(summary_card, "ESTADO DO STREAM")
        self.summary = self.label(summary_card, "")

        share_card = self.card(box)
        self.section(share_card, "COMPARTILHAR")
        share_row = Gtk.Box(spacing=8)
        self.share_button = self.button(share_row, "Ativar", self.toggle_share, cls="primary")
        self.rotate_button = self.button(share_row, "Rotacionar link", self.rotate_share)
        share_card.pack_start(share_row, False, False, 0)
        self.share_link = Gtk.Label(label="", xalign=0, wrap=True, selectable=True)
        share_card.pack_start(self.share_link, False, False, 0)
        self.share_copy = self.button(share_card, "Copiar link", self.copy_share_link)
        self.share_note = self.label(share_card, "", "muted")

        chat_card = self.card(box)
        self.section(chat_card, "CHAT")
        self.chat_scroll = Gtk.ScrolledWindow()
        self.chat_scroll.get_style_context().add_class("chat-scroll")
        self.chat_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.chat_scroll.set_size_request(-1, 140)
        self.chat_view = Gtk.TextView()
        self.chat_view.get_style_context().add_class("chat-view")
        self.chat_view.set_editable(False)
        self.chat_view.set_cursor_visible(False)
        self.chat_view.set_monospace(True)
        self.chat_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.chat_view.set_left_margin(8)
        self.chat_view.set_right_margin(8)
        self.chat_view.set_top_margin(6)
        self.chat_view.set_bottom_margin(6)
        self.chat_scroll.add(self.chat_view)
        chat_card.pack_start(self.chat_scroll, False, False, 0)

        chat_row = Gtk.Box(spacing=8)
        self.chat_entry = Gtk.Entry()
        self.chat_entry.set_placeholder_text("Mensagem para todos… (máx. 1023 bytes)")
        self.chat_entry.set_tooltip_text("Máx. 1023 bytes: o host recusa mensagens maiores")
        self.chat_entry.set_max_length(CHAT_ENTRY_LIMIT)
        self.chat_entry.set_hexpand(True)
        self.chat_entry.set_sensitive(False)
        self.chat_entry.connect("changed", self.chat_changed)
        self.chat_entry.connect("activate", lambda *_: self.send_chat())
        chat_row.pack_start(self.chat_entry, True, True, 0)
        self.chat_send = self.button(chat_row, "Enviar", self.send_chat, cls="primary")
        self.chat_send.set_sensitive(False)
        chat_card.pack_start(chat_row, False, False, 0)

        # O card cuida sozinho das threads de rede/keyring; o painel só passa
        # o link atual do share a cada frame de estado.
        self.soda_card = SodaArcadeCard(self, box)

        actions = self.card(box)
        self.section(actions, "OUTRAS AÇÕES")
        self.button(actions, "Abrir cliente Parsec", self.open_parsec)
        self.label(
            actions,
            "O cliente é somente visualização; a aprovação e as permissões ficam aqui.",
            "muted",
        )

    def toggle_host(self):
        if self.online:
            try:
                self.request({"shutdown": True})
                self.audio("stop")
                self.tell("Host parado; áudio devolvido ao sink físico.")
            except (OSError, ValueError) as error:
                self.tell(str(error))
        else:
            threading.Thread(target=self.start_host, daemon=True).start()
            self.tell("Iniciando o host (pode pedir autenticação)...")

    def start_host(self):
        try:
            done = subprocess.run(
                ["/usr/bin/pkexec", "systemctl", "start", "lowlatd.service"],
                capture_output=True, text=True, timeout=90,
            )
            if done.returncode:
                GLib.idle_add(self.tell, "Falha ao iniciar: " + (done.stderr.strip() or "pkexec"))
                return
            out = self.audio("start")
            GLib.idle_add(self.tell, "Host iniciado." + (" " + out if out else ""))
        except (OSError, subprocess.SubprocessError) as error:
            GLib.idle_add(self.tell, "Falha ao iniciar: " + str(error))

    def audio(self, action):
        try:
            done = subprocess.run(
                ["systemctl", "--user", action, "lowlat-audio-session.service"],
                capture_output=True, text=True, timeout=20,
            )
            return "" if done.returncode == 0 else (done.stderr.strip() or "roteamento de áudio falhou")
        except (OSError, subprocess.SubprocessError) as error:
            return str(error)

    def set_bitrate(self, mbps):
        self.request({"config": {"video": [{"encoderMaxBitrate": mbps}]}})
        self.tell(f"Bitrate solicitado: {mbps} Mbps.")

    def alert_approval(self, ident, label):
        """Notificação na área de trabalho + som no sink físico (nunca no bus).

        Roda na thread da UI: aqui só se escreve o arquivo e se envia a
        notificação. O som (pactl síncrono de até 5s) vai para uma thread
        daemon, pois nenhuma dessas chamadas pode travar o loop GTK.
        """
        write_approval_file(ident, label)
        try:
            note = Gio.Notification()
            note.set_title("lowlat — pedido de conexão")
            note.set_body(f"{label} quer se conectar")
            note.set_priority(Gio.NotificationPriority.HIGH)
            self.send_notification("lowlat-approval", note)
        except Exception:
            pass  # sem portal de notificações o painel continua funcionando

        threading.Thread(target=self.play_approval_sound, daemon=True).start()

    def play_approval_sound(self):
        """Bip no sink físico — sem tocar em widgets GTK nesta thread."""
        wav = ensure_approval_wav()
        if not wav:
            return
        sink = local_sink()
        try:
            if sink and shutil.which("pw-play"):
                cmd = ["pw-play", f"--target={sink}", wav]
            elif sink and shutil.which("paplay"):
                cmd = ["paplay", f"--device={sink}", wav]
            elif shutil.which("canberra-gtk-play"):
                cmd = ["canberra-gtk-play", "-f", wav]
            else:
                return
            subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except OSError:
            pass

    def decide(self, allow):
        req = (self.state.get("approval") or {}) if self.online else {}
        ident = req.get("id")
        if ident is None:
            self.tell("Não há pedido pendente.")
            return
        self.request({"approval": {"id": ident, "allow": bool(allow)}})
        clear_approval_file()
        self.tell("Resposta enviada ao host.")
        self.approval_seen = ident

    def open_parsec(self):
        if os.path.exists("/usr/bin/parsecd"):
            subprocess.Popen(["/usr/bin/parsecd"])
            self.tell("Cliente Parsec aberto no Xwayland.")
        else:
            self.tell("Cliente Parsec não encontrado.")

    # ---------- compartilhar link ----------
    def share_state(self):
        share = self.state.get("share") if isinstance(self.state, dict) else None
        return share if isinstance(share, dict) else None

    def toggle_share(self):
        share = self.share_state()
        enabled = bool(share.get("enabled")) if share is not None else False
        self.request({"share": not enabled})
        self.tell(
            "Compartilhamento ligado; o link aparece em instantes."
            if not enabled
            else "Compartilhamento desligado; convidados precisam ser amigos."
        )

    def rotate_share(self):
        self.request({"share": "rotate"})
        self.tell("Novo link solicitado; o anterior deixa de valer.")

    def share_clipboard(self):
        """Clipboard do GTK3 na sessão (Wayland ou X11)."""
        display = Gdk.Display.get_default()
        if display is None:
            return None
        return Gtk.Clipboard.get_for_display(display, Gdk.SELECTION_CLIPBOARD)

    def copy_feedback(self, text):
        self.share_copy.set_label(text)
        if self.copy_timer is not None:
            GLib.source_remove(self.copy_timer)
        self.copy_timer = GLib.timeout_add_seconds(2, self.reset_copy_label)

    def reset_copy_label(self):
        self.copy_timer = None
        self.share_copy.set_label("Copiar link")
        return False

    def copy_share_link(self):
        # Sempre o link completo do estado; o label só o exibe.
        link = self.link
        if not link:
            self.tell("Nenhum link para copiar.")
            return
        try:
            clipboard = self.share_clipboard()
            if clipboard is None:
                raise RuntimeError("área de transferência indisponível")
            clipboard.set_text(link, -1)
        except Exception as error:
            self.copy_feedback("Falha ao copiar")
            self.tell(f"Falha ao copiar o link: {error}")
            return
        self.copy_feedback("Link copiado")

    def render_share(self, online, state):
        """Atualiza o card sem reconstruir a janela; tolera a chave ausente."""
        share = state.get("share") if isinstance(state, dict) else None
        if not isinstance(share, dict):
            self.link = ""
            self.share_button.set_label("Ativar")
            self.share_button.set_sensitive(False)
            self.rotate_button.set_sensitive(False)
            self.share_link.set_text("")
            self.share_link.set_tooltip_text(None)
            self.share_link.hide()
            self.share_copy.set_sensitive(False)
            self.share_note.set_text(
                "Host sem suporte a link; atualize o daemon"
                if online else "Inicie o host para compartilhar um link."
            )
            if hasattr(self, "soda_card"):
                self.soda_card.set_share("", False)
            return
        enabled = bool(share.get("enabled"))
        link = share.get("link") if isinstance(share.get("link"), str) else ""
        self.link = link
        if hasattr(self, "soda_card"):
            self.soda_card.set_share(link, enabled)
        self.share_button.set_sensitive(True)
        self.rotate_button.set_sensitive(True)
        self.share_button.set_label("Desativar" if enabled else "Ativar")
        if enabled and link:
            self.share_link.set_text(link)
            self.share_link.set_tooltip_text(link)
            self.share_link.show()
            self.share_copy.set_sensitive(True)
            self.share_note.set_text("Quem tiver o link entra; rotacione para invalidar o anterior.")
        else:
            self.share_link.set_text("")
            self.share_link.set_tooltip_text(None)
            self.share_link.hide()
            self.share_copy.set_sensitive(False)
            self.share_note.set_text(
                "Compartilhamento desligado — convidados precisam ser amigos"
                if not enabled else "Ligado, mas o host ainda não forneceu um link."
            )

    # ---------- chat ----------
    def chat_changed(self, _entry):
        self.chat_send.set_sensitive(
            self.chat_supported and bool(self.chat_entry.get_text().strip())
        )

    def send_chat(self):
        if not self.chat_supported:
            return
        text = self.chat_entry.get_text().strip()
        if not text:
            return
        if not chat_fits(text):
            self.tell("Mensagem muito longa: máximo 1023 bytes")
            self.chat_entry.grab_focus()
            return
        # Sem eco local: a linha só aparece quando volta no estado do host.
        try:
            self.channel.request({"chat": {"text": text}})
        except (OSError, ValueError) as error:
            self.tell(str(error))
            return
        self.chat_entry.set_text("")

    def chat_at_end(self):
        adj = self.chat_scroll.get_vadjustment()
        return adj.get_value() + adj.get_page_size() >= adj.get_upper() - 4.0

    def chat_scroll_to_end(self):
        GLib.idle_add(self.chat_scroll_end_idle)

    def chat_scroll_end_idle(self):
        adj = self.chat_scroll.get_vadjustment()
        adj.set_value(max(0.0, adj.get_upper() - adj.get_page_size()))
        return False

    def trim_chat(self):
        buffer = self.chat_view.get_buffer()
        excess = buffer.get_line_count() - CHAT_MAX_LINES
        if excess > 0:
            buffer.delete(buffer.get_start_iter(), buffer.get_iter_at_line(excess))

    def set_chat_lines(self, lines):
        lines = [line for line in lines if line][-CHAT_MAX_LINES:]
        at_end = self.chat_at_end()
        self.chat_view.get_buffer().set_text("\n".join(lines))
        if lines and at_end:
            self.chat_scroll_to_end()

    def append_chat_lines(self, lines):
        lines = [line for line in lines if line]
        if not lines:
            return
        buffer = self.chat_view.get_buffer()
        at_end = self.chat_at_end()
        for line in lines:
            if buffer.get_char_count():
                buffer.insert(buffer.get_end_iter(), "\n")
            buffer.insert(buffer.get_end_iter(), line)
        self.trim_chat()
        if at_end:
            self.chat_scroll_to_end()

    def render_chat(self, online, state):
        """Anexa só as linhas novas; o render roda a cada frame de estado."""
        messages = state.get("messages") if isinstance(state, dict) else None
        mode, fresh, newest = chat_plan(messages, self.chat_last_seq)
        if mode == "unavailable":
            self.chat_supported = False
            self.chat_last_seq = None
            self.chat_entry.set_sensitive(False)
            self.chat_send.set_sensitive(False)
            notice = (
                "Chat indisponível: instale o lowlatd com suporte a chat"
                if online else "Inicie o host para conversar."
            )
            if self.chat_notice != notice:
                self.chat_notice = notice
                self.chat_view.get_buffer().set_text(notice)
            return
        self.chat_supported = True
        self.chat_notice = None
        self.chat_entry.set_sensitive(True)
        if mode == "clear":
            self.chat_last_seq = None
            buffer = self.chat_view.get_buffer()
            if buffer.get_char_count():
                buffer.set_text("")
        elif mode == "rebuild":
            self.set_chat_lines([chat_line(m) for m in fresh])
            self.chat_last_seq = newest
        elif mode == "append":
            self.append_chat_lines([chat_line(m) for m in fresh])
            self.chat_last_seq = newest
        self.chat_changed(self.chat_entry)

    # ---------- pagina de configuracoes ----------
    def settings_page(self):
        box = self.page("Config", "settings")

        self.section(box, "AO VIVO — SEM REINICIAR")
        live = self.card(box)
        grid = Gtk.Grid(column_spacing=16, row_spacing=10)
        live.pack_start(grid, False, False, 0)

        grid.attach(Gtk.Label(label="Bitrate (Mbps)", xalign=0), 0, 0, 1, 1)
        self.live_bitrate = Gtk.SpinButton.new_with_range(2, 100, 1)
        self.live_bitrate.set_value(float(self.state.get("bitrate", 10) or 10))
        grid.attach(self.live_bitrate, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="FPS", xalign=0), 0, 1, 1, 1)
        self.live_fps = Gtk.SpinButton.new_with_range(15, 144, 1)
        self.live_fps.set_value(float(self.state.get("fps", 60) or 60))
        grid.attach(self.live_fps, 1, 1, 1, 1)

        self.live_full = Gtk.Switch()
        self.live_full.set_active(True)
        self.live_full.set_halign(Gtk.Align.START)
        row = Gtk.Box(spacing=12)
        row.pack_start(Gtk.Label(label="Enviar frames repetidos (full FPS)", xalign=0), True, True, 0)
        row.pack_end(self.live_full, False, False, 0)
        live.pack_start(row, False, False, 0)

        self.button(live, "Aplicar ao vivo", self.apply_live, cls="primary")
        self.label(
            live,
            "FPS é limitado ao refresh do monitor; o host enquadra o valor pedido.",
            "muted",
        )

        self.section(box, "PRÓXIMA INICIALIZAÇÃO — ROOT + RESTART")
        boot = self.card(box)
        grid = Gtk.Grid(column_spacing=16, row_spacing=10)
        boot.pack_start(grid, False, False, 0)

        specs = (
            ("Encoder", "boot_encoder", (("auto", "Automático"), ("vaapi", "VA-API"), ("nvenc", "NVENC")), 0),
            ("Conversão de cor", "boot_convert", (("auto", "Automática"), ("gl", "OpenGL"), ("vulkan", "Vulkan")), 1),
            ("Qualidade", "boot_quality", (("latency", "Latência"), ("balanced", "Equilibrada"), ("quality", "Qualidade")), 2),
        )
        for title, attr, choices, row in specs:
            grid.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
            combo = Gtk.ComboBoxText()
            for value, text in choices:
                combo.append(value, text)
            setattr(self, attr, combo)
            grid.attach(combo, 1, row, 1, 1)

        grid.attach(Gtk.Label(label="Máx. convidados", xalign=0), 0, 3, 1, 1)
        self.boot_guests = Gtk.SpinButton.new_with_range(1, 4, 1)
        grid.attach(self.boot_guests, 1, 3, 1, 1)

        grid.attach(Gtk.Label(label="Dispositivo de áudio", xalign=0), 0, 4, 1, 1)
        self.boot_audio = Gtk.Entry(text="LowlatSink.monitor")
        grid.attach(self.boot_audio, 1, 4, 1, 1)

        self.boot_hevc = self.switch_row(boot, "Permitir HEVC (H.265)")
        self.boot_mute = self.switch_row(boot, "Manter áudio local no host")
        self.boot_full = self.switch_row(boot, "Full FPS ao iniciar")
        self.boot_persist = self.switch_row(
            boot, "Salvar bitrate e FPS atuais como padrão (senão: 10 Mbps e refresh do monitor)"
        )

        self.button(boot, "Salvar e reiniciar host", self.save_startup, cls="primary")
        self.label(
            boot,
            "Ao vivo vale até o host reiniciar. Salvar desconecta convidados e pede autenticação. "
            "O host (não o cliente) não tem decoder: \"conversão de cor\" é o caminho GPU que "
            "alimenta o encoder; o decoder fica no cliente.",
            "muted",
        )
        self.fill_startup()

        self.theme_section(box)

    def switch_row(self, box, text):
        row = Gtk.Box(spacing=12)
        row.pack_start(Gtk.Label(label=text, xalign=0, wrap=True), True, True, 0)
        switch = Gtk.Switch()
        switch.set_halign(Gtk.Align.START)
        row.pack_end(switch, False, False, 0)
        box.pack_start(row, False, False, 0)
        return switch

    # ---------- tema ----------
    def theme_section(self, box):
        self.section(box, "TEMA")
        card = self.card(box)

        grid = Gtk.Grid(column_spacing=16, row_spacing=8)
        card.pack_start(grid, False, False, 0)
        self.theme_buttons = {}
        for row, key in enumerate(theme.COLOR_KEYS):
            grid.attach(Gtk.Label(label=THEME_LABELS.get(key, key), xalign=0), 0, row, 1, 1)
            button = Gtk.ColorButton()
            button.set_use_alpha(False)
            button.set_rgba(self.rgba_from_hex(self.theme.get(key, theme.DEFAULT_THEME[key])))
            button.connect("color-set", self.theme_color_changed, key)
            grid.attach(button, 1, row, 1, 1)
            self.theme_buttons[key] = button

        image_row = Gtk.Box(spacing=8)
        image_row.pack_start(Gtk.Label(label="Imagem de fundo", xalign=0), False, False, 0)
        self.theme_image = Gtk.FileChooserButton(
            "Escolher imagem de fundo", Gtk.FileChooserAction.OPEN
        )
        image_filter = Gtk.FileFilter()
        image_filter.set_name("Imagens")
        image_filter.add_mime_type("image/*")
        self.theme_image.add_filter(image_filter)
        self.theme_image.set_hexpand(True)
        self.theme_image.connect("file-set", self.theme_image_changed)
        image_row.pack_start(self.theme_image, True, True, 0)
        self.button(image_row, "Limpar", self.theme_clear_image)
        card.pack_start(image_row, False, False, 0)

        dim_row = Gtk.Box(spacing=12)
        dim_row.pack_start(Gtk.Label(label="Escurecimento", xalign=0), False, False, 0)
        self.theme_dim = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05
        )
        self.theme_dim.set_hexpand(True)
        self.theme_dim.set_value(float(self.theme.get("background_dim", 0.5)))
        self.theme_dim.connect("value-changed", self.theme_dim_changed)
        dim_row.pack_start(self.theme_dim, True, True, 0)
        card.pack_start(dim_row, False, False, 0)

        actions = Gtk.Box(spacing=8)
        self.button(actions, "Restaurar padrão", self.theme_restore)
        self.button(actions, "Salvar", self.theme_save, cls="primary")
        card.pack_start(actions, False, False, 0)
        self.label(card, f"Preferências em {theme.theme_path()}", "muted")
        self.sync_theme_widgets()

    def rgba_from_hex(self, value):
        rgba = Gdk.RGBA()
        text = value if isinstance(value, str) else ""
        # Gdk.RGBA.parse do GTK3 não aceita #RRGGBBAA: separa o alfa.
        if len(text) == 9 and text.startswith("#"):
            if not rgba.parse(text[:7]):
                rgba.parse("#000000")
            try:
                rgba.alpha = int(text[7:9], 16) / 255.0
            except ValueError:
                pass
        elif not rgba.parse(text or "#000000"):
            rgba.parse("#000000")
        return rgba

    def hex_from_rgba(self, rgba):
        def part(value):
            return max(0, min(255, int(round(value * 255))))

        text = "#%02x%02x%02x" % (part(rgba.red), part(rgba.green), part(rgba.blue))
        alpha = part(rgba.alpha)
        return text if alpha == 255 else text + "%02x" % alpha

    def effective_theme(self):
        """Tema aplicado agora; imagem inexistente/ilegível cai para a cor."""
        current = dict(self.theme)
        if not theme.image_readable(current.get("background_image")):
            current["background_image"] = ""
        return current

    def apply_theme(self):
        provider = getattr(self, "theme_provider", None)
        if provider is None:
            return
        try:
            provider.load_from_data(
                theme.panel_css(self.effective_theme()).encode("utf-8")
            )
        except (GLib.Error, ValueError) as error:
            # Durante a montagem da janela o toast ainda pode não existir.
            if hasattr(self, "message"):
                self.tell(f"Tema não aplicado: {error}")
            else:
                sys.stderr.write(f"tema não aplicado: {error}\n")

    def sync_theme_widgets(self):
        if not hasattr(self, "theme_buttons"):
            return
        for key, button in self.theme_buttons.items():
            button.set_rgba(
                self.rgba_from_hex(self.theme.get(key, theme.DEFAULT_THEME[key]))
            )
        self.theme_dim.set_value(float(self.theme.get("background_dim", 0.5)))
        if theme.image_readable(self.theme.get("background_image")):
            self.theme_image.set_filename(
                theme.image_path(self.theme.get("background_image"))
            )
        elif hasattr(self.theme_image, "unselect_all"):
            self.theme_image.unselect_all()

    def theme_color_changed(self, button, key):
        self.theme[key] = self.hex_from_rgba(button.get_rgba())
        self.apply_theme()

    def theme_image_changed(self, chooser):
        name = chooser.get_filename()
        if not name:
            return
        if not theme.image_readable(name):
            self.theme["background_image"] = ""
            self.sync_theme_widgets()
            self.tell("Imagem ilegível; mantendo o fundo por cor.")
        else:
            self.theme["background_image"] = name
        self.apply_theme()

    def theme_clear_image(self):
        self.theme["background_image"] = ""
        self.sync_theme_widgets()
        self.apply_theme()

    def theme_dim_changed(self, scale):
        self.theme["background_dim"] = round(scale.get_value(), 3)
        self.apply_theme()

    def theme_restore(self):
        self.theme = dict(theme.DEFAULT_THEME)
        self.sync_theme_widgets()
        self.apply_theme()
        self.tell("Tema padrão restaurado; clique em Salvar para gravar.")

    def theme_save(self):
        try:
            theme.save(self.theme)
        except OSError as error:
            self.tell(f"Falha ao salvar o tema: {error}")
            return
        self.tell("Tema salvo em " + theme.theme_path())

    def startup_args(self):
        """Flags reais do processo, sem root (cmdline é legível por qualquer uid)."""
        try:
            pid = subprocess.run(
                ["systemctl", "show", "-p", "MainPID", "--value", "lowlatd.service"],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            if pid.isdigit():
                raw = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
                parts = [part.decode() for part in raw if part]
                if parts and parts[0].endswith("lowlatd"):
                    return parts[1:]
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            return open(os.path.join(os.path.dirname(__file__), "args.txt")).read().split()
        except OSError:
            return []

    def fill_startup(self):
        args = self.startup_args()

        def value(flag, default):
            return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else default

        self.boot_encoder.set_active_id(value("--encoder", "auto"))
        self.boot_convert.set_active_id(value("--convert", "auto"))
        self.boot_quality.set_active_id(value("--quality", "latency"))
        self.live_full.set_active("--full-fps" in args)
        self.boot_full.set_active("--full-fps" in args)
        self.boot_hevc.set_active("--no-hevc" not in args)
        self.boot_mute.set_active("--no-host-mute" in args)
        self.boot_audio.set_text(value("--audio-device", "LowlatSink.monitor"))
        self.boot_guests.set_value(float(value("--max-guests", 1)))
        self.live_bitrate.set_value(float(value("--bitrate", self.live_bitrate.get_value())))
        self.live_fps.set_value(float(value("--fps", self.live_fps.get_value())))

    def apply_live(self):
        mbps = int(self.live_bitrate.get_value())
        fps = int(self.live_fps.get_value())
        full = self.live_full.get_active()
        self.request({"config": {"video": [{
            "encoderMaxBitrate": mbps,
            "encoderFPS": fps,
            "fullFPS": full,
        }]}})
        self.tell(f"Ao vivo: {mbps} Mbps, {fps} FPS, full-FPS {full}.")

    def save_startup(self):
        dialog = Gtk.MessageDialog(
            transient_for=self.window, modal=True,
            message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.OK_CANCEL,
            text="Salvar configuração e reiniciar o host?",
        )
        dialog.format_secondary_text("Convidados conectados serão desconectados.")
        answer = dialog.run()
        dialog.destroy()
        if answer != Gtk.ResponseType.OK:
            return
        # GTK3 não é thread-safe: lê todos os widgets aqui (main thread) e
        # passa um snapshot imutável para a thread que escreve/reinicia.
        snapshot = {
            "hevc": self.boot_hevc.get_active(),
            "mute": self.boot_mute.get_active(),
            "guests": int(self.boot_guests.get_value()),
            "quality": self.boot_quality.get_active_id() or "latency",
            "persist": self.boot_persist.get_active(),
            "bitrate": int(self.live_bitrate.get_value()),
            "fps": int(self.live_fps.get_value()),
            "convert": self.boot_convert.get_active_id(),
            "encoder": self.boot_encoder.get_active_id(),
            "full": self.boot_full.get_active(),
            "audio": self.boot_audio.get_text().strip(),
        }
        threading.Thread(
            target=self.write_startup, args=(snapshot,), daemon=True
        ).start()
        self.tell("Salvando configuração (pode pedir autenticação)...")

    def write_startup(self, snapshot):
        args = ["--require-tray"]
        if not snapshot["hevc"]:
            args.append("--no-hevc")
        if snapshot["mute"]:
            args.append("--no-host-mute")
        args += [
            "--max-guests", str(snapshot["guests"]),
            "--quality", snapshot["quality"],
        ]
        if snapshot["persist"]:
            args += [
                "--bitrate", str(snapshot["bitrate"]),
                "--fps", str(snapshot["fps"]),
            ]
        convert = snapshot["convert"]
        encoder = snapshot["encoder"]
        if convert and convert != "auto":
            args += ["--convert", convert]
        if encoder and encoder != "auto":
            args += ["--encoder", encoder]
        if snapshot["full"]:
            args.append("--full-fps")
        device = snapshot["audio"]
        if device:
            args += ["--audio-device", device]
        text = " ".join(args)

        # Somente esta linha é trocada: a sessão Parsec e o PULSE_SERVER ficam.
        # Gravação atômica: escreve em .new (0600) e renomeia, para nunca
        # deixar o env truncado se o processo morrer no meio.
        script = (
            "import os,re,sys;p='/etc/lowlat/lowlatd.env';s=open(p).read();a=sys.argv[1];"
            "assert re.fullmatch(r'[A-Za-z0-9_./*:+=-]+( [A-Za-z0-9_./*:+=-]+)*',a),'invalid args';"
            "s=re.sub(r'(?m)^LOWLATD_ARGS=.*$','LOWLATD_ARGS='+a,s,count=1);"
            "t=p+'.new';open(t,'w').write(s);os.chmod(t,0o600);os.replace(t,p)"
        )
        try:
            done = subprocess.run(
                ["/usr/bin/pkexec", "/bin/sh", "-c",
                 'python3 -c "$1" "$2" && systemctl restart lowlatd.service',
                 "sh", script, text],
                capture_output=True, text=True, timeout=120,
            )
            if done.returncode:
                GLib.idle_add(self.tell, "Falha: " + (done.stderr.strip() or "pkexec"))
                return
            cache = os.path.join(os.path.dirname(__file__), "args.txt")
            with open(cache, "w") as handle:
                handle.write(text + "\n")
            self.audio("start")
            GLib.idle_add(self.tell, "Configuração salva; host reiniciado.")
        except (OSError, subprocess.SubprocessError) as error:
            GLib.idle_add(self.tell, "Falha: " + str(error))

    # ---------- pagina de convidados ----------
    def guests_page(self):
        self.guests_box = self.page("Convidados", "guests")
        self.guests = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.guests_box.pack_start(self.guests, False, False, 0)
        self.empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=40)
        icon = Gtk.Label(label="▣")
        icon.get_style_context().add_class("empty-icon")
        self.empty.pack_start(icon, False, False, 0)
        title = Gtk.Label(label="Nenhum convidado")
        title.get_style_context().add_class("app-title")
        self.empty.pack_start(title, False, False, 0)
        self.empty.pack_start(
            Gtk.Label(label="Quando alguém se conectar, aparece aqui com as permissões.",
                      xalign=0.5, wrap=True, max_width_chars=38),
            False, False, 0,
        )

    def latency_values(self, guest):
        lat = guest.get("latency") or {}

        def num(key):
            try:
                return float(lat.get(key, 0) or 0)
            except (TypeError, ValueError):
                return 0.0

        return (
            ("Enc", f"{num('encode'):.1f} ms"),
            ("Dec", f"{num('decode'):.1f} ms"),
            ("Rede", f"{num('network'):.1f} ms"),
            ("Bitrate", f"{num('bitrate'):.0f} Mbps"),
            ("CG", f"{int(lat.get('cg', 0) or 0)}"),
        )

    def make_row(self, guest):
        ident = guest.get("id")
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.get_style_context().add_class("card")
        self.guests.pack_start(card, False, False, 0)

        head = Gtk.Box(spacing=10)
        name = guest.get("name") or f"convidado {ident}"
        label = Gtk.Label(label=name, xalign=0)
        label.get_style_context().add_class("app-title")
        head.pack_start(label, False, False, 0)
        pill = Gtk.Label(label="conectado" if guest.get("connected") else "conectando")
        pill.get_style_context().add_class("pill")
        pill.get_style_context().add_class("pill-on" if guest.get("connected") else "pill-warn")
        head.pack_start(pill, False, False, 0)
        time_label = Gtk.Label(label=self.guest_time_text(ident, guest.get("connected")), xalign=0)
        time_label.get_style_context().add_class("muted")
        head.pack_start(time_label, False, False, 0)
        card.pack_start(head, False, False, 0)

        self.section(card, "PERMISSÕES")
        perms = Gtk.Box(spacing=0)
        perms.get_style_context().add_class("linked")
        toggles = {}
        for key, device in DEVICES:
            b = Gtk.ToggleButton(label=DEVICE_NAMES[key])
            b.get_style_context().add_class("toggle")
            # Set the state before connecting: a programmatic toggle would
            # otherwise send a permission change back to the host on every
            # rebuild of this list.
            b.set_active(bool(guest.get(key)))
            b.connect("toggled", lambda w, d=device: self.set_permission(ident, d))
            perms.pack_start(b, True, True, 0)
            toggles[device] = b
        card.pack_start(perms, False, False, 0)

        self.section(card, "LATÊNCIAS")
        grid = Gtk.Grid(column_spacing=8, row_spacing=8)
        grid.set_column_homogeneous(True)
        metrics = {}
        for position, (metric, value) in enumerate(self.latency_values(guest)):
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tile.get_style_context().add_class("metric")
            val = Gtk.Label(label=value, xalign=0)
            val.get_style_context().add_class("metric-value")
            tile.pack_start(val, False, False, 0)
            cap = Gtk.Label(label=metric, xalign=0)
            cap.get_style_context().add_class("metric-label")
            tile.pack_start(cap, False, False, 0)
            grid.attach(tile, position % 3, position // 3, 1, 1)
            metrics[metric] = val
        card.pack_start(grid, False, False, 0)

        self.button(card, "Desconectar", lambda: self.request({"kick": ident}), cls="danger")
        return {"metrics": metrics, "time": time_label}

    def guest_time_text(self, ident, connected):
        """Texto do tempo conectado; sem contagem enquanto não conecta."""
        if not connected:
            return "conectando…"
        since = self.connected_since.get(ident)
        return "" if since is None else format_elapsed(time.monotonic() - since)

    def tick_guest_times(self):
        """Atualiza os labels a cada segundo (o painel é dono da contagem)."""
        now = time.monotonic()
        for ident, row in self.rows.items():
            label = row.get("time")
            if label is None:
                continue
            since = self.connected_since.get(ident)
            if since is None:
                label.set_text("conectando…")
            else:
                label.set_text(format_elapsed(now - since))
        return True

    def set_permission(self, guest, device):
        self.request({"permission": {"guest": guest, "device": device}})
        self.tell("Permissão alterada; o host confirma no estado.")

    def request(self, message):
        try:
            self.channel.request(message)
        except (OSError, ValueError) as error:
            self.tell(str(error))

    # ---------- atualizacao ----------
    def set_pill(self, label, text, on):
        label.set_text(text)
        style = label.get_style_context()
        style.remove_class("pill-on")
        style.remove_class("pill-off")
        style.remove_class("pill-live")
        style.add_class("pill-on" if on else "pill-off")

    def render(self, online, state):
        self.online = online
        self.state = state
        guests = state.get("guests", []) if online else []
        if not isinstance(guests, list):
            guests = []

        # O id é único por conexão: guarda o instante em que cada convidado
        # apareceu conectado e descarta os que sumiram (ou desconectaram).
        # monotonic() ignora ajustes do relógio (NTP) na duração.
        now = time.monotonic()
        live = set()
        for guest in guests:
            ident = guest.get("id")
            if ident is None or not guest.get("connected"):
                continue
            live.add(ident)
            self.connected_since.setdefault(ident, now)
        for ident in list(self.connected_since):
            if ident not in live:
                del self.connected_since[ident]

        self.status.set_text(
            "Host ativo" if online else "Host indisponível"
        )
        self.set_pill(self.host_pill, "online" if online else "offline", online)
        self.set_pill(self.status_pill, "on" if online else "off", online)
        self.action.set_label("Parar host" if online else "Iniciar host")
        self.info.set_text(
            f"{state.get('output', '')}  •  {state.get('width', 0)}×{state.get('height', 0)}  •  "
            f"{state.get('fps', 0)} FPS  •  {str(state.get('codec', '')).upper()}  •  "
            f"{state.get('bitrate', 0)} Mbps"
            if online else "Inicie o host para aceitar conexões."
        )
        self.summary.set_text(
            f"{len(guests)} convidado(s)  •  capacidade {state.get('capacity', '—')}"
            if online else "Sem host. O áudio local não é desviado."
        )
        current = int(state.get("bitrate", 0) or 0)
        for n, b in self.bitrate_buttons.items():
            style = b.get_style_context()
            if n == current:
                style.add_class("primary")
            else:
                style.remove_class("primary")

        self.render_share(online, state)
        self.render_chat(online, state)

        # O estado chega ~20x/s por causa das latencias: reconstruir widgets
        # a cada frame piscaria a lista. So troca a estrutura quando ela muda.
        signature = tuple(
            (g.get("id"), g.get("name"), g.get("connected"),
             g.get("gamepad"), g.get("keyboard"), g.get("mouse"))
            for g in guests
        )
        if signature != self.signature:
            self.signature = signature
            for child in self.guests.get_children():
                self.guests.remove(child)
            self.rows = {}
            if not guests:
                self.guests.pack_start(self.empty, False, False, 0)
                self.empty.show_all()
            else:
                for guest in guests:
                    self.rows[guest.get("id")] = self.make_row(guest)
            self.guests.show_all()

        for guest in guests:
            row = self.rows.get(guest.get("id"))
            if row:
                for metric, value in self.latency_values(guest):
                    label = row["metrics"].get(metric)
                    if label is not None:
                        label.set_text(value)

        req = (state.get("approval") or {}) if online else {}
        if req.get("id") is not None:
            self.approval_box.show_all()
            if req.get("id") != self.approval_seen:
                self.approval_seen = req.get("id")
                label = req.get("label", "alguém")
                self.approval_label.set_text(
                    f"{label} quer se conectar ao seu desktop."
                )
                self.window.show_all()
                self.alert_approval(req["id"], label)
        else:
            self.approval_box.hide()
            # clear_approval_file() faz I/O e este render roda ~20x/s: só
            # apaga o arquivo quando havia um pedido visível (transição).
            if self.approval_seen is not None:
                clear_approval_file()
            self.approval_seen = None


if __name__ == "__main__":
    GLib.set_prgname("com.lowlat.panel")
    GLib.set_application_name("lowlat")
    App().run([arg for arg in sys.argv if arg != "--background"])