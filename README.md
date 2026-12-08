# Keypal

A confidant who knows you deeply and helps you unconditionally — always.

Keypal is a personal AI assistant that lives in your favorite messaging app. Powered by [omp](https://github.com/can1357/oh-my-pi) with DeepSeek, it can hold conversations, build and deploy web apps, schedule tasks, manage host tools, and fix its own errors — all from a chat interface.

## Features

- **Chat** — Warm, context-aware conversations with streaming responses
- **Build & Deploy** — Describe what you want, Keypal writes the code and deploys it
- **Scheduled Tasks** — Automate recurring jobs with natural language
- **Host Tools** — Extend capabilities with channel-aware host tools
- **Self-Healing** — Auto-restarts on crash, auto-diagnoses and fixes errors
- **Self-Extending** — Creates new scripts and skills on its own, tracked in git
- **File & Image Support** — Send files/images to Keypal, receive files back
- **Multi-Channel** — Pluggable architecture for adding messaging platforms

## Quick Start

```bash
git clone https://github.com/Foreverskyin0216/keypal.git
cd keypal
cp .env.example .env   # Fill in your tokens
make setup             # Install deps + pre-flight checks
make run               # Start bot (foreground)
```

## Environment Variables

The canonical, always-up-to-date variable table lives in
[`.omp/AGENTS.md`](.omp/AGENTS.md#environment-variables); [`.env.example`](.env.example)
is the copy-paste template. This README keeps only the core variables and the
per-feature knobs most people need.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `TG_BOT_TOKEN` | Yes | — | Telegram bot token from [@BotFather](https://t.me/BotFather) |
| `OMP_BIN` | No | `omp` | omp executable |
| `OMP_MODEL` | No | — | omp model (empty = omp default; set the DeepSeek selector here) |
| `OMP_THINKING` | No | — | omp thinking level |
| `OMP_APPROVAL_MODE` | No | `always-ask` | omp tool approval mode |
| `ALLOWED_TG_USERS` | No | — | Comma-separated user IDs for access control (empty = allow all) |
| `ENABLE_GIT` | No | `false` | Enable `/git` command for commit/push management |
| `LOG_LEVEL` | No | `INFO` | Logging level |
| `PUBLIC_DOMAIN` | No | — | Public domain used in generated links/prototypes |

### LINE channel

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `ENABLE_LINE` | No | `false` | Start the LINE channel alongside Telegram |
| `ENABLE_LINE_SQUARE` | No | `false` | Also listen to Square (OpenChat) events |
| `LINE_EMAIL` | If LINE enabled | — | LINE account email |
| `LINE_PASSWORD` | If LINE enabled | — | LINE account password |
| `LINE_PINCODE` | No | — | Fixed 6-digit pincode (empty = random each login) |
| `LINE_RESET_STORAGE_ON_START` | No | `false` | Clear the LINE session file on every restart |
| `ALLOWED_LINE_USERS` | No | — | Comma-separated LINE MIDs (empty = allow all, with warning) |
| `LINE_BOT_NAME` | No | `香草` | Persona name in the LINE system prompt |
| `LINE_IMAGE_DIR` | No | `assets/whale_png` | Project-relative reaction images |
| `LINE_ALLOWED_TOOLS` | No | `WebSearch,WebFetch` | Built-in tool allowlist; empty = full OMP toolset |
| `LINE_ENABLE_BASHKIT` | No | `false` | Enable the sandboxed bashkit tool for LINE |
| `LINE_BASHKIT_DMS_ONLY` | No | `true` | Refuse bashkit in groups/rooms/Squares |
| `LINE_BASHKIT_ALLOW_SQUARE` | No | `false` | With `DMS_ONLY`, allow bashkit in Square chats |
| `LINE_BASHKIT_RATE_LIMIT` | No | `10` | Max bashkit calls per user per minute |

### Model credentials

Keypal does not call the model directly; omp resolves the provider key. For a
cloud deployment using DeepSeek's official API:

```dotenv
OMP_MODEL=deepseek/deepseek-flash
DEEPSEEK_API_KEY=your-key
DEEPSEEK_BASE_URL=https://api.deepseek.com
```

`deepseek/deepseek-flash` is OMP's direct DeepSeek provider. For a custom
endpoint, use OMP's `models.yml` provider override instead of a `.env` URL.
Keypal ignores these extra variables; omp reads them.

### Chat profiles

Every chat gets an auto-generated profile. You do **not** write per-chat
profiles; set only these global defaults:

| Variable | Default | Values / notes |
|----------|---------|----------------|
| `PROFILE_BOT_ROLE` | `個人助理` | Free text. Short role line used by the profile and triage prompt. |
| `PROFILE_LANGUAGE` | `繁體中文` | Free text. Language line in the profile. |
| `PROFILE_POLICY_DM` | `always` | `always` / `proactive` / `balanced` / `reserved`. |
| `PROFILE_POLICY_GROUP` | `balanced` | Same values. Applies to Talk groups and rooms. |
| `PROFILE_POLICY_SQUARE` | `balanced` | Same values. Applies to Squares and threads. |
| `PROFILE_SUMMARY_MAX_CHARS` | `300` | Maximum characters for the AI-maintained summary. |
| `PROFILE_EPOCH_MESSAGES` | `30` | Messages between summary updates after the first one. |

#### Policy values

| Value | Behavior |
|-------|----------|
| `always` | Every non-direct message invokes the main agent. Use with care. |
| `proactive` | Non-direct messages go through the persona-aware triage gate. |
| `balanced` | Non-direct messages go through the persona-aware triage gate. |
| `reserved` | Non-direct messages are ignored; only DMs reply automatically. |

Unknown policy values behave like `balanced`. Direct messages always bypass
the policy gate. There is no name/keyword shortcut: non-direct messages are
judged by the triage model using the full channel persona prompt.

#### Per-chat profile fields

These fields are derived automatically and are not user-editable:

| Field | Source / notes |
|-------|----------------|
| `chat_id` | DM partner MID, group/room MID, or Square chat MID. |
| `channel` | `line` today. |
| `chat_type` | `dm`, `group`, `room`, `square`, or `thread`. |
| `title` | Chat title when available. |
| `bot_role` | Global `PROFILE_BOT_ROLE`. |
| `language` | Global `PROFILE_LANGUAGE`. |
| `member_count` | Count only. Populated after `list_chat_members` is called. |
| `roster_digest` | Internal hash used to detect membership changes. Never rendered. |
| `summary` | AI-maintained via the `update_chat_profile` tool; bounded by `PROFILE_SUMMARY_MAX_CHARS`. |
| `version`, `messages_since_summary`, `updated_at` | Store metadata. |

Member names are **never** stored in the profile. This keeps the block a
constant size regardless of group size. Call `list_chat_members` when names
are needed.

Rendered profile block:

```text
[Chat profile]
channel: line
chat_type: group
bot_role: 個人助理
members: 127
policy: balanced
summary: 固定週末爬山；最近在討論合歡山路線。
```

### Persona-aware reply gate

Non-direct group/Square messages are classified by a cheap OpenAI-compatible
model before the main agent is invoked. The gate receives the channel's full
system prompt (persona, boundaries, and rules), the chat profile, and recent
context; there is no fixed name/keyword list.

| Variable | Default | Notes |
|----------|---------|-------|
| `TRIAGE_ENABLED` | `false` | Enable the persona-aware reply gate. |
| `TRIAGE_BASE_URL` | `https://api.deepseek.com` | OpenAI-compatible base URL. |
| `TRIAGE_API_KEY` | — | Empty = use `DEEPSEEK_API_KEY`. |
| `TRIAGE_MODEL` | `deepseek-flash` | Model alias used for the gate. |
| `TRIAGE_TIMEOUT_SECONDS` | `10` | Request timeout. |
| `TRIAGE_MAX_TOKENS` | `4` | Output cap; the gate only needs `true` or `false`. |
| `TRIAGE_TEMPERATURE` | `0` | Sampling temperature. |
| `TRIAGE_DISABLE_THINKING` | `true` | Sends `thinking: disabled` for DeepSeek. |
| `TRIAGE_MAX_CALLS_PER_MINUTE` | `12` | Per-chat triage budget. |
| `TRIAGE_COOLDOWN_SECONDS` | `0` | Quiet period after a positive decision; `0` judges every message. |
| `TRIAGE_RECENT_FULL` | `4` | Most recent messages included verbatim in the triage prompt. |
| `TRIAGE_RECENT_COMPACT` | `8` | Older messages included as short snippets in the triage prompt. |

Direct messages bypass the gate. If the gate is disabled or has no API key,
non-direct group messages stay silent.

### Daily rhythm

The bot can generate one daily life rhythm and inject it as a stable block.
It uses the triage endpoint/key by default; without a key it falls back to a
deterministic local timeline. `RHYTHM_DRAMA_PERCENT` controls how often a day
gets one notable event (0–100, deterministic per date).

| Variable | Default | Notes |
|----------|---------|-------|
| `RHYTHM_ENABLED` | `true` | Generate and inject one rhythm per local day. |
| `RHYTHM_TIMEZONE` | `Asia/Taipei` | Timezone for the daily date and `[Now: HH:MM]`. |
| `RHYTHM_DAYS_TO_KEEP` | `7` | Number of daily rhythms retained. |
| `RHYTHM_DRAMA_PERCENT` | `20` | Chance (0–100) that a day gets a notable event. |
| `RHYTHM_BASE_URL` | — | Rhythm endpoint; empty = `TRIAGE_BASE_URL`. |
| `RHYTHM_API_KEY` | — | Rhythm key; empty = `TRIAGE_API_KEY`. |
| `RHYTHM_MODEL` | — | Rhythm model; empty = `TRIAGE_MODEL`. |
| `RHYTHM_TIMEOUT_SECONDS` | `20` | Generation timeout. |
| `RHYTHM_MAX_TOKENS` | `800` | JSON output cap. |
| `RHYTHM_TEMPERATURE` | `0.9` | Generation temperature. |
| `RHYTHM_DISABLE_THINKING` | `true` | Send `thinking: disabled` for DeepSeek. |

Rendered block:

```text
[Today's rhythm]
date: 2026-11-15
weekday: Saturday
mood: calm
energy: medium
08:00 早餐與整理房間 (low)
10:30 採買與備料 (medium)
16:00 散步與喝咖啡 (high)
19:00 晚餐與散步 (high)
notes: 今天節奏和平常差不多。
(Let this shape your tone and availability; do not recite it unless asked.)
```

`[Now: HH:MM]` is appended separately after the stable blocks, so the daily
rhythm and chat profile can stay cached while the current time changes.

### Emotional state

The bot tracks a bounded emotional state and injects it as a neutral block.
**How each state is expressed is intentionally not implemented in code**; the
channel system prompt owns the behavior rules.

| Dimension | Scope | Meaning | Decay |
|-----------|-------|---------|-------|
| `valence` | Global | Overall mood (-1..1) | `EMOTION_VALENCE_TAU_HOURS` |
| `energy` | Global | Energy (0..1) | `EMOTION_ENERGY_TAU_HOURS` |
| `patience` | Per chat | Tolerance (0..1) | `EMOTION_PATIENCE_TAU_MINUTES` |
| `warmth` | Per chat | Closeness (0..1) | `EMOTION_WARMTH_TAU_HOURS` |

The daily rhythm supplies the baseline: `energy`, `availability`, and `mood`
map to the day's starting values. Values decay back toward that baseline.

The main agent can call `update_emotion` with one qualitative event:
`compliment`, `thanks`, `kindness`, `interesting`, `rudeness`,
`boundary_push`, or `apology`. The tool applies bounded deltas; the model does
not choose raw numbers.

| Variable | Default | Notes |
|----------|---------|-------|
| `EMOTION_ENABLED` | `true` | Track and inject the state block. |
| `EMOTION_VALENCE_TAU_HOURS` | `3` | Mood decay time. |
| `EMOTION_ENERGY_TAU_HOURS` | `6` | Energy decay time. |
| `EMOTION_PATIENCE_TAU_MINUTES` | `45` | Per-chat patience decay time. |
| `EMOTION_WARMTH_TAU_HOURS` | `24` | Per-chat warmth decay time. |

Rendered block:

```text
[Emotional state]
valence: 0.12
energy: 0.60
patience: 0.70
warmth: 0.50
```

The block is placed after the profile and recent messages, before
`[Now: HH:MM]`, so the stable prefix stays cacheable.

### Reaction images

The LINE bot can send one local reaction image when the moment clearly fits.
Images live in `LINE_IMAGE_DIR`; each filename is the usage description. The
prompt includes a `[Whale images]` catalog, and the model calls
`send_whale_image` with an exact name. There is no sticker tool and no URL
image tool.

| Variable | Default | Notes |
|----------|---------|-------|
| `LINE_IMAGE_DIR` | `assets/whale_png` | Folder of PNG/JPG/JPEG/WEBP reaction images. |

Only direct children of the folder are eligible; path traversal and files
over 5 MB are rejected.

### Chat notes

`create_note` creates a Note post in the current Talk group/room or Square.
DMs are not supported. The tool uses the timeline channel token and the same
`post/create.json` path as linejs. Text is capped at 2000 characters.

| Tool | Purpose |
|------|---------|
| `create_note` | Create a text Note post. |
| `list_notes` | List Note posts and find `post_id` values. |
| `read_note` | Read one Note post by `post_id`. |
| `react_note` | React with 1=love, 2=like, 3=haha, 4=wow, 5=sad. |
| `delete_note` | Delete one Note post by `post_id`; use only on explicit request. |

| Chat type | Note home |
|-----------|-----------|
| Talk group/room | `c...` / `r...` chat MID |
| Square | the Square MID (`s...`), resolved from the Square chat |
| DM | not supported |

### Mentions

The AI can mention a chat member by writing `@DisplayName` in its reply. The
LINE sender resolves the exact display name to the member MID and adds the
`MENTION` content metadata with UTF-16 offsets. It works for normal replies,
`send_message`, and scheduled messages/prompts. Use `list_chat_members` first
to get exact names; no mention is added unless the AI writes `@Name`.

## Commands

| Command | Description |
|---------|-------------|
| `/help` | Show available commands |
| `/services` | Manage hosted prototypes |
| `/schedules` | Manage scheduled tasks |
| `/git` | View pending commits & push (opt-in) |
| `/usage` | View token spending for current session |
| `/reset` | Start a fresh conversation |

## Makefile

```bash
make setup        # Install deps, run pre-flight checks
make run          # Start bot (foreground)
make bg-run       # Start bot (background, with auto-restart + auto-repair)
make stop         # Stop background bot
make status       # Show running status
make healthcheck  # Run service healthcheck
make test         # Run tests
make lint         # Run linter
make clean        # Stop all services + clear all schedules
```

## Architecture

```
Messaging Platform (Telegram, LINE, ...)
  |
  v
Channel Layer (auth, handlers, platform-specific UI)
  |
  v
Service Layer (platform-agnostic)
  ├── MessageQueue    Per-user ordering + concurrency control
  └── OmpChatService  omp RPC (streaming, host tools, sessions)
        |
        v
      Scripts & Skills (deploy, schedule, monitor, self-repair)
```

Each messaging platform gets its own channel module with a dedicated system prompt and chat service instance. Services are platform-agnostic — adding a new channel requires no changes to the service layer. OMP conversation sessions are stored under `~/.keypal/omp_sessions/` and resumed per chat after a restart.

## Self-Healing

- **Prototypes** crash → immediate detection → notify user → omp diagnoses and fixes → auto-restart
- **Scheduled tasks** fail → watchdog catches → omp auto-repairs
- **Bot** crashes → guardian detects → omp diagnoses → auto-restart

## Self-Extending

Scripts and skills live in the repo and are symlinked to `~/.keypal/`. When the bot's agent creates a new script or skill, it's written directly into the repo — tracked by git and portable across machines.

## Tech Stack

- Python 3.12+ / [uv](https://docs.astral.sh/uv/)
- [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) v22+
- [omp](https://github.com/can1357/oh-my-pi) with DeepSeek

## License

See [LICENSE](LICENSE).
