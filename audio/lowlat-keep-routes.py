#!/usr/bin/env python3
"""Mantém o bus do lowlat ligado ao sink físico após reconexões/restarts."""
import json
import shutil
import subprocess
import time

from config import value

BUS = value("LOWLAT_SINK", "LowlatSink")
HARDWARE = value("LOWLAT_HARDWARE")
LOCAL_APPS = {
    name.strip().lower()
    for name in value("LOWLAT_LOCAL_APPS", "discord").split(",")
    if name.strip()
}


def pactl(*args):
    return subprocess.check_output(["pactl", *args], text=True, stderr=subprocess.PIPE, timeout=5)


def listing(kind):
    return json.loads(pactl("-f", "json", "list", kind))


def already_linked():
    """True se pw-link já liga o monitor do bus ao playback do sink físico.

    Nesse caso o module-loopback seria um segundo caminho para o mesmo áudio
    (volume/eco dobrados). Só tratamos pw-link, que é o caminho do PipeWire
    usado quando ele existe.
    """
    if not shutil.which("pw-link"):
        return False
    try:
        output = subprocess.check_output(["pw-link", "-l"], text=True,
                                         stderr=subprocess.PIPE, timeout=5)
    except (subprocess.SubprocessError, OSError):
        return False
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if line != f"{BUS}:monitor_FL":
            continue
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if "->" in following and f"{HARDWARE}:playback_FL" in following:
            return True
    return False


def reconcile():
    sinks = {s["name"]: s["index"] for s in listing("sinks")}
    if BUS not in sinks:
        pactl("load-module", "module-null-sink", "sink_name=" + BUS,
              "rate=48000", "channels=2", "sink_properties=device.description=" + BUS)
        print("Created " + BUS, flush=True)
        return
    if not HARDWARE or HARDWARE not in sinks:
        return
    modules = listing("modules")
    if not already_linked() and not any(m["name"] == "module-loopback"
               and f"source={BUS}.monitor" in m.get("argument", "")
               and ("sink=" + HARDWARE) in m.get("argument", "") for m in modules):
        pactl("load-module", "module-loopback", f"source={BUS}.monitor",
              "sink=" + HARDWARE, "latency_msec=20",
              "source_dont_move=true", "sink_dont_move=true")
        print(f"Connected {BUS} monitor to {HARDWARE}", flush=True)
    if pactl("get-default-sink").strip() != BUS:
        pactl("set-default-sink", BUS)
        print(f"Restored {BUS} as default", flush=True)
    displaced = {i for name, i in sinks.items() if name.startswith("sink-lowlat-")}
    for stream in listing("sink-inputs"):
        binary = stream.get("properties", {}).get("application.process.binary", "").lower()
        if binary in LOCAL_APPS:
            target = HARDWARE
        elif stream["sink"] in displaced:
            target = BUS
        else:
            continue
        if stream["sink"] != sinks[target]:
            pactl("move-sink-input", str(stream["index"]), target)
            print(f"Routed {binary or stream['index']} to {target}", flush=True)


if __name__ == "__main__":
    while True:
        try:
            reconcile()
        except (subprocess.SubprocessError, ValueError, OSError) as exc:
            print(f"Audio unavailable, retrying: {type(exc).__name__}", flush=True)
        time.sleep(2)
