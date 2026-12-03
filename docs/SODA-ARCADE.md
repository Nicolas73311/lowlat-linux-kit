# Publicar o link lowlat no Soda Arcade

PoC isolado, **não oficial**, para listar o link Parsec do lowlat
(`https://parsec.gg/g/<peer>/<secret>/`) como uma sala do Soda Arcade.

O contrato foi observado no cliente **Smash Soda** (MIT) e verificado apenas
por leitura de código. **Nada foi executado contra a API real neste
repositório**: os testes usam um transporte HTTP falso, sem rede. A API pode
validar o peer/link no servidor; não há teste E2E.

Há dois fluxos: o **v1** (`/room/create/smash`), já usado antes e mantido
como padrão, e o **v2** (`/v2/room`), que permite nome e tags. O v2 é
**experimental e não confirmado para client de terceiro**: o formulário novo
do site usa esse endpoint, mas não há garantia de que o token do login v1
sirva para criar salas v2 nem de que a API aceite publicações externas.

O script fica em `scripts/soda_arcade_publish.py`, usa só a biblioteca padrão
do Python 3 e **não é instalado** pelo `install.sh`. Não rode como root: o
keyring do `secret-tool` é o da sessão do usuário.

## Pré-requisito: client app registrado

O login e a criação de sala usam credenciais de um **client app registrado no
Soda Arcade**, não as credenciais do usuário:

- `X-Client-Id` e `X-Client-Secret` do app;
- escopos necessários: `auth.login`, `auth.session.read`, `rooms.write`;
- o app precisa ser autorizado para a origem/cliente usado. Se a API recusar
  com `origin_not_authorized` ou `missing_scope`, o problema é o registro do
  app, não o script.

**Não extraia, copie nem faça hardcode de segredos de binários.** Peça as
credenciais ao usuário e forneça por ambiente:

```sh
export SODA_CLIENT_ID='<client-id>'
export SODA_CLIENT_SECRET='<client-secret>'
```

Os valores acima são placeholders de documentação. O script **rejeita** antes
da rede valores como `...`, `<...>`, `<id>`, `client-id`, `client-secret`,
`your-client-id`, `your-client-secret`, `changeme` e `TODO` (comparação do
valor inteiro, sem diferenciar maiúsculas). IDs legítimos que apenas contenham
essas substrings são aceitos. O `--dry-run` também resolve as credenciais e,
portanto, rejeita placeholders. **Sem um client app registrado no Soda
Arcade, o login v1 não funciona**, mesmo com e-mail e senha corretos.

O e-mail pode vir de `SODA_EMAIL`; a senha é sempre pedida com `getpass` e
nunca é gravada. O código 2FA é opcional (`--code`) e só é solicitado se a
resposta indicar que ele falta.

## Login

```sh
python3 scripts/soda_arcade_publish.py login
```

- Lê client id/secret de `SODA_CLIENT_ID`/`SODA_CLIENT_SECRET`, do keyring ou
  pergunta.
- Lê o e-mail de `SODA_EMAIL` ou pergunta.
- Pede a senha com `getpass`.
- Envia `POST /api/login` com `{"email","password","code","remember_me":true}`,
  `User-Agent: SmashSoda` e os headers de client.
- Em caso de sucesso, grava no keyring via `secret-tool`:

  | serviço | chave | conteúdo |
  |---|---|---|
  | `lowlat-soda-arcade` | `token` | token de sessão |
  | `lowlat-soda-arcade` | `client-id` | client id do app |
  | `lowlat-soda-arcade` | `client-secret` | client secret do app |
  | `lowlat-soda-arcade` | `email` | e-mail usado |

  A senha **não** é gravada em lugar nenhum.

### 401 no login

O fluxo v1 chama apenas `POST /api/login`; ele não valida o token depois. Um
**401** nessa chamada pode significar:

- client id/secret inválidos ou de um app não autorizado;
- senha incorreta;
- 2FA ausente/inválido (a mensagem pode não dizer qual).

Se o corpo do 401 vier sem `message`, o script não consegue distinguir esses
casos. Use `--debug` para ver o status e o corpo redigido da resposta:

```sh
python3 scripts/soda_arcade_publish.py login --debug
```

O `--debug` mostra método, URL, status, origem das credenciais (`env`,
`keyring` ou `prompt`, sem valores) e o corpo da resposta redigido e truncado
em ~2000 caracteres. Token, senha, client secret, client id e segredo de link
saem como `***`; headers secretos também são mascarados. A linha final
`erro: ...` passa pela mesma redação: código 2FA e client id também não
aparecem em claro. Para 2FA, repita com:

```sh
python3 scripts/soda_arcade_publish.py login --code 123456
```

Se o 401 persistir, use `logout` e refaça o login para descartar credenciais
antigas do keyring.

Conferir o token sem imprimi-lo:

```sh
secret-tool lookup service lowlat-soda-arcade key token >/dev/null && echo ok
```

### Sem `secret-tool`

Se `libsecret`/`secret-tool` não estiver instalado, o `login` falha com uma
mensagem clara antes de autenticar. Alternativas:

```sh
# Não persiste: imprime o token para uso imediato via ambiente.
python3 scripts/soda_arcade_publish.py login --no-store

export SODA_TOKEN='<token>'   # token do --no-store ou de outra sessão
```

`SODA_TOKEN` tem prioridade sobre o keyring. O `--no-store` é o único caso em
que o token aparece na saída; evite redirecionar isso para logs.

## Logout

Remove as credenciais do keyring (`secret-tool`):

```sh
python3 scripts/soda_arcade_publish.py logout
```

Remove `token`, `client-id`, `client-secret` e `email` do serviço
`lowlat-soda-arcade`. Para manter o client app e remover só `token`/`email`:

```sh
python3 scripts/soda_arcade_publish.py logout --keep-client
```

Se `secret-tool` não existir, o comando falha com mensagem clara. O `logout`
é idempotente: chave que não existe é tratada como sucesso e as demais
continuam sendo removidas. O `logout` não altera variáveis de ambiente; se
`SODA_TOKEN`/`SODA_CLIENT_ID`/`SODA_CLIENT_SECRET`/`SODA_EMAIL` estiverem
definidos, ele avisa e eles ainda têm prioridade até serem removidos do shell.
Depois do logout, rode `login` de novo para gravar credenciais novas.

## Publicar a sala

1. No painel do lowlat, abra o cartão **Compartilhar** e copie o link
   `https://parsec.gg/g/<peer>/<secret>/`. O segredo não é registrado na
   documentação do kit; ele é lido em tempo de execução.
2. Rode:

```sh
python3 scripts/soda_arcade_publish.py publish \
  --link 'https://parsec.gg/g/<peer>/<secret>/'
```

> **Cuidado:** o próprio `--link` contém o segredo. Ele fica no histórico do
> shell e pode aparecer em `ps`/lista de processos enquanto o comando roda.
> Use um terminal confiável, evite colar em logs/CI e limpe o histórico depois
> se necessário. As aspas só protegem a interpretação do shell, não o
> histórico nem o `ps`.

O comando valida e normaliza o link (aceita sem barra final, remove
`www.`), extrai `peer_id` e `secret`. Sem `--name`/`--tags`, ele usa o
**v1** e envia `POST /api/room/create/smash` com **todos** os campos:

| campo | default | opção de CLI |
|---|---|---|
| `type` | `parsec` | fixo |
| `link` | — | derivado de `--link` |
| `peer_id` | — | derivado de `--link` |
| `secret` | — | derivado de `--link` |
| `country` | `US` | `--country` |
| `game` | `lowlat` | `--game` |
| `guest_limit` | `4` (int) | `--guest-limit` |
| `details` | `""` | `--details` |
| `stream_url` | `""` | `--stream-url` |
| `rep` | `70` (int) | `--rep` |
| `theme` | `default` | `--theme` |
| `preview_type` | `auto` | `--preview-type auto\|snapshot\|custom` |
| `is_mature` | `false` | `--is-mature` |
| `artwork_id` | ausente | `--artwork-id` (só com `preview_type=custom`) |

A saída é só o `id` da sala, para uso em scripts:

```sh
room_id="$(python3 scripts/soda_arcade_publish.py publish --link "$LINK")"
```

O v1 **não** tem nome nem categoria/tags: o `game` é um rótulo curto e
`details` é texto livre. Se esses campos forem suficientes, continue no v1.

## Publicar no v2 (nome, tags e descrição)

O v2 exige `--name` (3–50 caracteres). Informar `--name` ou `--tags` já
seleciona o v2 com `--api auto` (o default):

```sh
python3 scripts/soda_arcade_publish.py publish \
  --link 'https://parsec.gg/g/<peer>/<secret>/' \
  --name 'Sala do lowlat' \
  --tags 'Fighting,Competitive' \
  --game 'Street Fighter' \
  --details 'Sessão aberta'
```

- `--api {auto,v1,v2}`: `auto` usa v2 se houver `--name`/`--tags`, senão v1.
  `--api v2` sem `--name` é erro; `--api v1` com `--name`/`--tags`/
  `--user-limit`/`--private` também é erro explícito.
- `--name`: obrigatório no v2, 3–50 caracteres.
- `--tags "Fighting,Competitive"` (alias `--category`): vira
  `meta.info.tags`, no máximo **5** itens; não existe campo `category`.
  `--tags ""` ou só espaços é tratado como ausente e não força o v2.
- `--game`: no v2 vira `meta.game.name` (opcional, máx. 50).
- `--details`: no v2 vira `meta.info.description` (opcional, máx. 500); no
  v1 continua sendo `details`.
- `--user-limit`: 1–20, default 4. Se omitido, usa o valor de
  `--guest-limit`; `--guest-limit` sozinho não seleciona o v2.
- `--private` (só v2) e `--is-mature`/`--mature` (v1 e v2).
- Flags **só do v1** (`--country`, `--stream-url`, `--rep`, `--theme`,
  `--preview-type`, `--artwork-id`) geram erro claro no v2 se passadas
  explicitamente; os defaults continuam valendo no v1 e não contam como uso
  explícito.

O body v2 envia apenas `meta.parsec.link`; o servidor/modelo deriva `id` e
`secret`. O endpoint é `POST https://soda-arcade.com/api/v2/room`, com os
mesmos headers globais e `Accept: application/json, text/plain, */*`.

## Sala rastreada e `--force`

Uma publicação bem-sucedida (v1 ou v2) grava o state local descrito em
“Fechar a sala”. Se já houver uma sala rastreada, um novo `publish` **recusa**
a publicação para não sobrescrever o state e depois fechar a sala errada:

```text
erro: ha uma sala rastreada (v2 id 42); rode `close` antes de publicar outra
ou use --force para sobrescrever
```

Feche a sala anterior com `close` ou use `--force` para substituir o state.
`--force` apenas permite a nova publicação; ele imprime um aviso e o state só
é trocado se a criação der certo. O dry-run não é bloqueado pelo state.

## Dry-run

```sh
python3 scripts/soda_arcade_publish.py publish --link "$LINK" --dry-run
```

Imprime método, URL, headers redigidos (`Authorization: Bearer ***`,
`X-Client-Id: ***`, `X-Client-Secret: ***`) e o body, **sem chamar a rede**.
Mostra o endpoint e o body do fluxo escolhido (v1 `/room/create/smash` ou v2
`/v2/room`). Por padrão, o campo `secret` e o trecho secreto do `link`
aparecem como `***` (inclusive em `meta.parsec.link` no v2).
O `Content-Length` é calculado sobre o JSON **compacto** usado no envio real,
mesmo que o body exibido seja indentado e mascarado. Também funciona sem
token/credenciais: os valores ausentes aparecem como `<ausente>`.

Para depurar o body exato, use `--show-secret` (o link já contém o segredo, e
o valor aparecerá no terminal):

```sh
python3 scripts/soda_arcade_publish.py publish --link "$LINK" --dry-run --show-secret
```

## Fechar a sala

O `close` escolhe a API pelo state local. Sem state, mantém o fallback v1:

```sh
python3 scripts/soda_arcade_publish.py close
```

- **State v2**: `DELETE /api/v2/room/{id}` sem body e remove o state.
- **State v1**: `POST /api/room/close` com headers de client + Bearer e
  **body vazio** (`Content-Length: 0`); remove o state. A identificação é pelo
  token; não é enviado id nem link.
- **Sem state**: fecha a sala ativa v1 daquela conta, como acima.

Toda publicação bem-sucedida grava
`~/.local/state/lowlat/soda-arcade-room.json` (ou sob `$XDG_STATE_HOME`):

```json
{"api":"v2","id":42,"name":"Sala do lowlat"}
```

No v1 o `name` fica vazio. O diretório é forçado para `0700` e o arquivo para
`0600`; **nenhum token ou credencial é salvo** ali. Se o diretório já existir
com permissão mais aberta, o script corrige para `0700`.

Com state v2, `DELETE /api/v2/room/{id}`; com state v1, o `POST /room/close`.
Também é possível fechar uma sala v2 explícita sem depender do state:

```sh
python3 scripts/soda_arcade_publish.py close --id 42
```

Não existe `/close` no v2; o `close --id` é só o DELETE explícito. Se o state
apontar para o mesmo id, ele também é removido.

## Conta, onboarding e termos

```sh
python3 scripts/soda_arcade_publish.py me
```

Faz `GET /api/v2/auth/me` e mostra os campos reconhecidos de conta,
onboarding e `hosting_terms_accepted`. Se a API responder **428** ou indicar
termos pendentes, o script apenas explica que é preciso concluir o onboarding
e aceitar os termos **no app/site do Soda Arcade**. Ele nunca aceita termos
automaticamente.

## Onde a sala aparece

A sala criada é do tipo **`parsec`**: uma listagem que aponta para o link
`parsec.gg`, com o aviso de que o convidado deve copiar o link e abrir no
cliente Parsec. Ela **não** é uma sala nativa `arcade` (que usa outro fluxo e
hospedagem/desktop próprios).

Para conferir/gerenciar, abra o Soda Arcade no navegador, entre na conta e use
a área de salas/hospedagem do site ou do app. O `id` impresso pelo `publish`
identifica a sala na API; o script não abre navegador nem faz upload de
artwork.

## Erros e segurança

- O erro sempre inclui o status HTTP e a mensagem de `message`, `error` ou
  `errors` (objeto de arrays) quando existir.
- **428**: onboarding incompleto — conclua no app/site.
- **403 `hosting_terms_required`**: aceite os termos de hospedagem manualmente.
- **403 `missing_scope`/`origin_not_authorized`**: revise o client app e os
  escopos; não é possível contornar pelo script.
- **429**: limite de requisições; aguarde e tente de novo (sem retry
  automático).
- **401**: no `login`, pode ser client creds inválidas, senha ou 2FA — o
  corpo pode vir sem mensagem. Use `login --debug`; se necessário, `logout` e
  refaça o login. Em `publish`/`close`/`me`, normalmente é token
  inválido/expirado; rode `login` outra vez.
- Token, senha, client secret, client id, código 2FA e o `secret` extraído do
  link são redigidos nas mensagens de erro, inclusive na linha final `erro:`;
  se a API ecoar `link`/`meta.parsec.link`, o segredo sai como `***`. O token
  só é impresso de propósito com `login --no-store`. O link passado em
  `--link` contém o segredo e pode ficar no histórico/`ps`; veja o aviso
  acima.
- O script não foi projetado para rodar como root e não altera `panel/`,
  `crates/`, units, patch do fork nem o instalador.

## Limitações conhecidas

- **API não oficial**, derivada do Smash Soda (MIT). Pode mudar ou quebrar a
  cada atualização do Soda Arcade, sem aviso.
- **v2 experimental/não confirmado.** O endpoint `/v2/room` e o `DELETE` por
  id foram inferidos do formulário novo do site. Não sabemos se o token do
  login v1 pode criar salas v2 para um client de terceiro; se a API recusar,
  use o v1 ou publique pelo site.
- **Sem refresh token e sem OAuth.** Quando o token expirar, é preciso rodar
  `login` de novo. O `remember_me` não garante renovação.
- **Sem teste E2E.** Não sabemos se a API valida o peer, o segredo ou a
  existência do host no servidor; uma sala pode ser criada e ainda assim o
  link não funcionar para convidados.
- **Sala `parsec`, não `arcade`.** Não há integração com o host nativo do
  Soda Arcade, gamepads, chat ou overlay dele. Vale para v1 e v2.
- **Termos de uso e moderação** do Soda Arcade se aplicam. Publicar links
  automaticamente pode violar regras ou rate limits; use com moderação.
- **Keyring por usuário.** Rodar como root ou em outra sessão não é
  suportado e pode não encontrar o token salvo; nesse caso use `SODA_TOKEN`.
- **Sem renovação/limpeza automática.** `close` fecha a sala ativa (v1) ou a
  sala rastreada; não gerencia histórico nem remove salas antigas fora do
  state.
- **State local e único.** Só uma sala é rastreada por vez; publicar outra é
  recusado até `close` ou `--force`. Use `close --id` se o state tiver sido
  perdido e você souber o id v2.

## Testes

```sh
python3 -m py_compile scripts/soda_arcade_publish.py
python3 -m pytest -q tests/test_soda_arcade.py
```

Os testes usam um transporte falso: nada de `urlopen` real, keyring real ou
chamadas à rede. Cobrem normalização do link, body completo v1 e v2, validação
de nome/tags/descrição/user_limit, escolha auto→v1/v2, recusa de flags v1-only
no v2, `--tags` vazio, rejeição de placeholders de credenciais, login com
`data.token` e `token`, `login --debug` redigido, headers v1/v2, `close` v1
com body vazio, `close` por state v1/v2 e por `--id`, refusa de publicação com
state rastreado/`--force`, `logout`/`--keep-client`, redação do segredo do
link em erros, id positivo, state file `0600`/diretório `0700`, `--dry-run`
sem rede e erros 403/428/429.
