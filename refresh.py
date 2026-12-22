"""Відкриває сторінки каналів у браузері Firefox, бере свіже посилання на потік
і підставляє його в manual.m3u та playlist.m3u. Список каналів у refresh.json."""
import json
import os
import re
import sys

import requests
from playwright.sync_api import sync_playwright

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "refresh.json")
MANUAL = os.path.join(BASE, "manual.m3u")
PLAYLIST = os.path.join(BASE, "playlist.m3u")
GROUP = "Авто-оновлення"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0"
FULL_LINK = re.compile(r"k=\d{10}p[^&\s]{6,}S[0-9a-f]{20,}")


def grab(page_url):
    """Повертає список адрес .m3u8, які запитала сторінка."""
    urls = []
    with sync_playwright() as p:
        browser = p.firefox.launch(headless=True)
        ctx = browser.new_context(user_agent=UA, locale="ru-RU", viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        page.on("request", lambda r: urls.append(r.url) if ".m3u8" in r.url else None)
        page.goto(page_url, wait_until="domcontentloaded", timeout=60000)
        for _ in range(14):
            page.wait_for_timeout(5000)
            if any(FULL_LINK.search(u) for u in urls):
                break
            try:
                page.click("#preroll", timeout=1500)  # деякі плеєри стартують лише після кліку
            except Exception:
                pass
        title = page.title()
        browser.close()
    print("  заголовок сторінки:", title[:80])
    return urls


def verify(url, referer):
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Referer": referer}, timeout=20)
        print("  перевірка посилання:", r.status_code, r.text[:12].replace("\n", " "))
        return r.status_code == 200 and r.text.lstrip().startswith("#EXTM3U")
    except Exception as e:
        print("  помилка перевірки:", e)
        return False


def set_entry(path, tvg_id, name, url):
    text = open(path, encoding="utf-8").read() if os.path.exists(path) else "#EXTM3U\n"
    out, info, replaced = ["#EXTM3U"], None, False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            info = line
        elif line.startswith("http") and info is not None:
            if f'tvg-id="{tvg_id}"' in info:
                if not replaced:
                    out += [info, url]
                    replaced = True
            else:
                out += [info, line]
            info = None
    if not replaced:
        out += [f'#EXTINF:-1 tvg-id="{tvg_id}" group-title="{GROUP}",{name}', url]
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")


def main():
    channels = json.load(open(CONFIG, encoding="utf-8"))
    done = 0
    for ch in channels:
        print("Канал:", ch["name"])
        try:
            urls = grab(ch["page"])
        except Exception as e:
            print("  помилка браузера:", e)
            continue
        print("  запитів .m3u8 від сторінки:", len(urls))
        good = [u for u in urls if FULL_LINK.search(u)] or [u for u in urls if "index.m3u8" in u]
        if not good:
            print("  посилання не знайдено (можливо, сайт не віддав його браузеру з GitHub)")
            continue
        url = good[0]
        print("  знайдено:", url[:70] + "…", f"({len(url)} знаків)")
        if verify(url, ch["page"]):
            set_entry(MANUAL, ch["id"], ch["name"], url)
            set_entry(PLAYLIST, ch["id"], ch["name"], url)
            done += 1
            print("  оновлено")
        else:
            print("  посилання не відкрилось, не змінюю")
    print(f"Оновлено каналів: {done} з {len(channels)}")


if __name__ == "__main__":
    main()
