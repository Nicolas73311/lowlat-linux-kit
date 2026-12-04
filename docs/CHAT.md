# Chat over Parsec user data

**Implemented and validated with the stock client** (2026-12-03). Chat rides
the same Parsec user-data channel as the clipboard, in both directions, and is
shown in the panel's **Chat** card. Both paths were checked end to end with the
stock Parsec client: guest→panel (a guest line reaches the Chat card) and
panel→guest (a line sent from the panel reaches the guest's client).

## Protocol

- The transport is Parsec **user-data, opcode 17**, with **sub-id `0`**.
  Smash Soda and the Parsec SDK establish the convention:
  `ParsecClientSendUserData(ps, 0, text)` from the guest and
  `ParsecHostSendUserData(guest.id, 0, text)` from the host. lowlat uses the
  same identifier on both sides (`id::CHAT = 0`).
- The body is **UTF-8 text in C-string form**: NUL-terminated, with no JSON
  envelope and no timestamp. lowlat always writes the terminator and strips it
  on receipt; a body that is not valid UTF-8 is not repaired.
- The protocol has no room primitive. **A broadcast is one send per guest**;
  `send_user_data_all` simply walks every connected guest and calls
  `send_user_data` for each. A direct line names one guest instead.

## Daemon (`lowlat-desktop` `99f4006`)

- **In-memory ring of the last 50 messages**, never written to disk. The ring
  and its sequence survive a signaling reconnect but not a daemon restart.
- Each entry is `{seq, guest, name, text, ts}`:
  - `seq` is monotonic across the ring, so the panel can order and deduplicate
    identical lines.
  - `guest` is the host-assigned guest number, or `null` for a line the desktop
    sent. `name` comes from signaling (capped at 64 bytes), so a guest cannot
    choose what the panel calls it; the fallback is `guest N`.
  - `text` is capped at **1023 bytes of UTF-8**, cut on a character boundary.
  - `ts` is Unix seconds.
- Inbound guest text is accepted only if it is valid UTF-8 and not empty or
  all whitespace after the terminator is cut. Empty and oversized input is
  dropped or clipped; malformed input never reaches the ring.
- An inbound guest line is recorded and then **rebroadcast to every guest**,
  which is what makes it visible in the stock client.
- **Message content is never logged.** The journal line carries only the guest,
  the sub-id, the byte length and, for ids that do not carry user text, a short
  printable prefix. For chat and clipboard the `body=` field is empty.
- The state published to an authorised tray includes `state.messages`, oldest
  first.
- Tray commands over the session channel:
  - `{"chat":{"text":"..."}}` — broadcast to every guest.
  - `{"chat":{"guest":N,"text":"..."}}` — direct to guest `N`.
  A command is refused if the text is empty, longer than 1023 bytes, contains
  an embedded NUL, or names a guest that is not an integer.
- A host-sent line is recorded with `guest` `null` and name `Host`, whether or
  not any guest is connected.

## Panel (`9155734` + `277a2aa`)

- A **Chat** card below the share card. It reads `state.messages` and updates
  incrementally by `seq`: contiguous new lines are appended, a gap or a
  rewind rebuilds the view, and an unchanged `seq` is ignored. The view keeps
  at most 200 lines.
- Sending is **broadcast only**: `{"chat":{"text":"..."}}`. There is no local
  echo; the line appears when it comes back in the daemon's state.
- The 1023-byte cap is enforced before sending, independent of the entry's
  1000-character GTK limit. A longer message is not sent: the panel shows
  "Mensagem muito longa: máximo 1023 bytes" and keeps the text for editing.
- If the daemon does not publish `state.messages` (an older `lowlatd`), the
  card shows **"Chat indisponível: instale o lowlatd com suporte a chat"** and
  disables the entry and the Send button. With the host offline it shows
  "Inicie o host para conversar." instead.
- Line breaks from a peer are flattened to spaces before display, so one
  message cannot forge the `[HH:MM] Name: text` format. The line is rendered as
  plain text, not markup.

## Overlay no jogo

O overlay mostra as últimas mensagens do chat **sobre o jogo**, em texto puro,
sem card, painel, moldura ou qualquer fundo. O texto é branco com contorno
preto para legibilidade, alinhado à direita no canto superior direito, com
recuo padrão de **48 px** em relação às bordas superior e direita. Um padding
interno transparente de 10 px mantém o contorno do texto longe da borda da
janela. A janela é click-through (não recebe clique nem rolagem), não reserva
espaço (`exclusive_zone = -1`) e nunca rouba o foco do jogo.

```sh
lowlat-chat-overlay --toggle              # liga se estiver desligado; desliga se estiver ligado
lowlat-chat-overlay --quit                # encerra uma instância ativa
lowlat-chat-overlay --toggle --margin 64  # recuo maior, em pixels
```

`--margin` aceita um inteiro maior ou igual a zero e vale para as bordas
superior e direita; o padrão é 48. `--margin 0` remove o recuo da camada, mas
o padding interno continua evitando que a sombra do texto seja cortada.

O `--toggle` encerra o processo ao desligar (não deixa um tray oculto). O
processo fala com o daemon como um tray e apenas lê `state.messages`; ele não
envia mensagens. A janela mostra no máximo 8 mensagens e corta cada linha
longa (~56 caracteres) para não cobrir a tela; textos curtos ficam intactos.

A instância é única. O controle usa
`$XDG_RUNTIME_DIR/lowlat-chat-overlay.sock` (modo `0600`) e um protocolo de uma
linha: `quit` responde `OK` e o cliente espera o socket desaparecer antes de
considerar o overlay parado. Se o socket continuar existindo, o `--toggle`
mostra um erro e **não** inicia uma segunda instância. Antes de conectar,
remover ou reutilizar o nó, o caminho é verificado com `lstat`: precisa ser um
socket e pertencer ao uid atual. Arquivo comum, symlink ou socket de outro
usuário é recusado. O servidor também confere o `SO_PEERCRED` de cada cliente
antes de aceitar um comando.

O `XDG_RUNTIME_DIR` é obrigatório. Se estiver ausente ou vazio, `--show`,
`--toggle` e `--quit` falham com mensagem clara
(“XDG_RUNTIME_DIR não definido; execute dentro da sessão gráfica”). Se estiver
definido mas o diretório não existir, a abertura falha com erro claro (o
overlay não cria diretórios). Não há fallback para `/tmp`.

O `--toggle` inicia o filho destacado com o stderr em
`$XDG_RUNTIME_DIR/lowlat-chat-overlay.log` (modo `0600`, truncado a cada
início). Se o filho não conseguir abrir o socket, o pai mostra a última linha
desse arquivo no stderr. O stderr do filho fica aberto enquanto o overlay
viver, então avisos e tracebacks de runtime também podem cair nesse arquivo;
mensagens do chat nunca são escritas nele. O leitor lê apenas o fim do
arquivo, com limite de tamanho e sem seguir symlink.

Atalho sugerido no Niri, em `~/.config/niri/config/keybinds.kdl` (adicione você
mesmo; o instalador não edita a sua configuração):

```kdl
Mod+Shift+C { spawn "lowlat-chat-overlay" "--toggle"; }
```

O `install.sh` cria o launcher `~/.local/bin/lowlat-chat-overlay`; o
`panel/chat_overlay.py` já é copiado junto com os outros arquivos do painel.

### Limitações

- **Direct scanout/tearing pode ser desabilitado enquanto o overlay está
  visível.** Uma superfície `overlay` acima do conteúdo fullscreen força o
  compositor a compor a tela; se você depende de direct scanout ou tearing para
  latência mínima, use o overlay só quando precisar ler o chat.
- **Multi-monitor:** não há seletor de saída. O compositor coloca a superfície
  na saída que ele escolher (no Niri, normalmente a focada quando o overlay é
  aberto). Para mover de monitor, desligue e ligue o overlay com o monitor
  desejado em foco.
- **DRM lease/KMS exclusivo:** se um jogo ou aplicação tomar o KMS
  exclusivamente, nenhuma superfície do compositor (inclusive este overlay)
  aparece sobre ele.
- **Só existe enquanto o processo está ativo.** `--toggle` desligado encerra o
  processo; não há ícone de tray nem segundo plano.
- **Chat somente leitura.** O overlay não tem campo de entrada nem envia
  mensagens; use o painel para responder.

## Known limitations

- **No persistence.** The ring lives only in the daemon process; a restart
  clears the conversation.
- **The sender may see its own line echoed.** The rebroadcast includes the
  author because the host has no way to exclude one guest from a user-data
  broadcast. This matches Smash Soda's behaviour.
- **No rate limit.** Any guest can send as fast as the control channel
  carries; there is no per-guest throttle or queue.
- **The socket is open to every local uid; the protocol is not.** The session
  socket `/run/lowlatd/session` is mode `0666`, so any local process can open
  it, but the greeting admits a connection as tray or helper only when its
  kernel-authenticated uid is root's or the active seat's. Any other uid is
  refused at hello and receives no state, so `state.messages` reaches only an
  authorised tray. The mode is not the boundary; the greeting is.
- **The guest→host path with a stock client depends on sub-id `0`.** Following
  the Smash Soda / SDK convention, the daemon matches sub-id `0`; the path was
  validated with the stock client on 2026-12-03, but a client that used another
  sub-id would be ignored (see Testing for the diagnostic).

## Testing

Validated with the stock Parsec client on 2026-12-03 in both directions.

1. With the host online, have a friend type in the Parsec client's chat.
   The line should appear in the panel's Chat card, preceded by `[HH:MM]` and
   the name signaling reported.
2. If it does not appear, check which sub-id the client actually used:

   ```sh
   journalctl -u lowlatd -n 20 -o cat | grep 'sent id='
   ```

   The line reports the real sub-id and, for ids that are not chat or
   clipboard, a printable prefix of the body. If the id is not `0`, the daemon
   treats the message as somebody else's protocol and ignores it.
3. Type in the panel and send: the guest should see the line in the Parsec
   client. The panel itself shows it only after the daemon publishes it back
   in `state.messages`. This is the panel→guest direction validated on
   2026-12-03.

## Commits

- `lowlat-desktop` `99f4006` — "Chat: relay Parsec user-data chat through the
  daemon".
- kit `0454008` — "Kit: sync chat support" (core patch).
- kit `9155734` — "Panel: chat card over the host channel".
- kit `277a2aa` — "Panel: cap chat at the daemon's byte limit".
