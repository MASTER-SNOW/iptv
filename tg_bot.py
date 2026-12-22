"""Telegram-бот: приймає канали від власника й дописує їх у manual.m3u та playlist.m3u."""
import os
import re
import sys
from datetime import datetime, timedelta, timezone
import requests

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
BASE = os.path.dirname(os.path.abspath(__file__))
MANUAL = os.path.join(BASE, "manual.m3u")
PLAYLIST = os.path.join(BASE, "playlist.m3u")
STREAM_HEADERS = {"User-Agent": "VLC/3.0.18 LibVLC/3.0.18"}

# Категорія (group-title) для каналів з бота: "Нові 22.12 тест", де 22.12 це дата додавання
CATEGORY_TEMPLATE = "Нові {date} тест"


def today():
    """Дата за київським часом (UTC+2 взимку, UTC+3 влітку)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Kyiv"))
    except Exception:
        return datetime.now(timezone.utc) + timedelta(hours=2)


def make_info(name):
    d = today()
    category = CATEGORY_TEMPLATE.format(date=f"{d:%d.%m}")
    return f'#EXTINF:-1 group-title="{category}" added="{d:%Y-%m-%d}",{name}'


HELP = (
    "Надішли посилання на канал, можна з назвою:\n"
    "Назва https://посилання\n\n"
    "Команди:\n"
    "/list - канали, додані вручну\n"
    "/del частина назви - видалити канали з таким словом у назві"
)


def api(method, **params):
    try:
        return requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}", data=params, timeout=30).json()
    except Exception as e:
        print("Помилка Telegram:", e)
        return {}


def say(chat, text):
    api("sendMessage", chat_id=chat, text=text[:4000], disable_web_page_preview="true")


def parse(text):
    m = re.search(r"https?://\S+", text)
    if not m:
        return None
    url = m.group(0)
    name = text[: m.start()] + " " + text[m.end():]
    name = re.sub(r"[,|\r\n\t]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" -–—:")
    return (name or "Канал"), url


def alive(url):
    try:
        with requests.get(url, headers=STREAM_HEADERS, stream=True, timeout=(6, 10)) as r:
            if not 200 <= r.status_code < 300:
                return False
            if "text/html" in r.headers.get("Content-Type", "").lower():
                return False
            return bool(next(r.iter_content(chunk_size=512), b""))
    except Exception:
        return False


def read(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read()
    return "#EXTM3U\n"


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def entries(text):
    """Повертає список (extinf, url) і незмінні рядки-заголовки."""
    items, info = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            info = line
        elif line.startswith("http") and info:
            items.append((info, line))
            info = None
    return items


def append_to(path, name, url):
    text = read(path)
    if url in text:
        return False
    if not text.endswith("\n"):
        text += "\n"
    text += f"{make_info(name)}\n{url}\n"
    write(path, text)
    return True


def remove_from(path, needle):
    text = read(path)
    kept, removed = ["#EXTM3U"], []
    for info, url in entries(text):
        title = info.rsplit(",", 1)[-1]
        if needle.lower() in title.lower():
            removed.append(title.strip())
        else:
            kept += [info, url]
    if removed:
        write(path, "\n".join(kept) + "\n")
    return removed


def handle(chat, text):
    text = text.strip()
    if text.startswith("/start") or text.startswith("/help"):
        say(chat, HELP)
    elif text.startswith("/list"):
        names = [i.rsplit(",", 1)[-1].strip() for i, _ in entries(read(MANUAL))]
        say(chat, f"Додано вручну: {len(names)}\n" + "\n".join(f"- {n}" for n in names[:60]))
    elif text.startswith("/del"):
        needle = text[4:].strip()
        if len(needle) < 3:
            say(chat, "Напиши так: /del частина назви (мінімум 3 літери)")
            return
        removed = remove_from(MANUAL, needle)
        remove_from(PLAYLIST, needle)
        if removed:
            say(chat, f"Видалено ({len(removed)}):\n" + "\n".join(f"- {n}" for n in removed[:30]))
        else:
            say(chat, "Не знайшов таких каналів у manual.m3u")
    else:
        parsed = parse(text)
        if not parsed:
            say(chat, "Не бачу посилання. Надішли його разом з назвою.\n\n" + HELP)
            return
        name, url = parsed
        added = append_to(MANUAL, name, url)
        append_to(PLAYLIST, name, url)
        state = "працює" if alive(url) else "з GitHub не відкрилось (можливо, закрите за регіоном)"
        if added:
            say(chat, f"Додано: {name}\nПеревірка: {state}")
        else:
            say(chat, f"Це посилання вже є в manual.m3u\nПеревірка: {state}")


def main():
    if not TOKEN:
        print("TELEGRAM_TOKEN не задано, пропускаю")
        return
    me = api("getMe").get("result", {})
    print("Бот:", me.get("username"))
    hook = api("getWebhookInfo").get("result", {})
    if hook.get("url"):
        print("УВАГА: встановлено webhook, getUpdates не працюватиме:", hook.get("url"))
    data = api("getUpdates", timeout=0)
    updates = data.get("result", [])
    print("Нових повідомлень:", len(updates))
    last = None
    for u in updates:
        last = u["update_id"]
        msg = u.get("message") or {}
        text = msg.get("text")
        chat = str(msg.get("chat", {}).get("id", ""))
        if not text or not chat:
            continue
        if not CHAT or chat != CHAT:
            say(chat, f"Доступ закрито. Твій chat id: {chat}\nДодай його в секрет TELEGRAM_CHAT_ID у репозиторії.")
            continue
        handle(chat, text)
    if last is not None:
        api("getUpdates", offset=last + 1, timeout=0)  # підтверджуємо, що все прочитано


if __name__ == "__main__":
    main()
