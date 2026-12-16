# ChatGPT Explorer

[![build](https://github.com/felinto-dev/chatgpt-explorer/actions/workflows/build.yml/badge.svg)](https://github.com/felinto-dev/chatgpt-explorer/actions/workflows/build.yml)
[![publish](https://github.com/felinto-dev/chatgpt-explorer/actions/workflows/publish.yml/badge.svg)](https://github.com/felinto-dev/chatgpt-explorer/actions/workflows/publish.yml)
[![ghcr](https://img.shields.io/badge/ghcr.io-chatgpt--explorer-blue)](https://github.com/felinto-dev/chatgpt-explorer/pkgs/container/chatgpt-explorer)

A local, **read-only** viewer and search engine for your own ChatGPT history — plus an
MCP server so AI agents can query that archive.

Your conversations never leave your machine. The image contains code only; the archive lives
in a volume you mount, and nothing is uploaded anywhere.

> Not affiliated with OpenAI. It reads only what your own account already holds.

![Search and recent conversations](docs/welcome.png)

<details>
<summary>More screenshots (and Spanish)</summary>

![Reading a conversation](docs/conversation.png)

![MCP keys with per-account scope](docs/mcp-keys.png)

![Spanish UI](docs/welcome-es.png)
</details>

*(Screenshots use fictional data.)*

---

## Why

ChatGPT's web UI is a chat, not an archive: no full-text search across years, no filters by
project, no way to inspect what the model was doing behind an answer, no easy export. This
project turns your own history into a browsable, searchable local database.

## Languages

The UI ships in **English** (default), **Brazilian Portuguese** and **Spanish**, selected from the
header. The choice is stored per browser; the server never sees it, and dates follow the locale.

## What it does

- **Full-text search** over every message, with per-conversation snippets and date grouping
  (SQLite FTS5, accent-insensitive, prefix matching). Clicking a result opens the conversation
  at the matching message — scrolled into view, highlighted, with every occurrence marked and a
  `↑ 3/40 ↓` counter in the toolbar to walk through them (`F3` / `Shift+F3` also work).
- **Reader** that renders the whole thread: markdown, tables, code blocks, attachments,
  tool calls, search citations and the model's reasoning blocks.
- **Projects** from your ChatGPT sidebar, with their conversations and files.
- **Attachments** downloaded locally and shown inline (click to zoom).
- **Alternative versions**: regenerated answers and edited prompts, which the normal UI hides
  behind `current_node`.
- **Deleted conversations are kept**: when a conversation disappears from the account listing it
  is flagged, never removed — badge in the list, a note in the header and a `deleted` filter.
- **Sensitive-data scan**: CPF/CNPJ (check digits), e-mail, phone, CEP, card (Luhn + BIN
  validation), passwords and tokens — grouped by value across conversations, with a
  "hide on export" option. Nothing is masked while you read.
- **Export**: one conversation as Markdown, or the whole archive as a `.zip` with attachments.
- **Multiple accounts**, each with its own index, sync state and MCP endpoint.
- **MCP server** (stdio and HTTP) exposing search, read, projects, attachments and PII lookup
  to agents such as Claude, Codex or Cursor.

Everything is read-only by design — see [Read-only, enforced](#read-only-enforced).

## Quick start (Docker)

```bash
docker run -d --name chatgpt-explorer -p 8765:8765 \
  -v "$PWD/ce-data:/data" ghcr.io/felinto-dev/chatgpt-explorer:latest
```

Or from source:

```bash
git clone https://github.com/felinto-dev/chatgpt-explorer.git
cd chatgpt-explorer
docker compose up -d --build
```

Images are published to GHCR on every push to `main` (`:latest`, `:main`, `:sha-…`) and on tags
(`:1.2.3`), built for `linux/amd64` and `linux/arm64`.

Open <http://localhost:8765> and set the access password on first run (stored hashed in
`./data/secrets.db`).

The archive is empty at first: go to the UI, add an account and paste your own
`accessToken` from `https://chatgpt.com/api/auth/session`. The sync then walks your
conversation list in the background (the API allows roughly one request per minute per
account, so a few thousand conversations take hours — it resumes where it stopped).

Data layout inside the volume:

```
/data
├── chatgpt.db              SQLite: conversations, messages, FTS, PII, versions
├── secrets.db              UI password hash + per-account sync state
├── mcp_tokens.json         one MCP token per account (chmod 600)
├── raw/<account>/*.json    raw conversation payloads (source of truth)
├── files/<account>/        attachments
└── index-*.json, projects-*.json, files-manifest-*.json
```

## Run without Docker

Requires Python 3.10+ — no third-party packages at all.

```bash
export CHATGPT_ARCHIVE_DIR="$HOME/.local/share/chatgpt-explorer"
python3 app.py
```

Background sync: `python3 sync_cron.py` (conversations) and `python3 sync_files.py`
(attachments). Both are safe to run from cron; they take a lock and resume.

| variable | default | meaning |
|---|---|---|
| `CHATGPT_ARCHIVE_DIR` | `~/.local/share/chatgpt-archive` | where the archive lives |
| `CHATGPT_ARCHIVE_PORT` | `8765` | HTTP port |
| `CHATGPT_ARCHIVE_HOST` | `0.0.0.0` | bind address (`127.0.0.1` for this machine only) |

## CapRover

`caprover/chatgpt-explorer.yml` is a ready one-click template: paste it into
**Apps → One-Click Apps/Databases → `>> TEMPLATE <<`**, pick a password and deploy.

| variable | default | meaning |
|---|---|---|
| `CHATGPT_EXPLORER_PASSWORD` | random 16-byte hex | web panel password (min. 8 chars) |
| `CHATGPT_ARCHIVE_DIR` | `/data` | where the archive lives (mounted volume) |
| `CHATGPT_ARCHIVE_PORT` | `8765` | HTTP port inside the container |
| `CHATGPT_ARCHIVE_HOST` | `0.0.0.0` | bind address |
| `CHATGPT_EXPLORER_PROXY` | _(empty)_ | default proxy list for accounts without their own |

The password comes from the environment, so there is no first-run setup step: the container
reads `CHATGPT_EXPLORER_PASSWORD` and compares it in memory — nothing is written to disk.
Change it later by editing the env var and redeploying. If you run the container **without**
that variable and without a stored hash, the app generates a password once and prints it in the
logs (`panel password generated: …`), so a bare `docker run` is never locked out.

Conversations live in the named volume `<app>-data`; the image itself has no data.

## Deleted conversations

While a round is running the sidebar footer shows `syncing 1104/1158` plus a progress bar and
an estimate — how long is left and the clock time it should finish, in the browser's timezone.
The rate is conversations per minute measured in the current round.

Downloads become visible while a round is still running: after every five conversations the
index is refreshed and the open UI reloads its list on the next poll (5 s), as long as you are
not typing in the filter. Rounds are time-boxed, so a large backlog is processed in chunks.

The sync only ever adds. When a conversation that used to be listed is no longer returned by
`/backend-api/conversations`, the payload stays on disk and the app records it in
`conv_state(conv_id, deleted_at, seen_at)`:

- the list shows a red `deleted` badge, the reader shows *Deleted on ChatGPT on… — this is the
  archived copy*, and the sidebar has a `deleted` checkbox that filters to only those;
- if you restore the conversation on ChatGPT it reappears in the listing and the flag clears by
  itself;
- the flag lives in its own table, so `build_index.py --rebuild` (which drops `conv`) cannot
  lose it;
- detection only compares listings: conversations that were never listed (archived ones, for
  example) are never assumed deleted.

MCP: `list_conversations(deleted_only=true)` and a `deleted` field on every search/listing result.

## Proxy for sync

ChatGPT rate-limits per IP (roughly one conversation request per minute per account). If you
sync several accounts from the same connection — or the same account from several machines — you
can route the sync through proxies.

Each account has its own list, one proxy per line, in **manage → Proxy for sync**:

```
http://user:pass@10.0.0.5:8080
socks5://10.0.0.6:1080
socks5h://10.0.0.7:1080
```

- **Schemes:** `http`, `https` (TLS to the proxy), `socks5` (DNS resolved locally) and
  `socks5h` (DNS resolved by the proxy). HTTP proxies accept `user:pass@` basic auth; SOCKS5
  accepts username/password authentication too.
- **Rotation:** with more than one entry, requests rotate round-robin and fall back to the next
  proxy if one refuses the tunnel.
- **Scope:** the proxy applies to sync (conversations and attachments) and to the on-demand
  calls made from the UI (online search, fetch, projects, token renewal).
- **Environment fallback:** `CHATGPT_EXPLORER_PROXY` (same format, comma or newline separated)
  is used for accounts without their own list — handy in Docker/CapRover.
- **Test button:** makes a real `GET /backend-api/me` through the proxy and reports status and
  latency, so you know it works before the next sync round.

The proxy cannot widen what the app may do: the https-only, `chatgpt.com`-only, GET-only checks
run *before* the proxy is considered.

## MCP (AI agents)

Two transports, one tool set (`mcp_core.py`). Every key carries a **scope**: all accounts, or a
specific list of them. An agent configured for one account cannot read another, and the check
happens on the server — a valid conversation id from outside the scope is refused.

### Keys and scopes (HTTP)

In **gerir → MCP para agentes de IA** you create keys. Each one gets an id, a token, a scope and
a paste-ready JSON block:

```json
{"mcpServers": {"chatgpt-explorer": {"type": "http",
  "url": "http://192.168.0.10:8765/mcp/<key_id>",
  "headers": {"Authorization": "Bearer <token>"}}}}
```

Create one key per client — "Claude Desktop (personal account)", "CI agent (all accounts)" — and
revoke it alone later. `novo token` rotates a key, `apagar` deletes it.

### stdio

```json
{"mcpServers": {"chatgpt-explorer": {"command": "python3",
  "args": ["/path/to/mcp_archive.py", "--accounts", "<id>,<id>"]}}}
```

Omit `--accounts` (or set `MCP_ACCOUNTS`) to expose everything; pass one or more ids to pin the
process to those accounts.

### Tools

| tool | what it does |
|---|---|
| `archive_stats` | totals, period, projects, attachments, sensitive-data findings, accounts in scope |
| `search_conversations` | FTS5 search across messages, snippet highlighted with « » |
| `list_conversations` | list by date, filter by project |
| `read_conversation` | whole conversation, roles and timestamps, with a character budget |
| `list_projects` / `read_project` | folders, their conversations and files |
| `sensitive_data` | CPF/CNPJ, e-mail, phone, postal code, password, card — by kind or by repeated value |
| `export_markdown` | the conversation as Markdown, same as the export button |
| `list_attachments` | attachments plus the local path when downloaded |

There is no write tool, and no tool that talks to chatgpt.com.

## Read-only, enforced

- Every HTTP request to `chatgpt.com` goes through `net.open_get`, which refuses anything that
  is not `GET` — no POST/PUT/PATCH/DELETE, no conversation created, edited or deleted.
- The UI and the MCP server open SQLite with `file:...?mode=ro` plus `PRAGMA query_only=ON`,
  so a write fails at the database level (`attempt to write a readonly database`).
- The container runs as an unprivileged user with a read-only root filesystem; only `/data`
  is writable.

## Privacy

The repository ships **code only**. `.gitignore` and `.dockerignore` both exclude the database,
raw payloads, attachments, exports, tokens, logs and cached indexes — and the Dockerfile copies
nothing but `*.py` and `index.html`.

If you fork this: keep the volume out of version control, and remember that your
`accessToken` is a full-power session credential — rotate it if it ever leaks.

## Credits

Built as a personal tool; modular pieces are plain-stdlib Python so it stays hackable.
Design cues from the ChatGPT UI, TypingMind and DeepSeek.

MIT licensed.

---

### Português (BR)

Visualizador **somente leitura** do seu histórico do ChatGPT, com busca full-text, projetos,
anexos, versões alternativas, varredura de dados sensíveis, exportação em Markdown/zip e um
servidor MCP para agentes de IA. A imagem Docker contém apenas código: o acervo fica num volume
(`./data`), nunca no repositório nem na imagem. Toda requisição ao chatgpt.com é `GET`; o banco
abre em modo somente leitura. Rode com `docker compose up -d --build` e abra
<http://localhost:8765>.
