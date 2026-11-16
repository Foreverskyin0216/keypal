from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    tg_bot_token: str
    claude_model: str = "sonnet"  # Default model for all channels
    tg_claude_model: str = ""  # Override model for Telegram (empty = use default)
    harness: str = "claude"  # Agent runtime: "claude" (Claude Agent SDK) or "omp"
    omp_bin: str = "omp"  # omp executable
    omp_model: str = ""  # Empty = omp's configured/default model
    omp_thinking: str = ""  # off/minimal/low/medium/high/xhigh/max (empty = omp default)
    omp_approval_mode: str = "always-ask"  # omp tools.approvalMode override
    line_claude_model: str = ""  # Model for LINE text turns (empty = sonnet, the per-channel default)
    line_image_claude_model: str = ""  # Model for LINE turns with image attachments (empty = sonnet)
    allowed_tg_users: str = ""  # Comma-separated Telegram user IDs, empty = allow all
    enable_git: bool = False  # Enable /git command and auto-commit
    log_level: str = "INFO"
    public_domain: str = ""
    enable_line: bool = False
    enable_line_square: bool = False  # Listen to Square (OpenChat) events too
    line_email: str = ""
    line_password: str = ""
    line_bot_name: str = "香草"  # Persona name used in the LINE system prompt
    line_image_dir: str = "~/Downloads/whale_png"  # Local reaction images; filenames describe when to use them
    allowed_line_users: str = ""  # Comma-separated LINE MIDs, empty = allow all
    # Global profile defaults. Per-chat profiles are auto-generated from chat
    # metadata; these values only supply the role, language, policy, and
    # summary cadence. No per-chat profile files are required.
    profile_bot_role: str = "個人助理"
    profile_language: str = "繁體中文"
    profile_policy_dm: str = "always"
    profile_policy_group: str = "balanced"
    profile_policy_square: str = "balanced"
    profile_summary_max_chars: int = 300
    profile_epoch_messages: int = 30
    # Staged reply gate. When enabled, non-direct group/Square messages are
    # classified by a cheap DeepSeek-compatible model before the main agent.
    # If no API key is configured, triage is disabled and strict mention/reply
    # behavior remains.
    triage_enabled: bool = False
    triage_base_url: str = "https://api.deepseek.com"
    triage_api_key: str = ""
    triage_model: str = "deepseek-flash"
    triage_timeout_seconds: float = 10.0
    triage_max_tokens: int = 4
    triage_temperature: float = 0.0
    triage_disable_thinking: bool = True
    triage_max_calls_per_minute: int = 12
    triage_cooldown_seconds: int = 30
    triage_recent_messages: int = 20
    # Daily life rhythm. Generated once per local day, then injected as a
    # stable block. Uses the triage endpoint/key when rhythm-specific values
    # are empty; falls back to a local timeline if no key is configured.
    rhythm_enabled: bool = True
    rhythm_timezone: str = "Asia/Taipei"
    rhythm_days_to_keep: int = 7
    rhythm_drama_percent: int = 20
    rhythm_base_url: str = ""
    rhythm_api_key: str = ""
    rhythm_model: str = ""
    rhythm_timeout_seconds: float = 20.0
    rhythm_max_tokens: int = 800
    rhythm_temperature: float = 0.9
    rhythm_disable_thinking: bool = True
    # Emotional state. This only tracks values and decay; how each state is
    # expressed is intentionally left to the channel system prompt.
    emotion_enabled: bool = True
    emotion_valence_tau_hours: float = 3.0
    emotion_energy_tau_hours: float = 6.0
    emotion_patience_tau_minutes: float = 45.0
    emotion_warmth_tau_hours: float = 24.0
    line_enable_bashkit: bool = False  # Opt-in sandboxed bashkit tool for LINE
    line_bashkit_dms_only: bool = True  # Refuse bashkit in groups/rooms/Squares
    line_bashkit_rate_limit: int = 10  # Max bashkit calls per user per minute
    # Comma-separated tool names the LINE channel is permitted to use.
    # Default locks the channel to web search / fetch only — group members are
    # not the bot owner, so granting Bash/Read/Write etc. would expose the host.
    # Set to empty string to disable the allowlist (full SDK default toolset).
    line_allowed_tools: str = (
        "WebSearch,WebFetch,"
        "mcp__keypal_line__react_to_message,"
        "mcp__keypal_line__send_whale_image,"
        "mcp__keypal_line__create_note,"
        "mcp__keypal_line__list_notes,"
        "mcp__keypal_line__read_note,"
        "mcp__keypal_line__react_note,"
        "mcp__keypal_line__delete_note,"
        "mcp__keypal_line__list_chat_members,"
        "mcp__keypal_line__update_chat_profile,"
        "mcp__keypal_line__update_emotion,"
        "mcp__keypal_line__open_thread_on_message"
    )

    @property
    def allowed_tg_user_ids(self) -> set[int]:
        if not self.allowed_tg_users.strip():
            return set()
        return {int(uid.strip()) for uid in self.allowed_tg_users.split(",") if uid.strip()}

    @property
    def allowed_line_user_mids(self) -> set[str]:
        if not self.allowed_line_users.strip():
            return set()
        return {mid.strip() for mid in self.allowed_line_users.split(",") if mid.strip()}

    @property
    def line_allowed_tool_list(self) -> list[str] | None:
        """Return the LINE tool allowlist, or None when no restriction is configured."""
        if not self.line_allowed_tools.strip():
            return None
        return [t.strip() for t in self.line_allowed_tools.split(",") if t.strip()]

    @property
    def rhythm_effective_api_key(self) -> str:
        return self.rhythm_api_key or self.triage_api_key

    @property
    def rhythm_effective_base_url(self) -> str:
        return self.rhythm_base_url or self.triage_base_url

    @property
    def rhythm_effective_model(self) -> str:
        return self.rhythm_model or self.triage_model


settings = Settings()  # type: ignore[call-arg]
