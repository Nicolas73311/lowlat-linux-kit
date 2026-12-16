# lowlat para Linux desktop — kit de instalação

Instala o host [lowlat](https://github.com/nomi-san/lowlat) na variante
[chopin014/lowlat-desktop](https://github.com/chopin014/lowlat-desktop) (aprovação
de conexão e permissões por convidado), com:

- **patch DCC** nos dois caminhos de captura/conversão (evita frames pretos e
  flicker em GPUs AMD);
- **latências por convidado** no estado publicado no canal de controle;
- **sincronização de áudio**: o tray liga/desliga o roteamento com Host/Quit;
- **painel GTK independente** com status, bitrate/FPS/full-FPS ao vivo,
  convidados, permissões, kick, aprovação e publicação opcional do link no
  Soda Arcade (v2 experimental);
- **sistema de áudio** com bus virtual, apps desviados durante a hospedagem e
  devolvidos ao sink físico ao sair (Discord fica no físico por padrão).

O host continua aparecendo como um computador Parsec normal na sua conta —
basta o cliente oficial (Windows/Android/Linux) para conectar.

## Uso

```sh
git clone https://github.com/Nicolas73311/lowlat-linux-kit
cd lowlat-linux-kit
./install.sh                      # abre o menu numerado
```

O menu:

```
  1) Instalar tudo: lowlat + painel + áudio
  2) Instalar somente o lowlat (sem painel e sem áudio)
  3) Desinstalar os arquivos deste kit
  0) Sair
```

O menu aparece sempre que você roda `./install.sh` — basta digitar o número e Enter.

As opções **1 e 2** já verificam as dependências como primeiro passo. Se
faltar algo, detectam o package manager (`pacman`, `apt`, `dnf` ou `zypper`) e
instalam **somente o que falta**, com `pkexec` (ou `sudo`), pedindo senha
quando necessário. Cada dependência faltante é mapeada para o pacote da
distro: a opção **1** pode acrescentar PyGObject/GTK3 e PipeWire (painel e
áudio); a opção **2** cobre só toolchain/compile, zenity e polkit. Se nada
estiver faltando, o instalador segue direto, sem chamar `pkexec`.

Depois de instalar:

```sh
sudo lowlat-login --install   # uma vez: guarda o token de login da sua conta
lowlat-launch                 # inicia a hospedagem
lowlat-panel                  # abre o painel (ou use a entrada no launcher)
```

## Pedidos de conexão: notificação, som e atalho

Quando chega um pedido de conexão, o painel emite uma notificação na área de
trabalho e toca um bip curto **somente no sink físico local** — nunca no
`LowlatSink`, para o convidado não ouvir. O sink é lido de `LOWLAT_HARDWARE` em
`~/.config/lowlat/audio.env`, ou detectado via `pactl` (descartando
`module-null-sink` e buses `lowlat`).

`Ctrl+F1` aceita o pedido pendente (equivale a `lowlat-approve`); use
`lowlat-approve --deny` para recusar pelo terminal. Para usar o atalho no Niri,
adicione ao seu `keybinds.kdl`:

```kdl
Ctrl+F1 { spawn "lowlat-approve"; }
```

**O instalador não mexe na sua config do Niri** — a linha acima é adicionada por
você.

## Permissões por convidado

Cada convidado tem três permissões independentes — **Gamepad**, **Teclado** e
**Mouse** —, controladas pelos toggles no cartão do convidado. O padrão é
`true/true/true`. O painel envia
`{"permission":{"guest":N,"device":0|1|2}}` (0 = gamepad, 1 = teclado,
2 = mouse); o host confirma no estado, e o toggle é reconstruído a partir de
`state.guests[].gamepad/keyboard/mouse`.

- **Somente durante a sessão.** As permissões não são persistidas: reiniciar o
  `lowlatd` devolve todas ao padrão `true/true/true`.
- **Convidado novo herda as flags do signaling** (`admission.rs:1066`). Não há
  persistência por identidade; vale o que a oferta autenticada do convidado
  trouxe.

> Validated end to end with a stock client on 2026-12-03: the panel's guest
> permission toggles took effect on the guest.

O teste exercitou os toggles de permissão com um convidado real usando o
cliente stock; esta nota não afirma que os três dispositivos foram alternados
individualmente.

## Dependências verificadas

Comum: `git`, `cargo`, `rustc` ≥ 1.88, compilador C (`cc`/`gcc`), `python3`,
`systemctl`, `pkexec`, `busctl`, `zenity`.

Modo completo acrescenta `pactl`, PyGObject com GTK 3 (`python3-gi` +
`gir1.2-gtk-3.0`) e `gtk-layer-shell` (overlay em Wayland); `pw-link` é
opcional (com PulseAudio puro usa-se `module-loopback`).

O script implica falta de bibliotecas de runtime (`libvulkan.so.1`,
`libva.so.2`) e a ausência de host de bandeja, mas não bloqueia por isso.
Também limpa as variáveis `http_proxy`/`https_proxy` ao clonar e compilar —
proxies locais costumam quebrar `git` e `cargo`.

Serve para qualquer distro com systemd (user manager ativo, polkit e
`pkexec`). As units usam `%h`/`%t` e `/usr/bin/env python3`, sem caminhos
fixos de usuário. Em distros com apenas PulseAudio, `pw-link` não é exigido:
o monitor do bus é ligado ao sink físico com `module-loopback`. As dicas de
pacotes cobrem Arch, Debian/Ubuntu, Fedora e openSUSE; em outras, o instalador
lista genericamente o que falta.

## Arquivos que o instalador toca

| Caminho | Conteúdo |
|---|---|
| `/usr/bin/lowlatd`, `lowlat-login`, `lowlat-launch` | binário patchado + helpers do fork (via `packaging/install.sh`) |
| `/etc/lowlat/lowlatd.env` | **só a linha `LOWLATD_ARGS`**; `KESSEL_SESSION` e `PULSE_SERVER` são preservados |
| `~/.local/share/lowlat/{src,audio}` | fonte com patches, scripts de áudio |
| `~/.local/share/lowlat-panel` | painel GTK instalado (com `args.txt` e backups) |
| `~/.local/bin/{lowlat-panel,lowlat-audio,lowlat-launch,lowlat-approve}` | wrappers do usuário |
| `~/.config/lowlat/audio.env` | sink físico detectado e apps que ficam no físico |
| `~/.config/systemd/user/lowlat-*.service` | unidades do painel e do áudio |
| `~/.config/systemd/user/lowlat-tray.service.d/override.conf` | `LOWLAT_APPROVAL=panel` (modo completo) |

Na opção 2 nada disso é instalado: o hook de áudio é removido do
tray antes de compilar, e a aprovação continua pelo zenity.

## Configuração do áudio

`~/.config/lowlat/audio.env` (criado na instalação):

```
LOWLAT_SINK=LowlatSink
LOWLAT_HARDWARE=<sink-físico-detectado>
LOWLAT_LOCAL_APPS=discord
```

O valor de `LOWLAT_HARDWARE` é detectado na instalação: o instalador usa o
sink padrão, mas descarta `module-null-sink` (inclusive `LowlatSink` e buses de
outros apps). Se o padrão estiver num bus virtual, ele escolhe a saída analógica
da placa, depois outras analógicas, USB e por fim HDMI/DisplayPort. Rodar o
instalador de novo atualiza a detecção e preserva `LOWLAT_LOCAL_APPS`.

Variáveis de ambiente têm precedência. `LOWLAT_LOCAL_APPS` é uma lista de
nomes de binários separada por vírgulas que devem continuar no sink físico
enquanto você hospeda.

As unidades de áudio **não** são habilitadas no boot: elas são iniciadas pelo
tray ou pelo wrapper `lowlat-launch` quando a hospedagem começa, e paradas ao
sair — inclusive pelo Quit do tray.

## Desinstalação

Escolha a opção 3 no menu (`./install.sh`) para remover wrappers, painel, áudio e unidades do usuário.
O binário e os arquivos do sistema podem ser removidos com
`pkexec sh ~/.local/share/lowlat/src/lowlat-desktop/packaging/install.sh --uninstall`.
O `/etc/lowlat/lowlatd.env` é mantido de propósito: contém o token de login.

## Origens e licenças

- Host: [nomi-san/lowlat](https://github.com/nomi-san/lowlat) e
  [chopin014/lowlat-desktop](https://github.com/chopin014/lowlat-desktop), MIT.
- Painel GTK: adaptado de
  [cottarts/Open-Parsec-for-Linux](https://github.com/cottarts/Open-Parsec-for-Linux),
  MIT. Nenhum logo ou arte gráfica do iPadOS foi incluído.
- Patches: `patches/lowlat-desktop-linux.patch`, gerados contra o commit
  `d2f0f43ff67df1b3a8a49f5c0118868403f27ef5` da branch `desktop`.

Este projeto é independente da Parsec/Unity e dos mantenedores citados.
