"""1) qidirish, 2) tanlash va yozish, 3) sifat nazorati."""
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from . import formatting as fmt
from .ai import Gemini, QuotaError
from .cover import make_cover
from .config import OFFICIAL_DOMAINS, SOURCE_PAGES, Config
from .storage import Storage

log = logging.getLogger(__name__)

STYLE_PATH = Path(__file__).resolve().parent.parent / "prompts" / "style.md"
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; SoliqNewsBot/1.0)"}
MAX_WRITE_ATTEMPTS = 2
MAX_CANDIDATES_TRIED = 2


@dataclass
class Draft:
    post_html: str  # footer bilan birga, tayyor
    news: dict
    image_path: Optional[str] = None
    qc_notes: list[str] = field(default_factory=list)


def is_official(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in OFFICIAL_DOMAINS)


def first_line(body: str) -> str:
    for line in fmt.visible_text(body).split("\n"):
        if line.strip():
            return line.strip()
    return ""


def style_guide() -> str:
    try:
        return STYLE_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def script_rule(script: str) -> str:
    if script == "latin":
        return "Postni o'zbek tilida, LOTIN yozuvida yozing."
    return "Постни ўзбек тилида, КИРИЛЛ ёзувида ёзинг (лотин эмас)."


class Pipeline:
    def __init__(self, cfg: Config, store: Storage, ai: Gemini):
        self.cfg = cfg
        self.store = store
        self.ai = ai
        self.tz = ZoneInfo(cfg.timezone)

    def max_len(self) -> int:
        # Rasm bilan yuborilganda caption 1024 belgidan oshmasligi kerak (footer ~30 belgi)
        return 980 if self.cfg.image_mode != "off" else fmt.MAX_TEXT_LEN

    # ---------- yordamchi ----------
    async def _get(self, url: str, timeout: float = 20) -> Optional[httpx.Response]:
        try:
            async with httpx.AsyncClient(headers=HTTP_HEADERS, follow_redirects=True, timeout=timeout) as c:
                r = await c.get(url)
                if r.status_code < 400:
                    return r
        except Exception as e:
            log.info("fetch failed %s: %s", url, e)
        return None

    async def fetch_article_text(self, url: str, limit: int = 12000) -> str:
        r = await self._get(url)
        if not r:
            return ""
        soup = BeautifulSoup(r.text, "html.parser")
        for t in soup(["script", "style", "nav", "header", "footer", "form", "noscript"]):
            t.decompose()
        main = soup.find("article") or soup.find("main") or soup.body or soup
        text = re.sub(r"\n\s*\n+", "\n", main.get_text("\n", strip=True))
        return text[:limit]

    async def listing_links(self, report: Optional[dict] = None) -> list[dict]:
        """Rasmiy saytlarning yangiliklar sahifalaridan havolalar."""
        found: dict[str, str] = {}
        for page in SOURCE_PAGES:
            r = await self._get(page)
            if report is not None:
                report[page] = 0 if r else None
            if not r:
                continue
            before = len(found)
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.find_all("a", href=True):
                title = " ".join(a.get_text(" ", strip=True).split())
                if len(title) < 30:
                    continue
                url = urljoin(str(r.url), a["href"]).split("#")[0]
                if is_official(url) and url not in found:
                    found[url] = title
            if report is not None:
                report[page] = len(found) - before
        return [{"title": t, "url": u} for u, t in list(found.items())[:60]]

    async def _resolve(self, uri: str) -> Optional[str]:
        """Google grounding redirect havolasini haqiqiy manzilga aylantiradi."""
        r = await self._get(uri, timeout=15)
        return str(r.url) if r else None

    # ---------- 1. qidirish ----------
    async def search_candidates(self) -> list[dict]:
        today = datetime.now(self.tz).date()
        since = today - timedelta(days=7)
        links = await self.listing_links()
        used = self.store.used_titles()
        links_block = "\n".join(f"- {l['title']} — {l['url']}" for l in links) or "(yo'q)"
        used_block = "\n".join(f"- {t}" for t in used) or "(yo'q)"
        prompt = f"""Bugun {today.isoformat()}. Siz O'zbekiston soliq va buxgalteriya yangiliklarini kuzatuvchi tahlilchisiz.

Vazifa: {since.isoformat()} dan keyin e'lon qilingan, O'zbekistondagi soliq va buxgalteriya sohasidagi yangiliklar va o'zgarishlarni toping.
Faqat rasmiy manbalar: {", ".join(OFFICIAL_DOMAINS)}.
Ustuvorlik: soliq imtiyozlari, yengilliklar, stavkalar pasayishi, muddatlar uzaytirilishi, jarimalardan ozod qilish, tadbirkorlar uchun yangi qulayliklar. Keyin — muhim yangi tartiblar va hisobot o'zgarishlari.

Rasmiy saytlardan yig'ilgan havolalar (foydalanish mumkin):
{links_block}

Avval yozilgan mavzular (TAKRORLAMANG):
{used_block}

Javobni FAQAT JSON massiv ko'rinishida qaytaring (8 tagacha element), boshqa matnsiz:
[{{"title": "...", "url": "rasmiy saytdagi aniq maqola havolasi", "date": "YYYY-MM-DD", "summary": "2-3 gap, aniq raqamlar bilan", "category": "imtiyoz|yengillik|o'zgarish", "score": 1-10}}]
score — kanal o'quvchilari (tadbirkor, buxgalter) uchun qiziqarlilik va imtiyoz/yengillikka aloqadorlik bahosi."""
        searched = self.cfg.use_google_search
        if not searched and not links:
            raise RuntimeError("Rasmiy saytlardan (soliq.uz, lex.uz, mf.uz) yangiliklar ro'yxatini o'qib bo'lmadi. /sources bilan tekshiring.")
        if searched:
            try:
                items, sources = await self.ai.json(prompt, search=True, temperature=0.3, retries=1)
            except Exception as e:
                if not links:
                    raise
                log.warning("google_search unavailable, falling back to listing links: %s", e)
                searched = False
        if not searched:
            prompt += "\n\nMUHIM: FAQAT yuqoridagi ro'yxatdagi havolalardan tanlang, url ni aynan ko'chiring. Sanasi noma'lum bo'lsa, eng yangi ko'ringanlarini tanlang."
            items, sources = await self.ai.json(prompt, temperature=0.3, model=self.cfg.qc_model)
        allowed = {l["url"] for l in links}
        if isinstance(items, dict):
            items = items.get("items") or items.get("news") or [items]

        # Grounding manbalarini haqiqiy havolaga aylantiramiz (faqat tekshirish uchun)
        grounded = set()
        for s in sources[:15]:
            real = await self._resolve(s["uri"])
            if real:
                grounded.add(real.split("#")[0].rstrip("/"))

        out = []
        for it in items or []:
            url = (it.get("url") or "").strip()
            title = (it.get("title") or "").strip()
            if not url or not title or not is_official(url) or self.store.is_used(url):
                continue
            if not searched and url not in allowed:
                continue
            it["grounded"] = url.rstrip("/") in grounded
            out.append(it)
        out.sort(key=lambda x: (x.get("grounded", False), float(x.get("score") or 0)), reverse=True)
        log.info("candidates: %s", [(c["title"], c.get("score")) for c in out])
        return out

    # ---------- 2. yozish ----------
    async def write_post(self, news: dict, article: str, feedback: Optional[list[str]] = None,
                         previous: Optional[str] = None, admin_note: Optional[str] = None) -> str:
        system = (
            "Siz tajribali soliq maslahatchisi va Telegram kanal muallifisiz. "
            "Faqat berilgan manbadagi faktlarga tayanasiz, hech narsani o'ylab topmaysiz.\n\n"
            "Uslub qo'llanmasi:\n" + style_guide()
        )
        parts = [
            script_rule(self.cfg.post_script),
            "Format: Telegram HTML. Faqat <b>, <i>, <u>, <a href> teglaridan foydalaning. Markdown, jadval, hashtag yo'q. "
            "Instagram/Telegram havolalarini yozmang — ular avtomatik qo'shiladi.",
            f"Yangilik: {news.get('title')}\nSana: {news.get('date')}\nHavola: {news.get('url')}\nQisqacha: {news.get('summary')}",
        ]
        if article:
            parts.append("Manba matni (faktlar uchun yagona asos):\n" + article)
        else:
            parts.append("Manba matnini havola orqali o'qing.")
        if previous:
            parts.append("Avvalgi variant:\n" + previous)
        if feedback:
            parts.append("Sifat nazorati topgan kamchiliklar — ularni albatta tuzating:\n- " + "\n- ".join(feedback))
        if admin_note:
            parts.append("Kanal egasining tahrir bo'yicha ko'rsatmasi (ustuvor):\n" + admin_note)
        elif previous and not feedback:
            parts.append("Kanal egasi qayta yozishni so'radi: boshqacha sarlavha va tuzilish bilan, yanada qiziqarli va aniqroq yozing.")
        parts.append("Faqat tayyor post matnini qaytaring.")
        raw, _ = await self.ai.text("\n\n".join(parts), system=system, url_context=not article, temperature=0.8)
        return fmt.sanitize(raw)

    # ---------- 3. sifat nazorati ----------
    async def quality_check(self, body_html: str, news: dict, article: str) -> list[str]:
        issues = fmt.program_checks(body_html, self.cfg.post_script, self.max_len())
        prompt = f"""Siz qattiq muharrir va soliq bo'yicha ekspertsiz. Quyidagi Telegram postini tekshiring.

Mezonlar:
1. Faktlar manbaga to'liq mos (raqamlar, sanalar, stavkalar, hujjat raqamlari). Manbada yo'q fakt — xato.
2. Mavzu soliq/buxgalteriyaga oid va o'quvchi uchun foydali; imtiyoz/yengillik bo'lsa aniq ko'rsatilgan.
3. Uslub qo'llanmasiga mos (savol-javob shakli, maslahatchi izohi, manba havolasi) ({news.get('url')}).
4. Til: {"kirill" if self.cfg.post_script != "latin" else "lotin"} yozuvidagi to'g'ri o'zbek tili, imlo va grammatik xatolarsiz.
5. Jadval yo'q, ortiqcha gaplar yo'q, 650–950 belgi atrofida.

Uslub qo'llanmasi:
{style_guide()}

Manba: {news.get('title')} — {news.get('url')}
Manba matni:
{article or "(havolani o'qing)"}

Post:
{body_html}

FAQAT JSON qaytaring: {{"approved": true/false, "issues": ["aniq kamchilik 1", ...]}}
Kichik uslubiy injiqliklar uchun rad etmang; faqat jiddiy kamchiliklarni yozing."""
        try:
            res, _ = await self.ai.json(prompt, url_context=not article, temperature=0.1, model=self.cfg.qc_model)
            if not res.get("approved", False):
                issues.extend(str(i) for i in res.get("issues", []) if i)
                if not res.get("issues"):
                    issues.append("Muharrir postni rad etdi.")
        except QuotaError:
            raise
        except Exception as e:
            log.warning("QC parse error: %s", e)
            issues.append("Sifat nazorati javobini o'qib bo'lmadi.")
        return issues

    async def _write_with_qc(self, news: dict, article: str, previous: Optional[str] = None,
                             admin_note: Optional[str] = None) -> tuple[Optional[str], list[str]]:
        feedback: Optional[list[str]] = None
        body = previous
        last_issues: list[str] = []
        for attempt in range(MAX_WRITE_ATTEMPTS):
            body = await self.write_post(news, article, feedback=feedback, previous=body, admin_note=admin_note)
            last_issues = await self.quality_check(body, news, article)
            log.info("QC attempt %s: %s", attempt + 1, last_issues or "OK")
            if not last_issues:
                return body, []
            feedback = last_issues
        # Faqat dasturiy xatolar bo'lmasa — eng oxirgi variantni ogohlantirish bilan qaytaramiz
        hard = fmt.program_checks(body or "", self.cfg.post_script, self.max_len())
        if body and not hard:
            return body, last_issues
        return None, last_issues

    async def make_image(self, news: dict, body: str = "") -> Optional[str]:
        """IMAGE_MODE: auto = Gemini rasm, bo'lmasa bepul muqova; cover = faqat muqova; off = rasmsiz."""
        mode = self.cfg.image_mode
        if mode == "off":
            return None
        os.makedirs("data/images", exist_ok=True)
        path = f"data/images/{datetime.now(self.tz).strftime('%Y%m%d_%H%M%S')}.png"
        if mode == "auto":
            prompt = (
                "Professional, clean, modern flat illustration for a Telegram post about Uzbekistan tax news. "
                f"Topic: {news.get('title')}. {news.get('summary', '')} "
                "Business / accounting / tax relief theme, calm blue and green palette, 16:9. "
                "Absolutely no text, letters, numbers or logos in the image."
            )
            data = await self.ai.image(prompt)
            if data:
                with open(path, "wb") as f:
                    f.write(data)
                return path
        title = first_line(body) or news.get("title", "")
        try:
            return make_cover(title, path, handle=self.cfg.channel_id)
        except Exception as e:
            log.warning("cover failed: %s", e)
            return None

    def finalize(self, body: str) -> str:
        return fmt.with_footer(body, self.cfg.instagram_url, self.cfg.telegram_profile_url)

    # ---------- to'liq jarayon ----------
    async def generate(self, exclude_urls: Optional[set[str]] = None) -> Draft:
        candidates = await self.search_candidates()
        if exclude_urls:
            candidates = [c for c in candidates if c["url"] not in exclude_urls]
        if not candidates:
            raise RuntimeError("Rasmiy manbalarda mos yangilik topilmadi.")
        last_issues: list[str] = []
        for news in candidates[:MAX_CANDIDATES_TRIED]:
            article = await self.fetch_article_text(news["url"])
            body, issues = await self._write_with_qc(news, article)
            if body:
                news["article"] = article
                image = await self.make_image(news, body)
                return Draft(self.finalize(body), news, image, issues)
            last_issues = issues
        raise RuntimeError("Sifat nazoratidan o'tgan post chiqmadi: " + "; ".join(last_issues[:5]))

    async def revise(self, body_with_footer: str, news: dict, admin_note: Optional[str]) -> Draft:
        article = news.get("article") or await self.fetch_article_text(news["url"])
        previous = fmt.strip_footer_like(body_with_footer)
        body, issues = await self._write_with_qc(news, article, previous=previous, admin_note=admin_note)
        if not body:
            raise RuntimeError("Qayta yozilgan post sifat nazoratidan o'tmadi: " + "; ".join(issues[:5]))
        return Draft(self.finalize(body), news, None, issues)
