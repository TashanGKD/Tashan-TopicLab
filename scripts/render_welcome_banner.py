"""Render the transparent email letterhead locally with Playwright Chromium."""
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

assets = Path(__file__).resolve().parents[1] / "topiclab-backend" / "app" / "resources" / "welcome"
# Outlook can replace the page colors and discard CSS backgrounds. Render just
# the letterhead as an inline transparent PNG. Keep text and links in the email.
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
    page = browser.new_page(viewport={"width": 560, "height": 84}, device_scale_factor=2)
    page.goto((assets / "message.html").as_uri())
    page.set_content("""<!doctype html><html><style>
        body { margin:0; }
        .brand { position:absolute; top:31px; width:142px; height:30px; }
        .mark { background:url(tashan.png) center/100% 100%; clip-path:inset(0 48% 0 0); }
        .word { background:#418e86; mask:url(tashan.png) center/100% 100%; clip-path:inset(0 0 0 52%); }
        .ridge { position:absolute; inset:0 0 0 155px; transform:scaleX(-1);
            mask:radial-gradient(ellipse 50% 50% at 50% 50%,#000 40%,transparent 99%); }
        </style>
        <div class="brand mark"></div><div class="brand word"></div>
        <div class="ridge">
          <svg width="405" height="84" viewBox="0 0 405 84">
            <defs>
              <mask id="mist">
                <image href="mountains.webp" width="405" height="228" y="-144"
                       style="filter:invert(1) brightness(2.1)" />
              </mask>
              <linearGradient id="ink" x2="0" y2="1">
                <stop stop-color="#4894bc"/><stop offset="1" stop-color="#1c9c92"/>
              </linearGradient>
            </defs>
            <rect width="405" height="84" fill="url(#ink)" mask="url(#mist)"/>
          </svg>
        </div></html>""")
    page.evaluate("""async () => {
        await Promise.all(['mountains.webp', 'tashan.png'].map(src => {
            const asset = new Image();
            asset.src = src;
            return asset.decode();
        }));
    }""")

    page.screenshot(path=str(assets / "banner.png"), omit_background=True)
    browser.close()
