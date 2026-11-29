"""Leitura simples de ~/.config/lowlat/audio.env (sem dependências).

Variáveis de ambiente têm precedência, para que a unidade systemd ou o
usuário possam sobrepor o que foi detectado na instalação.
"""
import os
from pathlib import Path


def directory():
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lowlat"


def load():
    values = {}
    path = directory() / "audio.env"
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("\"'")
    return values


def value(key, default=""):
    return os.environ.get(key) or load().get(key, default)
