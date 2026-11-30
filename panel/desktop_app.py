#!/usr/bin/env python3
"""Painel de controle do lowlat no desktop.

Interface GTK independente (baseada no painel do Open-Parsec for Linux, MIT)
que fala diretamente com /run/lowlatd/session como um tray extra: status,
convidados, permissoes, aprovacao e latencias. Nao substitui o icone da bandeja.
"""
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import wave

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gio

from host_channel import Channel

DEVICES = (("gamepad", 0), ("keyboard", 1), ("mouse", 2))
BITRATES = (5, 10, 20, 50)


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
    env_file = os.path.join(os.path.expanduser("~"), ".config", "lowlat", "audio.env")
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
        self.signature = None
        self.approval_seen = None
        self.background = "--background" in sys.argv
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
        self.window.set_default_size(520, 600)
        self.window.connect("delete-event", lambda w, e: (w.hide() or True))

        css = Gtk.CssProvider()
        css.load_from_data(
            b"window { background: #17171a; color: #f2f2f5; } "
            b".nav { background: #202024; padding: 10px 14px; } "
            b".title { font-size: 19px; font-weight: bold; } "
            b".subtitle { color: #9a9aa2; } "
            b".card { background: #2a2a30; border-radius: 10px; padding: 14px; } "
            b".approval { background: #4a3320; border-radius: 10px; padding: 14px; } "
            b"button { background: #303036; color: #e6e6ea; border: none; "
            b"box-shadow: none; padding: 7px 12px; border-radius: 6px; } "
            b"button.primary { background: #a040ff; color: white; } "
            b"button:checked { background: #a040ff; color: white; } "
            b"label { font-size: 13px; }"
        )
        Gtk.StyleContext.add_provider_for_screen(
            self.window.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.window.add(outer)

        top = Gtk.Box(spacing=8)
        top.get_style_context().add_class("nav")
        title = Gtk.Label(label="lowlat")
        title.get_style_context().add_class("title")
        top.pack_start(title, True, True, 0)
        self.button(top, "↻", self.refresh)
        self.button(top, "✕", self.quit_all)
        outer.pack_start(top, False, False, 0)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        outer.pack_start(self.stack, True, True, 0)

        bottom = Gtk.Box(homogeneous=True, spacing=10)
        bottom.get_style_context().add_class("nav")
        self.button(bottom, "▣  Host", lambda: self.stack.set_visible_child_name("host"))
        self.button(bottom, "♙  Convidados", lambda: self.stack.set_visible_child_name("guests"))
        self.button(bottom, "⚙  Config", lambda: self.stack.set_visible_child_name("settings"))
        outer.pack_end(bottom, False, False, 0)

        self.message = Gtk.Label(xalign=0, margin=8, wrap=True)
        outer.pack_end(self.message, False, False, 0)

        self.host_page()
        self.guests_page()
        self.settings_page()

        self.channel = Channel(lambda online, state: GLib.idle_add(self.render, online, state))
        if not self.background:
            self.window.show_all()
        self.background = False

    def page(self, name, key):
        scroll = Gtk.ScrolledWindow()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=18)
        scroll.add(box)
        self.stack.add_titled(scroll, key, name)
        return box

    def button(self, box, text, fn):
        b = Gtk.Button(label=text)
        b.connect("clicked", lambda *_: fn())
        box.pack_start(b, False, False, 0)
        return b

    def label(self, box, text, cls=None):
        lab = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True)
        if cls:
            lab.get_style_context().add_class(cls)
        box.pack_start(lab, False, False, 0)
        return lab

    def tell(self, text):
        self.message.set_text(str(text))
        return False

    def refresh(self):
        self.render(self.online, self.state)
        self.tell("Estado atualizado.")

    def quit_all(self):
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
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("card")
        box.pack_start(card, False, False, 0)

        self.status = self.label(card, "Conectando ao host…", "title")
        self.info = self.label(card, "", "subtitle")
        self.action = self.button(card, "Iniciar host", self.toggle_host)
        self.action.get_style_context().add_class("primary")

        self.label(card, "Bitrate máximo (Mbps)")
        br = Gtk.Box(spacing=6)
        self.bitrate_buttons = {}
        for n in BITRATES:
            b = Gtk.Button(label=str(n))
            b.connect("clicked", lambda w, n=n: self.set_bitrate(n))
            br.pack_start(b, False, False, 0)
            self.bitrate_buttons[n] = b
        card.pack_start(br, False, False, 0)

        self.approval_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.approval_box.get_style_context().add_class("approval")
        self.approval_label = self.label(self.approval_box, "")
        row = Gtk.Box(spacing=8)
        self.button(row, "Permitir", lambda: self.decide(True))
        self.button(row, "Recusar", lambda: self.decide(False))
        self.approval_box.pack_start(row, False, False, 0)
        self.approval_box.hide()
        box.pack_start(self.approval_box, False, False, 0)

        self.summary = self.label(box, "")
        self.label(box, "Outras ações")
        self.button(box, "Abrir cliente Parsec (Xwayland)", self.open_parsec)
        self.label(box, "O cliente é somente visualização; a aprovação e as permissões ficam aqui.", "subtitle")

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
            self.tell("Iniciando o host (pode pedir autenticação)…")

    def start_host(self):
        try:
            done = subprocess.run(
                ["pkexec", "systemctl", "start", "lowlatd.service"],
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
        """Notificação na área de trabalho + som no sink físico (nunca no bus)."""
        write_approval_file(ident, label)
        try:
            note = Gio.Notification()
            note.set_title("lowlat — pedido de conexão")
            note.set_body(f"{label} quer se conectar")
            note.set_priority(Gio.NotificationPriority.HIGH)
            self.send_notification("lowlat-approval", note)
        except Exception:
            pass  # sem portal de notificações o painel continua funcionando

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
        client = shutil.which("parsecd")
        if client:
            subprocess.Popen([client])
            self.tell("Cliente Parsec aberto no Xwayland.")
        else:
            self.tell("Cliente Parsec não encontrado.")

    # ---------- pagina de configuracoes ----------
    def settings_page(self):
        box = self.page("Config", "settings")

        self.label(box, "Ao vivo — sem reiniciar", "title")
        live = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        live.get_style_context().add_class("card")
        box.pack_start(live, False, False, 0)
        grid = Gtk.Grid(column_spacing=14, row_spacing=8)
        live.pack_start(grid, False, False, 0)

        grid.attach(Gtk.Label(label="Bitrate (Mbps)", xalign=0), 0, 0, 1, 1)
        self.live_bitrate = Gtk.SpinButton.new_with_range(2, 100, 1)
        self.live_bitrate.set_value(float(self.state.get("bitrate", 10) or 10))
        grid.attach(self.live_bitrate, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="FPS", xalign=0), 0, 1, 1, 1)
        self.live_fps = Gtk.SpinButton.new_with_range(15, 144, 1)
        self.live_fps.set_value(float(self.state.get("fps", 60) or 60))
        grid.attach(self.live_fps, 1, 1, 1, 1)

        self.live_full = Gtk.CheckButton(label="Enviar frames repetidos (full FPS)")
        self.live_full.set_active(True)
        live.pack_start(self.live_full, False, False, 0)
        self.button(live, "Aplicar ao vivo", self.apply_live)
        self.label(
            live,
            "FPS é limitado ao refresh do monitor; o host enquadra o valor pedido.",
            "subtitle",
        )

        self.label(box, "Próxima inicialização — root + restart", "title")
        boot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        boot.get_style_context().add_class("card")
        box.pack_start(boot, False, False, 0)
        grid = Gtk.Grid(column_spacing=14, row_spacing=8)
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

        self.boot_hevc = Gtk.CheckButton(label="Permitir HEVC (H.265)")
        boot.pack_start(self.boot_hevc, False, False, 0)
        self.boot_mute = Gtk.CheckButton(label="Manter áudio local no host")
        boot.pack_start(self.boot_mute, False, False, 0)
        self.boot_full = Gtk.CheckButton(label="Full FPS ao iniciar")
        boot.pack_start(self.boot_full, False, False, 0)
        self.boot_persist = Gtk.CheckButton(
            label="Salvar bitrate e FPS atuais como padrão (senão: 10 Mbps e refresh do monitor)"
        )
        boot.pack_start(self.boot_persist, False, False, 0)

        self.button(boot, "Salvar e reiniciar host", self.save_startup)
        self.label(
            boot,
            "Ao vivo vale até o host reiniciar. Salvar desconecta convidados e pede autenticação. "
            "O host (não o cliente) não tem decoder: \"conversão de cor\" é o caminho GPU que "
            "alimenta o encoder; o decoder fica no cliente.",
            "subtitle",
        )
        self.fill_startup()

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
        threading.Thread(target=self.write_startup, daemon=True).start()
        self.tell("Salvando configuração (pode pedir autenticação)…")

    def write_startup(self):
        args = ["--require-tray"]
        if not self.boot_hevc.get_active():
            args.append("--no-hevc")
        if self.boot_mute.get_active():
            args.append("--no-host-mute")
        args += [
            "--max-guests", str(int(self.boot_guests.get_value())),
            "--quality", self.boot_quality.get_active_id() or "latency",
        ]
        if self.boot_persist.get_active():
            args += [
                "--bitrate", str(int(self.live_bitrate.get_value())),
                "--fps", str(int(self.live_fps.get_value())),
            ]
        convert = self.boot_convert.get_active_id()
        encoder = self.boot_encoder.get_active_id()
        if convert and convert != "auto":
            args += ["--convert", convert]
        if encoder and encoder != "auto":
            args += ["--encoder", encoder]
        if self.boot_full.get_active():
            args.append("--full-fps")
        device = self.boot_audio.get_text().strip()
        if device:
            args += ["--audio-device", device]
        text = " ".join(args)

        # Somente esta linha é trocada: a sessão Parsec e o PULSE_SERVER ficam.
        script = (
            "import re,sys;p='/etc/lowlat/lowlatd.env';s=open(p).read();a=sys.argv[1];"
            "assert re.fullmatch(r'[A-Za-z0-9_./*:+=-]+( [A-Za-z0-9_./*:+=-]+)*',a),'invalid args';"
            "s=re.sub(r'(?m)^LOWLATD_ARGS=.*$','LOWLATD_ARGS='+a,s,count=1);"
            "open(p,'w').write(s)"
        )
        try:
            done = subprocess.run(
                [shutil.which("pkexec") or "pkexec", "/bin/sh", "-c",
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
        box = self.page("Convidados", "guests")
        self.guests = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.pack_start(self.guests, False, False, 0)

    def latency_text(self, guest):
        lat = guest.get("latency") or {}

        def num(key):
            try:
                return float(lat.get(key, 0) or 0)
            except (TypeError, ValueError):
                return 0.0

        return (
            f"enc {num('encode'):.1f} ms · dec {num('decode'):.1f} ms · "
            f"rede {num('network'):.1f} ms · {num('bitrate'):.1f} Mbps · cg {int(lat.get('cg', 0) or 0)}"
        )

    def make_row(self, guest):
        ident = guest.get("id")
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        row.get_style_context().add_class("card")
        head = Gtk.Box(spacing=8)
        name = guest.get("name") or f"convidado {ident}"
        self.label(head, f"{name}  •  {'conectado' if guest.get('connected') else 'conectando'}", "title")
        row.pack_start(head, False, False, 0)

        perms = Gtk.Box(spacing=6)
        toggles = {}
        for key, device in DEVICES:
            b = Gtk.ToggleButton(label=key)
            # Set the state before connecting: a programmatic toggle would
            # otherwise send a permission change back to the host on every
            # rebuild of this list (the state arrives ~20x/s with latencies).
            b.set_active(bool(guest.get(key)))
            b.connect("toggled", lambda w, d=device: self.set_permission(ident, d))
            perms.pack_start(b, False, False, 0)
            toggles[device] = b
        row.pack_start(perms, False, False, 0)

        lat = Gtk.Label(xalign=0, wrap=True)
        lat.get_style_context().add_class("subtitle")
        row.pack_start(lat, False, False, 0)
        self.button(row, "Desconectar", lambda: self.request({"kick": ident}))
        self.guests.pack_start(row, False, False, 0)
        return {"lat": lat, "toggles": toggles}

    def set_permission(self, guest, device):
        self.request({"permission": {"guest": guest, "device": device}})
        self.tell("Permissão alterada; o host confirma no estado.")

    def request(self, message):
        try:
            self.channel.request(message)
        except (OSError, ValueError) as error:
            self.tell(str(error))

    # ---------- atualizacao ----------
    def render(self, online, state):
        self.online = online
        self.state = state
        guests = state.get("guests", []) if online else []
        if not isinstance(guests, list):
            guests = []

        self.status.set_text(
            f"Host ativo  •  {len(guests)} convidado(s)" if online else "Host indisponível"
        )
        self.action.set_label("Parar host" if online else "Iniciar host")
        self.info.set_text(
            f"{state.get('output', '')}  •  {state.get('width', 0)}×{state.get('height', 0)}  •  "
            f"{state.get('fps', 0)} FPS  •  {str(state.get('codec', '')).upper()}  •  "
            f"{state.get('bitrate', 0)} Mbps"
            if online else "Inicie o host para aceitar conexões."
        )
        current = int(state.get("bitrate", 0) or 0)
        for n, b in self.bitrate_buttons.items():
            style = b.get_style_context()
            if n == current:
                style.add_class("primary")
            else:
                style.remove_class("primary")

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
                self.label(self.guests, "Nenhum convidado conectado.", "subtitle")
            for guest in guests:
                self.rows[guest.get("id")] = self.make_row(guest)
            self.guests.show_all()

        for guest in guests:
            row = self.rows.get(guest.get("id"))
            if row:
                row["lat"].set_text(self.latency_text(guest))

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
            self.approval_seen = None
            clear_approval_file()


if __name__ == "__main__":
    GLib.set_prgname("com.lowlat.panel")
    GLib.set_application_name("lowlat")
    App().run([arg for arg in sys.argv if arg != "--background"])
