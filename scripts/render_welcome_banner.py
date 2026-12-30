"""Render the static email header once locally with Playwright and a Chinese font."""
import os
import runpy
from html import escape
from pathlib import Path

from playwright.sync_api import sync_playwright

app = Path(__file__).resolve().parents[1] / "topiclab-backend" / "app"
mail = runpy.run_path(str(app / "services" / "welcome_mail.py"))
assets = mail["ASSETS"]
# Outlook may discard a CSS background or recolor the text independently.
# Ship a single opaque 2x header, with all body text and links kept in HTML.
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
    page = browser.new_page(viewport={"width": 600, "height": 260}, device_scale_factor=2)
    page.goto((assets / "message.html").as_uri())
    page.set_content(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
        <style>
        body {{box-sizing:border-box; height:100vh; margin:0; padding:34px 44px; background:#f1f8f9 url(mountains.webp) center bottom/cover no-repeat;}}
        img {{display:block; width:156px;}}
        h1 {{margin:26px 0 6px; font:bold 36px/1.4 'Songti SC',SimSun,serif;
             letter-spacing:2px; color:#113e59;}}
        p {{margin:0; font:19px/1.6 'PingFang SC','Microsoft YaHei',sans-serif; color:#155765;}}
        </style>
        <img src="tashan.png" alt="他山">
        <h1>{escape(mail['SUBJECT'])}</h1><p>{escape(mail['TAGLINE'])}</p></html>""")
    page.evaluate("""async () => {
        const bg = new Image();
        bg.src = 'mountains.webp';
        await Promise.all([bg.decode(), document.images[0].decode(), document.fonts.ready]);
    }""")
    page.screenshot(path=str(assets / "banner.png"))
    browser.close()
