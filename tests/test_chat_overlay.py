"""Testes do overlay de chat: funções puras e controle por socket, sem GTK."""
import os
import socket
import threading

import pytest

from chat_overlay import (
    format_messages,
    overlay_lines,
    parse_args,
    send_command,
    socket_path,
    toggle,
)

TS = 1700000000
SOCKET_BASENAME = "lowlat-chat-overlay.sock"


def msg(seq, text="oi", **extra):
    return {"seq": seq, "guest": None, "name": "Host", "text": text, "ts": TS, **extra}


class FakeServer:
    def __init__(self, path):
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
        finally:
            self.sock.close()

    def close(self):
        self.thread.join(2)
        self.sock.close()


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


def test_socket_path_falls_back_to_tmp_without_xdg():
    expected = f"/tmp/lowlat-chat-overlay-{os.getuid()}.sock"
    assert socket_path({}) == expected
    assert socket_path({"XDG_RUNTIME_DIR": ""}) == expected


def test_parse_args_actions():
    assert parse_args([]).action == "show"
    assert parse_args(["--show"]).action == "show"
    assert parse_args(["--toggle"]).action == "toggle"
    assert parse_args(["--quit"]).action == "quit"
    with pytest.raises(SystemExit):
        parse_args(["--show", "--quit"])
    with pytest.raises(SystemExit):
        parse_args(["--nada"])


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


def test_toggle_stops_running_instance(tmp_path):
    path = str(tmp_path / "control.sock")
    server = FakeServer(path)
    spawned = []
    try:
        action = toggle(path, spawn=lambda: spawned.append(True))
    finally:
        server.close()
    assert action == "stopped"
    assert spawned == []
    assert server.received == [b"quit\n"]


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
