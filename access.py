"""Проверка доступа: пользоваться ботом могут только участники целевого канала/чата."""

import logging
import os
import time

log = logging.getLogger("access")

# (chat_id, user_id) -> (monotonic_time, allowed)
_cache: dict[tuple[str, int], tuple[float, bool]] = {}


def _cache_ttl() -> float:
    try:
        return max(0.0, float(os.environ.get("ACCESS_CACHE_TTL", "300")))
    except (TypeError, ValueError):
        return 300.0


def chat_member_allowed(member) -> bool:
    """Разрешаем владельца, администратора и обычного участника канала/чата."""
    status = getattr(member, "status", "")
    if status in ("creator", "administrator", "member"):
        return True
    # Ограниченный участник тоже может быть участником чата.
    return status == "restricted" and bool(getattr(member, "is_member", False))


async def is_user_allowed(bot, chat_id, user_id: int) -> bool:
    """Проверяет через Telegram, что пользователь состоит в целевом чате/канале."""
    if not chat_id or not user_id:
        return False

    key = (str(chat_id), int(user_id))
    ttl = _cache_ttl()
    now = time.monotonic()
    if ttl > 0:
        cached = _cache.get(key)
        if cached and now - cached[0] < ttl:
            return cached[1]

    try:
        member = await bot.get_chat_member(chat_id, user_id)
        allowed = chat_member_allowed(member)
    except Exception as e:
        log.warning(
            "Не удалось проверить доступ пользователя %s в чате %s: %s",
            user_id,
            chat_id,
            e,
        )
        allowed = False

    if ttl > 0:
        if len(_cache) > 2048:
            _cache.clear()
        _cache[key] = (now, allowed)
    return allowed
