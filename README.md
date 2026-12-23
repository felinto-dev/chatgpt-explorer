# ChatGPT Explorer

Arquivo local e somente leitura das conversas do ChatGPT.

Código público em <https://github.com/felinto-dev/chatgpt-explorer> (imagem Docker, MCP,
licença MIT). Este diretório é a instalação com os seus dados — nada daqui é versionado.

Interface de leitura (somente GET) para as conversas da conta, com busca full-text.
Nada é escrito na conta: nenhum POST/PUT/DELETE, nenhuma conversa criada, editada ou apagada.

## Interface

Redesign escuro inspirado no chatgpt.com, no TypingMind e no DeepSeek, sem inventar recurso que
não existe: é um arquivo somente leitura, então não há caixa de mensagem nem botão de enviar.
O que parece "composer" é busca.

**Idiomas:** inglês por padrão, com PT-BR e espanhol no seletor do topo (fica no
`localStorage`, o servidor não vê). Toda string passa por `t()` com dicionário `I18N` — para
adicionar outro idioma, basta incluir as chaves em `I18N.<code>` e a opção em `LANGS`.

**Imagem publicada:** `ghcr.io/felinto-dev/chatgpt-explorer:latest` (pública, amd64 e arm64),
gerada pelo workflow `publish.yml` a cada push em `main`.

**Conversas excluídas:** o sync nunca apaga nada. Quando uma conversa que estava na listagem
desaparece de `/backend-api/conversations`, ela é marcada em `conv_state(conv_id, deleted_at,
seen_at)` e continua no disco, indexada e pesquisável. Na lista aparece um selo vermelho
`deleted`; no cabeçalho da conversa, o aviso "Excluída no ChatGPT em DD/MM/AAAA — esta é a
cópia arquivada"; e a barra lateral tem o filtro `excluídas`, que mostra só essas. Se você
restaurar a conversa no ChatGPT, o flag some sozinho. Como a tabela é separada, um
`build_index.py --rebuild` não perde a marcação. No MCP: campo `deleted` em cada resultado e
`list_conversations(deleted_only=true)`.

**Proxy para sincronizar:** cada conta pode ter uma lista de proxies (um por linha) em
`gerir → Proxy para sincronizar`, com botão `testar` que faz um `GET /backend-api/me` de
verdade. Aceita `http://user:pass@host:porta`, `https://…`, `socks5://…` e `socks5h://…`;
com mais de um, alterna em rodízio e cai para o próximo se um recusar o túnel. Sem lista na
conta, vale `CHATGPT_EXPLORER_PROXY`. O proxy nunca amplia o que o app pode fazer: as travas
de https, host `chatgpt.com` e GET-only rodam antes dele. Implementação em `proxy.py`, sem
dependências externas.

**Senha por ambiente:** `CHATGPT_EXPLORER_PASSWORD` define a senha do painel sem gravar nada
em disco (comparada em memória). Sem ela e sem `auth.txt`, o app gera uma senha na primeira
execução e mostra no log. É o que o template do CapRover usa
(`caprover/chatgpt-explorer.yml` no repositório).

- **Tela inicial:** busca grande (atalho `/`) com os seis itens mais recentes em cartões e três
  atalhos (`dados sensíveis`, `projetos`, `exportar acervo`). O hero não repete o título do
  cabeçalho nem as contagens, que ficam no topo e no rodapé da coluna esquerda.
- **Coluna esquerda:** abas `Conversas`/`Projetos`, filtro da lista (`Filtrar conversas…`),
  agrupamento por período (Hoje, Ontem, Últimos 7 dias, …), item ativo com tinta de acento e
  barra à esquerda, e o rodapé com conta, `gerir`, `+ conta` e o estado do sync.
- **Barra da conversa:** `sensíveis` e `exportar .md` visíveis; `⋯` abre ferramentas, markup
  bruto, copiar texto, copiar .md e o link para o ChatGPT.
- **Mensagens:** bolha azul-acinzentada para você, texto corrido para o assistente, horário
  discreto, separador de data com réguas finas e, no hover, `copiar` e `citar` por mensagem.
  Blocos de código têm botão `copiar`.
- **Cores:** fundo `#0e1116`, painéis `#13171d`/`#191f27`, texto `#e9edf2`, acento azul `#7aa2ff`
  (foco, aba ativa, item selecionado, links) e âmbar `#eab308` reservado a dado sensível.
- **Aviso do token:** faixa com barra âmbar e botão `renovar token`, que abre o diálogo da conta.

Backup do arquivo antes de mexer: `index.html.bak`.

## MCP (agentes de IA)

Dois transportes, o mesmo núcleo (`mcp_core.py`) e **nada de escrita**: o SQLite abre em
`mode=ro` com `PRAGMA query_only`, projetos e anexos vêm de cache em disco, e nenhuma chamada
sai para a API do chatgpt.com.

### Por HTTP — chaves com escopo

Você cria chaves no painel **gerir → MCP para agentes de IA**. Cada chave tem id, token e um
**escopo**: todas as contas ou uma lista escolhida. O endpoint é `POST .../mcp/<id_da_chave>`
com `Authorization: Bearer <token>`, e o servidor filtra toda consulta pelo escopo — uma
conversa de conta fora do escopo é recusada mesmo com o id certo. Token de uma chave no
endpoint de outra dá 401. `novo token` rotaciona só aquela chave; `apagar` remove o endpoint.

### Por stdio — sem rede

`python3 mcp_archive.py` atende todas as contas; `python3 mcp_archive.py --accounts <id>,<id>`
(ou `MCP_ACCOUNTS`) prende àquelas contas, com as mesmas regras de escopo.

Ferramentas:

| ferramenta | para que serve |
|---|---|
| `archive_stats` | totais, período, projetos, anexos, dados sensíveis, contas no escopo |
| `search_conversations` | busca FTS5 em todas as mensagens, trecho em « » |
| `list_conversations` | lista por data, filtrando conta e projeto |
| `read_conversation` | conversa inteira (papéis, datas, texto), com limite de caracteres |
| `list_projects` / `read_project` | pastas do ChatGPT, conversas e arquivos de cada uma |
| `sensitive_data` | CPF/CNPJ/e-mail/telefone/CEP/senha/cartão, por tipo ou valor repetido |
| `export_markdown` | a conversa em Markdown, igual ao botão `exportar .md` |
| `list_attachments` | anexos da conversa e caminho local quando já baixado |

Registrar no Codex CLI (já feito em `~/.codex/config.toml`):

```toml
# stdio: todas as contas
[mcp_servers.chatgpt-explorer]
command = "/usr/bin/python3"
args = ["/Users/felinto/.local/share/chatgpt-archive/mcp_archive.py"]
startup_timeout_sec = 30

# stdio preso a uma conta (opcional, uma entrada por conta)
[mcp_servers.chatgpt-explorer-conta1]
command = "/usr/bin/python3"
args = ["/Users/felinto/.local/share/chatgpt-archive/mcp_archive.py",
        "--conta", "1b1e84c7-6450-4cbf-8265-37c0c7814bb4"]
```

No Claude Desktop e no Cursor, o endpoint HTTP vira `mcpServers` em
`~/Library/Application Support/Claude/claude_desktop_config.json` (o JSON sai pronto no painel
`gerir`):

```json
{"mcpServers": {"chatgpt-explorer": {"type": "http",
  "url": "http://192.168.0.2:8765/mcp/1b1e84c7-6450-4cbf-8265-37c0c7814bb4",
  "headers": {"Authorization": "Bearer <token da conta>"}}}}
```

Teste rápido sem cliente: o servidor fala JSON-RPC por linha, então
`echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python3 mcp_archive.py` já responde.

## Busca

Duas camadas, no mesmo campo:

- **índice local** (padrão) — FTS5 sobre o que já foi baixado; vários trechos por conversa
- **conta inteira** (checkbox `conta`) — consulta `/backend-api/conversations/search`
  no servidor do ChatGPT; cobre as 1.071 sem baixar nada

A busca online devolve **1 melhor trecho por conversa**, sem paginação, e ignora
saída de ferramentas. Resultados ainda não baixados vêm com o selo `não baixada`;
clicar baixa e indexa na hora (GET), depois abre.

## Múltiplas contas

Cada conta tem seu próprio token, sua pasta de JSON e seu índice.

```
raw/<account_id>/<conversa>.json      payloads da conta
index-<account_id>.json               lista de conversas da conta
projects-<account_id>.json            cache de projetos
secrets.db                            tabela `account` (id, label, email, plan, token)
chatgpt.db                            coluna `account` em `conv`
```

- **Adicionar:** botão `+ conta` no topo → cole o `accessToken` (só ele) → o servidor
  valida com um `GET /backend-api/me` antes de salvar. O `account_id` vem do próprio
  JWT (`chatgpt_account_id`), então renovar o token da mesma conta **atualiza** o
  registro em vez de duplicar.
- **Trocar:** seletor no cabeçalho. A escolha fica em `sessionStorage` (por aba).
- **Gerir:** botão `gerir` ao lado de `+ conta`, com três ações:
  - *apelido* → `POST /api/accounts/rename` `{id, label}` (só local, máx. 60 caracteres)
  - *renovar token* → `POST /api/accounts/renew` `{id, token}`. Valida o JWT, confere que
    o `chatgpt_account_id` é o mesmo da conta (token de outra conta é recusado com aviso
    para usar `+ conta`), testa `GET /backend-api/me` e regrava. Reativa o sync na hora.
  - *remover* → `POST /api/accounts/delete` `{id, purge}`. Com `purge:true` apaga também
    `raw/<id>/`, o índice e as linhas no banco; sem ele, a conta sai da lista mas os
    arquivos ficam no disco. Pede confirmação mostrando quantas conversas serão apagadas.
- **Sync:** uma rodada percorre todas as contas. Conta com token expirado/recusado é
  marcada como desativada e pulada — as outras continuam.
- **Status:** `sync_state.json` guarda o estado por conta; `/api/status` e `/api/accounts`
  devolvem por conta.

## Onde fica o token

No SQLite, em **`secrets.db`** (tabela `secret`, chave `access_token`), permissão `600`.

Banco separado do `chatgpt.db` de propósito: `build_index.py --rebuild` apaga e recria o
banco do arquivo, e qualquer cópia do `chatgpt.db` (backup, outra máquina) não deve
levar a credencial junto. Verificado: o token **não** aparece nos bytes do `chatgpt.db`.

```bash
# ler / trocar o token
python3 -c "import secrets_store; print(secrets_store.get_token()[:30])"
# depois de copiar o accessToken novo:
python3 -c "import secrets_store, pathlib; secrets_store.set_token(pathlib.Path('/tmp/novo.txt').read_text())"
```

`secrets_store.get_token()` ainda aceita um `token.txt` antigo como fallback (migração).

## Somente leitura — garantido no código

Todo acesso à conta passa por `net.py`, que recusa qualquer coisa que não seja
**GET para `chatgpt.com` via https**:

```python
net.open_get(url, headers)     # única porta de saída para a API
```

Única exceção: `net.open_post_read()`, um POST restrito a **um** caminho exato
(`/backend-api/memories/about_you/summary/stream`) com corpo `{}` — é o endpoint
que só *calcula* o resumo do perfil ("sobre você") e não grava nada. Qualquer outro
caminho ou corpo levanta `ReadOnlyViolation` antes de sair da máquina.

`net._check()` levanta `ReadOnlyViolation` para POST, PUT, PATCH, DELETE, http:// ou
qualquer host fora da lista (inclusive `chatgpt.com.evil.com`). Não existe `urlopen`
direto em `app.py` nem em `sync_cron.py` — são 0 ocorrências.

O servidor web local também só aceita `POST` em `/api/login`; qualquer outro caminho
responde 404, então a aplicação não tem como repassar escrita para a conta.

## Senha e rede

O app escuta em `0.0.0.0:8765` e exige senha. A senha fica como **hash SHA-256** em
`auth.txt` (permissão 600) — nunca em texto claro.

- **Inatividade: 5 minutos** bloqueiam sozinho. Duas camadas:
  - cliente — timer que dispara após 5 min sem mouse/tecla/scroll; limpa a tela e o `sessionStorage`
  - servidor — sessões ficam em memória com `last_seen`; passados 5 min sem requisição, o `sid` é
    descartado e a API responde 401 (não adianta reescrever o token no console)
  - heartbeat de 60 s mantém a sessão viva **só enquanto houver atividade**
  - ajuste: `CHATGPT_ARCHIVE_IDLE=600` (segundos)
- A sessão vale **por aba**: guardada em `sessionStorage`. Recarregar mantém; fechar a
  aba (ou abrir outra) volta a pedir a senha.
- Toda rota `/api/*` exige o header `X-Auth-Token`; sem ele responde `401`.
- `/api/login` aceita POST com `{"password": "..."}` e devolve o token.
- O `index.html` é público, mas não contém dados — a lista e as conversas vêm da API.

Para trocar a senha:
```bash
cd ~/.local/share/chatgpt-archive
python3 -c "import hashlib,pathlib; p=pathlib.Path('auth.txt'); p.write_text(hashlib.sha256('NOVA_SENHA'.encode()).hexdigest()+'\n'); p.chmod(0o600)"
```

Limitação: é HTTP puro, sem TLS — na rede local a senha viaja em claro. Para uso fora
de casa, use um túnel (Tailscale/SSH) em vez de expor a porta.

## Ferramentas, fontes e raciocínio

O `raw/` guarda três camadas que não viram texto: `thoughts` (resumo do raciocínio
dos modelos thinking), `content_references` (as fontes citadas) e as saídas de
ferramenta (`web.run`, `api_tool`, `python`, `dalle.text2im`, `file_search`…).

O indexador grava isso na coluna `msg.extra` (JSON):

| chave | conteúdo |
|---|---|
| `tool` | nome da ferramenta que produziu a mensagem |
| `results` / `n_results` | domínios e links de `search_result_groups` (buscas web) |
| `refs` | fontes citadas: título, url, domínio, trecho — deduplicadas por URL |
| `thoughts` | resumos do raciocínio |
| `recap` | "processou por N segundos" |
| `code` | mensagem é bloco de código/execução (renderiza monoespaçado) |

Na interface:

- **fontes (N)** — lista numerada abaixo da resposta, aberta quando são até 3.
- **ferramenta** — bloco recolhível com nome, nº de resultados, prévia de uma linha
  e saída completa (limitada a 200 px com rolagem). Continua oculto até marcar
  **ferramentas** no topo da conversa.
- **raciocínio** — bloco recolhido com os resumos do modelo; `recap` em itálico.
- Mensagens que só têm metadado (sem texto) aparecem enxutas, sem balão.

Detalhes que o payload exige:

- os marcadores internos de citação (`\uE200…\uE201`) e restos `【n†source】` são
  removidos do texto — sem isso vazam como `[cite][turn1search0]`.
- saídas JSON são indentadas e **desescapadas**: o payload às vezes traz `\\u00e7`
  literal, que sem tratamento aparece como `promo\u00e7\u00f5es`. E há JSON com
  escape duplo, então `JSON.parse` sozinho não resolve.

## Anexos (imagens, DALL-E, uploads)

O payload do ChatGPT traz imagens como ponteiros (`sediment://file_…`,
`file-service://file-…`), não como conteúdo. O módulo `files.py` transforma esses
ponteiros em arquivos locais:

- `files-manifest-<acc>.json` — índice dos anexos: conversa, mensagem, `ts`, nome,
  mime, tamanho, tipo (`image` / `dalle` / `attachment`) e se já está local.
- `files/<acc>/<file_id>.<ext>` — os binários.
- Download: `GET /backend-api/files/download/{id}` devolve `download_url`; **essa URL
  só aceita o request com o header Authorization** — sem ele, 403
  `File stream access denied`.
- `sync_files.py` (cron `chatgpt-archive-files`, a cada 5 min) baixa lotes de 40,
  com pausa entre arquivos e trava `files.lock`. Para em 429 e retoma na próxima.
  `FILES_MAX`, `FILES_PAUSE` e `FILES_BUDGET` ajustam lote, pausa e tempo da rodada.
- **Anexo que a OpenAI apagou:** `resolve:HTTP404` ou `indisponivel:file_not_found`
  significa que o blob não existe mais do lado dela. O manifesto grava `gone` e a fila
  não tenta mais — antes cada rodada gastava o orçamento inteiro nesses mortos.
  `files.stats()` devolve `total`, `local`, `missing` e `gone`.
  Códigos que marcam `gone`: `404`/`410` (blob apagado), `422` (id inválido) e `403`
  `{"detail":"Forbidden"}` — imagens antigas que a OpenAI não entrega mais para este token.
  `429` não marca: é ritmo, a rodada recua e tenta de novo (4 recuos seguidos e ela pula a
  conta). `scan_account` preserva o `gone` ao remontar o manifesto, e a interface mostra
  `anexo indisponível` em vez do botão de baixar.
- **Ponteiro composto:** `sediment://<conv>#file_abc#p` — o id real é o segmento que começa
  com `file-`/`file_`. Sem esse recorte, o download recebia `conv#file_abc` e voltava `422`.

Na interface: miniatura dentro da mensagem certa (casada por `ts`), clique para
ampliar, botão de baixar quando o arquivo ainda não está local. Imagem, áudio e vídeo
são servidos via `/file?id=…&account=…`, que exige sessão — o elemento recebe `blob:`
porque o JS busca com o header `X-Auth-Token` e cria o object URL. Token nunca vai na URL.

- **Áudio e vídeo tocam na própria interface:** `.wav`, `.mp3`, `.m4a`, `.ogg`, `.flac` etc.
  viram um player `<audio controls>`; `.mp4`/`.webm` viram `<video controls>`, cada um com
  o nome do arquivo e um `↧` para baixar. O mime do manifesto às vezes vem vazio em uploads
  antigos, então `conv_files` e `_serve_file` completam por extensão (`files._guess_mime`,
  que normaliza `audio/x-wav` → `audio/wav`).
- **Download autenticado:** um `<a download href="/file?...">` comum não carrega o header
  `X-Auth-Token` e o servidor respondia 401 — o Chrome mostrava "File wasn't available on
  site". O clique agora usa `fetch` (blob) + `URL.createObjectURL` + `<a download>`
  temporário (`salvarArquivo` no `index.html`).
- **`local_file` com manifesto antigo:** entradas com `local: true` mas sem `"file"` no
  manifesto apontavam para o diretório da conta (que existe!) e `/file` quebrava com
  `IsADirectoryError`. Agora ele cai para `<file_id>.*` dentro de `files/<conta>/`.

## Indicador de progresso

Na barra do topo, ao lado do seletor de conta:

| Estado | Mostra |
|---|---|
| em dia | `1095 conversas · em dia` (ponto verde) |
| baixando | `96/1091` + barra de progresso (ponto âmbar pulsando) |
| parcial | `96/1091 · faltam 995` (ponto verde) |
| token expirado | `token expirado` (ponto vermelho) |
| erro | motivo do erro (HTTP 429, token recusado…) |

Atualiza a cada 5 s; ao voltar para a aba, atualiza na hora. Dentro de `gerir` a
mesma informação aparece por extenso.

Fonte dos números: `sync_state.json` → `accounts.<id>.{running,done,total}`.
O `sync_cron.py` grava no início da rodada e a cada 5 conversas baixadas, e fecha
com `running:false` num `finally` — se o processo morrer no meio, o estado não
fica preso. A API também ignora `running` mais antigo que 15 min.

Duas rodadas nunca se sobrepõem: `sync.lock` com PID; lock órfão é roubado,
lock vivo faz a rodada nova ser pulada.

## Serviço (sobrevive a logout e reinício)

O app roda como LaunchAgent — `~/Library/LaunchAgents/dev.felinto.chatgpt-archive.plist`
com `RunAtLoad` + `KeepAlive`. Se ele morrer, o launchd sobe de novo em ~10 s.

```bash
launchctl list | grep chatgpt-archive         # PID e status
launchctl kickstart -k gui/$(id -u)/dev.felinto.chatgpt-archive   # reiniciar
tail -f ~/.local/share/chatgpt-archive/server.log                 # log
launchctl unload ~/Library/LaunchAgents/dev.felinto.chatgpt-archive.plist  # parar
```

## Abrir

```bash
~/.local/bin/cgpt-archive      # sobe o servidor local e abre http://127.0.0.1:8765
```

Cada conversa tem URL própria: `http://127.0.0.1:8765/#/c/<id>`.
Recarregar a página mantém a conversa aberta; voltar/avançar do navegador funciona.
A conversa é renderizada inteira de uma vez, então o Ctrl+F do navegador alcança
todo o histórico (thread de 2.891 mensagens renderiza em ~0,3 s).

## Abas

- **Conversas** — lista/busca no arquivo local (+ `conta` para buscar em toda a conta)
- **Projetos** — os ChatGPT Projects: nome, datas, interações, arquivos anexados e as
  conversas de cada projeto. URL própria: `#/p/<project_id>`.

A lista de projetos vem de `GET /gizmos/snorlax/sidebar` (paginado por `cursor`) e é
cacheada em `projects.json` por 5 min. Projetos que aparecem nas conversas mas não no
sidebar (apagados) entram marcados como `órfão`. O filtro por projeto usa a coluna
`gizmo` da tabela `conv`, preenchida no momento da indexação.

## O que tem

- `raw/<id>.json` — conversa crua, exatamente como a API devolveu
- `chatgpt.db` — SQLite + FTS5 (busca sem sensibilidade a acento)
- `token.txt` — accessToken da sessão (permissão 600)
- `conversations_index.json` — lista de todas as conversas da conta (1.071)
- `sync.log` — histórico das rodadas de download

## Scripts

| arquivo | função |
|---|---|
| `app.py` | servidor HTTP local (porta 8765) + API `/api/list`, `/api/conversation`, `/api/stats` |
| `index.html` | interface |
| `sync_cron.py` | uma rodada de download (~10 conversas), respeitando 429/Retry-After; indexa o que baixou |
| `build_index.py` | indexa conversas novas; `--rebuild` recria tudo |
| `sanitize.py` | limpa o markup de widget do ChatGPT (`<box>`, `<Cite/>`, `{@body …}`) |
| `paths.py` | caminhos compartilhados (`CHATGPT_ARCHIVE_DIR`, `CHATGPT_ARCHIVE_PORT`) |
| `memories.py` | arquiva o resumo “sobre você” e os itens de memória, com histórico de mudanças |

Sync automático: cron do Hermes `chatgpt-archive-sync`, a cada 10 min
(`~/.hermes/scripts/chatgpt-archive-sync.py` → `sync_cron.py`).

## Limite conhecido

`/backend-api/conversation/{id}` aceita ~1 requisição por minuto por conta.
1071 conversas × ~1 min ≈ 18 h no total, feito em rodadas de 10 min.

## Quando o token expira

O sync se desliga sozinho e a interface avisa — a leitura continua normal.

- Antes de qualquer requisição, `sync_cron.py` lê o `exp` do JWT. Se já passou, grava
  `sync_state.json` (`ok:false, reason:"token expirado"`) e sai em menos de 1 s.
- Se a API devolver `401/403` (token revogado, por exemplo), faz o mesmo com
  `reason:"token recusado"`.
- Não há mais tentativa em loop nem log repetido: escreve o motivo uma vez.
- A interface consulta `/api/status` e mostra uma faixa:
  - **âmbar** quando faltam 5 dias ou menos
  - **"Sincronização desativada"** (com o checkbox `conta` desabilitado) quando parou
- O prazo é mostrado na unidade que faz sentido: `N dias` a partir de 48 h, `1 dia` entre
  24 e 48 h, `N horas` abaixo de 24 h, `N minutos` abaixo de 1 h. `/api/status` e
  `/api/accounts` trazem `days_left`, `hours_left` e `minutes_left`; a conta também aparece
  no painel `gerir` com o mesmo texto.
- Ao trocar o token, a rodada seguinte volta a gravar `ok:true` e a faixa desaparece.

## Exportar (Markdown e .zip)

Dois caminhos, ambos servidos pelo app local e sempre em modo leitura:

- **uma conversa**: barra da conversa → `exportar .md` baixa
  `AAAA-MM-DD_titulo_idcurto.md` com frontmatter (título, id, conta, datas,
  modelo, projeto, nº de mensagens, nº de fontes, data da exportação), separadores
  `## DD/MM/AAAA` e cada mensagem como `### você|gpt · HH:MM`.
- **acervo inteiro**: `gerir` → seção *Exportar acervo* → `baixar .zip`, com a
  opção *incluir anexos*. O zip traz um `indice.md` numerado e, quando marcado,
  os binários em `files/<conta>/`.

O que entra no markdown: texto limpo (marcadores internos de citação removidos),
raciocínio em `<details><summary>raciocínio</summary>`, recap em itálico, fontes
numeradas com título/domínio/URL, blocos de ferramenta em JSON indentado e links
para os anexos baixados. Se a conversa for aberta no Obsidian/GitHub, os
`<details>` continuam recolhidos e as imagens aparecem.

Rotas: `GET /api/export/conv?id=&account=` e `GET /api/export/zip?account=&files=0|1`
— exigem o mesmo `X-Auth-Token` das outras rotas. O zip é montado em arquivo
temporário, servido e apagado; nada fica acumulado em `exports/`.

## Dados sensíveis (varredura e ocultação)

Duas metades, com regra fixa: **na leitura nada é mascarado**; a ocultação só existe na
exportação, escolhida tipo por tipo.

- **Varredura:** `python3 sensitive.py [conta]` lê `msg.text`, valida o que acha e grava na
  tabela `pii(msg_id, conv_id, account, kind, value)`. Tipos: `cpf`, `cnpj`, `email`,
  `telefone`, `cartao`, `cep`, `jwt`, `chave`, `senha`. Vale checagem real, não só formato:
  CPF/CNPJ por dígito verificador; telefone por DDD ≥ 11 + primeiro dígito 2–5 ou 9;
  cartão por Luhn **+ BIN válido** (Visa 4, Mastercard 51–55/2221–2720, Amex 34/37, Elo,
  Discover, Diners, JCB), com o comprimento que o BIN implica e agrupamento 4-4-4-4 (4-6-5 no
  Amex) — Luhn sozinho aprova 1 em cada 10 ids de 15–16 dígitos; número colado em URL ou nome
  de arquivo é descartado; senha exige 6 caracteres ou um dígito/símbolo e não atravessa
  quebra de linha. O cron de conversas refaz a varredura da conta sempre que baixa conversa nova.
- **Atalho na interface:** botão `sensíveis` no topo (ou `Alt+S`) abre o painel com o total,
  filtros por tipo e a lista de achados — cada linha mostra o valor, a conversa e o trecho.
  Clicar abre a conversa, rola até a mensagem e contorna o valor.
- **Destaque no leitor:** o checkbox `sensíveis` na barra da conversa marca os valores em
  âmbar (`mark.pii`); a linha de metadados ganha `N dados sensíveis`. Desligar remove as marcas.
- **Ocultar na exportação:** no mesmo painel, marque os tipos e use `conversa aberta (.md)` ou
  `acervo (.zip)`. Cada valor vira `[CPF oculto]`, `[e-mail oculto]` etc.; o `indice.md` do zip
  registra no cabeçalho o que foi ocultado.

- **Agrupamento por valor:** o painel abre agrupado — o mesmo dado em várias conversas vira uma
  linha com `N conversas`, e clicar expande a lista de conversas (cada uma abre no trecho). O
  botão `agrupado` alterna para a lista mensagem a mensagem, que é a única que mostra o texto
  em volta. Comparação normalizada: `061.003.634-37` = `06100363437`, telefone sem `+55` nem
  zeros à esquerda, e-mail em minúsculas.

Rotas: `GET /api/pii/summary`, `GET /api/pii/groups?kind=&q=`, `GET /api/pii/group?kind=&value=`,
`GET /api/pii/items?kind=&limit=`, `GET /api/pii/conv?id=`, e `&hide=cpf,email,…` em
`/api/export/conv` e `/api/export/zip`.

## Versões alternativas (regenerações e edições)

O `mapping` do payload bruto guarda os ramos que o `current_node` deixou de fora: respostas
regeneradas e mensagens que você editou. O índice só segue o caminho ativo, então essas
versões ficavam invisíveis.

- `python3 branches.py [conta]` percorre `raw/<conta>/*.json`, acha todo nó com 2+ filhos,
  extrai o texto de cada irmão e grava em `branch(conv_id, anchor_idx, version, n_versions,
  node_id, role, ts, text, active)`.
- `GET /api/conversation` passou a devolver `branches` (só para as conversas que têm ramos).
- Na interface: pill `‹ versão 2 de 3 ›` acima da mensagem, com etiqueta `mensagem editada`
  ou `resposta regenerada`. Trocar de versão reescreve o corpo, atualiza o horário e deixa
  uma faixa azul à esquerda enquanto você está fora da versão original.
- Cobertura: **80 conversas, 110 pontos de ramo, 226 versões** (110 de usuário, 114 de
  assistente, 2 de ferramenta). O cron refaz a varredura quando baixa conversa nova.

## Memórias do perfil (“sobre você”)

O ChatGPT guarda um resumo do seu perfil e uma lista de itens de memória. Os dois
são arquivados localmente, com histórico:

- `GET /backend-api/memories` → itens (`id`, `content`, `status`, `conversation_id`…).
- `GET /backend-api/memories/about_you/summary/checksum` → checksum barato para saber se
  a fonte mudou.
- `POST /backend-api/memories/about_you/summary/stream` (corpo `{}`) → resumo em SSE
  (`event: section`, `data: {section: {id, title, description}}`). Só é chamado quando
  o checksum é novo.

Tabelas em `chatgpt.db`: `memory_item` (snapshot atual, `first_seen`/`last_seen`/`removed_at`),
`memory_item_hist` (cada texto distinto, com data), `memory_summary` (uma linha por versão:
`checksum`, `generated_at`, `fetched_at`, `sections` JSON), `memory_sync` (última checagem).

O `sync_cron` faz a checagem a cada rodada por conta. Como tudo fica no banco local, o
histórico continua legível mesmo depois que o token expira ou é revogado.

Na interface: botão **memórias** no cabeçalho (ou `alt+m`, ou o chip na tela inicial).
Mostra o resumo em seções (com seletor de versões antigas e a marca “mudou nesta versão”),
a linha do tempo (`adicionado`, `removido`, `alterado`, `resumo regerado` com as seções
afetadas) e a lista de itens. Rotas: `/api/memories` e `/api/memories/version`.

```bash
python3 memories.py                # sincroniza todas as contas com token válido
python3 memories.py show <conta>   # resumo do que está arquivado
```

## Token

`exp` do JWT é 2026-11-25. Depois disso, pegar um `accessToken` novo em
`https://chatgpt.com/api/auth/session` (com a aba logada) e substituir `token.txt`.
