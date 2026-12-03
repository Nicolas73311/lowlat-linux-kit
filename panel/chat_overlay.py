#!/usr/bin/env python3
"""Chat read-only flutuante sobre o jogo: texto puro, sem fundo e click-through.

O overlay é um layer-shell `overlay` ancorado no canto superior direito. A
janela é 100% transparente (sem card, frame ou painel), recebe a região de
entrada vazia e nunca pede foco. Ele fala com o daemon como um tray extra,
apenas lendo `state.messages`; não envia mensagens.

O controle é um socket Unix de uma linha em
`$XDG_RUNTIME_DIR/lowlat-chat-overlay.sock` (0600). `--toggle` encerra a
instância existente ou inicia uma destacada; `--quit` apenas encerra.
"""
import argparse
import os
import socket
import subprocess
import sys
import threading

from host_channel import Channel

SOCKET_NAME = "lowlat-chat-overlay.sock"
NAMESPACE = "lowlat-chat-overlay"
MAX_LINES = 8
MAX_CHARS = 64
WIDTH = 460
MARGIN = 32


class OverlayError(RuntimeError):
    """Falha de ambiente que deve ser mostrada ao usuário, sem stack trace."""


class AlreadyRunning(OverlayError):
    """Já existe uma instância atendendo no socket de controle."""


def socket_path(environ=None):
    """Socket de controle no runtime do usuário; `/tmp` só sem XDG."""
    environ = os.environ if environ is None else environ
    runtime = environ.get("XDG_RUNTIME_DIR") if environ else None
    if runtime:
        return os.path.join(runtime, SOCKET_NAME)
    return f"/tmp/lowlat-chat-overlay-{os.getuid()}.sock"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="lowlat-chat-overlay",
        description="Mostra o chat do lowlat sobre o jogo, sem fundo e click-through.",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--show", dest="action", action="store_const", const="show",
                       help="abre a janela do overlay")
    group.add_argument("--toggle", dest="action", action="store_const", const="toggle",
                       help="encerra o overlay se estiver ativo; senão, inicia")
    group.add_argument("--quit", dest="action", action="store_const", const="quit",
                       help="encerra o overlay ativo")
    parser.set_defaults(action="show")
    return parser.parse_args(argv)


def _chat_line(message):
    """Importa o formatador do painel só quando há mensagem para mostrar."""
    from desktop_app import chat_line
    return chat_line(message)


def format_messages(messages, limit=MAX_LINES):
    """Últimas `limit` mensagens como linhas `[HH:MM] Nome: texto`.

    Entradas que não são dict, sem texto ou com texto só de espaços são
    ignoradas. O daemon já achata quebras de linha; ainda assim o formatador
    do painel garante que nenhuma mensagem invente uma linha nova.
    """
    if not isinstance(messages, list) or not isinstance(limit, int) or limit <= 0:
        return []
    lines = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        line = _chat_line(message)
        if line:
            lines.append(line)
    return lines[-limit:]


def overlay_lines(state, limit=MAX_LINES):
    """Aceita o `state` do daemon (ou a lista de mensagens) e devolve linhas."""
    if isinstance(state, dict):
        return format_messages(state.get("messages"), limit)
    return format_messages(state, limit)


def send_command(path, command, timeout=1.0):
    """Entrega um comando de uma linha ao overlay; False se ninguém atende."""
    if not isinstance(command, str) or not command or "\n" in command:
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            sock.sendall(command.encode("utf-8") + b"\n")
        return True
    except OSError:
        return False


def spawn_show():
    """Inicia uma instância `--show` fora do processo atual."""
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "--show"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=None,
        start_new_session=True,
        close_fds=True,
    )


def toggle(path=None, spawn=None, preflight=None):
    """Alterna o overlay; retorna 'stopped' ou 'started'."""
    path = path or socket_path()
    if send_command(path, "quit"):
        return "stopped"
    if preflight is not None:
        preflight()
    (spawn or spawn_show)()
    return "started"


def _create_control_socket(path):
    if os.path.exists(path):
        if send_command(path, "ping"):
            raise AlreadyRunning("lowlat-chat-overlay já está em execução")
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(path)
        os.chmod(path, 0o600)
        sock.listen(4)
    except OSError:
        sock.close()
        raise
    return sock


def _serve_control(sock, on_quit):
    """Lê comandos de uma linha em uma thread; `quit` encerra a janela."""
    while True:
        try:
            conn, _ = sock.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(1.0)
            data = b""
            try:
                while len(data) < 256:
                    part = conn.recv(256 - len(data))
                    if not part:
                        break
                    data += part
                    if b"\n" in part:
                        break
            except OSError:
                continue
        command = data.split(b"\n", 1)[0].strip()
        if command == b"quit":
            on_quit()
            return


def load_gtk():
    """Importa GTK/layer-shell/cairo tarde, com erros legíveis."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gtk, Gdk, GLib
    except (ImportError, ValueError) as exc:
        raise OverlayError(
            "GTK3/PyGObject não encontrado; instale python-gobject e gtk3"
        ) from exc
    try:
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell
    except (ImportError, ValueError) as exc:
        raise OverlayError(
            "gtk-layer-shell não encontrado; instale com: sudo pacman -S gtk-layer-shell"
        ) from exc
    try:
        import cairo
    except ImportError as exc:
        raise OverlayError("pycairo não encontrado; instale python-cairo") from exc
    supported = getattr(GtkLayerShell, "is_supported", None)
    if supported is not None and not supported():
        raise OverlayError(
            "gtk-layer-shell exige Wayland; a sessão atual não suporta layer-shell"
        )
    return Gtk, Gdk, GLib, GtkLayerShell, cairo


CSS = b"""
window, window.background, box, label {
    background-color: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
}
label.chat-overlay {
    color: #ffffff;
    font-family: monospace;
    font-size: 13px;
    text-shadow: 2px 0 0 #000000, -2px 0 0 #000000,
                 0 2px 0 #000000, 0 -2px 0 #000000,
                 1px 1px 0 #000000, -1px -1px 0 #000000,
                 1px -1px 0 #000000, -1px 1px 0 #000000;
}
"""


class _Overlay:
    def __init__(self, Gtk, Gdk, GLib, GtkLayerShell, cairo):
        self.Gtk = Gtk
        self.Gdk = Gdk
        self.GLib = GLib
        self.GtkLayerShell = GtkLayerShell
        self.cairo = cairo
        self.lines = []

        self.window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        screen = self.window.get_screen()
        if screen is None:
            raise OverlayError("sem sessão gráfica: não foi possível abrir a janela")

        self.window.set_title("lowlat chat")
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        self.window.set_app_paintable(True)
        self.window.set_accept_focus(False)
        self.window.set_focus_on_map(False)
        self.window.set_can_focus(False)
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.window.set_visual(visual)
        self.window.set_size_request(WIDTH, -1)
        self.window.connect("destroy", lambda _w: Gtk.main_quit())

        self.label = Gtk.Label()
        self.label.get_style_context().add_class("chat-overlay")
        self.label.set_use_markup(False)
        self.label.set_selectable(False)
        self.label.set_xalign(1.0)
        self.label.set_halign(Gtk.Align.END)
        self.label.set_justify(Gtk.Justification.RIGHT)
        self.label.set_line_wrap(True)
        self.label.set_max_width_chars(MAX_CHARS)
        self.label.set_text("")
        self.window.add(self.label)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        GtkLayerShell.init_for_window(self.window)
        GtkLayerShell.set_namespace(self.window, NAMESPACE)
        GtkLayerShell.set_layer(self.window, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self.window, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self.window, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_exclusive_zone(self.window, -1)
        GtkLayerShell.set_keyboard_mode(
            self.window, GtkLayerShell.KeyboardMode.NONE
        )
        GtkLayerShell.set_margin(self.window, GtkLayerShell.Edge.TOP, MARGIN)
        GtkLayerShell.set_margin(self.window, GtkLayerShell.Edge.RIGHT, MARGIN)

    def click_through(self):
        """Região de entrada vazia: o ponteiro atravessa o overlay."""
        gdk_window = self.window.get_window()
        if gdk_window is None:
            return False
        gdk_window.input_shape_combine_region(self.cairo.Region(), 0, 0)
        return False

    def update(self, online, state):
        """Atualiza só quando o estado traz mensagens; nunca registra conteúdo."""
        if not isinstance(state, dict):
            return False
        messages = state.get("messages")
        if not isinstance(messages, list):
            return False
        lines = format_messages(messages, MAX_LINES)
        if lines == self.lines:
            return False
        self.lines = lines
        self.label.set_text("\n".join(lines))
        return False

    def show(self):
        self.window.show_all()
        self.click_through()
        self.window.connect("map", lambda _w: self.click_through())
        self.GLib.idle_add(self.click_through)


def run_overlay(path=None):
    try:
        Gtk, Gdk, GLib, GtkLayerShell, cairo = load_gtk()
    except OverlayError as exc:
        sys.stderr.write(f"erro: {exc}\n")
        return 2

    path = path or socket_path()
    try:
        control = _create_control_socket(path)
    except AlreadyRunning as exc:
        sys.stderr.write(f"{exc}\n")
        return 0
    except OSError as exc:
        sys.stderr.write(f"erro: não foi possível abrir {path}: {exc}\n")
        return 2

    try:
        overlay = _Overlay(Gtk, Gdk, GLib, GtkLayerShell, cairo)
    except OverlayError as exc:
        control.close()
        try:
            os.unlink(path)
        except OSError:
            pass
        sys.stderr.write(f"erro: {exc}\n")
        return 2

    def quit_from_control():
        GLib.idle_add(Gtk.main_quit)

    channel = Channel(
        lambda online, state: GLib.idle_add(overlay.update, online, state)
    )
    threading.Thread(
        target=_serve_control, args=(control, quit_from_control), daemon=True
    ).start()

    def quit_from_signal():
        Gtk.main_quit()
        return False

    import signal
    try:
        import gi
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
    except (ImportError, ValueError):
        GLibUnix = None
    adder = getattr(GLibUnix, "signal_add", None) if GLibUnix else None
    for signum in (signal.SIGINT, signal.SIGTERM):
        if adder is not None:
            adder(GLib.PRIORITY_DEFAULT, signum, quit_from_signal)
        else:
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, quit_from_signal)

    try:
        overlay.show()
        Gtk.main()
    finally:
        channel.stop.set()
        control.close()
        try:
            os.unlink(path)
        except OSError:
            pass
    return 0


def main(argv=None):
    args = parse_args(argv)
    if args.action == "toggle":
        try:
            toggle(preflight=load_gtk)
        except OverlayError as exc:
            sys.stderr.write(f"erro: {exc}\n")
            return 2
        return 0
    if args.action == "quit":
        send_command(socket_path(), "quit")
        return 0
    return run_overlay()


if __name__ == "__main__":
    sys.exit(main())
