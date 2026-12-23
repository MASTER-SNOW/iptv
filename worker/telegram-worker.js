// Cloudflare Worker: приймає повідомлення від Telegram-бота й одразу змінює manual.m3u та playlist.m3u на GitHub.
// Змінні (Settings -> Variables and Secrets у Cloudflare):
//   TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, GITHUB_TOKEN, WEBHOOK_SECRET

const REPO = "MASTER-SNOW/iptv";
const BRANCH = "main";
const MANUAL = "manual.m3u";
const PLAYLIST = "playlist.m3u";
const CATEGORY_TEMPLATE = "Нові {date} тест";

const HELP =
  "Надішли посилання на канал, можна з назвою:\n" +
  "Назва https://посилання\n\n" +
  "Команди:\n" +
  "/list - канали, додані вручну\n" +
  "/del частина назви - видалити канали з таким словом у назві";

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("ok");
    if (request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("forbidden", { status: 403 });
    }
    let update;
    try {
      update = await request.json();
    } catch (e) {
      return new Response("ok");
    }
    const msg = update.message;
    if (!msg || !msg.text) return new Response("ok");
    const chat = String(msg.chat.id);
    try {
      if (chat !== String(env.TELEGRAM_CHAT_ID)) {
        await say(env, chat, `Доступ закрито. Твій chat id: ${chat}`);
      } else {
        await handle(env, chat, msg.text);
      }
    } catch (e) {
      await say(env, chat, "Помилка: " + (e && e.message ? e.message : e));
    }
    return new Response("ok"); // завжди 200, щоб Telegram не повторював запит
  },
};

async function say(env, chat, text) {
  await fetch(`https://api.telegram.org/bot${env.TELEGRAM_TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: chat, text: text.slice(0, 4000), disable_web_page_preview: true }),
  });
}

// ---------- GitHub ----------
function ghHeaders(env, extra) {
  return Object.assign(
    {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      "User-Agent": "tg-worker",
      Accept: "application/vnd.github+json",
    },
    extra || {}
  );
}

async function readFile(env, path) {
  const base = `https://api.github.com/repos/${REPO}/contents/${path}?ref=${BRANCH}`;
  const meta = await fetch(base, { headers: ghHeaders(env) });
  if (!meta.ok) throw new Error(`GitHub: не вдалося прочитати ${path} (${meta.status})`);
  const sha = (await meta.json()).sha;
  const raw = await fetch(base, { headers: ghHeaders(env, { Accept: "application/vnd.github.raw+json" }) });
  if (!raw.ok) throw new Error(`GitHub: не вдалося прочитати ${path} (${raw.status})`);
  return { text: await raw.text(), sha };
}

function toBase64(text) {
  const bytes = new TextEncoder().encode(text);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

async function writeFile(env, path, text, sha, message) {
  const r = await fetch(`https://api.github.com/repos/${REPO}/contents/${path}`, {
    method: "PUT",
    headers: ghHeaders(env),
    body: JSON.stringify({ message, content: toBase64(text), sha, branch: BRANCH }),
  });
  if (r.status === 409 || r.status === 422) return false; // файл змінився за цей час
  if (!r.ok) throw new Error(`GitHub: не вдалося записати ${path} (${r.status})`);
  return true;
}

// читає файл, змінює функцією edit(text) -> новий текст або null (нічого міняти), пише; одна повторна спроба
async function editFile(env, path, edit, message) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const { text, sha } = await readFile(env, path);
    const next = edit(text);
    if (next === null || next === text) return false;
    if (await writeFile(env, path, next, sha, message)) return true;
  }
  throw new Error(`GitHub: ${path} постійно змінюється, спробуй ще раз`);
}

// ---------- m3u ----------
function entries(text) {
  const items = [];
  let info = null;
  for (let line of text.split(/\r?\n/)) {
    line = line.trim();
    if (line.startsWith("#EXTINF")) info = line;
    else if (line.startsWith("http") && info) {
      items.push([info, line]);
      info = null;
    }
  }
  return items;
}

function kyivDate() {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Kyiv",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const g = (t) => parts.find((p) => p.type === t).value;
  return { dm: `${g("day")}.${g("month")}`, iso: `${g("year")}-${g("month")}-${g("day")}` };
}

function makeInfo(name) {
  const d = kyivDate();
  const category = CATEGORY_TEMPLATE.replace("{date}", d.dm);
  return `#EXTINF:-1 group-title="${category}" added="${d.iso}",${name}`;
}

function addEntry(text, name, url) {
  if (text.includes(url)) return null;
  if (!text.endsWith("\n")) text += "\n";
  return text + `${makeInfo(name)}\n${url}\n`;
}

function removeEntries(text, needle, removed) {
  const kept = ["#EXTM3U"];
  for (const [info, url] of entries(text)) {
    const title = info.slice(info.lastIndexOf(",") + 1).trim();
    if (title.toLowerCase().includes(needle.toLowerCase())) removed.push(title);
    else kept.push(info, url);
  }
  return removed.length ? kept.join("\n") + "\n" : null;
}

function parse(text) {
  const m = text.match(/https?:\/\/\S+/);
  if (!m) return null;
  let name = text.slice(0, m.index) + " " + text.slice(m.index + m[0].length);
  name = name.replace(/[,|\r\n\t]+/g, " ").replace(/\s+/g, " ").trim().replace(/^[-–—:\s]+|[-–—:\s]+$/g, "");
  return [name || "Канал", m[0]];
}

async function alive(url) {
  try {
    const r = await fetch(url, {
      headers: { "User-Agent": "VLC/3.0.18 LibVLC/3.0.18" },
      signal: AbortSignal.timeout(8000),
    });
    if (!r.ok) return false;
    if ((r.headers.get("content-type") || "").toLowerCase().includes("text/html")) return false;
    return true;
  } catch (e) {
    return false;
  }
}

// ---------- команди ----------
async function handle(env, chat, rawText) {
  const text = rawText.trim();
  if (text.startsWith("/start") || text.startsWith("/help")) {
    return say(env, chat, HELP);
  }
  if (text.startsWith("/list")) {
    const { text: m } = await readFile(env, MANUAL);
    const names = entries(m).map(([i]) => i.slice(i.lastIndexOf(",") + 1).trim());
    return say(env, chat, `Додано вручну: ${names.length}\n` + names.slice(0, 60).map((n) => "- " + n).join("\n"));
  }
  if (text.startsWith("/del")) {
    const needle = text.slice(4).trim();
    if (needle.length < 3) return say(env, chat, "Напиши так: /del частина назви (мінімум 3 літери)");
    const removed = [];
    await editFile(env, MANUAL, (t) => removeEntries(t, needle, removed), `Telegram: видалено ${needle}`);
    await editFile(env, PLAYLIST, (t) => removeEntries(t, needle, []), `Telegram: видалено ${needle}`);
    return say(
      env,
      chat,
      removed.length
        ? `Видалено (${removed.length}):\n` + removed.slice(0, 30).map((n) => "- " + n).join("\n")
        : "Не знайшов таких каналів у manual.m3u"
    );
  }
  const parsed = parse(text);
  if (!parsed) return say(env, chat, "Не бачу посилання. Надішли його разом з назвою.\n\n" + HELP);
  const [name, url] = parsed;
  const added = await editFile(env, MANUAL, (t) => addEntry(t, name, url), `Telegram: додано ${name}`);
  await editFile(env, PLAYLIST, (t) => addEntry(t, name, url), `Telegram: додано ${name}`);
  const state = (await alive(url)) ? "працює" : "з серверів Cloudflare не відкрилось (можливо, закрите за регіоном або за адресою)";
  return say(env, chat, (added ? `Додано: ${name}` : "Це посилання вже є в manual.m3u") + `\nПеревірка: ${state}`);
}
