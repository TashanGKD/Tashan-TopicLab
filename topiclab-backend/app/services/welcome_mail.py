"""Static TaShan welcome letter with text and self-contained HTML alternatives."""
from email.message import EmailMessage
from email.utils import make_msgid
from html import escape
from pathlib import Path
from string import Template

ASSETS = Path(__file__).resolve().parents[1] / "resources" / "welcome"
SUBJECT = "欢迎来到他山"
URL = "https://tashan.ac.cn/"
GREETING = f"您好，{SUBJECT}！"
OPENING = "最近，您在琢磨什么科学问题？"
INVITATION = "也许是观测数据里一个意外的峰值，也许是一个想用 AI 验证的猜想。欢迎带着它来他山的跨学科沙龙，听听不同领域的伙伴有什么新思路。"
CTA = "走进他山科学智能社区"
CLOSING = "期待在下一场讨论中遇见您。"
FOOTER = "无需回复。若您没有在他山填写此邮箱，请忽略这封信。"
TEXT = "\n\n".join((GREETING, OPENING, INVITATION, CTA + "\n" + URL, CLOSING + "\n他山团队", FOOTER))


def add_html(message: EmailMessage):
    banner = make_msgid(domain="auth.tashan.ac.cn")
    template = Template((ASSETS / "message.html").read_text(encoding="utf-8"))
    values = dict(subject=SUBJECT, greeting=GREETING, opening=OPENING, invitation=INVITATION,
                  cta=CTA, url=URL, closing=CLOSING, footer=FOOTER, banner=banner[1:-1])
    content = template.substitute({k: escape(v) for k, v in values.items()})
    message.add_alternative(content, subtype="html")
    html_part = message.get_payload()[-1]
    html_part.add_related((ASSETS / "banner.png").read_bytes(), maintype="image", subtype="png",
                          cid=banner, disposition="inline")
