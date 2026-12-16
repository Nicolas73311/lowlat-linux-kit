#!/usr/bin/env bash
# Instalador do lowlat-desktop com patches para Linux desktop + painel GTK +
# roteamento de áudio. Rode ./install.sh e escolha 1 (tudo), 2 (só lowlat)
# ou 3 (desinstalar). A verificação de dependências é parte da instalação.
set -euo pipefail

KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="https://github.com/chopin014/lowlat-desktop.git"
PIN="d2f0f43ff67df1b3a8a49f5c0118868403f27ef5"
DATA="$HOME/.local/share/lowlat"
# O painel fica fora de $DATA: este é o caminho que o launcher publicado já usa.
PANEL_DIR="$HOME/.local/share/lowlat-panel"
SRC="$DATA/src/lowlat-desktop"
BIN="$HOME/.local/bin"
CFG="$HOME/.config/lowlat"
# theme.json segue a mesma regra de panel/theme.py: XDG_CONFIG_HOME > ~/.config.
THEME_CFG="${XDG_CONFIG_HOME:-$HOME/.config}/lowlat"
UNITS="$HOME/.config/systemd/user"
DESKTOP="$HOME/.local/share/applications"

MODE=full
UNINSTALL=0
missing=()
missing_keys=()

menu() {
    cat <<'EOF'

===== lowlat para Linux desktop =====

  1) Instalar tudo: lowlat + painel + áudio
  2) Instalar somente o lowlat (sem painel e sem áudio)
  3) Desinstalar os arquivos deste kit
  0) Sair

EOF
    printf 'Escolha uma opção: '
}

# Sempre pergunta, independentemente de argumentos.
menu
read -r choice

case "$choice" in
    1) MODE=full ;;
    2) MODE=core ;;
    3) UNINSTALL=1 ;;
    0|q|Q|sair|Sair|SAIR) echo "Cancelado."; exit 0 ;;
    -h|--help|h|help) menu; exit 0 ;;
    *) printf 'erro: opção inválida: %s (use 1, 2, 3 ou 0)\n' "$choice" >&2; exit 2 ;;
esac

info() { printf '==> %s\n' "$*"; }
warn() { printf 'aviso: %s\n' "$*" >&2; }
die() { printf 'erro: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
need() { have "$1" || { missing+=("$1"); missing_keys+=("$1"); }; }

os_hints() {
    local id=""
    [ -r /etc/os-release ] && id="$(. /etc/os-release; printf '%s' "${ID:-}")"
    case "$id" in
        arch|cachyos|manjaro|endeavouros)
            echo "  Arch: sudo pacman -S git rust cargo gcc pkgconf python python-gobject gtk3 \\
                         pipewire pipewire-pulse zenity polkit vulkan-icd-loader \\
                         libva-mesa-driver libva-intel-driver"
            ;;
        debian|ubuntu|linuxmint|pop)
            echo "  Debian/Ubuntu: sudo apt install git cargo rustc build-essential pkg-config \\
                         python3 python3-gi gir1.2-gtk-3.0 pipewire pipewire-pulse \\
                         zenity polkit mesa-vulkan-drivers libva2"
            ;;
        opensuse*|sles)
            echo "  openSUSE: sudo zypper install git cargo rust gcc pkgconf python3 \\
                         python3-gobject gtk3 pipewire pipewire-pulse zenity polkit \\
                         mesa-vulkan-drivers libva2"
            ;;
        fedora|nobara)
            echo "  Fedora: sudo dnf install git cargo rust gcc pkgconf python3 \\
                         python3-gobject gtk3 pipewire pipewire-pulse-utils \\
                         zenity polkit mesa-vulkan-drivers libva"
            ;;
        *)
            echo "  Instale: git, Rust/cargo, compilador C, Python3, systemd, polkit, zenity"
            echo "  e (modo completo) PyGObject/GTK3, PipeWire + pulse, pw-link."
            ;;
    esac
}

check_deps() {
    missing=()
    missing_keys=()
    info "Verificando dependências (modo: $MODE)"
    need git
    need cargo
    need rustc
    need python3
    need systemctl
    need pkexec
    need busctl
    need zenity
    if have cc || have gcc; then :; else missing+=("cc|gcc"); missing_keys+=("compiler"); fi

    if [ "$MODE" = full ]; then
        need pactl
        # pw-link é de PipeWire; em distros só com PulseAudio usamos
        # module-loopback, então não é obrigatório.
        have pw-link || warn "pw-link ausente: o áudio usará module-loopback do PulseAudio."
        if ! python3 -c "import gi; gi.require_version('Gtk','3.0'); from gi.repository import Gtk" >/dev/null 2>&1; then
            missing+=("python3-gi+Gtk3")
            missing_keys+=("gtk3")
        fi
    fi

    if have rustc; then
        local ver
        ver="$(rustc --version | awk '{print $2}')"
        local major minor
        major="${ver%%.*}"; minor="${ver#*.}"; minor="${minor%%.*}"
        if [ "${major:-0}" -lt 1 ] || { [ "${major:-0}" -eq 1 ] && [ "${minor:-0}" -lt 88 ]; }; then
            warn "rustc $ver é antigo: o código usa let-chains; use 1.88+ (rustup update stable)."
        else
            info "rustc $ver OK"
        fi
    fi

    # Bibliotecas de runtime: aviso, não bloqueio (nomes variam por distro).
    # Capturamos a saída antes do grep: com pipefail, um grep -q que fecha o
    # pipe cedo faz o ldconfig terminar por SIGPIPE e o teste falso.
    if have ldconfig; then
        local libs
        libs="$(ldconfig -p 2>/dev/null || true)"
        for lib in libvulkan.so.1 libva.so.2; do
            grep -qF "$lib" <<< "$libs" || warn "$lib não encontrado — encode/vulkan podem falhar."
        done
    fi
    local session_state
    session_state="$(systemctl --user is-system-running 2>/dev/null || true)"
    case "$session_state" in
        offline|"") warn "systemd --user não está ativo; o painel e o áudio não funcionarão." ;;
        *) info "systemd --user: $session_state" ;;
    esac
    if [ "$MODE" = full ]; then
        local buses
        buses="$(busctl --user list 2>/dev/null || true)"
        grep -qi StatusNotifierHost <<< "$buses" || \
            warn "nenhum host de bandeja encontrado: o tray do lowlat pode não aparecer na barra."
    fi

    if [ "${#missing[@]}" -gt 0 ]; then
        echo >&2
        echo "Faltando: ${missing[*]}" >&2
        echo >&2
        os_hints >&2
        return 1
    fi
    info "Dependências OK."
}

# Cada dependência lógica vira o pacote correspondente no manager da distro.
packages_for_key() {
    local key="$1" pm="$2"
    case "$key" in
        git) printf 'git' ;;
        cargo) printf 'cargo' ;;
        rustc) [ "$pm" = pacman ] && printf 'rust' || printf 'rustc' ;;
        python3) [ "$pm" = pacman ] && printf 'python' || printf 'python3' ;;
        compiler) case "$pm" in apt) printf 'build-essential' ;; *) printf 'gcc' ;; esac ;;
        zenity) printf 'zenity' ;;
        pkexec) printf 'polkit' ;;
        systemctl|busctl) printf 'systemd' ;;
        pactl) case "$pm" in
                   pacman) printf 'pipewire-pulse' ;;
                   apt) printf 'pipewire-pulse pulseaudio-utils' ;;
                   *) printf 'pulseaudio-utils' ;;
               esac ;;
        gtk3) case "$pm" in
                  pacman) printf 'python-gobject gtk3' ;;
                  apt) printf 'python3-gi gir1.2-gtk-3.0' ;;
                  *) printf 'python3-gobject gtk3' ;;
              esac ;;
    esac
}

install_deps() {
    # Nada faltando: não chama pkexec, segue a instalação normalmente.
    if [ "${#missing_keys[@]}" -eq 0 ]; then
        info "Nenhuma dependência faltando; seguindo a instalação."
        return 0
    fi

    local pm="" candidate root=() pkgs="" key package
    for candidate in pacman apt dnf zypper; do
        if have "$candidate"; then pm="$candidate"; break; fi
    done
    [ -n "$pm" ] || die "nenhum package manager conhecido (pacman, apt, dnf, zypper) encontrado."

    if have pkexec; then
        root=(pkexec)
    elif have sudo; then
        root=(sudo)
    else
        die "sem pkexec nem sudo: não posso instalar pacotes."
    fi

    # Só os pacotes que faltam, sem repetir (python3-gi pode vir de duas chaves).
    for key in "${missing_keys[@]}"; do
        for package in $(packages_for_key "$key" "$pm"); do
            case " $pkgs " in
                *" $package "*) ;;
                *) pkgs="${pkgs:+$pkgs }$package" ;;
            esac
        done
    done
    [ -n "$pkgs" ] || die "não soube mapear as dependências faltantes para $pm."

    info "Instalando somente o que falta com $pm: $pkgs (pode pedir senha)..."
    case "$pm" in
        pacman) "${root[@]}" pacman -S --needed --noconfirm $pkgs ;;
        apt) "${root[@]}" apt update && "${root[@]}" apt install -y $pkgs ;;
        dnf) "${root[@]}" dnf install -y $pkgs ;;
        zypper) "${root[@]}" zypper --non-interactive install $pkgs ;;
    esac
    check_deps
}

write_env_args() {
    local args="$1"
    local script='import os,re,sys;p="/etc/lowlat/lowlatd.env";s=open(p).read();a=sys.argv[1];'
    script+='assert re.fullmatch(r"[A-Za-z0-9_./*:+=-]+( [A-Za-z0-9_./*:+=-]+)*",a),"invalid args";'
    script+='s=re.sub(r"(?m)^LOWLATD_ARGS=.*$","LOWLATD_ARGS="+a,s,count=1);'
    # Gravação atômica: um corte no meio de open(p,"w") deixaria o arquivo (com
    # o token de login) truncado. Escreve no .new, ajusta o modo e troca.
    script+='n=p+".new";open(n,"w").write(s);os.chmod(n,0o640);os.replace(n,p)'
    pkexec python3 -c "$script" "$args"
}

detect_gpu_args() {
    local vga
    vga="$(lspci 2>/dev/null | grep -iE 'VGA|3D controller' | head -1 || true)"
    case "$vga" in
        *NVIDIA*) printf '%s' "--encoder nvenc" ;;
        *AMD*|*Radeon*|*ATI*) printf '%s' "--encoder vaapi --convert vulkan" ;;
        *) printf '%s' "" ;;
    esac
}

prepare_source() {
    info "Preparando o fonte em $SRC"
    mkdir -p "$DATA/src"
    if [ ! -d "$SRC/.git" ]; then
        env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
            git clone --branch desktop "$REPO" "$SRC"
    fi
    git -C "$SRC" fetch --all --quiet 2>/dev/null || true
    git -C "$SRC" checkout --quiet "$PIN"
    git -C "$SRC" checkout -- .
    if git -C "$SRC" apply --check "$KIT/patches/lowlat-desktop-linux.patch" >/dev/null 2>&1; then
        git -C "$SRC" apply "$KIT/patches/lowlat-desktop-linux.patch"
        info "Patches aplicados (DCC, latências, áudio, aprovação)."
    elif grep -q 'ImageLayout::GENERAL' "$SRC/crates/capture/src/vulkan.rs" &&
         grep -q 'round2(guest.metrics.video.encode_ms)' "$SRC/crates/daemon/src/app.rs" &&
         grep -q 'lowlat-audio-session.service' "$SRC/crates/daemon/src/main.rs"; then
        info "Patches já aplicados."
    else
        die "o fonte tem alterações locais; não sei se os patches já estão aplicados."
    fi

    if [ "$MODE" = core ]; then
        # Sem o sistema de áudio, o hook do tray não deve chamar uma unit inexistente.
        python3 - "$SRC/crates/daemon/src/main.rs" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
start = s.find("                            // Desktop audio follows hosting whichever control")
if start < 0:
    raise SystemExit(0)
end = s.find("                            }\n", start)
if end < 0:
    raise SystemExit("Não encontrei o fim do bloco de áudio")
open(p, "w").write(s[:start] + s[end + len("                            }\n"):])
print("Hook de áudio removido (modo core-only).")
PY
    fi
}

build_and_install_core() {
    prepare_source
    info "Compilando (release)..."
    env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
        cargo build --manifest-path "$SRC/Cargo.toml" --release -p lowlatd
    info "Instalando binário e unidades do sistema (pkexec)..."
    # Caminho absoluto: pkexec não mantém o cwd do chamador.
    pkexec sh "$SRC/packaging/install.sh"

    local args="--require-tray --no-host-mute --max-guests 1 --quality latency --full-fps $(detect_gpu_args)"
    if [ "$MODE" = full ]; then
        args="$args --audio-device LowlatSink.monitor"
    fi
    # A linha LOWLATD_ARGS é a única tocada: o token de login fica intacto.
    if [ -f /etc/lowlat/lowlatd.env ]; then
        write_env_args "$args"
    else
        local tmp
        tmp="$(mktemp)"
        printf 'KESSEL_SESSION=\nLOWLATD_ARGS=%s\nPULSE_SERVER=unix:/run/user/%s/pulse/native\n' \
            "$args" "$(id -u)" > "$tmp"
        pkexec install -D -m 640 "$tmp" /etc/lowlat/lowlatd.env
        rm -f "$tmp"
    fi
    info "Host instalado: lowlat-launch para iniciar; faça o login com: sudo lowlat-login --install"
}

install_audio() {
    info "Instalando roteamento de áudio..."
    mkdir -p "$DATA/audio" "$CFG" "$UNITS" "$BIN"
    cp "$KIT"/audio/*.py "$KIT"/audio/lowlat-audio.sh "$KIT"/audio/lowlat-launch "$DATA/audio/"
    chmod 755 "$DATA/audio/lowlat-audio.sh" "$DATA/audio/lowlat-launch"
    install -m 755 "$DATA/audio/lowlat-audio.sh" "$BIN/lowlat-audio"
    install -m 755 "$DATA/audio/lowlat-launch" "$BIN/lowlat-launch"

    # O sink físico é diferente em cada máquina. O default é a melhor pista,
    # mas pode estar apontando para um bus virtual de outro app — por isso
    # todos os module-null-sink são excluídos antes de escolher.
    local physical=""
    if have pactl; then
        physical="$(python3 - <<'PY'
import json
import subprocess


def output(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL)


try:
    sinks = json.loads(output("pactl", "-f", "json", "list", "sinks"))
    modules = json.loads(output("pactl", "-f", "json", "list", "modules"))
    default = output("pactl", "get-default-sink").strip()
except Exception:
    raise SystemExit(0)

virtual = set()
for module in modules:
    if module.get("name") == "module-null-sink":
        for part in module.get("argument", "").split():
            if part.startswith("sink_name="):
                virtual.add(part.split("=", 1)[1])

names = [sink["name"] for sink in sinks]


def physical(name):
    return bool(name) and name in names and name not in virtual \
        and not name.startswith("sink-lowlat-")


def score(name):
    name = name.lower()
    # Fallback quando o default é um bus virtual: prefira a saída analógica
    # da placa, depois outras analógicas, USB e por fim HDMI/DisplayPort.
    if "pci" in name and "analog" in name:
        return 0
    if "analog" in name:
        return 1
    if "usb" in name:
        return 2
    if "hdmi" in name or "dp-" in name:
        return 3
    return 4


if physical(default):
    print(default)
else:
    candidates = [name for name in names if physical(name)]
    if candidates:
        print(min(candidates, key=score))
PY
)"
    fi

    local local_apps="discord"
    if [ -f "$CFG/audio.env" ]; then
        local_apps="$(sed -n 's/^LOWLAT_LOCAL_APPS=//p' "$CFG/audio.env" | head -1)"
        [ -n "$local_apps" ] || local_apps="discord"
    fi
    # Preserva a configuração anterior antes de sobrescrever (sink/local apps).
    if [ -f "$CFG/audio.env" ]; then
        cp -f "$CFG/audio.env" "$CFG/audio.env.bak"
    fi
    if [ -n "$physical" ]; then
        printf 'LOWLAT_SINK=LowlatSink\nLOWLAT_HARDWARE=%s\nLOWLAT_LOCAL_APPS=%s\n' \
            "$physical" "$local_apps" > "$CFG/audio.env"
        chmod 600 "$CFG/audio.env"
        info "Sink físico detectado: $physical"
    else
        warn "não consegui detectar o sink físico; edite ~/.config/lowlat/audio.env."
        if [ ! -f "$CFG/audio.env" ]; then
            printf 'LOWLAT_SINK=LowlatSink\nLOWLAT_HARDWARE=\nLOWLAT_LOCAL_APPS=%s\n' \
                "$local_apps" > "$CFG/audio.env"
            chmod 600 "$CFG/audio.env"
        fi
    fi
    install -m 644 "$KIT/units/lowlat-audio-session.service" "$UNITS/"
    install -m 644 "$KIT/units/lowlat-audio-routing.service" "$UNITS/"
    systemctl --user daemon-reload || warn "falha ao recarregar o systemd --user (áudio)."
    info "Áudio instalado (as units iniciam com a hospedagem, não no boot)."
}

install_panel() {
    info "Instalando painel GTK..."
    local soda_module="$KIT/scripts/soda_arcade_publish.py"
    if [ ! -f "$soda_module" ]; then
        die "módulo do Soda Arcade não encontrado: $soda_module"
    fi
    # Instalações antigas gravavam o painel em $DATA/panel; o serviço e o
    # launcher usam $PANEL_DIR. Migra uma vez, preservando args.txt e backups.
    if [ -d "$DATA/panel" ] && [ ! -e "$PANEL_DIR" ]; then
        info "Migrando painel de $DATA/panel para $PANEL_DIR"
        # O serviço reinicia no fim desta função; parar antes evita mover o
        # diretório com o painel em execução.
        systemctl --user stop lowlat-panel.service >/dev/null 2>&1 || true
        mkdir -p "$(dirname "$PANEL_DIR")"
        mv "$DATA/panel" "$PANEL_DIR"
    elif [ -d "$DATA/panel" ]; then
        warn "painel legado em $DATA/panel mantido; usando $PANEL_DIR"
    fi
    mkdir -p "$PANEL_DIR" "$UNITS" "$DESKTOP" "$BIN"
    # O painel importa soda_arcade_publish como módulo vizinho. Copie-o
    # primeiro para nunca deixar uma instalação de painel sem esse import.
    cp "$soda_module" "$PANEL_DIR/"
    cp "$KIT"/panel/*.py "$PANEL_DIR/"
    # theme.py vai junto com panel/*.py. Cria o tema padrão só se o usuário
    # ainda não tiver um: nunca sobrescreve preferências existentes.
    mkdir -p "$THEME_CFG"
    if [ ! -e "$THEME_CFG/theme.json" ]; then
        if ! python3 - "$KIT/panel" "$THEME_CFG/theme.json" <<'PY'
import sys

sys.path.insert(0, sys.argv[1])
import theme

theme.save(theme.DEFAULT_THEME, sys.argv[2])
PY
        then
            warn "não foi possível criar $THEME_CFG/theme.json; o painel usará os padrões."
        fi
    fi
    cat > "$BIN/lowlat-panel" <<EOF
#!/bin/sh
exec python3 "$PANEL_DIR/desktop_app.py" "\$@"
EOF
    chmod 755 "$BIN/lowlat-panel"
    cat > "$BIN/lowlat-chat-overlay" <<EOF
#!/bin/sh
exec python3 "$PANEL_DIR/chat_overlay.py" "\$@"
EOF
    chmod 755 "$BIN/lowlat-chat-overlay"
    install -m 755 "$KIT/bin/lowlat-approve" "$BIN/lowlat-approve"
    cat > "$DESKTOP/lowlat-panel.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=lowlat — controle
Comment=Status, convidados, permissões e aprovação do host lowlat
Exec=$BIN/lowlat-panel
Icon=utilities-system-monitor
Categories=System;Utility;
Terminal=false
EOF
    install -m 644 "$KIT/units/lowlat-panel.service" "$UNITS/"
    mkdir -p "$UNITS/lowlat-tray.service.d"
    install -m 644 "$KIT/units/lowlat-tray-approval.conf" "$UNITS/lowlat-tray.service.d/override.conf"
    systemctl --user daemon-reload || warn "falha ao recarregar o systemd --user (painel)."
    systemctl --user enable lowlat-panel.service || warn "falha ao habilitar lowlat-panel.service."
    systemctl --user restart lowlat-panel.service || warn "falha ao reiniciar lowlat-panel.service."
    systemctl --user enable lowlat-session.service || warn "falha ao habilitar lowlat-session.service."
    systemctl --user restart lowlat-tray.service 2>/dev/null || warn "falha ao reiniciar lowlat-tray.service."
    info "Painel disponível: lowlat-panel (também no launcher)."
    info "Estado: lowlat-panel.service=$(systemctl --user is-active lowlat-panel.service 2>/dev/null || true) lowlat-session.service=$(systemctl --user is-active lowlat-session.service 2>/dev/null || true)"
}

uninstall_kit() {
    info "Removendo arquivos do kit..."
    systemctl --user disable --now lowlat-panel.service >/dev/null 2>&1 || true
    # install_panel habilita lowlat-session.service; desabilitar aqui para não
    # deixar a unit órfã apontando para arquivos que o uninstall remove.
    systemctl --user disable --now lowlat-session.service >/dev/null 2>&1 || true
    systemctl --user stop lowlat-audio-session.service lowlat-audio-routing.service >/dev/null 2>&1 || true
    # Encerra o overlay antes de remover o launcher e o painel; sem isso o
    # processo continuaria vivo segurando o socket até o logout.
    if [ -x "$BIN/lowlat-chat-overlay" ]; then
        "$BIN/lowlat-chat-overlay" --quit >/dev/null 2>&1 || true
    fi
    rm -f "$BIN/lowlat-panel" "$BIN/lowlat-approve" "$BIN/lowlat-audio" "$BIN/lowlat-launch"
    rm -f "$BIN/lowlat-chat-overlay"
    rm -f "$DESKTOP/lowlat-panel.desktop"
    rm -f "$UNITS/lowlat-audio-session.service" "$UNITS/lowlat-audio-routing.service" \
          "$UNITS/lowlat-panel.service" "$UNITS/lowlat-tray.service.d/override.conf"
    rmdir "$UNITS/lowlat-tray.service.d" 2>/dev/null || true
    # PANEL_DIR inclui o soda_arcade_publish.py copiado ao lado do painel.
    rm -rf "$DATA/audio" "$PANEL_DIR" "$DATA/panel"
    # theme.json é preferência do usuário (cores e imagem): NÃO é removido.
    rm -f "$CFG/audio.env"
    systemctl --user daemon-reload
    info "Fonte e binário do lowlat NÃO foram removidos. Use: pkexec sh $SRC/packaging/install.sh --uninstall"
    info "O arquivo /etc/lowlat/lowlatd.env foi preservado (tem o token de login)."
    info "O tema $THEME_CFG/theme.json foi preservado (é preferência do usuário)."
}

if [ "$UNINSTALL" -eq 1 ]; then
    uninstall_kit
    exit 0
fi

if ! check_deps; then
    warn "Dependências faltando; instalando automaticamente para o modo $MODE."
    install_deps || die "não foi possível instalar as dependências"
fi

build_and_install_core
if [ "$MODE" = full ]; then
    install_audio
    install_panel
fi

info "Pronto."
cat <<'EOF'

============================================================
IMPORTANTE — falta o login na sua conta Parsec:

    sudo lowlat-login --install   # uma vez: guarda o token de login da sua conta

Sem isso o host não aparece na lista de computadores do Parsec.
Depois do login: lowlat-launch (iniciar) e lowlat-panel (painel).
============================================================
EOF
