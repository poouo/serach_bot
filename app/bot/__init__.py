"""Telegram bot package (python-telegram-bot based public channel search bot)."""

from .i18n import t
from .service import BotService

__all__ = ["BotService", "t"]
