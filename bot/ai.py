"""Gemini API bilan ishlash uchun yupqa qatlam."""
import asyncio
import json
import logging
import re
from typing import Any, Optional

from google import genai
from google.genai import types

log = logging.getLogger(__name__)


class QuotaError(RuntimeError):
    pass


class Gemini:
    def __init__(self, api_key: str, text_model: str, image_model: str, fallback_models: list | None = None):
        # SDK ichidagi uzoq qayta urinishlarni o'chiramiz va vaqt chegarasini qo'yamiz (o'zimiz boshqaramiz)
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=120_000, retry_options=types.HttpRetryOptions(attempts=1)),
        )
        self.text_model = text_model
        self.image_model = image_model
        self.fallback_models = fallback_models or []
        self.calls = 0  # nechta so'rov yuborildi (log uchun)

    async def text(
        self,
        prompt: str,
        system: Optional[str] = None,
        search: bool = False,
        url_context: bool = False,
        temperature: float = 0.7,
        retries: int = 2,
        model: Optional[str] = None,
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
        chain = [model or self.text_model] + [m for m in self.fallback_models if m != (model or self.text_model)]
        last_err: Exception | None = None
        for m in chain:
            for attempt in range(retries):
                try:
                    self.calls += 1
                    resp = await asyncio.wait_for(
                        self.client.aio.models.generate_content(model=m, contents=prompt, config=cfg), 150
                    )
                    return (resp.text or "").strip(), _grounding_sources(resp)
                except Exception as e:
                    last_err = e
                    msg = str(e)
                    log.warning("Gemini %s error (attempt %s): %s", m, attempt + 1, msg[:300])
                    if any(k in msg for k in ("429", "RESOURCE_EXHAUSTED", "404", "NOT_FOUND", "503", "UNAVAILABLE")) \
                            or isinstance(e, asyncio.TimeoutError):
                        break  # bu modelda limit tugagan / yo'q — keyingi modelga o'tamiz
                    await asyncio.sleep(5 * (attempt + 1))
        if last_err and ("429" in str(last_err) or "RESOURCE_EXHAUSTED" in str(last_err)):
            raise QuotaError("Gemini bepul kunlik limiti tugadi")
        raise RuntimeError(f"Gemini javob bermadi: {str(last_err)[:200]}")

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
