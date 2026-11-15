from keypal.channels.telegram.prompt import GIT_PROMPT_ADDON, TELEGRAM_SYSTEM_PROMPT, load_output_style
from keypal.config import settings
from keypal.services.factory import create_chat_service

_prompt = TELEGRAM_SYSTEM_PROMPT
if settings.enable_git:
    _prompt += GIT_PROMPT_ADDON

_style = load_output_style()
if _style:
    _prompt += "\n\n## Output Style\n" + _style

chat_service = create_chat_service(system_prompt=_prompt, session_prefix="tg", model=settings.tg_claude_model)
