#!/usr/bin/env python3
"""Roteamento de áudio por evento para o lowlat — sem polling.

Enquanto o host está ativo: cria o bus virtual, liga o monitor ao sink físico,
faz dele o default e desvia os apps. Na saída, devolve cada app ao seu sink
original e o default ao sink físico. `LOWLAT_LOCAL_APPS` (vírgulas) nomeia
aplicativos que devem continuar no sink físico (padrão: discord).
"""
import json
import os
import shutil
import signal
import subprocess
from pathlib import Path

from config import value

BUS = value("LOWLAT_SINK", "LowlatSink")
HARDWARE = value("LOWLAT_HARDWARE")
LOCAL_APPS = {
    name.strip().lower()
    for name in value("LOWLAT_LOCAL_APPS", "discord").split(",")
    if name.strip()
}
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
statefile = RUNTIME / "lowlat-session-routes.json"


def run(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE, timeout=5).strip()


def get(kind):
    return json.loads(run("pactl", "-f", "json", "list", kind))


def identity(stream):
    return str(stream["index"])


def save():
    temporary = statefile.with_suffix(".new")
    temporary.write_text(json.dumps(state))
    temporary.chmod(0o600)
    temporary.replace(statefile)


def links(up):
    if not HARDWARE:
        return
    if shutil.which("pw-link"):
        for channel in ("FL", "FR"):
            args = (f"{BUS}:monitor_{channel}", f"{HARDWARE}:playback_{channel}")
            # `-u` não existe em pw-link: para desfazer o link a flag é -d
            # (--disconnect). A conexão (up) segue sem flag; desconectar antes
            # garante que subir duas vezes não duplica o link.
            subprocess.run(["pw-link", "-d", *args], capture_output=True)
            if up:
                subprocess.run(["pw-link", *args], capture_output=True)
        return

    # Distros só com PulseAudio não têm pw-link: o monitor vai para o físico
    # por module-loopback (o mesmo que lowlat-keep-routes.py mantém).
    modules = get("modules")
    found = []
    for module in modules:
        argument = module.get("argument", "")
        if (module.get("name") == "module-loopback"
                and f"source={BUS}.monitor" in argument
                and f"sink={HARDWARE}" in argument):
            found.append(str(module["index"]))
    if up and not found:
        run("pactl", "load-module", "module-loopback",
            f"source={BUS}.monitor", f"sink={HARDWARE}", "latency_msec=20",
            "source_dont_move=true", "sink_dont_move=true")
    elif not up:
        for index in found:
            run("pactl", "unload-module", index)


def reconcile():
    sinks = {s["name"]: s["index"] for s in get("sinks")}
    if BUS not in sinks or not HARDWARE or HARDWARE not in sinks:
        raise RuntimeError("Required audio output unavailable")
    names = {v: k for k, v in sinks.items()}
    streams = get("sink-inputs")
    changed = False
    for stream in streams:
        props = stream.get("properties", {})
        if not props.get("application.process.binary") or stream["sink"] not in names:
            continue
        key = identity(stream)
        if key not in state["streams"]:
            original = names[stream["sink"]]
            if original == BUS or original.startswith("sink-lowlat-"):
                original = state["default"]
            state["streams"][key] = original
            changed = True
    if changed:
        save()
    if run("pactl", "get-default-sink") != BUS:
        run("pactl", "set-default-sink", BUS)
    for stream in streams:
        binary = stream.get("properties", {}).get("application.process.binary", "").lower()
        target = HARDWARE if binary in LOCAL_APPS else BUS
        if identity(stream) in state["streams"] and stream["sink"] != sinks[target]:
            try:
                run("pactl", "move-sink-input", str(stream["index"]), target)
            except subprocess.CalledProcessError:
                pass  # A stream can close mid-event.


def restore():
    """Infallible on purpose: nothing here may block the default's return."""
    try:
        sinks = {s["name"]: s["index"] for s in get("sinks")}
    except (subprocess.SubprocessError, ValueError):
        sinks = {}
    default = state["default"] if state["default"] in sinks else (HARDWARE or "")
    bus_index = sinks.get(BUS)
    try:
        streams = get("sink-inputs")
    except (subprocess.SubprocessError, ValueError):
        streams = []
    for stream in streams:
        if bus_index is None or stream["sink"] != bus_index:
            continue
        target = state["streams"].get(identity(stream), default)
        if target not in sinks:
            target = default
        if not target:
            continue
        try:
            run("pactl", "move-sink-input", str(stream["index"]), target)
        except subprocess.CalledProcessError:
            pass
    if default:
        try:
            run("pactl", "set-default-sink", default)
        except subprocess.CalledProcessError as exc:
            print(f"Could not restore default sink {default}: {exc}", flush=True)
    links(False)
    statefile.unlink(missing_ok=True)
    print("Stopped: application outputs and default restored.", flush=True)


def terminate(*_):
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, terminate)
signal.signal(signal.SIGINT, terminate)
state = None
subscriber = None
try:
    if statefile.exists():
        state = json.loads(statefile.read_text())
    else:
        default = run("pactl", "get-default-sink")
        if default == BUS or default.startswith("sink-lowlat-"):
            default = HARDWARE or default
        state = {"default": default, "streams": {}}
        save()
    sinks = {s["name"] for s in get("sinks")}
    if BUS not in sinks:
        run("pactl", "load-module", "module-null-sink", "sink_name=" + BUS,
            "rate=48000", "channels=2", "sink_properties=device.description=" + BUS)
    subscriber = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE,
                                  text=True, env={**os.environ, "LC_ALL": "C"})
    links(True)
    reconcile()
    print(f"Started: {BUS} is the default, monitor linked to {HARDWARE or 'nothing'} "
          "(no timer); waiting for audio events.", flush=True)
    for event in subscriber.stdout:
        if " on sink-input " in event or " on server " in event:
            try:
                reconcile()
            except subprocess.CalledProcessError:
                pass
    raise RuntimeError("Audio event connection closed")
except KeyboardInterrupt:
    pass
finally:
    if subscriber is not None:
        subscriber.terminate()
        subscriber.wait(timeout=5)
    if state is not None:
        restore()
