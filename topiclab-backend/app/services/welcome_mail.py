"""Static TaShan welcome letter with text and self-contained HTML alternatives."""
from email.message import EmailMessage
from email.utils import make_msgid
from html import escape
from pathlib import Path
from string import Template

ASSETS = Path(__file__).resolve().parents[1] / "resources" / "welcome"
SUBJECT = "欢迎来到他山"
URL = "https://tashan.ac.cn/"
TAGLINE = "让科学灵感找到实践的路径"
OPENING = "最近，您在琢磨什么科学问题？也许是一组出乎意料的观测数据，也许是一个想用 AI 验证的猜想。"
INVITATION = "在他山科学智能社区，您可以带着问题来听一门课，在跨学科沙龙里听听不同的见解，或是找到几位伙伴，一起设计实验、验证想法。"
CTA = "走进他山科学智能社区"
CLOSING = "期待在下一场讨论中遇见您。"
FOOTER = "这是一封来自他山的欢迎邮件，无需回复。如果您没有填写这个邮箱，请忽略此邮件。"
TEXT = "\n\n".join(("您好！", OPENING, INVITATION, CTA + "\n" + URL, CLOSING + "\n他山团队", FOOTER))


def add_html(message: EmailMessage):
    logo, mountains = (make_msgid(domain="tashan.ac.cn") for _ in range(2))
    template = Template((ASSETS / "message.html").read_text(encoding="utf-8"))
    values = dict(subject=SUBJECT, tagline=TAGLINE, opening=OPENING, invitation=INVITATION,
                  cta=CTA, url=URL, closing=CLOSING, footer=FOOTER, preview=TAGLINE,
                  logo=logo[1:-1], mountains=mountains[1:-1])
    content = template.substitute({k: escape(v) for k, v in values.items()})
    message.add_alternative(content, subtype="html")
    html_part = message.get_payload()[-1]
    for cid, filename, mime in ((logo, "tashan.png", "png"), (mountains, "mountains.webp", "webp")):
        html_part.add_related((ASSETS / filename).read_bytes(), maintype="image", subtype=mime,
                              cid=cid, disposition="inline")
