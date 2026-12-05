"""Серверная фиксация хода голосового разговора (sideband) и контроль длительности.

Отдельный процесс (`manage.py run_voice_monitor`), не web: для каждой активной сессии с call_id
подключается к звонку провайдера по WebSocket (серверный ключ) и сохраняет расшифровки реплик.
Сессии, превысившие лимит времени, завершаются (hangup). Раз в час удаляет просроченные расшифровки.
"""
from __future__ import annotations

import asyncio
import logging

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.integrations import voiceai

from . import voice
from .models import VoiceSession

log = logging.getLogger(__name__)


async def watch(session_id, call_id):
    try:
        async with voiceai.client(async_=True).realtime.connect(call_id=call_id) as conn:
            async for event in conn:
                data = event.model_dump() if hasattr(event, "model_dump") else dict(event)
                await sync_to_async(voice.record_event)(session_id, data)
                if data.get("type") == "error":
                    log.warning("Realtime error event in session %s", session_id)
    except Exception as exc:  # noqa: BLE001 — разрыв/ошибка фиксируется, звонок завершается
        log.warning("Sideband for %s ended: %s", session_id, exc.__class__.__name__)
    await sync_to_async(_capture_done)(session_id)


def _capture_done(session_id):
    VoiceSession.objects.filter(pk=session_id).update(capture_done=True)


def _active():
    return list(VoiceSession.objects.filter(status=VoiceSession.Status.ACTIVE).exclude(provider_call_id="")
                .values_list("pk", "provider_call_id"))


def _timeouts():
    for session in voice.expired_active():
        voice.end(session, reason=VoiceSession.EndReason.TIMEOUT)


async def run(stop_after=None):
    tasks, last_purge, started = {}, None, timezone.now()
    while True:
        await sync_to_async(_timeouts)()
        for pk, call_id in await sync_to_async(_active)():
            if pk not in tasks:
                tasks[pk] = asyncio.create_task(watch(pk, call_id))
        for pk in [k for k, t in tasks.items() if t.done()]:
            tasks.pop(pk)
        if last_purge is None or (timezone.now() - last_purge).total_seconds() > 3600:
            await sync_to_async(voice.purge)()
            last_purge = timezone.now()
        if stop_after and (timezone.now() - started).total_seconds() > stop_after:
            return
        await asyncio.sleep(2)
