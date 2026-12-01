# Invite link — handoff / current status

Factual snapshot so the work can be resumed without the conversation.

## Feature

An invite link `https://parsec.gg/g/<peer>/<secret>/` that lets a guest join
**without being a friend**, while the normal Accept/Reject approval still
applies to whoever connects.

- Channel contract: `{"share": true | false | "rotate"}`.
- State contract: `state.share = {enabled, peer, secret, link}`.
- Secret: 8 hex chars, stored in `/var/lib/lowlat/share.json`.
  The unit declares `StateDirectory=lowlat`, so systemd creates `/var/lib/lowlat`
  (mode 0700) and the file is never briefly world-readable.
- Peer: read from the `KESSEL_HOST_PEER` environment variable.

## Commits

- lowlat-desktop `fdc21f8` — "Desktop: DCC capture fix, tray audio sync and
  invite link" (adds `crates/daemon/src/share.rs`, channel/approval wiring,
  `kessel-login.py --peer`, unit + env changes).
- kit `31873a2` — "Kit: sync the invite link and fixes into the core patch"
  (patch synced from the above and validated).
- kit `57d9413` — "Panel: invite link card (share on/off, rotate, copy)"
  (the Compartilhar card in `panel/desktop_app.py`).
- kit `<this commit>` — "Docs: share handoff status".

## Current state (verified just before this commit)

- `/usr/bin/lowlatd`: present, new build.
  sha256 `932410a239d9c7a2baf0ab0921107e752e83bfe5ddef80f79038dcb9bf345029`
  (6674128 bytes, dated 01 Dec 18:05).
- `lowlatd.service`: installed, and it already declares
  `StateDirectory=lowlat`, `StateDirectoryMode=0700`, `RuntimeDirectory=lowlatd`.
- `systemctl is-active lowlatd` → **active**.
- `/usr/bin/lowlat-login`: present (10955 bytes, 01 Dec 18:10) and **already has
  `--peer`** (argparse flag at line 252; `need_root("--peer")` at line 258;
  `KESSEL_SESSION` guard at line 261). No reinstall needed.
- `KESSEL_HOST_PEER`: **not set** in `/etc/lowlat/lowlatd.env` — the
  `lowlat-login --peer` step has **not** been run yet.
- `/var/lib/lowlat/share.json`: **does not exist** (directory exists but is
  empty) — the share has never been enabled.
- Panel: installed at `~/.local/share/lowlat-panel/desktop_app.py` (37580 bytes);
  it is identical to kit HEAD *before* `57d9413`, i.e. it **lacks the Compartilhar
  card**. The committed kit panel is now ahead, so the installed panel is stale.
  User unit: `~/.config/systemd/user/lowlat-panel.service`
  (`ExecStart=%h/.local/bin/lowlat-panel --background`).

## Known issue to fix

The Parsec peer id is **base64 / alphanumeric**, e.g. `3MkV5c6JqRDVhjiNC5BUshzmquH`,
**not** digits. The current validation wrongly requires digits only:

- `crates/daemon/src/share.rs`, `valid_peer` (~line 230):
  `peer.bytes().all(|byte| byte.is_ascii_digit())`.
- `scripts/kessel-login.py` (~lines 145-146 and 233): `char.isdigit()` /
  `peer.isdigit()` checks that raise "host peer id must be digits".

The numeric check must be relaxed (accept the alphanumeric/base64 peer) or the
peer will be rejected and no link can be produced. Same code is mirrored in the
kit patch `patches/lowlat-desktop-linux.patch`.

## Pending

1. `lowlat-login` already carries `--peer`; nothing to install there.
2. Record the peer: `sudo env -u http_proxy ... lowlat-login --peer`
   (writes `KESSEL_HOST_PEER`).
3. Ensure `lowlatd` is up (currently active).
4. Install the panel: copy the committed
   `panel/desktop_app.py` to `~/.local/share/lowlat-panel/desktop_app.py`
   and restart `lowlat-panel.service` (it now has the Compartilhar card).
5. Turn the share on and copy the link.

## How to resume

Do the Pending steps above. See the link in the panel → **Compartilhar** card
(Activate → link appears → "Copiar link"). To turn it off: `lowlat-launch --quit`
or the panel's **Desativar** button.
