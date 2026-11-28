"""Gemini API bilan ishlash uchun yupqa qatlam."""
import asyncio
import json
import logging
import re
from typing import Any, Optional

from google import genai
from google.genai import types

log = logging.getLogger(__name__)


class Gemini:
    def __init__(self, api_key: str, text_model: str, image_model: str):
        self.client = genai.Client(api_key=api_key)
        self.text_model = text_model
        self.image_model = image_model

    async def text(
        self,
        prompt: str,
        system: Optional[str] = None,
        search: bool = False,
        url_context: bool = False,
        temperature: float = 0.7,
        retries: int = 3,
    ) -> tuple[str, list[dict]]:
        """Matn qaytaradi va (agar qidiruv yoqilgan bo'lsa) foydalanilgan manbalar ro'yxatini."""
        tools = []
        if search:
            tools.append(types.Tool(google_search=types.GoogleSearch()))
        if url_context:
            tools.append(types.Tool(url_context=types.UrlContext()))
        cfg = types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
            tools=tools or None,
        )
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                resp = await self.client.aio.models.generate_content(
                    model=self.text_model, contents=prompt, config=cfg
                )
                return (resp.text or "").strip(), _grounding_sources(resp)
            except Exception as e:  # tarmoq / limit xatolari
                last_err = e
                log.warning("Gemini text error (attempt %s): %s", attempt + 1, e)
                await asyncio.sleep(5 * (attempt + 1))
        raise RuntimeError(f"Gemini javob bermadi: {last_err}")

    async def json(self, prompt: str, system: Optional[str] = None, **kw) -> tuple[Any, list[dict]]:
        raw, sources = await self.text(prompt, system=system, **kw)
        return extract_json(raw), sources

    async def image(self, prompt: str) -> Optional[bytes]:
        try:
            resp = await self.client.aio.models.generate_content(
                model=self.image_model,
                contents=prompt,
                config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
            )
            for cand in resp.candidates or []:
                for part in (cand.content.parts if cand.content else []) or []:
                    if part.inline_data and part.inline_data.data:
                        return part.inline_data.data
        except Exception as e:
            log.warning("Gemini image error: %s", e)
        return None


def _grounding_sources(resp) -> list[dict]:
    out = []
    try:
        for cand in resp.candidates or []:
            gm = getattr(cand, "grounding_metadata", None)
            for ch in (getattr(gm, "grounding_chunks", None) or []):
                web = getattr(ch, "web", None)
                if web and web.uri:
                    out.append({"uri": web.uri, "title": web.title or ""})
    except Exception:
        pass
    return out


def extract_json(raw: str) -> Any:
    """Model javobidan JSON ni ajratib oladi (```json ...``` yoki oddiy matn ichida)."""
    if not raw:
        raise ValueError("bo'sh javob")
    m = re.search(r"```(?:json)?\s*(.+?)```", raw, re.S)
    if m:
        raw = m.group(1)
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    for open_c, close_c in (("[", "]"), ("{", "}")):
        s, e = raw.find(open_c), raw.rfind(close_c)
        if s != -1 and e > s:
            try:
                return json.loads(raw[s : e + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError(f"JSON topilmadi: {raw[:200]}")
