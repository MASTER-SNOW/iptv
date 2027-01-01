import os
import re
import json
import time
import requests
import subprocess
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

BASE = os.path.dirname(os.path.abspath(__file__))

OUTPUT = os.path.join(BASE, "playlist.m3u")
REGISTRY = os.path.join(BASE, "sources.json")
HISTORY = os.path.join(BASE, "history.json")
MANUAL = os.path.join(BASE, "manual.m3u")

HEADERS = {"User-Agent": "Mozilla/5.0 IPTV-Collector/2.0"}

TOKEN = os.environ.get("GITHUB_TOKEN", "")
API_HEADERS = dict(HEADERS)
if TOKEN:
    API_HEADERS["Authorization"] = f"Bearer {TOKEN}"

INITIAL_SOURCES = [
    "https://iptv-org.github.io/iptv/countries/ua.m3u",
    "https://iptv-org.github.io/iptv/countries/ru.m3u",
    "https://iptv-org.github.io/iptv/countries/by.m3u",
    "https://iptv-org.github.io/iptv/languages/ukr.m3u",
    "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8",
    "https://iptv-org.github.io/iptv/categories/xxx.m3u",
]

SEARCH_QUERIES = [
    "iptv ukraine m3u",
    "ukraine tv m3u",
    "ukrainian channels m3u",
    "iptv belarus m3u",
    "iptv russia m3u",
    "iptv adult m3u",
    "iptv Porn m3u",
    "iptv erotica m3u",
    "iptv ukrainian channels",
    "ua tv channels playlist",
    "ukraine television m3u",
    "ukraina iptv playlist",
    "russian tv channels playlist",
    "belarus tv channels playlist",
    "UA RU BY IPTV",
    "UA RU BY m3u8",
    "ukr rus bel tv playlist",
    "ua-ru-by channels",
    "україна iptv",
    "українські канали m3u",
    "ukraine iptv playlist",
    "ukrainian tv playlist",
    "ua iptv m3u8",
    "ukr iptv",
    "украина iptv",
    "украинские каналы m3u",
    "украинские тв каналы плейлист",
    "iptv плейлист украина",
    "украинское тв m3u8",
    "укр каналы iptv",
    "ukraine channels m3u8",
    "ukrainian iptv list",
    "ukraine live tv m3u",
    "ukrainian tv channels playlist",
    "iptv ua free",
    "ukraine free iptv",
    "iptv xxx m3u",
    "iptv 18+ playlist",
    "adult tv channels m3u8",
]

MAX_REPOS_PER_QUERY = 100
MAX_FILES_PER_REPO = 10
MAX_WORKERS = 50

REMOVE = []


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def due(history, name, hours):
    """True, якщо задача name не запускалась останні hours годин."""
    last = history.get("_state", {}).get(name)
    if not last:
        return True
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(last)
        return age.total_seconds() >= hours * 3600
    except Exception:
        return True


def mark(history, name):
    history.setdefault("_state", {})[name] = datetime.now(timezone.utc).isoformat()


# Посилання з "живим" токеном містять unix-час (10 цифр), після якого вони не працюють.
EXPIRY_RE = re.compile(r"(?<![0-9])((?:1[6-9]|20)[0-9]{8})(?![0-9])")
EXPIRED_KEEP_DAYS = 7  # старіші мітки часу не чіпаємо: це, найімовірніше, не токен


def is_expired(url, now=None):
    now = now or time.time()
    for ts in EXPIRY_RE.findall(url):
        ts = int(ts)
        if now - EXPIRED_KEEP_DAYS * 86400 < ts < now:
            return True
    return False


def prune_manual():
    """Видаляє з manual.m3u канали, у яких минув термін дії токена в посиланні."""
    if not os.path.exists(MANUAL):
        return
    with open(MANUAL, encoding="utf-8") as f:
        items = parse_m3u(f.read())
    kept = [(i, u) for i, u in items if not is_expired(u)]
    removed = len(items) - len(kept)
    if removed:
        with open(MANUAL, "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n")
            for info, url in kept:
                f.write(info + "\n" + url + "\n")
    print("Прострочених каналів прибрано з manual.m3u:", removed)


# Ручний канал, що колись працював, а тепер мертвий підряд стільки днів, видаляється.
# Канали, які з сервера GitHub ніколи не відкривались (IP/гео-прив'язка), не чіпаємо.
MANUAL_DEAD_DAYS = 3
MANUAL_KEEP_GROUPS = ("Авто-оновлення",)


def prune_dead_manual(history, ok_by_url):
    """Оновлює лічильники живості ручних каналів і прибирає ті, що давно мертві.
    Повертає множину URL, видалених з manual.m3u."""
    if not os.path.exists(MANUAL):
        return set()
    with open(MANUAL, encoding="utf-8") as f:
        items = parse_m3u(f.read())
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    kept, dropped = [], set()
    for info, url in items:
        h = history.setdefault(url, {})
        if url in ok_by_url:
            if ok_by_url[url]:
                h["last_ok"] = now
                h.pop("dead_since", None)
            else:
                h.setdefault("dead_since", now)
        remove = False
        if (
            h.get("last_ok")
            and h.get("dead_since")
            and not any(g in info for g in MANUAL_KEEP_GROUPS)
        ):
            try:
                dead_days = (now_dt - datetime.fromisoformat(h["dead_since"])).total_seconds() / 86400
                remove = dead_days >= MANUAL_DEAD_DAYS
            except Exception:
                pass
        if remove:
            dropped.add(url)
            print("Мертвий ручний канал видалено:", info)
        else:
            kept.append((info, url))
    if dropped:
        with open(MANUAL, "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n")
            for info, url in kept:
                f.write(info + "\n" + url + "\n")
    print("Мертвих ручних каналів видалено:", len(dropped))
    return dropped


def load_text(url):
    return requests.get(url, headers=HEADERS, timeout=30).text


def parse_m3u(text):
    items, info = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            info = line
        elif line.startswith("http") and info:
            items.append((info, line))
            info = None
    return items


ADULT_RE = re.compile(
    r"adult|xxx|18\+|porn|erotic|\bsex\b|эрот|ерот|для дорослих|для взрослых|"
    r"playboy|hustler|brazzers|penthouse|dorcel|redlight|private tv|venus",
    re.IGNORECASE,
)


def is_adult(info):
    """Канали для дорослих беремо з будь-якої країни."""
    return bool(ADULT_RE.search(info))


TARGET_EVIDENCE = [
    re.compile(r"[А-Яа-яІіЇїЄєҐґЎў]"),                                   # кирилиця в назві/групі
    re.compile(r'tvg-id="[^"]*\.(ua|ru|by)(@|")', re.IGNORECASE),         # id каналу .ua/.ru/.by
    re.compile(r'group-title="[^"]*(Ukrain|Russia|Belarus)', re.IGNORECASE),
    re.compile(r"\[(UA|RU|BY)\]|\((UA|RU|BY)\)", re.IGNORECASE),          # мітка країни в назві
]

# джерела, які самі є списками UA/RU/BY (за назвою чи адресою)
COUNTRY_SOURCE_RE = re.compile(
    r"(?<![a-z])(ua|ukr|ukraine|russia|belarus|ru|rus)(?![a-z])|/by\.m3u", re.IGNORECASE
)


def country_source(source):
    return bool(COUNTRY_SOURCE_RE.search(source.get("url", "") + " " + source.get("name", "")))


def is_target_channel(info):
    """Пропускає лише українські, російські, білоруські канали та дорослі (з будь-якої країни).
    Іноземні без ознак UA/RU/BY більше не беремо."""
    if is_adult(info):
        return True
    allowed = {"UA", "UKR", "UKRAINE", "RU", "RUS", "RUSSIA", "BY", "BLR", "BEL", "BELARUS"}
    match = re.search(r'tvg-country="([^"]+)"', info, re.IGNORECASE)
    if match:
        countries = re.split(r"[,;|]", match.group(1))
        return any(c.strip().upper() in allowed for c in countries)
    return any(p.search(info) for p in TARGET_EVIDENCE)


def has_target_country(text):
    for info, _ in parse_m3u(text):
        if is_adult(info):
            return True
        if re.search(r'tvg-country="(UA|RU|BY|UKR|RUS|BLR|BEL)', info, re.IGNORECASE):
            return True
        if re.search(r'tvg-id="[^"]*\.ua"', info, re.IGNORECASE):
            return True
        if re.search(r'group-title="[^"]*(Ukrain|Україн|Украин)', info, re.IGNORECASE):
            return True
        if re.search(r'[іїєґІЇЄҐ]', info):
            return True
    return False


def discover_github(history):
    found = []
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if not manual and not due(history, "github", GITHUB_EVERY_HOURS):
        print("GitHub-пошук: пропускаю, шукав нещодавно")
        return found
    mark(history, "github")
    seen_repos = set()
    print("Шукаю нові GitHub-репозиторії...")
    for query in SEARCH_QUERIES:
        print("Пошук:", query)
        time.sleep(4)
        try:
            r = requests.get(
                "https://api.github.com/search/repositories",
                params={"q": query, "sort": "updated", "per_page": 50},
                headers=API_HEADERS,
                timeout=20,
            )
            if r.status_code != 200:
                print("GitHub API:", r.status_code)
                continue
            for repo in r.json().get("items", [])[:MAX_REPOS_PER_QUERY]:
                if repo.get("archived"):
                    continue
                name = repo["full_name"]
                if name in seen_repos:
                    continue
                seen_repos.add(name)
                branch = repo.get("default_branch", "master")
                try:
                    tr = requests.get(
                        f"https://api.github.com/repos/{name}/git/trees/{quote(branch, safe='/')}",
                        params={"recursive": "1"},
                        headers=API_HEADERS,
                        timeout=25,
                    )
                    if tr.status_code != 200:
                        continue
                    count = 0
                    for f in tr.json().get("tree", []):
                        path = f.get("path", "")
                        if not path.lower().endswith((".m3u", ".m3u8")):
                            continue
                        url = (
                            f"https://raw.githubusercontent.com/{name}/"
                            f"{quote(branch, safe='/')}/{quote(path, safe='/')}"
                        )
                        try:
                            text = requests.get(url, headers=HEADERS, timeout=20).text
                        except Exception:
                            continue
                        if not has_target_country(text):
                            continue
                        found.append({"url": url, "name": name + "/" + path})
                        count += 1
                        if count >= MAX_FILES_PER_REPO:
                            break
                except Exception:
                    continue
        except Exception as e:
            print("Помилка GitHub:", e)
    print("Нових джерел знайдено:", len(found))
    return found


TAVILY_KEY = os.environ.get("TAVILY_API_KEY", "")
# Tavily не частіше, ніж раз на стільки годин, тобто раз на добу (ручний запуск ігнорує це)
TAVILY_EVERY_HOURS = 20
# Пошук нових репозиторіїв на GitHub не частіше, ніж раз на стільки годин
GITHUB_EVERY_HOURS = 20
# Скільки годин пам'ятати результат перевірки картинки (ffmpeg):
# канал із нормальним кадром перевіряємо рідко, канал без кадру пробуємо частіше
FRAME_CACHE_OK_HOURS = 24 * 7
FRAME_CACHE_NONE_HOURS = 24 * 3

TAVILY_QUERIES = [
    "ukraine iptv m3u playlist ua tv channels",
    "russia iptv m3u playlist ru tv channels",
    "belarus iptv m3u playlist by tv channels",
    "adult xxx tv channels iptv m3u playlist",
    "erotic 18+ tv channels iptv m3u8 playlist",
]


def discover_tavily(history):
    found = []
    if not TAVILY_KEY:
        return found
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if not manual and not due(history, "tavily", TAVILY_EVERY_HOURS):
        print("Tavily: пропускаю, шукав нещодавно")
        return found
    mark(history, "tavily")
    print("Шукаю через Tavily...")
    for query in TAVILY_QUERIES:
        try:
            r = requests.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {TAVILY_KEY}"},
                json={"query": query, "max_results": 20},
                timeout=30,
            )
            if r.status_code != 200:
                print("Tavily:", r.status_code)
                continue
            for res in r.json().get("results", []):
                page = res.get("url", "")
                links = set()
                if page.lower().endswith((".m3u", ".m3u8")):
                    links.add(page)
                else:
                    try:
                        html = requests.get(page, headers=HEADERS, timeout=20).text
                    except Exception:
                        html = ""
                    links.update(re.findall(r'https?://[^\s"\'<>]+\.m3u8?', html))
                for link in links:
                    link = re.sub(
                        r"https://github\.com/([^/]+/[^/]+)/blob/",
                        r"https://raw.githubusercontent.com/\1/",
                        link,
                    )
                    try:
                        text = requests.get(link, headers=HEADERS, timeout=20).text
                    except Exception:
                        continue
                    if text.lstrip().startswith("#EXTM3U") and has_target_country(text):
                        found.append({"url": link, "name": "tavily/" + link})
        except Exception as e:
            print("Помилка Tavily:", e)
    print("Tavily знайшов джерел:", len(found))
    return found


def update_registry(new_sources):
    old = read_json(REGISTRY, [])
    known = {x.get("url") for x in old if isinstance(x, dict)}
    added = 0
    for item in new_sources:
        if item["url"] not in known:
            old.append(item)
            known.add(item["url"])
            added += 1
    save_json(REGISTRY, old)
    print("Додано нових джерел:", added)
    return old


def get_sources():
    sources = [{"url": u, "name": "Основне джерело"} for u in INITIAL_SOURCES]
    for item in read_json(REGISTRY, []):
        if isinstance(item, dict) and item.get("url", "").startswith("http"):
            sources.append(item)
    seen, result = set(), []
    for s in sources:
        if s["url"] not in seen:
            seen.add(s["url"])
            result.append(s)
    return result


def load_source(source):
    try:
        return parse_m3u(load_text(source["url"]))
    except Exception as e:
        print("Не вдалося прочитати:", source["name"], e)
        return []


def alive(item):
    info, url, source = item
    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=(6, 10)) as r:
            if not 200 <= r.status_code < 300:
                return item, False
            if "text/html" in r.headers.get("Content-Type", "").lower():
                return item, False
            chunk = next(r.iter_content(chunk_size=512), b"")
            return item, bool(chunk)
    except Exception:
        return item, False


# Скільки різних каналів з однаковою картинкою вважати заглушкою
SAME_LIMIT = 3


def frame_hash(item):
    url = item[1]
    cmd = ["ffmpeg", "-v", "error", "-rw_timeout", "10000000", "-i", url,
           "-frames:v", "1", "-vf", "scale=16:16,format=gray",
           "-f", "rawvideo", "-"]
    try:
        data = subprocess.run(cmd, capture_output=True, timeout=25).stdout
    except Exception:
        return None
    if len(data) != 256:
        return None
    avg = sum(data) / 256
    return sum(1 << i for i, v in enumerate(data) if v > avg)


def channel_name(info):
    name = info.rsplit(",", 1)[-1].lower()
    name = re.sub(r"\(.*?\)|\[.*?\]|\b(hd|fhd|sd|4k)\b", "", name)
    return " ".join(name.split())


def cached_frame(history, url):
    """Повертає (є_кеш, хеш). Кеш діє FRAME_CACHE_HOURS годин."""
    e = history.get(url, {})
    t = e.get("frame_time")
    if t:
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(t)
            limit = FRAME_CACHE_OK_HOURS if e.get("frame") is not None else FRAME_CACHE_NONE_HOURS
            if age.total_seconds() < limit * 3600:
                return True, e.get("frame")
        except Exception:
            pass
    return False, None


def drop_stubs(items, history):
    todo = [i for i in items if not cached_frame(history, i[1])[0]]
    print("Картинку перевіряю наново:", len(todo), "з", len(items))
    with ThreadPoolExecutor(8) as ex:
        fresh = list(ex.map(frame_hash, todo))
    now = datetime.now(timezone.utc).isoformat()
    for item, h in zip(todo, fresh):
        entry = history.setdefault(item[1], {})
        entry["frame"] = h
        entry["frame_time"] = now
    hashes = [cached_frame(history, i[1])[1] for i in items]
    groups = []
    for item, h in zip(items, hashes):
        if h is None:
            continue
        for g in groups:
            if bin(g[0] ^ h).count("1") <= 6:
                g[1].append(item)
                break
        else:
            groups.append((h, [item]))
    bad = set()
    for _, members in groups:
        if len({channel_name(m[0]) for m in members}) >= SAME_LIMIT:
            bad.update(m[1] for m in members)
    print("Заглушок прибрано:", len(bad))
    # без кадру відео канал вважається неробочим
    good = [i for i, h in zip(items, hashes)
            if i[1] not in bad and (h is not None or re.search(r'tvg-id="[^"]*\.ua"', i[0], re.IGNORECASE))]
    print("Без відео прибрано:", sum(h is None for h in hashes))
    return good


def build():
    start = time.time()

    prune_manual()
    history = read_json(HISTORY, {})
    new = discover_github(history) + discover_tavily(history)
    update_registry(new)
    sources = get_sources()
    print("Усього джерел:", len(sources))

    candidates, seen_urls = [], set()

    # канали, що вже є в плейлисті, лишаються (перевіряться на живість), навіть якщо іноземні
    keep_urls = set()
    if os.path.exists(OUTPUT):
        with open(OUTPUT, encoding="utf-8") as f:
            keep_urls = {u for _, u in parse_m3u(f.read())}
    print("Уже в плейлисті (залишаються, якщо живі):", len(keep_urls))

    for source in sources:
        print("Читаю:", source["name"])
        from_country_list = country_source(source)
        for info, url in load_source(source):
            if not (from_country_list or url in keep_urls or is_target_channel(info)):
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)
            candidates.append((info, url, source["name"]))

    if os.path.exists(MANUAL):
        with open(MANUAL, encoding="utf-8") as f:
            for info, url in parse_m3u(f.read()):
                if url not in seen_urls:
                    seen_urls.add(url)
                    candidates.append((info, url, "manual.m3u"))

    print("Зібрано посилань:", len(candidates))

    with ThreadPoolExecutor(MAX_WORKERS) as ex:
        results = list(ex.map(alive, candidates))

    now = datetime.now(timezone.utc).isoformat()
    working = []
    for item, ok in results:
        info, url, source = item
        history.setdefault(url, {}).update({"source": source, "last_check": now, "status": "working" if ok else "dead"})
        # канали з manual.m3u лишаються завжди, навіть якщо з сервера GitHub не відкриваються
        if ok or source == "manual.m3u":
            working.append(item)

    working = [item for item in working if not any(x.lower() in item[0].lower() for x in REMOVE)]

    # ручні канали, що були живі, а тепер мертві кілька днів підряд, прибираємо
    dropped_manual = prune_dead_manual(history, {item[1]: ok for item, ok in results})
    working = [item for item in working if item[1] not in dropped_manual]

    # ручні канали не перевіряємо на заглушки
    manual_items = [i for i in working if i[2] == "manual.m3u"]
    working = drop_stubs([i for i in working if i[2] != "manual.m3u"], history) + manual_items

    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        for info, url, source in working:
            f.write(info + "\n" + url + "\n")

    save_json(HISTORY, history)

    elapsed = round(time.time() - start, 1)
    lines = [
        "### Звіт оновлення",
        f"- Джерел: {len(sources)}",
        f"- Знайдено посилань: {len(candidates)}",
        f"- Робочих: {len(working)}",
        f"- Час: {elapsed} с",
    ]
    text = "\n".join(lines) + "\n"
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)


if __name__ == "__main__":
    build()
