from keypal.channels.telegram.prompt import GIT_PROMPT_ADDON, TELEGRAM_SYSTEM_PROMPT, load_output_style
from keypal.config import settings
from keypal.services.factory import create_chat_service
from keypal.tools.message_tools import SEND_FILE_PROMPT_ADDON, SEND_MESSAGE_PROMPT_ADDON
from keypal.tools.schedule_tools import SCHEDULE_PROMPT_ADDON

_prompt = TELEGRAM_SYSTEM_PROMPT
if settings.enable_git:
    _prompt += GIT_PROMPT_ADDON
_prompt += SCHEDULE_PROMPT_ADDON
_prompt += SEND_MESSAGE_PROMPT_ADDON
_prompt += SEND_FILE_PROMPT_ADDON

_style = load_output_style()
if _style:
    _prompt += "\n\n## Output Style\n" + _style

chat_service = create_chat_service(
    system_prompt=_prompt,
    session_prefix="tg",
    model=settings.tg_claude_model,
    enable_file_send=True,
)

_bot = None


def set_bot(bot) -> None:
    global _bot
    _bot = bot


def get_bot():
    return _bot
