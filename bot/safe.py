import asyncio
import logging

from aiogram.exceptions import (
    AiogramError,
    TelegramEntityTooLarge,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)

log = logging.getLogger("bot.safe")


async def safe(call, *args, retries: int = 4, **kwargs):
    """Call a Bot API method with retries. Returns None instead of raising."""
    for attempt in range(retries):
        try:
            return await call(*args, **kwargs)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except (TelegramEntityTooLarge, FileNotFoundError) as e:
            log.warning("%s: %s", getattr(call, "__name__", call), e)
            return None
        except (TelegramNetworkError, TelegramServerError):
            await asyncio.sleep(2 ** attempt)
        except AiogramError as e:
            # blocked bot, "message is not modified", too-old callback, migrated group, etc. - retrying won't help
            harmless = "message is not modified" in str(e) or "query is too old" in str(e)
            log.log(logging.INFO if harmless else logging.WARNING, "%s: %s", getattr(call, "__name__", call), e)
            return None
    log.error("gave up after %s attempts: %s", retries, getattr(call, "__name__", call))
    return None
