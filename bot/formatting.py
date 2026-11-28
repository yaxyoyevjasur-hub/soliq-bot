"""Post matnini Telegram HTML formatiga keltirish va dasturiy tekshiruvlar."""
import html
import re
from html.parser import HTMLParser

ALLOWED_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre", "blockquote", "tg-spoiler"}

MAX_TEXT_LEN = 4096
MAX_CAPTION_LEN = 1024


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("br",):
            self.out.append("\n")
            return
        if tag in ("p", "div", "li", "tr"):
            if self.out and not "".join(self.out).endswith("\n"):
                self.out.append("\n")
            if tag == "li":
                self.out.append("• ")
            return
        if tag not in ALLOWED_TAGS:
            return
        if tag == "a":
            href = dict(attrs).get("href", "")
            if not href.startswith(("http://", "https://", "tg://")):
                return
            self.out.append(f'<a href="{html.escape(href, quote=True)}">')
        else:
            self.out.append(f"<{tag}>")
        self.stack.append(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("p", "div", "li", "tr"):
            self.out.append("\n")
            return
        if tag in self.stack:
            # yopilmagan ichki teglarni ham yopamiz
            while self.stack:
                t = self.stack.pop()
                self.out.append(f"</{t}>")
                if t == tag:
                    break

    def handle_data(self, data):
        self.out.append(html.escape(data, quote=False))

    def result(self) -> str:
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        return "".join(self.out)


def markdown_to_html(text: str) -> str:
    """Model ba'zan Markdown qaytaradi — eng keng tarqalganlarini HTML ga o'tkazamiz."""
    text = re.sub(r"```[a-zA-Z]*\n?", "", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.S)
    text = re.sub(r"__(.+?)__", r"<i>\1</i>", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', text)
    text = re.sub(r"^#{1,6}\s*(.+)$", r"<b>\1</b>", text, flags=re.M)
    return text


def sanitize(text: str) -> str:
    text = markdown_to_html(text.strip())
    p = _Sanitizer()
    p.feed(text)
    p.close()
    out = p.result()
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def footer_html(instagram_url: str, telegram_url: str) -> str:
    return (
        f'📸 <a href="{html.escape(instagram_url, quote=True)}">Instagram</a> | '
        f'✈️ <a href="{html.escape(telegram_url, quote=True)}">Telegram</a>'
    )


def strip_footer_like(text: str) -> str:
    """Model o'zi footer yozib qo'ysa — olib tashlaymiz, footer dastur tomonidan qo'shiladi."""
    lines = text.rstrip().split("\n")
    while lines and re.search(r"instagram|t\.me/Jasur_Gayratovich\b(?!_)", lines[-1], re.I):
        lines.pop()
    return "\n".join(lines).rstrip()


def with_footer(body_html: str, instagram_url: str, telegram_url: str) -> str:
    return f"{strip_footer_like(body_html)}\n\n{footer_html(instagram_url, telegram_url)}"


def visible_text(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))


def has_table(text: str) -> bool:
    if re.search(r"<\s*table", text, re.I):
        return True
    lines = visible_text(text).split("\n")
    pipe_lines = [l for l in lines if l.count("|") >= 2]
    if len(pipe_lines) >= 2:
        return True
    if any(re.fullmatch(r"\s*\|?\s*:?-{3,}.*", l) for l in lines):
        return True
    tab_lines = [l for l in lines if l.count("\t") >= 2]
    return len(tab_lines) >= 2


def cyrillic_ratio(text: str) -> float:
    letters = [c for c in visible_text(text) if c.isalpha()]
    if not letters:
        return 0.0
    cyr = sum(1 for c in letters if "Ѐ" <= c <= "ӿ")
    return cyr / len(letters)


def program_checks(post_html: str, script: str, max_len: int = MAX_TEXT_LEN) -> list[str]:
    """Modelga bog'liq bo'lmagan qat'iy tekshiruvlar. Bo'sh ro'yxat = hammasi joyida."""
    issues = []
    text = visible_text(post_html)
    if has_table(post_html):
        issues.append("Postda jadval bor — jadval bo'lmasligi kerak.")
    if len(text) > max_len:
        issues.append(f"Post juda uzun: {len(text)} belgi (maksimum {max_len}).")
    if len(text) < 250:
        issues.append("Post juda qisqa.")
    ratio = cyrillic_ratio(post_html)
    if script == "cyrillic" and ratio < 0.6:
        issues.append("Post kirill yozuvida bo'lishi kerak.")
    if script == "latin" and ratio > 0.2:
        issues.append("Post lotin yozuvida bo'lishi kerak.")
    if re.search(r"\{\{|\}\}|\[.*?(manba|havola|link|ссылка|манба).*?\]", text, re.I):
        issues.append("Postda to'ldirilmagan shablon qolgan.")
    return issues
