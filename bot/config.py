import os
from dataclasses import dataclass, field
from datetime import time

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "ha", "on")


def _time(name: str, default: str) -> time:
    raw = (os.getenv(name) or default).strip()
    h, m = raw.split(":")
    return time(int(h), int(m))


def _instagram() -> str:
    url = (os.getenv("INSTAGRAM_URL") or "").strip()
    # Eski noto'g'ri yozilgan havola (Railway'da saqlanib qolgan bo'lishi mumkin) — to'g'risiga almashtiramiz
    if not url or "gayrativich" in url.lower():
        return "https://www.instagram.com/jasur_gayratovich_"
    return url


# Rasmiy manbalar: yangiliklar faqat shu domenlardan olinadi
OFFICIAL_DOMAINS = [
    "soliq.uz",
    "lex.uz",
    "mf.uz",
    "gov.uz",
    "president.uz",
    "my.gov.uz",
    "stat.uz",
    "cbu.uz",
    "customs.uz",
    "mehnat.uz",
    "economy.gov.uz",
    "parliament.gov.uz",
    "senat.uz",
]

# To'g'ridan-to'g'ri o'qiladigan sahifalar (yangiliklar ro'yxati). Xato bo'lsa e'tiborsiz qoldiriladi.
SOURCE_PAGES = [
    "https://soliq.uz/press/news",
    "https://soliq.uz/press/news?lang=uz",
    "https://lex.uz/uz/",
    "https://www.mf.uz/uz/news",
]


@dataclass
class Config:
    bot_token: str = field(default_factory=lambda: os.getenv("BOT_TOKEN", "").strip())
    channel_id: str = field(default_factory=lambda: os.getenv("CHANNEL_ID", "@Jasur_Gayratovich_Soliqmaslahati").strip())
    admin_username: str = field(default_factory=lambda: os.getenv("ADMIN_USERNAME", "").strip().lstrip("@"))
    admin_chat_id: str = field(default_factory=lambda: os.getenv("ADMIN_CHAT_ID", "").strip())

    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    text_model: str = field(default_factory=lambda: os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash").strip())
    # Sifat nazorati va yangilik tanlash uchun alohida model (bepul kunlik limit har model uchun alohida)
    qc_model: str = field(default_factory=lambda: os.getenv("GEMINI_QC_MODEL", "gemini-3.1-flash-lite").strip())
    # Limit tugasa navbatdagi bepul modellar
    fallback_models: list = field(default_factory=lambda: [m.strip() for m in os.getenv(
        "GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.5-flash").split(",") if m.strip()])
    # Google qidiruvi pullik (bepul limit 0) — sukut bo'yicha o'chiq, rasmiy saytlar to'g'ridan-to'g'ri o'qiladi
    use_google_search: bool = field(default_factory=lambda: _bool("USE_GOOGLE_SEARCH", False))
    image_model: str = field(default_factory=lambda: os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image").strip())
    # auto = Gemini rasm (kvota bo'lsa), bo'lmasa bepul muqova; cover = faqat muqova; off = rasmsiz
    image_mode: str = field(default_factory=lambda: os.getenv("IMAGE_MODE", "cover").strip().lower())

    timezone: str = field(default_factory=lambda: os.getenv("TIMEZONE", "Asia/Tashkent").strip())
    review_time: time = field(default_factory=lambda: _time("REVIEW_TIME", "17:00"))
    publish_time: time = field(default_factory=lambda: _time("PUBLISH_TIME", "17:30"))
    auto_publish_if_no_answer: bool = field(default_factory=lambda: _bool("AUTO_PUBLISH_IF_NO_ANSWER", False))

    post_script: str = field(default_factory=lambda: os.getenv("POST_SCRIPT", "cyrillic").strip().lower())
    instagram_url: str = field(default_factory=lambda: _instagram())
    telegram_profile_url: str = field(default_factory=lambda: os.getenv("TELEGRAM_PROFILE_URL", "https://t.me/Jasur_Gayratovich").strip())

    db_path: str = field(default_factory=lambda: os.getenv("DB_PATH", "data/bot.sqlite3").strip())

    def validate(self) -> list[str]:
        problems = []
        if not self.bot_token:
            problems.append("BOT_TOKEN yo'q")
        if not self.gemini_api_key:
            problems.append("GEMINI_API_KEY yo'q")
        if not (self.admin_username or self.admin_chat_id):
            problems.append("ADMIN_USERNAME yoki ADMIN_CHAT_ID kerak")
        return problems
