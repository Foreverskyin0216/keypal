# Keypal

A confidant who knows you deeply and helps you unconditionally — always.

Keypal is an AI chatbot that communicates through Telegram, providing warm, thoughtful, and elegant conversations. It acts as a personal close friend and AI assistant that can build, deploy, schedule, and manage services autonomously.

## Tech Stack

- **Language**: Python 3.12+
- **Package Manager**: [uv](https://docs.astral.sh/uv/)
- **Telegram Integration**: [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) (v22+, async, streaming via sendMessageDraft)
- **AI Backend**: [omp](https://github.com/can1357/oh-my-pi) (RPC mode) — all messages routed through omp with streaming, tool use, and host tools; DeepSeek is the supported model family
- **Deployment**: Oracle Cloud Compute (VM, polling mode)

## Architecture

### Message Flow

```
Channel (Telegram, LINE, ...)
    │
    ▼
Auth Check (user whitelist via ALLOWED_USERS)
    │
    ▼
Channel-specific handlers (channels/<platform>/)
    ├── Commands      /start, /help, /services, /schedules, /usage, /reset
    ├── Callbacks     Inline keyboard button actions
    └── Messages      Text, photos, documents
    │
    ▼
Service Layer (platform-agnostic)
    ├── MessageQueue       Per-user async queue (ordering + concurrency limit)
    └── OmpChatService     omp RPC (streaming, host tools, sessions)
        ├── on_draft       Streaming text → sendMessageDraft
        ├── on_status      Tool status → separate messages
        └── on_file        File output → send_photo / send_document
```

### Key Design Decisions

- **Multi-channel architecture**: Each messaging platform lives under `channels/<platform>/` with its own system prompt, chat service instance, and session prefix. Services are platform-agnostic.
- **Per-channel system prompts**: Each channel defines its own persona and capabilities in `channels/<platform>/prompt.py`.
- **Streaming responses**: omp RPC streaming + Telegram `sendMessageDraft` for real-time text streaming.
- **Persistent per-chat sessions**: omp session files live under `~/.keypal/omp_sessions/`; each chat resumes its newest session after a service restart.
- **omp for everything**: All messages go through omp with full Bash/file access and Keypal host tools.
- **Immediate error recovery**: Services use `service-monitor.sh` (crash → omp auto-repair), bot uses `guardian.sh`, scheduled tasks use `watchdog.sh --fix`.
- **Test before deploy**: System prompt requires testing prototypes and scheduled tasks before deployment.

## Project Structure

```
keypal/
├── Makefile                                 # setup, run, bg-run, stop, status, etc.
├── pyproject.toml
├── uv.lock
├── .omp/AGENTS.md
├── .env.example
├── src/
│   └── keypal/
│       ├── __init__.py
│       ├── __main__.py                      # Entry point (argparse --channel)
│       ├── config.py                        # Settings (pydantic-settings, .env)
│       ├── channels/
│       │   └── telegram/
│       │       ├── __init__.py              # chat_service instance (TG-specific)
│       │       ├── prompt.py                # Telegram system prompt
│       │       ├── auth.py                  # User whitelist filter
│       │       ├── app.py                   # PTB Application + setMyCommands
│       │       └── handlers/
│       │           ├── __init__.py          # Register all handlers
│       │           ├── commands.py          # /start /help /reset /usage
│       │           ├── services.py          # /services + inline keyboard
│       │           ├── schedules.py         # /schedules + inline keyboard
│       │           └── messages.py          # Text, photo, document handlers + streaming
│       └── services/
│           ├── queue.py                     # Per-user async message queue
│           ├── omp_chat.py                  # OmpChatService (RPC, streaming, host tools)
│           └── omp_rpc.py                   # omp RPC subprocess protocol
├── tests/
│
├── ~/.keypal/scripts/                       # Operational scripts (JSON output)
│   ├── init.sh                              # Pre-flight checks + auto-fix
│   ├── cleanup.sh                           # Log rotation + upload cleanup (daily cron)
│   ├── healthcheck.sh                       # Service health check (manual)
│   ├── guardian.sh                          # Bot process guardian (auto-restart + auto-repair)
│   ├── service-monitor.sh                   # Service process monitor (crash → omp fix)
│   ├── watchdog.sh                          # Task wrapper (failure → notify + diagnose + fix)
│   ├── deploy-prototype.sh                  # Deploy prototype via service-monitor
│   ├── stop-service.sh / clear-service.sh   # Service lifecycle
│   ├── list-services.sh                     # List running services
│   ├── create-schedule.sh                   # Create cron schedule
│   ├── pause/resume/update/clear-schedule.sh
│   └── list-schedules.sh                    # List scheduled tasks
```

## Development

### Prerequisites

- Python 3.12+
- uv
- A Telegram Bot Token (from [@BotFather](https://t.me/BotFather))

### Setup

```bash
make setup          # Installs deps and runs pre-flight checks
cp .env.example .env  # Fill in tokens
```

To enable the LINE channel, install the `line` extras (pulls in pycryptodome / pynacl / httpx for the bundled `linepy` module):

```bash
uv sync --extra line
```

### Running

```bash
make run            # Foreground
make bg-run         # Background with guardian (auto-restart + auto-repair)
make stop           # Stop background bot
make status         # Check status
```

### Testing

```bash
make test
make lint
```

## Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `TG_BOT_TOKEN` | Yes | — | Telegram bot token |
| `OMP_BIN` | No | `omp` | omp executable |
| `OMP_MODEL` | No | — | omp model (empty = omp's configured default; set the DeepSeek selector here) |
| `OMP_THINKING` | No | — | omp thinking level (`off`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`) |
| `OMP_APPROVAL_MODE` | No | `always-ask` | omp tool approval mode override |
| `DEEPSEEK_API_KEY` | For cloud | — | Direct DeepSeek API key; also used by triage/rhythm |
| `DEEPSEEK_BASE_URL` | No | `https://api.deepseek.com` | DeepSeek official OpenAI-compatible endpoint |
| `ALLOWED_TG_USERS` | No | — | Comma-separated Telegram user IDs (empty = allow all). First ID used for notifications. |
| `ENABLE_GIT` | No | `false` | Enable `/git` command and auto-commit |
| `LOG_LEVEL` | No | `INFO` | Logging level |
| `PUBLIC_DOMAIN` | No | — | Public domain used in generated links/prototypes |
| `ENABLE_LINE` | No | `false` | Start the LINE channel alongside Telegram |
| `ENABLE_LINE_SQUARE` | No | `false` | Also listen to Square (OpenChat) events |
| `LINE_EMAIL` | If `ENABLE_LINE` | — | LINE account email |
| `LINE_PASSWORD` | If `ENABLE_LINE` | — | LINE account password |
| `LINE_PINCODE` | No | — | Fixed 6-digit pincode for email login (empty = random each login) |
| `LINE_RESET_STORAGE_ON_START` | No | `false` | Clear the LINE session file on every process start (forces re-authentication) |
| `LINE_BOT_NAME` | No | `香草` | Persona name used in the LINE system prompt |
| `LINE_IMAGE_DIR` | No | `assets/whale_png` | Project-relative reaction images; filenames describe when to use them |
| `ALLOWED_LINE_USERS` | No | — | Comma-separated LINE MIDs (empty = allow all, with warning) |
| `PROFILE_BOT_ROLE` | No | `個人助理` | Global role line used by auto-generated chat profiles |
| `PROFILE_LANGUAGE` | No | `繁體中文` | Language line used by auto-generated chat profiles |
| `PROFILE_POLICY_DM` | No | `always` | Default participation policy for DMs |
| `PROFILE_POLICY_GROUP` | No | `balanced` | Default participation policy for groups/rooms |
| `PROFILE_POLICY_SQUARE` | No | `balanced` | Default participation policy for Squares/threads |
| `PROFILE_SUMMARY_MAX_CHARS` | No | `300` | Max characters for an AI-maintained chat summary |
| `PROFILE_EPOCH_MESSAGES` | No | `30` | Messages between allowed profile summary updates |
| `TRIAGE_ENABLED` | No | `false` | Enable the persona-aware reply gate for non-direct group/Square messages |
| `TRIAGE_BASE_URL` | No | `https://api.deepseek.com` | OpenAI-compatible base URL for triage |
| `TRIAGE_API_KEY` | No | — | Empty = use `DEEPSEEK_API_KEY` |
| `TRIAGE_MODEL` | No | `deepseek-flash` | Triage model alias |
| `TRIAGE_TIMEOUT_SECONDS` | No | `10` | Triage request timeout |
| `TRIAGE_MAX_TOKENS` | No | `4` | Triage output cap (true/false only) |
| `TRIAGE_TEMPERATURE` | No | `0` | Triage temperature |
| `TRIAGE_DISABLE_THINKING` | No | `true` | Send `thinking: disabled` for DeepSeek |
| `TRIAGE_MAX_CALLS_PER_MINUTE` | No | `12` | Per-chat triage budget |
| `TRIAGE_COOLDOWN_SECONDS` | No | `0` | Quiet period after a positive decision; `0` judges every message |
| `TRIAGE_RECENT_FULL` | No | `4` | Most recent messages included verbatim in the triage prompt |
| `TRIAGE_RECENT_COMPACT` | No | `8` | Older messages included as short snippets in the triage prompt |
| `RHYTHM_ENABLED` | No | `true` | Generate one daily life rhythm and inject it into prompts |
| `RHYTHM_TIMEZONE` | No | `Asia/Taipei` | Local timezone used for the daily date and current time |
| `RHYTHM_DAYS_TO_KEEP` | No | `7` | Number of daily rhythms retained |
| `RHYTHM_DRAMA_PERCENT` | No | `20` | Deterministic chance (0–100) that a day gets one notable event |
| `RHYTHM_BASE_URL` | No | — | Rhythm endpoint; empty = `TRIAGE_BASE_URL` |
| `RHYTHM_API_KEY` | No | — | Rhythm key; empty = `TRIAGE_API_KEY` |
| `RHYTHM_MODEL` | No | — | Rhythm model; empty = `TRIAGE_MODEL` |
| `RHYTHM_TIMEOUT_SECONDS` | No | `20` | Rhythm generation timeout |
| `RHYTHM_MAX_TOKENS` | No | `800` | Rhythm JSON output cap |
| `RHYTHM_TEMPERATURE` | No | `0.9` | Rhythm generation temperature |
| `RHYTHM_DISABLE_THINKING` | No | `true` | Send `thinking: disabled` for DeepSeek |
| `EMOTION_ENABLED` | No | `true` | Track and inject emotional state |
| `EMOTION_VALENCE_TAU_HOURS` | No | `3` | Mood decay time toward the daily baseline |
| `EMOTION_ENERGY_TAU_HOURS` | No | `6` | Energy decay time |
| `EMOTION_PATIENCE_TAU_MINUTES` | No | `45` | Per-chat patience decay time |
| `EMOTION_WARMTH_TAU_HOURS` | No | `24` | Per-chat warmth decay time |
| `LINE_ENABLE_BASHKIT` | No | `false` | Enable the sandboxed bashkit tool for LINE |
| `LINE_BASHKIT_DMS_ONLY` | No | `true` | Refuse bashkit in groups/rooms/Squares |
| `LINE_BASHKIT_ALLOW_SQUARE` | No | `false` | With `DMS_ONLY`, allow bashkit in Square chats |
| `LINE_BASHKIT_RATE_LIMIT` | No | `10` | Max bashkit calls per user per minute |
| `LINE_ALLOWED_TOOLS` | No | `WebSearch,WebFetch` | Comma-separated built-in tool allowlist for LINE. Default locks the channel to web search / fetch only (no Bash/Read/Write) since LINE groups expose the bot to non-owner users. Set to empty string to lift the restriction. LINE host tools are registered separately. |

### Model credentials

Keypal does not call the model directly, so its `Settings` does not read API
keys. omp resolves provider credentials from its own auth store
(`omp auth` / `omp login`) first, or from the project `.env` as a fallback.

For a cloud deployment using DeepSeek's official API:

```dotenv
OMP_MODEL=deepseek/deepseek-flash
DEEPSEEK_API_KEY=your-key
DEEPSEEK_BASE_URL=https://api.deepseek.com
```

`deepseek/deepseek-flash` is OMP's direct DeepSeek provider; its official base
URL is `https://api.deepseek.com`. For a custom endpoint, use OMP's
`models.yml` provider override instead of a `.env` URL. Keypal ignores the
DeepSeek variables; omp reads them.

## Conventions

- Use `async`/`await` everywhere — no blocking I/O in the event loop.
- Type hints on all function signatures.
- Use `pydantic-settings` for configuration; never hardcode secrets.
- Keep handlers thin: extract logic into services.
- Channel-specific code stays in `channels/<platform>/`, services are platform-agnostic.
- System prompts live in `channels/<platform>/prompt.py`.
- All operational scripts output JSON for programmatic consumption.
- Commit messages in English, imperative mood.
- Code comments in English.
