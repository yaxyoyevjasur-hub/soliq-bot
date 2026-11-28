import asyncio
import os
import tempfile

from bot import formatting as fmt
from bot.config import Config
from bot.pipeline import Pipeline, is_official
from bot.storage import Storage

CYR_BODY = (
    "<b>📢 ЯТТлар учун солиқ енгиллиги</b>\n\n"
    "2027 йил 1 январдан бошлаб якка тартибдаги тадбиркорлар учун айланмадан олинадиган солиқ ставкаси "
    "камайтирилади. Бу ўзгариш кичик бизнес вакилларига катта ёрдам беради.\n\n"
    "▪️ Ставка 4 фоиздан 2 фоизгача пасаяди.\n▪️ Ҳисобот топшириш муддати узайтирилади.\n"
    "▪️ Жарималар бир йилга бекор қилинади.\n\n"
    "💡 Амалда нима қилиш керак: ҳисоботларингизни янги ставка бўйича тайёрланг.\n\n"
    '📌 Манба: <a href="https://soliq.uz/press/news/1">soliq.uz</a>'
)


def test_sanitize_markdown_and_tags():
    out = fmt.sanitize("**Сарлавҳа**\n<script>x</script><p>Матн</p> [Манба](https://lex.uz/a)")
    assert "<b>Сарлавҳа</b>" in out
    assert "<script>" not in out
    assert '<a href="https://lex.uz/a">Манба</a>' in out


def test_sanitize_closes_tags_and_escapes():
    out = fmt.sanitize("<b>a < b & c")
    assert out == "<b>a &lt; b &amp; c</b>"


def test_table_detection():
    assert fmt.has_table("| a | b |\n|---|---|\n| 1 | 2 |")
    assert fmt.has_table("<table><tr><td>1</td></tr></table>")
    assert not fmt.has_table(CYR_BODY)


def test_footer_added_once():
    body = CYR_BODY + "\nInstagram: https://instagram.com/x"
    out = fmt.with_footer(body, "https://www.instagram.com/jasur_gayratovich_", "https://t.me/Jasur_Gayratovich")
    assert out.count("Instagram") == 1
    assert out.endswith('<a href="https://t.me/Jasur_Gayratovich">Telegram</a>')
    assert "Jasur_Gayratovich_Soliq" not in out


def test_program_checks():
    assert fmt.program_checks(CYR_BODY, "cyrillic") == []
    assert any("кирилл" in i or "kirill" in i for i in fmt.program_checks("Soliq " * 100, "cyrillic"))
    assert fmt.program_checks("қисқа", "cyrillic")


def test_is_official():
    assert is_official("https://soliq.uz/press/news/123")
    assert is_official("https://www.lex.uz/docs/1")
    assert not is_official("https://soliq.uz.evil.com/x")
    assert not is_official("https://kun.uz/news")


class FakeAI:
    def __init__(self):
        self.writes = 0

    async def json(self, prompt, system=None, **kw):
        if "JSON massiv" in prompt:
            return ([
                {"title": "ЯТТлар учун енгиллик", "url": "https://soliq.uz/press/news/1", "date": "2026-11-27",
                 "summary": "Ставка пасаяди", "score": 9},
                {"title": "Норасмий сайт", "url": "https://example.com/x", "score": 10},
            ], [])
        # QC: birinchi marta rad, keyin tasdiq
        if self.writes < 2:
            return ({"approved": False, "issues": ["Манба санаси кўрсатилмаган"]}, [])
        return ({"approved": True, "issues": []}, [])

    async def text(self, prompt, system=None, **kw):
        self.writes += 1
        if self.writes == 2:
            assert "Манба санаси кўрсатилмаган" in prompt  # QC feedback yozuvchiga yetib bordi
        return ("```html\n" + CYR_BODY.replace("<b>", "**").replace("</b>", "**") + "\n```", [])

    async def image(self, prompt):
        return None


def make_pipeline():
    tmp = tempfile.mkdtemp()
    cfg = Config()
    cfg.image_mode = "off"
    store = Storage(os.path.join(tmp, "t.db"))
    p = Pipeline(cfg, store, FakeAI())

    async def no_net(*a, **k):
        return None
    p._get = no_net

    async def links(report=None):
        return [{"title": "ЯТТлар учун енгиллик", "url": "https://soliq.uz/press/news/1"}]
    p.listing_links = links
    return p, store


def test_generate_flow_with_qc_retry():
    p, store = make_pipeline()
    d = asyncio.run(p.generate())
    assert d.news["url"] == "https://soliq.uz/press/news/1"
    assert d.qc_notes == []
    assert "<b>📢 ЯТТлар учун солиқ енгиллиги</b>" in d.post_html
    assert "instagram.com/jasur_gayratovich_" in d.post_html
    assert p.ai.writes == 2


def test_used_news_skipped():
    p, store = make_pipeline()
    store.mark_used("https://soliq.uz/press/news/1", "x")
    try:
        asyncio.run(p.generate())
        assert False, "should fail"
    except RuntimeError as e:
        assert "topilmadi" in str(e)


def test_no_sources_gives_clear_error():
    p, store = make_pipeline()

    async def none(report=None):
        return []
    p.listing_links = none
    try:
        asyncio.run(p.generate())
        assert False
    except RuntimeError as e:
        assert "/sources" in str(e)


def test_quota_falls_back_to_next_model():
    from bot.ai import Gemini, QuotaError

    class Resp:
        text = "OK"
        candidates = []

    class Models:
        def __init__(self):
            self.seen = []

        async def generate_content(self, model, contents, config):
            self.seen.append(model)
            if model == "a":
                raise Exception("429 RESOURCE_EXHAUSTED")
            return Resp()

    g = Gemini.__new__(Gemini)
    g.text_model, g.fallback_models, g.calls = "a", ["b"], 0
    models = Models()
    g.client = type("C", (), {"aio": type("A", (), {"models": models})()})()
    out, _ = asyncio.run(g.text("hi"))
    assert out == "OK" and models.seen == ["a", "b"]

    g.fallback_models = []
    try:
        asyncio.run(g.text("hi"))
        assert False
    except QuotaError:
        pass


def test_storage_one_active_draft_per_day():
    _, store = make_pipeline()
    a = store.create_draft("2026-11-28", "a", {"url": "u1"}, None)
    b = store.create_draft("2026-11-28", "b", {"url": "u2"}, None)
    assert store.get_draft(a)["status"] == "skipped"
    assert store.active_draft("2026-11-28")["id"] == b
