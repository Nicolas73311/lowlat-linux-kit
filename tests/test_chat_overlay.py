"""Testes do overlay: lógica pura e controle por socket, sem abrir janela/GTK real.

O módulo importa apenas `host_channel` no topo; GTK, layer-shell e cairo são
importados tarde, dentro das funções de UI. Os testes que importam módulos do
painel podem carregar PyGObject, mas nunca abrem uma janela.
"""
import os
import socket
import stat
import threading

import pytest

import chat_overlay
from chat_overlay import (
    OverlayError,
    UnsafeSocket,
    _create_control_socket,
    _last_status_line,
    _open_status,
    _serve_control,
    _socket_node,
    _wait_startup,
    clip_line,
    format_messages,
    overlay_lines,
    parse_args,
    send_command,
    socket_path,
    status_path,
    stop_overlay,
    toggle,
)

TS = 1700000000
SOCKET_BASENAME = "lowlat-chat-overlay.sock"
STATUS_BASENAME = "lowlat-chat-overlay.log"


def msg(seq, text="oi", **extra):
    return {"seq": seq, "guest": None, "name": "Host", "text": text, "ts": TS, **extra}


class FakeServer:
    """Servidor de uma conexão para testar cliente/controle sem GTK."""

    def __init__(self, path, ack=False, unlink=False):
        self.path = path
        self.ack = ack
        self.unlink = unlink
        self.received = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(1)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
            with conn:
                self.received.append(conn.recv(512))
                if self.ack:
                    conn.sendall(b"OK\n")
            if self.unlink:
                try:
                    os.unlink(self.path)
                except FileNotFoundError:
                    pass
        finally:
            self.sock.close()

    def close(self):
        self.thread.join(2)
        self.sock.close()


class DeadProc:
    def poll(self):
        return 1


class AliveProc:
    def poll(self):
        return None


def test_format_messages_keeps_only_the_last_lines():
    messages = [msg(i, f"linha {i}") for i in range(1, 13)]
    lines = format_messages(messages, 8)
    assert len(lines) == 8
    assert lines[0].endswith("linha 5")
    assert lines[-1].endswith("linha 12")


def test_format_messages_includes_author_and_time():
    from desktop_app import chat_stamp

    lines = format_messages([msg(1, "olá")])
    assert lines == [f"[{chat_stamp(TS)}] Host: olá"]

    guest = {"seq": 2, "guest": 3, "name": " Ana ", "text": "oi", "ts": TS}
    assert format_messages([guest]) == [f"[{chat_stamp(TS)}] Ana: oi"]


def test_format_messages_skips_empty_and_invalid_entries():
    for bad in (None, "lista", {"seq": 1}, 42):
        assert format_messages(bad) == []
    assert format_messages([]) == []
    assert format_messages([None, "x", {"text": ""}, {"text": "  \n\t "},
                            {"text": 7}]) == []
    assert format_messages([msg(1)], 0) == []
    assert format_messages([msg(1)], -1) == []


def test_format_messages_flattens_newlines():
    line = format_messages([msg(1, "a\r\nb\nc\rd", guest=2, name="Li\nne")])[0]
    assert "Li ne" in line
    assert line.endswith("a  b c d")
    assert "\n" not in line and "\r" not in line


def test_clip_line_keeps_short_text_and_limits_long_text():
    short = "[12:00] Host: oi"
    assert clip_line(short) == short
    long = "[12:00] Host: " + "x" * 200
    clipped = clip_line(long)
    assert len(clipped) == chat_overlay.MAX_LINE_CHARS
    assert clipped.endswith("…")
    assert "\n" not in clipped


def test_format_messages_limits_each_visual_line():
    long = format_messages([msg(1, "x" * 300)])[0]
    assert len(long) <= chat_overlay.MAX_LINE_CHARS
    assert long.endswith("…")


def test_overlay_lines_accepts_state_or_messages():
    messages = [msg(1, "um"), msg(2, "dois")]
    assert overlay_lines({"messages": messages}) == format_messages(messages)
    assert overlay_lines(messages) == format_messages(messages)
    assert overlay_lines({"messages": None}) == []
    assert overlay_lines(None) == []


def test_socket_path_uses_xdg_runtime_dir():
    assert socket_path({"XDG_RUNTIME_DIR": "/run/user/1000"}) == os.path.join(
        "/run/user/1000", SOCKET_BASENAME
    )
    assert status_path({"XDG_RUNTIME_DIR": "/run/user/1000"}) == os.path.join(
        "/run/user/1000", STATUS_BASENAME
    )


def test_socket_path_requires_xdg_runtime_dir():
    for env in ({}, {"XDG_RUNTIME_DIR": ""}):
        with pytest.raises(OverlayError, match="XDG_RUNTIME_DIR"):
            socket_path(env)
        with pytest.raises(OverlayError, match="XDG_RUNTIME_DIR"):
            status_path(env)


def test_socket_node_wraps_inspection_errors(tmp_path):
    bad = tmp_path / "regular"
    bad.write_text("x")
    with pytest.raises(OverlayError, match="não foi possível inspecionar"):
        _socket_node(str(bad / "socket"))


@pytest.mark.parametrize("argv", [["--show"], ["--toggle"], ["--quit"]])
def test_main_without_xdg_fails_cleanly(argv, monkeypatch, capsys):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert chat_overlay.main(argv) == 2
    err = capsys.readouterr().err
    assert "XDG_RUNTIME_DIR" in err
    assert "Traceback" not in err


@pytest.mark.parametrize("argv", [["--show"], ["--toggle"], ["--quit"]])
def test_main_with_invalid_xdg_fails_cleanly(argv, monkeypatch, capsys):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/etc/passwd")
    assert chat_overlay.main(argv) == 2
    err = capsys.readouterr().err
    assert "não foi possível inspecionar" in err
    assert "Traceback" not in err


def test_parse_args_actions():
    assert parse_args([]).action == "show"
    assert parse_args(["--show"]).action == "show"
    assert parse_args(["--toggle"]).action == "toggle"
    assert parse_args(["--quit"]).action == "quit"
    with pytest.raises(SystemExit):
        parse_args(["--show", "--quit"])
    with pytest.raises(SystemExit):
        parse_args(["--nada"])


def test_parse_args_margin_is_non_negative_integer():
    assert chat_overlay.MARGIN == 48
    assert parse_args([]).margin == 48
    assert parse_args(["--margin", "0"]).margin == 0
    assert parse_args(["--margin", "64"]).margin == 64
    with pytest.raises(SystemExit):
        parse_args(["--margin", "-1"])
    with pytest.raises(SystemExit):
        parse_args(["--margin", "12.5"])
    with pytest.raises(SystemExit):
        parse_args(["--margin", "abc"])


def test_spawn_show_passes_margin_to_child(tmp_path, monkeypatch):
    captured = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args

    monkeypatch.setattr(chat_overlay.subprocess, "Popen", FakePopen)
    fd = os.open(os.devnull, os.O_WRONLY)
    monkeypatch.setattr(chat_overlay, "_open_status", lambda _path: fd)
    status = str(tmp_path / "status.log")
    proc, returned_status = chat_overlay.spawn_show(status=status, margin=64)
    assert captured["args"][-3:] == ["--show", "--margin", "64"]
    assert returned_status == status
    assert proc is not None


def test_send_command_delivers_one_line(tmp_path):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path)
    try:
        assert send_command(path, "quit") is True
    finally:
        server.close()
    assert server.received == [b"quit\n"]


def test_send_command_without_server_is_false(tmp_path):
    assert send_command(str(tmp_path / "missing.sock"), "quit") is False


def test_send_command_rejects_socket_owned_by_other_uid(tmp_path, monkeypatch):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path)
    real_uid = os.getuid()
    try:
        monkeypatch.setattr(chat_overlay.os, "getuid", lambda: real_uid + 1)
        assert send_command(path, "quit") is False
    finally:
        monkeypatch.setattr(chat_overlay.os, "getuid", lambda: real_uid)
        server.close()
    assert server.received == []


def test_create_control_socket_is_private_and_listening(tmp_path):
    path = str(tmp_path / "control.sock")
    sock = _create_control_socket(path)
    try:
        st = os.lstat(path)
        assert stat.S_ISSOCK(st.st_mode)
        assert stat.S_IMODE(st.st_mode) == 0o600
    finally:
        sock.close()
        os.unlink(path)


def test_create_control_socket_replaces_stale_socket(tmp_path):
    path = str(tmp_path / "control.sock")
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(path)
    stale.close()
    old_inode = os.lstat(path).st_ino
    sock = _create_control_socket(path)
    try:
        assert os.lstat(path).st_ino != old_inode
    finally:
        sock.close()
        os.unlink(path)


def test_create_control_socket_refuses_regular_file(tmp_path):
    path = tmp_path / "control.sock"
    path.write_text("não é socket")
    with pytest.raises(UnsafeSocket):
        _create_control_socket(str(path))
    assert path.exists()


def test_create_control_socket_refuses_symlink(tmp_path):
    path = tmp_path / "control.sock"
    os.symlink(str(tmp_path / "missing"), path)
    with pytest.raises(UnsafeSocket):
        _create_control_socket(str(path))
    assert os.path.islink(path)


def test_serve_control_acks_quit_and_calls_shutdown(tmp_path):
    path = str(tmp_path / "control.sock")
    control = _create_control_socket(path)
    calls = []
    thread = threading.Thread(
        target=_serve_control, args=(control, lambda: calls.append(True)), daemon=True
    )
    thread.start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1.0)
            client.connect(path)
            client.sendall(b"quit\n")
            assert client.recv(16) == b"OK\n"
    finally:
        thread.join(2)
        control.close()
        os.unlink(path)
    assert calls == [True]


def test_serve_control_rejects_foreign_uid(tmp_path, monkeypatch):
    path = str(tmp_path / "control.sock")
    control = _create_control_socket(path)
    calls = []
    monkeypatch.setattr(chat_overlay, "_peer_uid", lambda _sock: os.getuid() + 1)
    thread = threading.Thread(
        target=_serve_control, args=(control, lambda: calls.append(True)), daemon=True
    )
    thread.start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1.0)
            client.connect(path)
            client.sendall(b"quit\n")
            try:
                data = client.recv(16)
            except ConnectionResetError:
                data = b""
            assert data == b""
    finally:
        control.close()
        thread.join(2)
        os.unlink(path)
    assert calls == []


def test_stop_overlay_waits_for_ack_and_socket_removal(tmp_path):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path, ack=True, unlink=True)
    try:
        assert stop_overlay(path, ack_timeout=1.0, settle_timeout=1.0) is True
    finally:
        server.close()


def test_stop_overlay_errors_when_socket_survives(tmp_path):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path, ack=True, unlink=False)
    try:
        with pytest.raises(OverlayError, match="socket de controle"):
            stop_overlay(path, ack_timeout=1.0, settle_timeout=0.05, poll=0.01)
    finally:
        server.close()
        os.unlink(path)


def test_stop_overlay_without_server_is_false(tmp_path):
    assert stop_overlay(str(tmp_path / "missing.sock")) is False


def test_toggle_stops_running_instance(tmp_path):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path, ack=True, unlink=True)
    spawned = []
    try:
        action = toggle(path, spawn=lambda: spawned.append(True))
    finally:
        server.close()
    assert action == "stopped"
    assert spawned == []
    assert server.received == [b"quit\n"]


def test_toggle_does_not_start_when_quit_not_confirmed(tmp_path):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path, ack=True, unlink=False)
    spawned = []
    try:
        with pytest.raises(OverlayError):
            toggle(
                path,
                spawn=lambda: spawned.append(True),
                stop=lambda p: stop_overlay(p, settle_timeout=0.05, poll=0.01),
            )
    finally:
        server.close()
        os.unlink(path)
    assert spawned == []


def test_toggle_starts_when_nothing_is_running(tmp_path):
    spawned = []
    action = toggle(str(tmp_path / "missing.sock"), spawn=lambda: spawned.append(True))
    assert action == "started"
    assert spawned == [True]


def test_toggle_runs_preflight_before_spawn(tmp_path):
    calls = []
    toggle(
        str(tmp_path / "missing.sock"),
        spawn=lambda: calls.append("spawn"),
        preflight=lambda: calls.append("preflight"),
    )
    assert calls == ["preflight", "spawn"]


def test_open_status_truncates_and_forces_0600(tmp_path):
    path = str(tmp_path / "status.log")
    fd = _open_status(path)
    os.write(fd, b"erro antigo\n")
    os.close(fd)
    fd = _open_status(path)
    try:
        st = os.fstat(fd)
        assert stat.S_ISREG(st.st_mode)
        assert stat.S_IMODE(st.st_mode) == 0o600
        assert st.st_size == 0
    finally:
        os.close(fd)


def test_open_status_refuses_symlink(tmp_path):
    target = tmp_path / "target"
    target.write_text("x")
    path = tmp_path / "status.log"
    os.symlink(str(target), path)
    with pytest.raises(OverlayError):
        _open_status(str(path))


def test_open_status_uses_nonblock_trunc_and_nofollow(tmp_path, monkeypatch):
    seen = []
    real_open = os.open

    def spy(path, flags, mode=0o777):
        seen.append(flags)
        return real_open(path, flags, mode)

    monkeypatch.setattr(chat_overlay.os, "open", spy)
    fd = _open_status(str(tmp_path / "status.log"))
    os.close(fd)
    flags = seen[0]
    assert flags & os.O_NONBLOCK
    assert flags & os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        assert flags & os.O_NOFOLLOW


def test_last_status_line_reads_last_nonempty_line(tmp_path):
    path = tmp_path / "status.log"
    path.write_text("primeira\n\nerro final\n")
    assert _last_status_line(str(path)) == "erro final"
    assert _last_status_line(str(tmp_path / "missing.log")) == ""


def test_last_status_line_refuses_symlink(tmp_path):
    target = tmp_path / "target"
    target.write_text("erro\n")
    path = tmp_path / "status.log"
    os.symlink(str(target), path)
    assert _last_status_line(str(path)) == ""


def test_last_status_line_reads_only_the_tail(tmp_path):
    path = tmp_path / "status.log"
    path.write_text("inicio\n" + "x" * 5000 + "\nfim\n")
    assert _last_status_line(str(path), limit=64) == "fim"


def test_wait_startup_reports_child_error(tmp_path):
    status = tmp_path / "status.log"
    status.write_text("erro: layer-shell ausente\n")
    with pytest.raises(OverlayError, match="layer-shell ausente"):
        _wait_startup(DeadProc(), str(status), str(tmp_path / "missing.sock"),
                      timeout=0.05)


def test_wait_startup_accepts_live_socket(tmp_path):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path)
    try:
        _wait_startup(AliveProc(), str(tmp_path / "status.log"), path, timeout=1.0)
    finally:
        server.close()
