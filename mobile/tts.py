"""Аудио-штурман: озвучивание статуса гонки (flet_tts / flutter_tts).

Пока локальное нативное расширение не собрано в APK, классы безопасно
молчат (speak() возвращает False, ничего не падает).
"""
from __future__ import annotations

import os
from typing import Optional

import flet as ft

__all__ = ["Tts", "Announcer"]


@ft.control("Tts")
class Tts(ft.Service):
    """Python-сторона локального расширения flet_tts (flutter_tts)."""

    async def speak(self, text: str) -> bool:
        try:
            r = await self._invoke_method("speak", {"text": text})
            return bool(r)
        except Exception:
            return False


class Announcer:
    """Озвучка фраз; молчит, если нативное расширение недоступно."""

    def __init__(self, page: Optional[ft.Page] = None) -> None:
        self._svc: Optional[Tts] = None
        self.last_text = ""
        if (
            page is not None
            and os.environ.get("RIDEFOLIO_AUTOTEST") != "1"
            and os.environ.get("TREKER_AUTOTEST") != "1"
        ):
            try:
                self._svc = Tts()
                page.services.append(self._svc)
            except Exception:
                self._svc = None

    @property
    def available(self) -> bool:
        return self._svc is not None

    async def say(self, text: str) -> bool:
        self.last_text = text
        if self._svc is None:
            return False
        try:
            return await self._svc.speak(text)
        except Exception:
            return False