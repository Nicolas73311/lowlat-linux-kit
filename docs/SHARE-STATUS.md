# Invite link — status

**Done and validated locally** (2026-12-02). The link is generated at runtime
by the daemon and the share is enabled on this machine; neither the live link
nor the secret is recorded here.

## Feature

An invite link `https://parsec.gg/g/<peer>/<secret>/` lets a guest join
**without being a friend**, while the normal Accept/Reject approval still
applies to whoever connects.

- Channel contract: `{"share": true | false | "rotate"}`.
- State contract: `state.share = {enabled, peer, secret, link}`.
- Secret: 8 hex chars, persisted in `/var/lib/lowlat/share.json` (mode 0600).
  The unit declares `StateDirectory=lowlat`; the directory is mode 0700 and the
  file is never briefly world-readable. The state survives a `lowlatd` restart.
- Peer: `KESSEL_HOST_PEER`, a base64url token (~27 chars; 8–64 accepted), read
  from the daemon environment.

## Invite secret logging

Since lowlat-desktop `a31e99c` (kit `b890ae8`), `lowlatd` logs only
`advertised share enabled=<bool> peer=<peer>`; the secret and the link never
reach the journal. The share secret was rotated after that upgrade, so the
previous links are invalid and the older journal entries contain only dead
secrets. The live link is read and copied from the panel's **Compartilhar**
card; it is not recorded here.

## Peer discovery

The Parsec peer id is base64url, **not digits** (~27 chars). The original
digit-only validation was fixed by lowlat-desktop `61816ca` and by the kit
patch `bbbcc0d`.

`lowlat-login --peer` gets this machine's peer from the account's `/v2/hosts`
listing, and that listing only contains hosts that are **online**. Run it while
`lowlatd` is online; the env file provides `KESSEL_SESSION`. Proxies are removed
so the API call does not go through them:

```sh
sudo sh -c 'set -a; . /etc/lowlat/lowlatd.env; set +a; \
  unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY; \
  exec lowlat-login --peer'
```

It writes `KESSEL_HOST_PEER` to `/etc/lowlat/lowlatd.env`; restart `lowlatd`
afterwards to load it.

## Panel

Use o instalador do kit (`./install.sh`, opção 1): ele copia `panel/*.py` e
`scripts/soda_arcade_publish.py` para `~/.local/share/lowlat-panel/` e
reinicia `lowlat-panel.service`.

Se o deploy for manual, copie **todos** os módulos do painel e o módulo do
Soda para o mesmo diretório (modo 0644, owner do usuário):

```sh
install -d ~/.local/share/lowlat-panel
install -m 644 panel/*.py scripts/soda_arcade_publish.py \
  ~/.local/share/lowlat-panel/
systemctl --user restart lowlat-panel.service
```

Copiar só `panel/desktop_app.py` **não funciona**: o painel importa
`soda_arcade_panel`, que por sua vez importa `soda_arcade_publish`; faltando
qualquer um deles, o painel falha com `ImportError`. Mantenha os `.py` juntos
no diretório de destino.

- The **Compartilhar** card shows the invite link in a selectable label and a
  **Copiar link** button. The button copies the complete `state.share.link` via
  GTK3 `Gtk.Clipboard` (works on this Wayland session), shows "Link copiado"
  for ~2 s, and "Falha ao copiar" on error.
- **Rotacionar** invalidates the previous link; **Desativar** turns sharing off.
- The card updates from the same state feed as the other cards.

## Commits

- lowlat-desktop `fdc21f8` — "Desktop: DCC capture fix, tray audio sync and
  invite link" (original feature).
- lowlat-desktop `61816ca` — "Share: accept the base64 peer id".
- kit `31873a2` — "Kit: sync the invite link and fixes into the core patch".
- kit `bbbcc0d` — "Kit: accept the base64 peer id in the patch".
- kit `57d9413` — "Panel: invite link card (share on/off, rotate, copy)".
- kit `b4bff2c` — "Panel: show and copy the invite link" (amends `661e5b9`;
  GTK3-only clipboard, feedback on copy).
- lowlat-desktop `a31e99c` — "Share: keep the invite secret out of the journal".
- kit `b890ae8` — "Kit: keep the invite secret out of the journal".
- kit `<this commit>` — "Docs: secret no longer logged".

## Validated end to end

**2026-12-03.** Tested with a second account on another device: the invite link
opened, the connection approval appeared, and **Accept** granted the guest
access. **Reject** was not exercised in this test.

## Security

- Never commit or publish the invite link or the secret. The link carries the
  secret and grants invite-only access until it is rotated or sharing is turned
  off.
- The session socket `/run/lowlatd/session` is mode `0666`, but that only lets a
  local process open it. The greeting admits a tray or helper only when the
  kernel-authenticated uid is root's or the active seat's; any other uid is
  refused at hello, so `state.share` — and with it the live link and secret —
  reaches only an authorised tray. Each share action is checked again because
  the seat's owner may change after connection. The file mode is not the
  boundary; the greeting is.
