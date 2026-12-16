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
import stat
import struct
import subprocess
import sys
import threading
import time

from host_channel import Channel
import theme

SOCKET_NAME = "lowlat-chat-overlay.sock"
STATUS_NAME = "lowlat-chat-overlay.log"
NAMESPACE = "lowlat-chat-overlay"
MAX_LINES = 8
MAX_LINE_CHARS = 56
MAX_CHARS = 64
WIDTH = 460
MARGIN = 48
PADDING = 10
QUIT_ACK_TIMEOUT = 1.0
QUIT_SETTLE_TIMEOUT = 1.2
STARTUP_TIMEOUT = 1.5


class OverlayError(RuntimeError):
    """Falha de ambiente que deve ser mostrada ao usuário, sem stack trace."""


class AlreadyRunning(OverlayError):
    """Já existe uma instância atendendo no socket de controle."""


class UnsafeSocket(OverlayError):
    """O caminho existe, mas não é um socket do próprio usuário."""


def _runtime_dir(environ=None):
    environ = os.environ if environ is None else environ
    runtime = environ.get("XDG_RUNTIME_DIR") if environ else None
    if not runtime:
        raise OverlayError(
            "XDG_RUNTIME_DIR não definido; execute dentro da sessão gráfica"
        )
    return runtime


def socket_path(environ=None):
    """Socket de controle no runtime do usuário; XDG_RUNTIME_DIR é obrigatório."""
    return os.path.join(_runtime_dir(environ), SOCKET_NAME)


def status_path(environ=None):
    """Arquivo de status do filho destacado no runtime do usuário."""
    return os.path.join(_runtime_dir(environ), STATUS_NAME)


def _socket_node(path):
    """Valida o nó do socket sem seguir symlink; None se não existe."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise OverlayError(
            f"não foi possível inspecionar {path}: {exc}"
        ) from exc
    if not stat.S_ISSOCK(st.st_mode):
        raise UnsafeSocket(
            f"{path} existe e não é um socket do usuário; recusando"
        )
    if st.st_uid != os.getuid():
        raise UnsafeSocket(
            f"{path} pertence a outro usuário; recusando"
        )
    return st


def _peer_uid(sock):
    creds = sock.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
    )
    _, uid, _ = struct.unpack("3i", creds)
    return uid


def non_negative_int(value):
    """Valida --margin: inteiro em pixels, nunca negativo."""
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("margem deve ser um inteiro") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("margem não pode ser negativa")
    return number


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
    parser.add_argument(
        "--margin", type=non_negative_int, default=MARGIN, metavar="PX",
        help=f"recuo superior/direito em pixels (padrão: {MARGIN})",
    )
    parser.set_defaults(action="show")
    return parser.parse_args(argv)


def _chat_line(message):
    """Importa o formatador do painel só quando há mensagem para mostrar."""
    from desktop_app import chat_line
    return chat_line(message)


def clip_line(line, limit=MAX_LINE_CHARS):
    """Mantém a mensagem em ~uma linha visual; texto curto fica intacto."""
    if not isinstance(line, str) or len(line) <= limit:
        return line
    return line[:limit - 1].rstrip() + "…"


def format_messages(messages, limit=MAX_LINES):
    """Últimas `limit` mensagens como linhas `[HH:MM] Nome: texto`.

    Entradas que não são dict, sem texto ou com texto só de espaços são
    ignoradas. O daemon já achata quebras de linha; ainda assim o formatador
    do painel garante que nenhuma mensagem invente uma linha nova. Linhas
    longas são cortadas para o overlay não cobrir a tela.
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
            lines.append(clip_line(line))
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
        if _socket_node(path) is None:
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            if _peer_uid(sock) != os.getuid():
                return False
            sock.sendall(command.encode("utf-8") + b"\n")
        return True
    except (OSError, UnsafeSocket):
        return False


def stop_overlay(path=None, ack_timeout=QUIT_ACK_TIMEOUT,
                 settle_timeout=QUIT_SETTLE_TIMEOUT, poll=0.02):
    """Pede `quit`, exige `OK` e espera o socket desaparecer.

    Retorna True se havia um servidor e ele saiu; False se o caminho estava
    livre ou era um socket stale. Levanta OverlayError se havia servidor mas
    ele não confirmou ou não liberou o socket.
    """
    path = path or socket_path()
    if _socket_node(path) is None:
        return False
    data = b""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(ack_timeout)
            sock.connect(path)
            if _peer_uid(sock) != os.getuid():
                raise OverlayError(f"{path} pertence a outro usuário; recusando")
            sock.sendall(b"quit\n")
            while b"\n" not in data and len(data) < 64:
                part = sock.recv(64 - len(data))
                if not part:
                    break
                data += part
    except ConnectionRefusedError:
        return False
    except socket.timeout as exc:
        raise OverlayError("overlay não confirmou o quit") from exc
    except OSError as exc:
        raise OverlayError(f"falha ao falar com {path}: {exc}") from exc
    if data.split(b"\n", 1)[0] != b"OK":
        raise OverlayError("overlay não confirmou o quit")
    deadline = time.monotonic() + settle_timeout
    while time.monotonic() < deadline:
        if not os.path.lexists(path):
            return True
        time.sleep(poll)
    raise OverlayError("overlay não encerrou; socket de controle ainda existe")


def _open_status(path):
    """Abre o status do filho em 0600, truncado e sem seguir symlink."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    except OSError as exc:
        raise OverlayError(
            f"não foi possível inspecionar {path}: {exc}"
        ) from exc
    if st is not None and (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()):
        raise OverlayError(
            f"{path} não é um arquivo de status do usuário; recusando"
        )
    flags = (os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NONBLOCK
             | getattr(os, "O_NOFOLLOW", 0))
    fd = os.open(path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise OverlayError(
                f"{path} não é um arquivo de status do usuário; recusando"
            )
        os.fchmod(fd, 0o600)
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
    except OSError:
        os.close(fd)
        raise
    except OverlayError:
        os.close(fd)
        raise
    return fd


def _last_status_line(path, limit=4096):
    """Lê só o fim do status, sem seguir symlink e sem seguir o dono errado."""
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return ""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return ""
        size = min(st.st_size, limit)
        if size <= 0:
            return ""
        os.lseek(fd, st.st_size - size, os.SEEK_SET)
        chunks = []
        remaining = size
        while remaining > 0:
            part = os.read(fd, remaining)
            if not part:
                break
            chunks.append(part)
            remaining -= len(part)
    except OSError:
        return ""
    finally:
        os.close(fd)
    text = b"".join(chunks).decode("utf-8", errors="replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _wait_startup(proc, status, path, timeout=STARTUP_TIMEOUT):
    """Confirma que o filho abriu o socket; em falha, mostra a última linha."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            message = _last_status_line(status)
            raise OverlayError(
                message or f"overlay terminou ao iniciar (código {code})"
            )
        if send_command(path, "ping"):
            time.sleep(0.1)
            code = proc.poll()
            if code is not None:
                message = _last_status_line(status)
                raise OverlayError(
                    message or f"overlay terminou ao iniciar (código {code})"
                )
            return
        time.sleep(0.05)
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=1.0)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
    message = _last_status_line(status)
    raise OverlayError(message or "overlay não abriu o socket de controle")


def spawn_show(status=None, margin=MARGIN):
    """Inicia uma instância `--show` destacada; erros vão para o status."""
    status = status or status_path()
    try:
        fd = _open_status(status)
    except OSError as exc:
        raise OverlayError(
            f"não foi possível preparar o status {status}: {exc}"
        ) from exc
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--show",
             "--margin", str(margin)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=fd,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        raise OverlayError(f"não foi possível iniciar o overlay: {exc}") from exc
    finally:
        os.close(fd)
    return proc, status


def toggle(path=None, spawn=None, preflight=None, stop=None, margin=MARGIN):
    """Alterna o overlay; retorna 'stopped' ou 'started'."""
    path = path or socket_path()
    if _socket_node(path) is not None:
        if (stop or stop_overlay)(path):
            return "stopped"
    if preflight is not None:
        preflight()
    result = (spawn or (lambda: spawn_show(margin=margin)))()
    if spawn is None:
        _wait_startup(result[0], result[1], path)
    return "started"


def _create_control_socket(path):
    node = _socket_node(path)
    if node is not None:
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
    """Lê comandos de uma linha em uma thread; `quit` responde `OK` e encerra."""
    while True:
        try:
            conn, _ = sock.accept()
        except OSError:
            return
        with conn:
            try:
                if _peer_uid(conn) != os.getuid():
                    continue
            except OSError:
                continue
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
                try:
                    conn.sendall(b"OK\n")
                except OSError:
                    pass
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


CSS = f"""
window, window.background, box, label {{
    background-color: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
}}
label.chat-overlay {{
    color: #ffffff;
    font-family: monospace;
    font-size: 13px;
    padding: {PADDING}px;
    text-shadow: 2px 0 0 #000000, -2px 0 0 #000000,
                 0 2px 0 #000000, 0 -2px 0 #000000,
                 1px 1px 0 #000000, -1px -1px 0 #000000,
                 1px -1px 0 #000000, -1px 1px 0 #000000;
}}
""".encode()


class _Overlay:
    def __init__(self, Gtk, Gdk, GLib, GtkLayerShell, cairo, margin=MARGIN):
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
        self.window.connect("destroy", lambda _w: self.request_quit())

        from gi.repository import Pango
        self.label = Gtk.Label()
        self.label.get_style_context().add_class("chat-overlay")
        self.label.set_use_markup(False)
        self.label.set_selectable(False)
        self.label.set_xalign(1.0)
        self.label.set_halign(Gtk.Align.END)
        self.label.set_justify(Gtk.Justification.RIGHT)
        self.label.set_line_wrap(False)
        self.label.set_ellipsize(Pango.EllipsizeMode.END)
        self.label.set_max_width_chars(MAX_CHARS)
        self.label.set_text("")
        self.window.add(self.label)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        # Mesmo theme.json do painel, por cima do CSS base transparente.
        self.theme = theme.load()
        self.apply_theme(screen)

        GtkLayerShell.init_for_window(self.window)
        GtkLayerShell.set_namespace(self.window, NAMESPACE)
        GtkLayerShell.set_layer(self.window, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self.window, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self.window, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_exclusive_zone(self.window, -1)
        GtkLayerShell.set_keyboard_mode(
            self.window, GtkLayerShell.KeyboardMode.NONE
        )
        GtkLayerShell.set_margin(self.window, GtkLayerShell.Edge.TOP, margin)
        GtkLayerShell.set_margin(self.window, GtkLayerShell.Edge.RIGHT, margin)

    def click_through(self):
        """Região de entrada vazia: o ponteiro atravessa o overlay."""
        gdk_window = self.window.get_window()
        if gdk_window is None:
            return False
        gdk_window.input_shape_combine_region(self.cairo.Region(), 0, 0)
        self.window.queue_draw()
        return False

    def apply_theme(self, screen):
        """Aplica cores/imagem do theme.json por cima do CSS base.

        Sem imagem o overlay continua transparente: o override só mexe no
        texto. Imagem inexistente/ilegível cai para o fundo transparente.
        """
        current = dict(self.theme)
        if not theme.image_readable(current.get("background_image")):
            current["background_image"] = ""
        provider = self.Gtk.CssProvider()
        try:
            provider.load_from_data(theme.overlay_css(current).encode("utf-8"))
        except self.GLib.Error as error:
            # Um tema inválido nunca pode derrubar o overlay, mas fica no log.
            sys.stderr.write(f"tema do overlay não aplicado: {error}\n")
            return
        self.Gtk.StyleContext.add_provider_for_screen(
            screen, provider, self.Gtk.STYLE_PROVIDER_PRIORITY_USER
        )

    def request_quit(self):
        """Encerra o loop só se ele estiver rodando; seguro em callbacks."""
        if self.Gtk.main_level() > 0:
            self.Gtk.main_quit()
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


def run_overlay(path=None, margin=MARGIN):
    try:
        path = path or socket_path()
    except OverlayError as exc:
        sys.stderr.write(f"erro: {exc}\n")
        return 2
    try:
        control = _create_control_socket(path)
    except AlreadyRunning as exc:
        sys.stderr.write(f"{exc}\n")
        return 0
    except OverlayError as exc:
        sys.stderr.write(f"erro: {exc}\n")
        return 2
    except OSError as exc:
        sys.stderr.write(f"erro: não foi possível abrir {path}: {exc}\n")
        return 2

    try:
        Gtk, Gdk, GLib, GtkLayerShell, cairo = load_gtk()
    except OverlayError as exc:
        control.close()
        try:
            os.unlink(path)
        except OSError:
            pass
        sys.stderr.write(f"erro: {exc}\n")
        return 2

    try:
        overlay = _Overlay(Gtk, Gdk, GLib, GtkLayerShell, cairo, margin=margin)
    except OverlayError as exc:
        control.close()
        try:
            os.unlink(path)
        except OSError:
            pass
        sys.stderr.write(f"erro: {exc}\n")
        return 2

    def quit_from_control():
        GLib.idle_add(overlay.request_quit)

    channel = Channel(
        lambda online, state: GLib.idle_add(overlay.update, online, state)
    )
    threading.Thread(
        target=_serve_control, args=(control, quit_from_control), daemon=True
    ).start()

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
            adder(GLib.PRIORITY_DEFAULT, signum, overlay.request_quit)
        else:
            GLib.unix_signal_add(
                GLib.PRIORITY_DEFAULT, signum, overlay.request_quit
            )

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
            toggle(preflight=load_gtk, margin=args.margin)
        except OverlayError as exc:
            sys.stderr.write(f"erro: {exc}\n")
            return 2
        return 0
    if args.action == "quit":
        try:
            stop_overlay(socket_path())
        except OverlayError as exc:
            sys.stderr.write(f"erro: {exc}\n")
            return 2
        return 0
    return run_overlay(margin=args.margin)


if __name__ == "__main__":
    sys.exit(main())
