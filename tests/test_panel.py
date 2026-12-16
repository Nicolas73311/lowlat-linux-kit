"""Testes das funções puras do painel (sem display, sem daemon)."""
import time

from desktop_app import App, chat_fits, chat_line, chat_plan, chat_stamp, format_elapsed

TS = 1700000000  # instante fixo; o formato é comparado com time.localtime


def msg(seq, **extra):
    return {"seq": seq, **extra}


def test_chat_fits_empty_is_true():
    assert chat_fits("") is True


def test_chat_fits_ascii_boundary():
    assert chat_fits("a" * 1023) is True
    assert chat_fits("a" * 1024) is False


def test_chat_fits_utf8_boundaries():
    # "á" ocupa 2 bytes; 511 repetições = 1022 bytes, 512 = 1024 bytes.
    assert chat_fits("\u00e1" * 511) is True
    assert chat_fits("\u00e1" * 512) is False
    # Emoji de 4 bytes; 255 repetições = 1020 bytes, 256 = 1024 bytes.
    assert chat_fits("\U0001F600" * 255) is True
    assert chat_fits("\U0001F600" * 256) is False


def test_chat_stamp_valid_matches_localtime():
    assert chat_stamp(TS) == time.strftime("%H:%M", time.localtime(TS))
    assert chat_stamp(float(TS)) == time.strftime("%H:%M", time.localtime(TS))


def test_chat_stamp_invalid_falls_back():
    for bad in (None, "agora", {}, []):
        assert chat_stamp(bad) == "--:--"


def test_chat_line_host():
    line = chat_line({"guest": None, "name": "Ignorado", "text": "olá", "ts": TS})
    assert line == f"[{chat_stamp(TS)}] Host: olá"


def test_chat_line_guest():
    line = chat_line({"guest": 2, "name": " Ana ", "text": "oi", "ts": TS})
    assert line == f"[{chat_stamp(TS)}] Ana: oi"
    for missing in ({"guest": 2, "text": "oi", "ts": TS},
                    {"guest": 2, "name": "   ", "text": "oi", "ts": TS},
                    {"guest": 2, "name": 7, "text": "oi", "ts": TS}):
        assert chat_line(missing) == f"[{chat_stamp(TS)}] Convidado 2: oi"


def test_chat_line_flattens_newlines_and_ignores_non_dict():
    line = chat_line({"guest": 2, "name": "Li\nne", "text": "a\r\nb\nc\rd", "ts": TS})
    assert line == f"[{chat_stamp(TS)}] Li ne: a  b c d"
    assert "\n" not in line and "\r" not in line
    assert chat_line("não é dict") == ""


def test_chat_plan_unavailable_and_clear():
    for bad in (None, {"seq": 1}, "lista"):
        assert chat_plan(bad, 0) == ("unavailable", [], None)
    for empty in ([], [{"text": "sem seq"}], [{"seq": "1"}], [{"seq": True}]):
        assert chat_plan(empty, 0) == ("clear", [], None)


def test_chat_plan_rebuild():
    first, second = msg(1), msg(2)
    # Primeiro estado: reconstrói a lista inteira.
    assert chat_plan([first, second], None) == ("rebuild", [first, second], 2)
    # Salto de seq (ring descartou linhas) e ring anterior ao painel.
    assert chat_plan([msg(5), msg(6)], 3) == ("rebuild", [msg(5), msg(6)], 6)
    assert chat_plan([msg(2), msg(3)], 9) == ("rebuild", [msg(2), msg(3)], 3)


def test_chat_plan_keep_when_nothing_new():
    messages = [msg(1), msg(2), msg(3)]
    assert chat_plan(messages, 3) == ("keep", [], 3)


def test_chat_plan_append_only_new_messages():
    first, second, third = msg(1), msg(2), msg(3)
    assert chat_plan([first, second, third], 1) == ("append", [second, third], 3)
    # Entradas inválidas são filtradas antes de calcular o que é novo.
    assert chat_plan([first, {"seq": "x"}, second], 1) == ("append", [second], 2)


def test_format_elapsed_values():
    assert format_elapsed(0) == "há 00:00:00"
    assert format_elapsed(59) == "há 00:00:59"
    assert format_elapsed(60) == "há 00:01:00"
    assert format_elapsed(3599) == "há 00:59:59"
    assert format_elapsed(3600) == "há 01:00:00"
    # Horas passam de 24 sem virar dia: a contagem é contínua.
    assert format_elapsed(86400) == "há 24:00:00"
    assert format_elapsed(90061) == "há 25:01:01"


def test_format_elapsed_invalid_falls_back():
    for bad in (None, -1, -3600, -0.5, float("inf"), float("-inf"),
                float("nan"), "agora", {}, []):
        assert format_elapsed(bad) == "há --:--:--"


def test_latency_values_formats_all_fields():
    guest = {"latency": {
        "encode": 12.34, "decode": 5.0, "network": 7.5,
        "bitrate": 20.6, "cg": 3,
    }}
    assert App.latency_values(None, guest) == (
        ("Enc", "12.3 ms"),
        ("Dec", "5.0 ms"),
        ("Rede", "7.5 ms"),
        ("Bitrate", "21 Mbps"),
        ("CG", "3"),
    )


def test_latency_values_defaults_and_invalid_fields():
    zero = (
        ("Enc", "0.0 ms"),
        ("Dec", "0.0 ms"),
        ("Rede", "0.0 ms"),
        ("Bitrate", "0 Mbps"),
        ("CG", "0"),
    )
    assert App.latency_values(None, {}) == zero
    assert App.latency_values(None, {"latency": None}) == zero
    invalid = {"latency": {
        "encode": "abc", "decode": None, "network": [],
        "bitrate": "x", "cg": None,
    }}
    assert App.latency_values(None, invalid) == zero
