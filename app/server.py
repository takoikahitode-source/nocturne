"""Nocturne — character chat service prototype.

FastAPI + SQLite backend. Chat replies come from an OpenAI-compatible LLM
server (LM Studio by default); character images come from ComfyUI.
Run: start.bat (or `python -m uvicorn app.server:app --port 8770`).
"""

import asyncio
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import date, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
IMG_DIR = DATA / "images"
IMG_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("NOCTURNE_DB") or DATA / "app.db")  # override for tests

DEFAULT_CONFIG = {
    "llm_base": "http://127.0.0.1:1234/v1",
    "llm_model": "",
    "llm_api_key": "lmstudio",
    "llm_max_tokens": 600,
    "llm_temperature": 0.9,
    "llm_thinking": False,
    "history_messages": 30,
    "comfy_url": "http://127.0.0.1:8188",
    "checkpoint": "unholyDesireMixSinister_v90.safetensors",
    "image_steps": 16,
    "image_cfg": 2.5,
    "start_points": 300,
    "daily_bonus": 50,
    "cost_chat": 1,
    "cost_image": 10,
    "admins": [],
    "single_user": False,
    "owner_name": "オーナー",
    # Affection difficulty. Gains of affection-type stats are scaled by gain_rate and shrink as the
    # value approaches its max (high_resist = how much slower at the top); losses are multiplied by loss_rate.
    "affection_strict": True,
    # Long-term memory: messages that fall out of the history window are summarized into chats.memory
    "memory_enabled": True,
    "memory_batch": 16,          # summarize once this many messages have fallen out of the window
    "memory_max_chars": 900,
    "affection_gain_rate": 0.4,
    "affection_high_resist": 0.75,
    "affection_loss_rate": 1.5,
    "affection_words": ["好感", "好意", "親密", "信頼", "デレ", "恋", "愛", "懐", "依存", "なつき"],
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    p = ROOT / "config.json"
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    if os.environ.get("NOCTURNE_LLM_BASE"):
        cfg["llm_base"] = os.environ["NOCTURNE_LLM_BASE"]
    return cfg


CFG = load_config()

# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, pw TEXT NOT NULL,
  birthdate TEXT NOT NULL, nsfw INTEGER DEFAULT 0, points INTEGER DEFAULT 0,
  is_admin INTEGER DEFAULT 0, last_bonus TEXT DEFAULT '', created TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, created TEXT);
CREATE TABLE IF NOT EXISTS characters(
  id INTEGER PRIMARY KEY, owner_id INTEGER, name TEXT NOT NULL, age INTEGER NOT NULL,
  tagline TEXT DEFAULT '', profile TEXT DEFAULT '', personality TEXT DEFAULT '',
  world TEXT DEFAULT '', scenario TEXT DEFAULT '', first_message TEXT DEFAULT '',
  examples TEXT DEFAULT '', tags TEXT DEFAULT '', nsfw INTEGER DEFAULT 0,
  cover TEXT DEFAULT '', public INTEGER DEFAULT 1, hidden INTEGER DEFAULT 0,
  chat_count INTEGER DEFAULT 0, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS likes(user_id INTEGER, char_id INTEGER, PRIMARY KEY(user_id, char_id));
CREATE TABLE IF NOT EXISTS comments(
  id INTEGER PRIMARY KEY, char_id INTEGER, user_id INTEGER, body TEXT, hidden INTEGER DEFAULT 0, created TEXT);
CREATE TABLE IF NOT EXISTS chats(
  id INTEGER PRIMARY KEY, user_id INTEGER, char_id INTEGER, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, chat_id INTEGER, role TEXT, content TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS reports(
  id INTEGER PRIMARY KEY, user_id INTEGER, target_type TEXT, target_id INTEGER,
  reason TEXT, status TEXT DEFAULT 'open', created TEXT);
CREATE TABLE IF NOT EXISTS point_log(
  id INTEGER PRIMARY KEY, user_id INTEGER, delta INTEGER, reason TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS endings_log(
  id INTEGER PRIMARY KEY, user_id INTEGER, char_id INTEGER, eid TEXT, chat_id INTEGER, created TEXT);
"""


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


with db() as _c:
    _c.executescript(SCHEMA)
    for _sql in ("ALTER TABLE characters ADD COLUMN stats TEXT DEFAULT ''",
                 "ALTER TABLE messages ADD COLUMN state TEXT DEFAULT ''",
                 "ALTER TABLE chats ADD COLUMN novel TEXT DEFAULT ''",
                 "ALTER TABLE chats ADD COLUMN novel_ch INTEGER DEFAULT 0",
                 "ALTER TABLE chats ADD COLUMN memory TEXT DEFAULT ''",
                 "ALTER TABLE chats ADD COLUMN memory_upto INTEGER DEFAULT 0",
                 "ALTER TABLE characters ADD COLUMN cast_list TEXT DEFAULT ''",
                 "ALTER TABLE messages ADD COLUMN alts TEXT DEFAULT ''",      # JSON [{content,state}] of regenerated replies
                 "ALTER TABLE messages ADD COLUMN alt INTEGER DEFAULT 0",     # index of the reply in use
                 "ALTER TABLE messages ADD COLUMN voice TEXT DEFAULT ''",     # cached inner voice
                 "ALTER TABLE chats ADD COLUMN note TEXT DEFAULT ''",         # user's direction for the story
                 "ALTER TABLE chats ADD COLUMN reply_len TEXT DEFAULT ''",    # '' | short | long
                 "ALTER TABLE chats ADD COLUMN branch INTEGER DEFAULT 0"):
        try:
            _c.execute(_sql)
        except sqlite3.OperationalError:
            pass


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


# ---------------------------------------------------------------- safety

# Words that indicate a minor. Checked on NSFW characters, NSFW chat input and
# every image prompt. Characters must be 18+ and the check is not optional.
MINOR_WORDS = [
    "ロリ", "ろり", "ショタ", "しょた", "幼女", "幼児", "児童", "小学生", "中学生", "高校生",
    "女子高生", "男子高校生", "女子中学生", "未成年", "ランドセル", "園児", "JK", "JC", "JS", "DC", "DK",
    "loli", "shota", "underage", "minor", "schoolgirl", "schoolboy", "school uniform",
    "elementary", "middle school", "high school", "teen", "preteen", "kid", "child", "toddler",
]
IMAGE_EXTRA = ["子供", "子ども", "こども", "少女", "幼い", "petite child", "young girl", "little girl", "baby"]
AGE_RE = re.compile(r"(\d{1,2})\s*(歳|才|さい|years?\s*old|yo\b)", re.I)


def minor_hit(text: str, strict: bool = False) -> str | None:
    t = text or ""
    low = t.lower()
    for w in MINOR_WORDS + (IMAGE_EXTRA if strict else []):
        if w.isascii():
            if re.search(r"(?<![a-z])" + re.escape(w.lower()) + r"(?![a-z])", low):
                return w
        elif w in t:
            return w
    for m in AGE_RE.finditer(t):
        if int(m.group(1)) < 18:
            return m.group(0)
    return None


def age_of(birthdate: str) -> int:
    b = date.fromisoformat(birthdate)
    t = date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


# ---------------------------------------------------------------- auth

def hash_pw(pw: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${h}"


def check_pw(pw: str, stored: str) -> bool:
    salt = stored.split("$", 1)[0]
    return secrets.compare_digest(hash_pw(pw, salt), stored)


def owner_user() -> dict:
    """Single-user mode: everyone who reaches the server is the owner (access is
    limited by Tailscale). The owner account is created on first use."""
    with db() as c:
        r = c.execute("SELECT * FROM users WHERE name=?", (CFG["owner_name"],)).fetchone()
        if not r and CFG.get("owner_id"):  # owner renamed themselves
            r = c.execute("SELECT * FROM users WHERE id=?", (CFG["owner_id"],)).fetchone()
        if not r:
            uid = c.execute("INSERT INTO users(name,pw,birthdate,points,is_admin,created) VALUES(?,?,?,?,1,?)",
                            (CFG["owner_name"], hash_pw(secrets.token_hex(16)), "1990-01-01", 0, now())).lastrowid
            add_points(c, uid, CFG["start_points"], "登録ボーナス")
            r = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return dict(r)


def current_user(request: Request) -> dict | None:
    if CFG["single_user"]:
        return owner_user()
    tok = request.cookies.get("sid")
    if not tok:
        return None
    with db() as c:
        r = c.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
                      (tok,)).fetchone()
    return dict(r) if r else None


def need_user(request: Request) -> dict:
    u = current_user(request)
    if not u:
        raise HTTPException(401, "ログインしてください")
    return u


def need_admin(request: Request) -> dict:
    u = need_user(request)
    if not u["is_admin"]:
        raise HTTPException(403, "管理者のみ")
    return u


def nsfw_on(u: dict | None) -> bool:
    return bool(u and u["nsfw"] and age_of(u["birthdate"]) >= 18)


def public_user(u: dict) -> dict:
    return {k: u[k] for k in ("id", "name", "nsfw", "points", "is_admin", "last_bonus")} | {
        "bonus_ready": u["last_bonus"] != date.today().isoformat(), "single_user": CFG["single_user"]}


def add_points(c: sqlite3.Connection, uid: int, delta: int, reason: str) -> int:
    if delta == 0:
        return c.execute("SELECT points FROM users WHERE id=?", (uid,)).fetchone()[0]
    if delta < 0:
        cur = c.execute("UPDATE users SET points=points+? WHERE id=? AND points>=?", (delta, uid, -delta))
        if cur.rowcount == 0:
            raise HTTPException(402, "ポイントが足りません")
    else:
        c.execute("UPDATE users SET points=points+? WHERE id=?", (delta, uid))
    c.execute("INSERT INTO point_log(user_id,delta,reason,created) VALUES(?,?,?,?)", (uid, delta, reason, now()))
    return c.execute("SELECT points FROM users WHERE id=?", (uid,)).fetchone()[0]


app = FastAPI(title="Nocturne")


@app.middleware("http")
async def no_cache_ui(request: Request, call_next):
    """Make phones pick up UI changes without a hard reload."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.post("/api/register")
async def register(request: Request, response: Response):
    if CFG["single_user"]:
        raise HTTPException(403, "このサーバーは個人用モードです")
    b = await request.json()
    name = (b.get("name") or "").strip()
    pw = b.get("password") or ""
    bd = b.get("birthdate") or ""
    if not (2 <= len(name) <= 20) or len(pw) < 6:
        raise HTTPException(400, "名前は2〜20文字、パスワードは6文字以上")
    try:
        if age_of(bd) < 18:
            raise HTTPException(403, "18歳未満の方はご利用いただけません")
    except ValueError:
        raise HTTPException(400, "生年月日を正しく入力してください")
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
            raise HTTPException(409, "その名前は使われています")
        first = c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0] == 0
        is_admin = 1 if first or name in CFG["admins"] else 0
        cur = c.execute("INSERT INTO users(name,pw,birthdate,points,is_admin,created) VALUES(?,?,?,?,?,?)",
                        (name, hash_pw(pw), bd, 0, is_admin, now()))
        uid = cur.lastrowid
        add_points(c, uid, CFG["start_points"], "登録ボーナス")
    return _login(response, uid)


@app.post("/api/login")
async def login(request: Request, response: Response):
    if CFG["single_user"]:
        raise HTTPException(403, "このサーバーは個人用モードです")
    b = await request.json()
    with db() as c:
        r = c.execute("SELECT * FROM users WHERE name=?", ((b.get("name") or "").strip(),)).fetchone()
    if not r or not check_pw(b.get("password") or "", r["pw"]):
        raise HTTPException(401, "名前かパスワードが違います")
    return _login(response, r["id"])


def _login(response: Response, uid: int):
    tok = secrets.token_urlsafe(32)
    with db() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?)", (tok, uid, now()))
        u = dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    response.set_cookie("sid", tok, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
    return public_user(u)


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    tok = request.cookies.get("sid")
    if tok:
        with db() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (tok,))
    response.delete_cookie("sid")
    return {"ok": True}


@app.get("/api/me")
async def me(request: Request):
    u = current_user(request)
    return public_user(u) if u else None


@app.post("/api/me/settings")
async def settings(request: Request):
    u = need_user(request)
    b = await request.json()
    nsfw = 1 if b.get("nsfw") else 0
    if nsfw and age_of(u["birthdate"]) < 18:
        raise HTTPException(403, "18歳未満は変更できません")
    with db() as c:
        c.execute("UPDATE users SET nsfw=? WHERE id=?", (nsfw, u["id"]))
    return {"nsfw": nsfw}


@app.post("/api/me/name")
async def change_name(request: Request):
    u = need_user(request)
    name = ((await request.json()).get("name") or "").strip()
    if not (1 <= len(name) <= 20):
        raise HTTPException(400, "名前は1〜20文字にしてください")
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE name=? AND id<>?", (name, u["id"])).fetchone():
            raise HTTPException(400, "その名前は使われています")
        c.execute("UPDATE users SET name=? WHERE id=?", (name, u["id"]))
    if CFG["single_user"] and u["name"] == CFG["owner_name"]:
        # keep config.json pointing at the owner so the account is found after a restart
        CFG["owner_name"], CFG["owner_id"] = name, u["id"]
        p = ROOT / "config.json"
        cfg = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        cfg["owner_name"], cfg["owner_id"] = name, u["id"]
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"name": name}


@app.post("/api/me/bonus")
async def bonus(request: Request):
    u = need_user(request)
    today = date.today().isoformat()
    with db() as c:
        cur = c.execute("UPDATE users SET last_bonus=? WHERE id=? AND last_bonus<>?", (today, u["id"], today))
        if cur.rowcount == 0:
            raise HTTPException(409, "今日のボーナスは受け取り済みです")
        pts = add_points(c, u["id"], CFG["daily_bonus"], "ログインボーナス")
    return {"points": pts}


SHOP = {"s": (500, 480), "m": (1200, 980), "l": (3000, 1980)}


@app.get("/api/shop")
async def shop():
    return [{"id": k, "points": v[0], "yen": v[1]} for k, v in SHOP.items()]


@app.post("/api/shop/buy")
async def buy(request: Request):
    """Dummy purchase: no payment is taken. Replace with a payment provider."""
    u = need_user(request)
    b = await request.json()
    pack = SHOP.get(b.get("id"))
    if not pack:
        raise HTTPException(400, "不明な商品")
    with db() as c:
        pts = add_points(c, u["id"], pack[0], f"購入(ダミー) {pack[1]}円")
    return {"points": pts}


@app.get("/api/me/points")
async def point_history(request: Request):
    u = need_user(request)
    with db() as c:
        return rows(c.execute("SELECT delta,reason,created FROM point_log WHERE user_id=? ORDER BY id DESC LIMIT 50",
                              (u["id"],)))


# ---------------------------------------------------------------- characters

CHAR_FIELDS = ["name", "age", "tagline", "profile", "personality", "world", "scenario",
               "first_message", "examples", "tags", "nsfw", "cover", "public", "stats"]
LIST_COLS = "c.id,c.name,c.age,c.tagline,c.tags,c.nsfw,c.cover,c.chat_count,c.created,c.owner_id"


def visible_sql(u: dict | None) -> str:
    base = "c.hidden=0 AND c.public=1"
    return base if nsfw_on(u) else base + " AND c.nsfw=0"


def char_or_404(c, cid: int, u: dict | None) -> dict:
    r = c.execute("SELECT c.*, (SELECT name FROM users WHERE id=c.owner_id) AS owner_name, "
                  "(SELECT COUNT(*) FROM likes WHERE char_id=c.id) AS likes FROM characters c WHERE id=?",
                  (cid,)).fetchone()
    if not r:
        raise HTTPException(404, "キャラが見つかりません")
    d = dict(r)
    mine = u and (u["id"] == d["owner_id"] or u["is_admin"])
    if not mine and (d["hidden"] or not d["public"]):
        raise HTTPException(404, "キャラが見つかりません")
    if d["nsfw"] and not nsfw_on(u) and not mine:
        raise HTTPException(403, "このキャラはNSFWです。マイページでNSFW表示をONにしてください")
    return d


@app.get("/api/characters")
async def list_characters(request: Request, sort: str = "new", tag: str = "", q: str = "", limit: int = 40,
                          mine: int = 0):
    u = current_user(request)
    where, args = [], []
    if mine:
        if not u:
            return []
        where.append("c.owner_id=?")
        args.append(u["id"])
    else:
        where.append(visible_sql(u))
    if tag:
        where.append("(',' || c.tags || ',') LIKE ?")
        args.append(f"%,{tag},%")
    if q:
        where.append("(c.name LIKE ? OR c.tagline LIKE ? OR c.tags LIKE ? OR c.profile LIKE ?)")
        args += [f"%{q}%"] * 4
    order = {
        "new": "c.id DESC",
        "popular": "(c.chat_count + 5*(SELECT COUNT(*) FROM likes WHERE char_id=c.id)) DESC, c.id DESC",
        "likes": "likes DESC, c.id DESC",
    }.get(sort, "c.id DESC")
    sql = (f"SELECT {LIST_COLS}, (SELECT COUNT(*) FROM likes WHERE char_id=c.id) AS likes "
           f"FROM characters c WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?")
    with db() as c:
        return rows(c.execute(sql, args + [min(limit, 100)]))


@app.get("/api/tags")
async def tags(request: Request):
    u = current_user(request)
    with db() as c:
        counts: dict[str, int] = {}
        for r in c.execute(f"SELECT tags FROM characters c WHERE {visible_sql(u)}"):
            for t in (r[0] or "").split(","):
                t = t.strip()
                if t:
                    counts[t] = counts.get(t, 0) + 1
    return [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])][:40]


@app.get("/api/characters/{cid}")
async def get_character(cid: int, request: Request):
    u = current_user(request)
    with db() as c:
        d = char_or_404(c, cid, u)
        d["liked"] = bool(u and c.execute("SELECT 1 FROM likes WHERE user_id=? AND char_id=?",
                                          (u["id"], cid)).fetchone())
    d["can_edit"] = bool(u and (u["id"] == d["owner_id"] or u["is_admin"]))
    return d


def parse_stats(v) -> list[dict]:
    """Stats come as a JSON list or as lines "名前,初期値,最小,最大,1回の最大変動"."""
    if not v:
        return []
    if isinstance(v, list):
        items = v
    else:
        v = str(v).strip()
        if v.startswith("["):
            items = json.loads(v)
        else:
            items = []
            for line in v.splitlines():
                f = [x.strip() for x in re.split(r"[,、]", line) if x.strip()]
                if not f:
                    continue
                try:
                    nums = [int(x) for x in f[1:5]]
                except ValueError:
                    raise HTTPException(400, f"パラメータの書き方が違います: {line}")
                items.append(dict(zip(["name", "init", "min", "max", "step"], [f[0]] + nums)))
    out = []
    for it in items[:6]:
        name = str(it.get("name", "")).strip()[:12]
        if not name:
            continue
        lo, hi = int(it.get("min", 0)), int(it.get("max", 100))
        if lo >= hi:
            raise HTTPException(400, f"パラメータ「{name}」の最小と最大がおかしいです")
        st = {"name": name, "init": max(lo, min(hi, int(it.get("init", lo)))), "min": lo, "max": hi,
              "step": max(1, int(it.get("step", 5)))}
        if it.get("alloc"):
            st["alloc"] = True
        out.append(st)
    return out


def char_cast(ch: dict) -> list[dict]:
    """Supporting characters shown with their own icon: [{"name": "蒼介", "cover": "/images/..."}]."""
    try:
        return [x for x in json.loads(ch.get("cast_list") or "[]") if x.get("name")]
    except ValueError:
        return []


def char_stats(ch: dict) -> list[dict]:
    try:
        return json.loads(ch.get("stats") or "[]")
    except ValueError:
        return []


def chat_state(c, chat_id: int, stats: list[dict]) -> dict:
    """Current values = state saved on the newest message that has one, else the initial values."""
    st = {s["name"]: s["init"] for s in stats}
    r = c.execute("SELECT state FROM messages WHERE chat_id=? AND state<>'' ORDER BY id DESC LIMIT 1",
                  (chat_id,)).fetchone()
    if r:
        saved = json.loads(r[0])
        st.update({k: v for k, v in saved.items() if k in st})
    return st


def is_affection(st: dict, novel: bool = False) -> bool:
    return novel or any(w in st["name"] for w in CFG["affection_words"])


def strict_delta(st: dict, cur: int, d: int, novel: bool = False) -> int:
    """Make affection hard to earn: scaled-down gains that shrink near the top, harsher losses."""
    if not CFG["affection_strict"] or not is_affection(st, novel) or d == 0:
        return d
    if d < 0:
        return -min(st["step"] * 2, round(-d * CFG["affection_loss_rate"]))
    progress = (cur - st["min"]) / max(1, st["max"] - st["min"])
    g = d * CFG["affection_gain_rate"] * (1 - CFG["affection_high_resist"] * progress)
    whole = int(g)
    return whole + (1 if secrets.randbelow(10000) < (g - whole) * 10000 else 0)  # random rounding


STATUS_RE = re.compile(r"[<＜]\s*status([^>＞]*)[>＞]?", re.S | re.I)


def apply_status(reply: str, stats: list[dict], state: dict, novel: bool = False) -> tuple[str, dict, dict]:
    """Strip the model's <status 名前=+3 ...> line and apply the clamped deltas."""
    m = STATUS_RE.search(reply)
    text = reply[:m.start()].rstrip() if m else reply
    new, deltas = dict(state), {}
    if m:
        for st in stats:
            mm = re.search(re.escape(st["name"]) + r"\s*[=:：]\s*([+\-−]?\d+)", m.group(1))
            if mm:
                d = int(mm.group(1).replace("−", "-"))
                d = max(-st["step"], min(st["step"], d))
                d = strict_delta(st, new[st["name"]], d, novel)
                v = max(st["min"], min(st["max"], new[st["name"]] + d))
                deltas[st["name"]] = v - new[st["name"]]
                new[st["name"]] = v
    return text, new, deltas


def clean_char(b: dict) -> dict:
    d = {k: b.get(k) for k in CHAR_FIELDS}
    d["name"] = (d["name"] or "").strip()[:40]
    if not d["name"]:
        raise HTTPException(400, "名前は必須です")
    try:
        d["age"] = int(d["age"])
    except (TypeError, ValueError):
        raise HTTPException(400, "年齢を数字で入力してください")
    if d["age"] < 18:
        raise HTTPException(400, "キャラクターは全員18歳以上にしてください")
    if not b.get("not_real_person"):
        raise HTTPException(400, "実在の人物ではないことを確認してください")
    for k in ["tagline", "profile", "personality", "world", "scenario", "first_message", "examples", "cover"]:
        d[k] = (d[k] or "").strip()[:6000]
    d["tags"] = ",".join(t.strip() for t in re.split(r"[,、#\s]+", d["tags"] or "") if t.strip())[:300]
    d["stats"] = json.dumps(parse_stats(b.get("stats")), ensure_ascii=False)
    d["nsfw"] = 1 if d["nsfw"] else 0
    d["public"] = 0 if d["public"] in (0, False, "0") else 1
    if d["nsfw"]:
        text = " ".join(str(d[k]) for k in CHAR_FIELDS if k not in ("cover",))
        hit = minor_hit(text)
        if hit:
            raise HTTPException(400, f"NSFWキャラに未成年を連想させる表現は使えません（「{hit}」）")
    return d


@app.post("/api/characters")
async def create_character(request: Request):
    u = need_user(request)
    d = clean_char(await request.json())
    if d["nsfw"] and not nsfw_on(u):
        raise HTTPException(403, "NSFWキャラを作るにはマイページでNSFW表示をONにしてください")
    with db() as c:
        cols = ",".join(CHAR_FIELDS)
        cur = c.execute(f"INSERT INTO characters(owner_id,{cols},created,updated) VALUES(?,{','.join('?' * len(CHAR_FIELDS))},?,?)",
                        [u["id"]] + [d[k] for k in CHAR_FIELDS] + [now(), now()])
    return {"id": cur.lastrowid}


@app.put("/api/characters/{cid}")
async def update_character(cid: int, request: Request):
    u = need_user(request)
    d = clean_char(await request.json())
    with db() as c:
        r = c.execute("SELECT owner_id FROM characters WHERE id=?", (cid,)).fetchone()
        if not r or (r[0] != u["id"] and not u["is_admin"]):
            raise HTTPException(403, "編集できません")
        c.execute(f"UPDATE characters SET {','.join(k + '=?' for k in CHAR_FIELDS)},updated=? WHERE id=?",
                  [d[k] for k in CHAR_FIELDS] + [now(), cid])
    return {"id": cid}


@app.delete("/api/characters/{cid}")
async def delete_character(cid: int, request: Request):
    u = need_user(request)
    with db() as c:
        r = c.execute("SELECT owner_id FROM characters WHERE id=?", (cid,)).fetchone()
        if not r or (r[0] != u["id"] and not u["is_admin"]):
            raise HTTPException(403, "削除できません")
        c.execute("DELETE FROM characters WHERE id=?", (cid,))
    return {"ok": True}


@app.post("/api/characters/{cid}/like")
async def like(cid: int, request: Request):
    u = need_user(request)
    with db() as c:
        char_or_404(c, cid, u)
        if c.execute("SELECT 1 FROM likes WHERE user_id=? AND char_id=?", (u["id"], cid)).fetchone():
            c.execute("DELETE FROM likes WHERE user_id=? AND char_id=?", (u["id"], cid))
            liked = False
        else:
            c.execute("INSERT INTO likes VALUES(?,?)", (u["id"], cid))
            liked = True
        n = c.execute("SELECT COUNT(*) FROM likes WHERE char_id=?", (cid,)).fetchone()[0]
    return {"liked": liked, "likes": n}


@app.get("/api/characters/{cid}/comments")
async def comments(cid: int, request: Request):
    u = current_user(request)
    with db() as c:
        char_or_404(c, cid, u)
        return rows(c.execute("SELECT m.id,m.body,m.created,u.name FROM comments m JOIN users u ON u.id=m.user_id "
                              "WHERE m.char_id=? AND m.hidden=0 ORDER BY m.id DESC LIMIT 100", (cid,)))


@app.post("/api/characters/{cid}/comments")
async def add_comment(cid: int, request: Request):
    u = need_user(request)
    body = ((await request.json()).get("body") or "").strip()[:500]
    if not body:
        raise HTTPException(400, "空のコメントは送れません")
    with db() as c:
        char_or_404(c, cid, u)
        c.execute("INSERT INTO comments(char_id,user_id,body,created) VALUES(?,?,?,?)", (cid, u["id"], body, now()))
    return {"ok": True}


# ---------------------------------------------------------------- reports / admin

@app.post("/api/reports")
async def report(request: Request):
    u = need_user(request)
    b = await request.json()
    if b.get("target_type") not in ("character", "comment", "message"):
        raise HTTPException(400, "不明な対象")
    reason = (b.get("reason") or "").strip()[:1000]
    if not reason:
        raise HTTPException(400, "理由を入力してください")
    with db() as c:
        c.execute("INSERT INTO reports(user_id,target_type,target_id,reason,created) VALUES(?,?,?,?,?)",
                  (u["id"], b["target_type"], int(b.get("target_id") or 0), reason, now()))
    return {"ok": True}


@app.get("/api/admin/reports")
async def admin_reports(request: Request):
    need_admin(request)
    with db() as c:
        out = rows(c.execute("SELECT r.*, u.name AS reporter FROM reports r JOIN users u ON u.id=r.user_id "
                             "ORDER BY r.status='open' DESC, r.id DESC LIMIT 200"))
        for r in out:
            if r["target_type"] == "character":
                t = c.execute("SELECT name,hidden FROM characters WHERE id=?", (r["target_id"],)).fetchone()
                r["target"] = f"キャラ: {t['name']}" + (" (非表示中)" if t["hidden"] else "") if t else "(削除済み)"
            elif r["target_type"] == "comment":
                t = c.execute("SELECT body,hidden FROM comments WHERE id=?", (r["target_id"],)).fetchone()
                r["target"] = f"コメント: {t['body'][:80]}" + (" (非表示中)" if t["hidden"] else "") if t else "(削除済み)"
            else:
                t = c.execute("SELECT content FROM messages WHERE id=?", (r["target_id"],)).fetchone()
                r["target"] = f"メッセージ: {t['content'][:80]}" if t else "(削除済み)"
    return out


@app.post("/api/admin/hide")
async def admin_hide(request: Request):
    need_admin(request)
    b = await request.json()
    table = {"character": "characters", "comment": "comments"}.get(b.get("target_type"))
    if not table:
        raise HTTPException(400, "非表示にできない対象です")
    with db() as c:
        c.execute(f"UPDATE {table} SET hidden=? WHERE id=?", (1 if b.get("hidden", True) else 0, int(b["target_id"])))
    return {"ok": True}


@app.post("/api/admin/reports/{rid}/close")
async def admin_close(rid: int, request: Request):
    need_admin(request)
    with db() as c:
        c.execute("UPDATE reports SET status='closed' WHERE id=?", (rid,))
    return {"ok": True}


# ---------------------------------------------------------------- chat

THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def visible_text(full: str) -> str:
    t = THINK_RE.sub("", full)
    i = t.find("<think>")
    if i >= 0:
        t = t[:i]
    m = re.search(r"[<＜]\s*s?t?a?t?u?s?[^>＞]*$|[<＜]\s*status", t, re.I)
    if m:  # hide the status line (also while it is still being streamed)
        t = t[:m.start()]
    return t.lstrip()


WEEKDAYS = "月火水木金土日"


def gap_text(last: str) -> str:
    """How long since the previous message, in words the model can act on."""
    try:
        sec = (datetime.now() - datetime.fromisoformat(last)).total_seconds()
    except (TypeError, ValueError):
        return ""
    if sec < 3600:
        return ""
    if sec < 86400:
        return f"約{int(sec // 3600)}時間"
    return f"約{int(sec // 86400)}日"


def time_prompt(last_user_gap: str) -> str:
    t = datetime.now()
    txt = f"## 現在の日時\n{t.year}年{t.month}月{t.day}日（{WEEKDAYS[t.weekday()]}）{t.hour}時{t.minute:02d}分"
    if last_user_gap:
        txt += (f"\n前回のやり取りから{last_user_gap}たっています。その間のことを自然に踏まえて返答してください"
                "（久しぶりなら再会らしく、時間帯に合った挨拶や様子にする）。")
    return txt


LEN_RULES = {
    "": "返答は長くなりすぎないようにしてください。",
    "short": "返答はLINEのように短く、1〜3文でテンポよく返してください。",
    "long": "返答は400〜700文字ほどで、情景・しぐさ・表情・心の揺れも小説のように丁寧に描写してください。",
}


CRAFT_RULES = """## 文章の質（毎回守る）
- 口調の一貫性: 一人称・呼び方・語彙・皮肉や照れの出方は、関係がどれだけ深まっても保つ。親密になっても別人のように素直で従順にならない。その人らしさが残ったまま、隙や本音が増えていくように書く。
- 感情は重ねて書く: 嬉しさと後ろめたさ、強がりと甘えのように、相反する気持ちを同時に持たせる。「幸せ」「虜」などの言葉で説明せず、言いよどみ・視線・手の動き・話のそらし方で見せる。
- 過去を使う: 以前の会話に出た言葉・物・約束・場所を具体的に拾い、今の場面につなげる。
- 相手の発言の細部に反応する。全肯定で受けず、からかう・言い返す・はぐらかす・問い返すなど、毎回違う返し方をする。
- セリフは人が実際に口にする言葉にする。状況説明、実況、心情の解説をセリフに言わせない。叫び声や「っ」「！」の連発に頼らず、短い一言や沈黙も使う。
- 書き出し・構成・締め方を前の返答と変える。毎回おねだりや問いかけで終えない。
- ユーザーの行動・セリフ・感情は書かない。キャラ側の行動と反応だけを書き、ユーザーが動く余地を残す。"""

PHRASE_RE = re.compile(r"[一-龥々ぁ-んァ-ヶー]+")


def overused_phrases(replies: list[str], ignore: str, limit: int = 10) -> list[str]:
    """Wording that keeps coming back in recent replies, longest first. `ignore` holds names and other fixed terms."""
    need = 3
    if len(replies) < need:
        return []
    count: dict[str, int] = {}
    for t in replies:
        seen = set()
        for run in PHRASE_RE.findall(t):
            for n in range(3, 11):
                for i in range(len(run) - n + 1):
                    g = run[i:i + n]
                    # start on a kanji/katakana so that plain grammar ("ています") is not reported
                    if not re.match(r"[一-龥ァ-ヶ]", g) or (i and re.match(r"[一-龥々ァ-ヶー]", run[i - 1])):
                        continue
                    if len(re.findall(r"[一-龥ァ-ヶ]", g)) >= 2:
                        seen.add(g)
        for g in seen:
            count[g] = count.get(g, 0) + 1
    out: list[str] = []
    for g in sorted((g for g, n in count.items() if n >= need), key=lambda g: (-count[g], -len(g))):
        if g in ignore or any(g in o or o in g or g[:3] == o[:3] for o in out):
            continue
        out.append(g)
        if len(out) >= limit:
            break
    return out


def craft_directive(ch: dict, user: dict, stats: list[dict], state: dict, msgs: list[dict]) -> str:
    """Short style reminder placed next to the newest turn, where the model follows it best."""
    txt = ("前の返答の文体や言い回しをまねず、「文章の質」の決まりに従って書き直すつもりで書くこと。"
           f"{user['name']}の行動やセリフは書かないこと。")
    deep = [s["name"] for s in stats if is_affection(s)
            and (state[s["name"]] - s["min"]) / max(1, s["max"] - s["min"]) >= 0.7]
    if deep:
        txt += (f"{ch['name']}はもう深く心を許しているが、元の性格・言葉づかい・立場の葛藤は消えていない。"
                "設定にある話し方に立ち返り、この人にしか言えないセリフを一つは入れること。")
    replies = [m["content"] for m in msgs if m["role"] == "assistant"][-8:]
    fixed = " ".join([str(ch.get(k) or "") for k in ("name", "profile", "world", "scenario")]
                     + [user["name"]] + [x["name"] for x in char_cast(ch)] + [s["name"] for s in stats])
    worn = overused_phrases(replies, fixed)
    if worn:
        txt += "次の言い回しは使いすぎなので今回は使わないこと：" + "、".join(worn) + "。"
    return txt


def system_prompt(ch: dict, user: dict, nsfw: bool, state: dict | None = None, novel: str = "",
                  memory: str = "", gap: str = "", note: str = "", reply_len: str = "") -> str:
    if novel:  # interactive novel: the model is the narrator / game master
        parts = [novel.replace("{{user}}", user["name"])]
    else:
        parts = [
            f"あなたはキャラクター「{ch['name']}」（{ch['age']}歳）としてユーザーとロールプレイ会話をします。",
            "常にキャラクターとして、日本語で、自然な会話文で返答してください。地の文は（）や*で短く添える程度にしてください。",
            "ユーザーの発言や行動を勝手に決めないでください。" + LEN_RULES.get(reply_len, LEN_RULES[""]),
            f"ユーザーの名前は「{user['name']}」です。",
        ]
        for label, key in [("プロフィール", "profile"), ("性格・話し方", "personality"),
                           ("世界観", "world"), ("状況", "scenario"), ("会話例", "examples")]:
            if ch.get(key):
                parts.append(f"## {label}\n{ch[key]}")
        cast = char_cast(ch)
        if cast:
            names = "、".join(x["name"] for x in cast)
            ex = cast[0]["name"]
            parts.append(
                f"## ほかの登場人物（{names}）\nこの人物たちも場面に応じてあなたが演じます。"
                f"その人物のセリフは、必ず行の先頭から {ex}「……」 のように名前のすぐ後にかぎかっこを付けて1行で書いてください"
                f"（画面ではその人物のアイコン付きの吹き出しになります）。{ch['name']}自身のセリフや地の文はこの形にしないでください。")
        parts.append(CRAFT_RULES)
    if memory:
        parts.append("## これまでの思い出（古い会話の要約。キャラとして覚えていること）\n" + memory)
    if not novel:
        parts.append(time_prompt(gap))
    stats = char_stats(ch)
    if stats and state is not None:
        cur = "\n".join(f"- {s['name']}: {state[s['name']]}（範囲 {s['min']}〜{s['max']}）" for s in stats)
        fmt = " ".join(f"{s['name']}=+0" for s in stats)
        parts.append(
            "## 現在のパラメータ（最重要）\n" + cur +
            "\n上の数値と、キャラ設定に書かれたパラメータごとの行動指針に必ず従って振る舞ってください。"
            "数値はシステムが管理しているので、本文中で数値を言ったり変えたりしないでください。"
            "\n返答の本文を書き終えたら、最後の行に今回のやり取りによる変動量を必ず次の形式で書いてください"
            f"（1回あたり各 ±{max(s['step'] for s in stats)} 以内、変化なしは +0）:\n<status {fmt}>")
        if CFG["affection_strict"]:
            parts.append(
                "## 好感度の採点基準（厳しめ）\n"
                "好感度・親密度などの好意を表すパラメータは、簡単には上げないでください。"
                "\n- 普通の会話、挨拶、ありきたりな褒め言葉、下心が見える言動、しつこいアプローチ → +0"
                "\n- キャラの性格や好みにちゃんと合った気づかい・面白い返し → +1"
                "\n- キャラの悩みや本音に本気で寄り添った、心を動かす出来事 → +2〜+3"
                "\n- 上限いっぱいの上昇は、物語の転機になるような特別な出来事だけ（ほぼ出さない）"
                "\n- 失礼、雑な扱い、地雷を踏む、他の女の話、強引な要求 → ためらわずマイナス"
                "\n同じ種類の褒め方やプレゼントを繰り返されたら効果は薄れて +0 にしてください。"
                "数値が高くなるほど、さらに上げるのは難しくなります。")
    if note:
        parts.append("## ユーザーからの演出の希望（キャラらしさと下の「表現の範囲」を守れる限り反映する）\n" + note)
    if nsfw:
        parts.append("## 表現の範囲\n登場人物は全員18歳以上の成人です。成人同士の合意のある大人向けの描写をしてもかまいません。"
                     "未成年や未成年に見える人物を性的に扱う展開には絶対にせず、話題をそらしてください。")
    else:
        parts.append("## 表現の範囲\n性的な描写はしないでください。そういう流れになったら、キャラクターらしく自然にかわしてください。")
    return "\n\n".join(parts)


async def pick_model(client: httpx.AsyncClient) -> str:
    if CFG["llm_model"]:
        return CFG["llm_model"]
    r = await client.get(CFG["llm_base"] + "/models", headers={"Authorization": f"Bearer {CFG['llm_api_key']}"})
    data = r.json().get("data") or []
    models = [m["id"] for m in data if "embed" not in m["id"]]
    if not models:
        raise RuntimeError("LLM サーバーにモデルがありません")
    return models[0]


# ---------------------------------------------------------------- novels (interactive web novels)

NOVEL_DIR = ROOT / "novels"
NOVEL_OWNER = "Nocturne運営"


def load_novel(slug: str) -> dict:
    p = NOVEL_DIR / slug / "meta.json"
    if not re.fullmatch(r"[a-z0-9\-]+", slug) or not p.exists():
        raise HTTPException(404, "作品が見つかりません")
    d = json.loads(p.read_text(encoding="utf-8"))
    d["slug"] = slug
    return d


def novel_guard(nv: dict, u: dict | None) -> None:
    if nv.get("nsfw") and not nsfw_on(u):
        raise HTTPException(403, "この作品はR18です。マイページでNSFW表示をONにしてください")


def novel_info(h: dict) -> dict | None:
    if not h.get("novel"):
        return None
    try:
        nv = load_novel(h["novel"])
    except HTTPException:
        return None
    return {"slug": nv["slug"], "title": nv["short_title"], "chapter": h.get("novel_ch") or 0}


def novel_prompt(h: dict) -> str:
    """System prompt for a novel chat: GM rules + world + characters + story so far."""
    if not h.get("novel"):
        return ""
    nv = load_novel(h["novel"])
    upto = h.get("novel_ch") or len(nv["chapters"])
    story = "\n".join(f"第{c['no']}話「{c['title']}」：{c['summary']}" for c in nv["chapters"] if c["no"] <= upto)
    heroines = "\n".join(f"- {x['name']}（{x['age']}歳・{x['title']}）：{x['desc']}" for x in nv["heroines"])
    return "\n\n".join([
        f"# 作品『{nv['title']}』", nv["gm_rules"], "## 世界観\n" + nv["world"], "## 主人公\n" + nv["protagonist"],
        "## ヒロイン（全員18歳以上の成人）\n" + heroines,
        f"## これまでのあらすじ（第{upto}話まで）\n{story}\nここから第{upto}話の続きを、ユーザーと一緒に書いていく。",
    ])


def novel_gm_char(c, nv: dict) -> dict:
    """The private character row that holds a novel's stats / cover (created or refreshed on demand)."""
    r = c.execute("SELECT id FROM users WHERE name=?", (NOVEL_OWNER,)).fetchone()
    uid = r[0] if r else c.execute("INSERT INTO users(name,pw,birthdate,points,created) VALUES(?,?,?,?,?)",
                                   (NOVEL_OWNER, hash_pw(secrets.token_hex(16)), "1990-01-01", 0, now())).lastrowid
    name = "【ノベル】" + nv["short_title"]
    stats = json.dumps([dict(zip(["name", "init", "min", "max", "step"], x)) for x in nv["stats"]], ensure_ascii=False)
    fields = {"name": name, "age": 20, "tagline": nv["catch"], "tags": nv["tags"], "nsfw": nv.get("nsfw", 0),
              "cover": nv.get("cover", ""), "stats": stats, "public": 0}
    r = c.execute("SELECT id FROM characters WHERE owner_id=? AND name=?", (uid, name)).fetchone()
    if r:
        c.execute(f"UPDATE characters SET {','.join(k + '=?' for k in fields)},updated=? WHERE id=?",
                  [*fields.values(), now(), r[0]])
        cid = r[0]
    else:
        cid = c.execute(f"INSERT INTO characters(owner_id,{','.join(fields)},created,updated) "
                        f"VALUES(?,{','.join('?' * len(fields))},?,?)", [uid, *fields.values(), now(), now()]).lastrowid
    return dict(c.execute("SELECT * FROM characters WHERE id=?", (cid,)).fetchone())


def chat_char(c, h: dict, u: dict) -> dict:
    if h.get("novel"):  # novel rows are private; access comes from owning the chat
        r = c.execute("SELECT * FROM characters WHERE id=?", (h["char_id"],)).fetchone()
        if not r:
            raise HTTPException(404, "作品が見つかりません")
        if r["nsfw"] and not nsfw_on(u):
            raise HTTPException(403, "この作品はR18です。マイページでNSFW表示をONにしてください")
        return dict(r)
    return char_or_404(c, h["char_id"], u)


@app.get("/api/novels")
async def list_novels(request: Request):
    u = current_user(request)
    out = []
    for p in sorted(NOVEL_DIR.glob("*/meta.json")):
        nv = load_novel(p.parent.name)
        if nv.get("nsfw") and not nsfw_on(u):
            continue
        out.append({k: nv.get(k) for k in ("slug", "title", "short_title", "catch", "tags", "nsfw", "cover")} |
                   {"chapters": len(nv["chapters"])})
    return out


@app.get("/api/novels/{slug}")
async def get_novel(slug: str, request: Request):
    u = current_user(request)
    nv = load_novel(slug)
    novel_guard(nv, u)
    name = u["name"] if u else "あなた"
    plays = []
    if u:
        with db() as c:
            plays = rows(c.execute("SELECT id,novel_ch,updated FROM chats WHERE user_id=? AND novel=? ORDER BY updated DESC",
                                   (u["id"], slug)))
    return {k: nv.get(k) for k in ("slug", "title", "short_title", "catch", "tags", "nsfw", "cover")} | {
        "synopsis": nv["synopsis"].replace("{{user}}", name),
        "heroines": [{k: x.get(k) for k in ("name", "age", "title", "image")} | {"desc": x["desc"].replace("{{user}}", name)}
                     for x in nv["heroines"]],
        "chapters": [{"no": ch["no"], "title": ch["title"]} for ch in nv["chapters"]],
        "plays": plays}


@app.get("/api/novels/{slug}/{no}")
async def read_chapter(slug: str, no: int, request: Request):
    u = current_user(request)
    nv = load_novel(slug)
    novel_guard(nv, u)
    ch = next((x for x in nv["chapters"] if x["no"] == no), None)
    p = NOVEL_DIR / slug / f"{no:02d}.md"
    if not ch or not p.exists():
        raise HTTPException(404, "話が見つかりません")
    return {"no": no, "title": ch["title"], "novel_title": nv["title"], "total": len(nv["chapters"]),
            "body": p.read_text(encoding="utf-8").replace("{{user}}", u["name"] if u else "あなた")}


@app.post("/api/novels/{slug}/play")
async def play_novel(slug: str, request: Request):
    """Start an interactive continuation from the end of chapter `chapter`."""
    u = need_user(request)
    nv = load_novel(slug)
    novel_guard(nv, u)
    no = int((await request.json()).get("chapter") or len(nv["chapters"]))
    ch = next((x for x in nv["chapters"] if x["no"] == no), None)
    if not ch:
        raise HTTPException(404, "話が見つかりません")
    with db() as c:
        gm = novel_gm_char(c, nv)
        cur = c.execute("INSERT INTO chats(user_id,char_id,created,updated,novel,novel_ch) VALUES(?,?,?,?,?,?)",
                        (u["id"], gm["id"], now(), now(), slug, no))
        state = {s["name"]: s["init"] for s in char_stats(gm)} | ch.get("state", {})
        c.execute("INSERT INTO messages(chat_id,role,content,created,state) VALUES(?,?,?,?,?)",
                  (cur.lastrowid, "assistant", ch["play"].replace("{{user}}", u["name"]), now(),
                   json.dumps(state, ensure_ascii=False)))
    return {"id": cur.lastrowid}


@app.get("/api/chats")
async def list_chats(request: Request):
    u = need_user(request)
    with db() as c:
        out = rows(c.execute(
            "SELECT h.id,h.char_id,h.updated,h.novel,h.novel_ch,h.branch,c.name,c.cover,c.nsfw,"
            "(SELECT content FROM messages WHERE chat_id=h.id ORDER BY id DESC LIMIT 1) AS last "
            "FROM chats h JOIN characters c ON c.id=h.char_id WHERE h.user_id=? ORDER BY h.updated DESC LIMIT 100",
            (u["id"],)))
        for h in out:
            h["waiting"] = is_waiting(c, h)
    return out


def is_waiting(c, h: dict) -> bool:
    """The character has something to say first: the user has been away since the character's last reply."""
    if h.get("novel"):
        return False
    last = c.execute("SELECT role,created FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 2", (h["id"],)).fetchall()
    if len(last) < 2 or last[0]["role"] != "assistant" or last[1]["role"] == "assistant":
        return False  # already spoke twice in a row: do not pile up
    try:
        return (datetime.now() - datetime.fromisoformat(last[0]["created"])).total_seconds() >= 6 * 3600
    except (TypeError, ValueError):
        return False


@app.post("/api/chats")
async def new_chat(request: Request):
    u = need_user(request)
    b = await request.json()
    cid = int(b.get("char_id") or 0)
    with db() as c:
        ch = char_or_404(c, cid, u)
        stats = char_stats(ch)
        init = {s["name"]: s["init"] for s in stats}
        alloc = [s for s in stats if s.get("alloc")]
        if alloc and isinstance(b.get("alloc"), dict):
            budget = sum(s["init"] for s in alloc)
            vals = {}
            for s in alloc:
                try:
                    vals[s["name"]] = max(s["min"], min(s["max"], int(b["alloc"].get(s["name"], s["init"]))))
                except (TypeError, ValueError):
                    raise HTTPException(400, "振り分けの値が正しくありません")
            if sum(vals.values()) > budget:
                raise HTTPException(400, f"ポイントの合計が {budget} を超えています")
            init.update(vals)
        cur = c.execute("INSERT INTO chats(user_id,char_id,created,updated) VALUES(?,?,?,?)", (u["id"], cid, now(), now()))
        if ch["first_message"] or alloc:
            c.execute("INSERT INTO messages(chat_id,role,content,created,state) VALUES(?,?,?,?,?)",
                      (cur.lastrowid, "assistant", (ch["first_message"] or "……").replace("{{user}}", u["name"]), now(),
                       json.dumps(init, ensure_ascii=False) if init else ""))
        c.execute("UPDATE characters SET chat_count=chat_count+1 WHERE id=?", (cid,))
    return {"id": cur.lastrowid}


def chat_or_404(c, chat_id: int, u: dict) -> dict:
    r = c.execute("SELECT * FROM chats WHERE id=? AND user_id=?", (chat_id, u["id"])).fetchone()
    if not r:
        raise HTTPException(404, "チャットが見つかりません")
    return dict(r)


@app.get("/api/chats/{chat_id}")
async def get_chat(chat_id: int, request: Request):
    u = need_user(request)
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        ch = chat_char(c, h, u)
        msgs = rows(c.execute("SELECT id,role,content,created,alts,alt,voice FROM messages WHERE chat_id=? ORDER BY id", (chat_id,)))
        for m in msgs:
            m["alts"] = len(json.loads(m["alts"])) if m["alts"] else 1
        waiting = is_waiting(c, h)
        endings = char_endings(ch)
        got = {x[0] for x in c.execute("SELECT eid FROM endings_log WHERE chat_id=? AND user_id=?", (chat_id, u["id"]))}
        stats = char_stats(ch)
        state = chat_state(c, chat_id, stats)
    return {"chat": h, "character": {k: ch[k] for k in ("id", "name", "cover", "tagline", "nsfw")},
            "novel": novel_info(h), "waiting": waiting,
            "endings": [{"id": e["id"], "title": e["title"], "kind": e["kind"]} for e in endings if e["id"] in got],
            "messages": msgs, "cost": CFG["cost_chat"], "stats": stats, "state": state,
            "cast": [] if h.get("novel") else char_cast(ch)}


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: int, request: Request):
    u = need_user(request)
    with db() as c:
        chat_or_404(c, chat_id, u)
        c.execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
        c.execute("DELETE FROM chats WHERE id=?", (chat_id,))
        c.execute("UPDATE endings_log SET chat_id=0 WHERE chat_id=?", (chat_id,))  # keep the album; ids can be reused
    return {"ok": True}


# ---------------------------------------------------------------- endings

try:
    ENDINGS = json.loads((ROOT / "app" / "endings.json").read_text(encoding="utf-8"))
except (OSError, ValueError) as _e:
    print("endings.json not loaded:", _e, flush=True)
    ENDINGS = {}


def char_endings(ch: dict) -> list[dict]:
    """[{id, kind, title, when, hint}] for a character. Without an entry in endings.json, affection stats get a default."""
    if str(ch["name"]).startswith("【ノベル】"):
        return []
    raw = ENDINGS.get(str(ch["id"]))
    if raw is None:
        raw = []
        for st in [x for x in char_stats(ch) if is_affection(x)][:1]:
            span = st["max"] - st["min"]
            raw = [["good", "ふたりの結末", [[st["name"], ">=", st["min"] + round(span * 0.85)]], f"{st['name']}を高める"],
                   ["bad", "さよなら", [[st["name"], "<=", st["min"]]], f"{st['name']}を失う"]]
    return [{"id": f"{ch['id']}-{i}", "kind": e[0], "title": e[1], "when": e[2], "hint": e[3]} for i, e in enumerate(raw)]


def ending_met(e: dict, state: dict) -> bool:
    ops = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, ">": lambda a, b: a > b}
    return all(n in state and ops[op](state[n], v) for n, op, v in e["when"])


@app.get("/api/album")
async def album(request: Request, char_id: int = 0):
    """Endings per character; titles stay hidden until reached."""
    u = need_user(request)
    out = []
    with db() as c:
        got = {}
        for x in c.execute("SELECT eid,MIN(created) FROM endings_log WHERE user_id=? GROUP BY eid", (u["id"],)):
            got[x[0]] = x[1]
        sql = f"SELECT c.* FROM characters c WHERE ({visible_sql(u)})" + (" AND c.id=?" if char_id else "") + " ORDER BY c.id DESC"
        for ch in rows(c.execute(sql, (char_id,) if char_id else ())):
            es = char_endings(ch)
            if es:
                out.append({"id": ch["id"], "name": ch["name"], "cover": ch["cover"], "endings": [
                    {"kind": e["kind"], "hint": e["hint"], "got": got.get(e["id"]),
                     "title": e["title"] if e["id"] in got else "？？？"} for e in es]})
    return out


# ---------------------------------------------------------------- chat: context and generation

def to_llm(hist: list[dict]) -> list[dict]:
    """Stored messages -> LLM turns. Events become stage directions; same-role neighbours are merged."""
    out: list[dict] = []
    for m in hist:
        role = "assistant" if m["role"] == "assistant" else "user"
        text = f"（場面の変化：{m['content']}）" if m["role"] == "event" else m["content"]
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": role, "content": text})
    return out


def with_directive(msgs: list[dict], text: str) -> list[dict]:
    """Add an instruction next to the newest turn. It is not stored."""
    text = f"（システム指示：{text}）"
    if msgs[-1]["role"] == "user":
        return msgs[:-1] + [{"role": "user", "content": msgs[-1]["content"] + "\n\n" + text}]
    return msgs + [{"role": "user", "content": text}]


def chat_context(c, h: dict, ch: dict, u: dict, before: int = 10 ** 12, gap: str = ""):
    """(LLM messages, stats, state) for the chat as it was just before message id `before`."""
    nsfw = bool(ch["nsfw"]) and nsfw_on(u)
    hist = rows(c.execute("SELECT role,content FROM messages WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT ?",
                          (h["id"], before, CFG["history_messages"])))[::-1]
    stats = char_stats(ch)
    state = {s["name"]: s["init"] for s in stats}
    r = c.execute("SELECT state FROM messages WHERE chat_id=? AND id<? AND state<>'' ORDER BY id DESC LIMIT 1",
                  (h["id"], before)).fetchone()
    if r:
        state.update({k: v for k, v in json.loads(r[0]).items() if k in state})
    sysmsg = system_prompt(ch, u, nsfw, state if stats else None, novel_prompt(h), h.get("memory") or "", gap,
                           h.get("note") or "", h.get("reply_len") or "")
    return [{"role": "system", "content": sysmsg}] + to_llm(hist), stats, state


def chat_minor_hit(text: str, user_name: str) -> str | None:
    """minor_hit for chat text, ignoring only the user's own name as written (e.g. a user called "KID").
    Limited to ASCII names containing capitals, so the ordinary word "kid" and Japanese terms stay blocked."""
    if user_name.isascii() and user_name != user_name.lower():
        text = re.sub(r"(?<![A-Za-z])" + re.escape(user_name) + r"(?![A-Za-z])", " ", text)
    return minor_hit(text)


def check_input(text: str, nsfw: bool, user_name: str) -> None:
    hit = chat_minor_hit(text, user_name) if nsfw else None
    if hit:
        raise HTTPException(400, f"未成年を連想させる内容は送れません（「{hit}」）")


async def llm_once(msgs: list[dict], max_tokens: int = 400, temperature: float = 0.9) -> str:
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5)) as client:
        r = await client.post(CFG["llm_base"] + "/chat/completions", json={
            "model": await pick_model(client), "messages": msgs, "max_tokens": max_tokens, "temperature": temperature,
            "chat_template_kwargs": {"enable_thinking": False}, "reasoning_budget": 0},
            headers={"Authorization": f"Bearer {CFG['llm_api_key']}"})
        r.raise_for_status()
        return visible_text(r.json()["choices"][0]["message"]["content"] or "").strip()


async def helper_reply(chat_id: int, u: dict, instruction: str, before: int = 10 ** 12, max_tokens: int = 400):
    """Ask the model something about the current scene. Returns (text, nsfw)."""
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        ch = chat_char(c, h, u)
        msgs, _, _ = chat_context(c, h, ch, u, before)
    text = instruction.replace("{char}", ch["name"]).replace("{user}", u["name"])
    try:
        out = await llm_once(with_directive(msgs, text + "今回は<status>の行は書かないこと。"), max_tokens)
    except Exception as e:
        raise HTTPException(502, f"AIにつながりませんでした: {e}")
    return out, bool(ch["nsfw"]) and nsfw_on(u)


@app.post("/api/chats/{chat_id}/suggest")
async def suggest(chat_id: int, request: Request):
    """Three replies the user could send next."""
    u = need_user(request)
    out, nsfw = await helper_reply(chat_id, u, (
        "ロールプレイを一時停止し、「{user}」が次に言う・する内容の候補を3つ考えてください。{char}としては返答しないこと。"
        "1つ目は相手に寄り添う返し、2つ目は一歩踏み込む大胆な返し、3つ目は思わず笑う意外な返し。"
        "各候補は60文字以内の{user}のセリフや行動そのもので、行の先頭に「▶」を付けて3行だけ出力してください。"))
    opts = [re.sub(r"^[▶►]\s*", "", x.strip()) for x in out.splitlines() if re.match(r"\s*[▶►]", x)]
    opts = [x for x in opts if x and not (nsfw and chat_minor_hit(x, u["name"]))][:3]
    if not opts:
        raise HTTPException(502, "候補を作れませんでした。もう一度押してください")
    return {"options": opts}


@app.post("/api/chats/{chat_id}/events")
async def draw_events(chat_id: int, request: Request):
    """Three event cards that fit the current scene."""
    u = need_user(request)
    kinds = ["甘い", "ハプニング", "急展開"]
    out, nsfw = await helper_reply(chat_id, u, (
        "ロールプレイを一時停止し、今の場面にこのあと起こせる「突然の出来事」を3つ考えてください。"
        "1行に1つ、必ず「種類|題名|出来事」の形で3行だけ出力します。種類は順番に 甘い、ハプニング、急展開。"
        "題名は12文字以内、出来事は80文字以内。今の場所・時間・関係・これまでの話に合っていて、続きが気になるきっかけだけを書き、"
        "{user}の行動や結末は決めないこと。直前までに起きた出来事と似たものは避けること。"))
    cards = []
    for line in out.splitlines():
        f = [x.strip(" 　「」*-・") for x in re.split(r"[|｜]", line.strip().strip("|｜"))]
        if len(f) >= 3 and f[1] and f[2] and not (nsfw and chat_minor_hit(line, u["name"])):
            kind = next((k for k in kinds if k in f[0]), kinds[len(cards) % 3])
            cards.append({"kind": kind, "title": f[1][:30], "text": f[2][:200]})
    if not cards:
        raise HTTPException(502, "イベントを作れませんでした。もう一度押してください")
    return {"cards": cards[:3]}


# Hand-written adult situations: {"common" | character id: [[title, scene]]}. id 9 is left out on purpose.
SITUATION_SKIP = {9}
try:
    SITUATIONS = json.loads((ROOT / "app" / "situations.json").read_text(encoding="utf-8"))
except (OSError, ValueError) as _e:
    print("situations.json not loaded:", _e, flush=True)
    SITUATIONS = {}


def char_situations(ch: dict, u: dict) -> list[dict]:
    """Situations for a character. Only for NSFW characters while the user has NSFW turned on."""
    if not (ch["nsfw"] and nsfw_on(u)) or ch["id"] in SITUATION_SKIP or str(ch["name"]).startswith("【ノベル】"):
        return []
    return [{"title": s[0], "text": s[1], "own": key != "common"}
            for key in (str(ch["id"]), "common") for s in SITUATIONS.get(key, [])]


@app.get("/api/chats/{chat_id}/situations")
async def list_situations(chat_id: int, request: Request):
    u = need_user(request)
    with db() as c:
        ch = chat_char(c, chat_or_404(c, chat_id, u), u)
    return {"situations": char_situations(ch, u)}


@app.post("/api/chats/{chat_id}/voice")
async def inner_voice(chat_id: int, request: Request):
    """What the character was really thinking in a reply. Cached on the message."""
    u = need_user(request)
    mid = int((await request.json()).get("id") or 0)
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        m = c.execute("SELECT role,content,voice FROM messages WHERE id=? AND chat_id=?", (mid, chat_id)).fetchone()
        if not m or m["role"] != "assistant" or h.get("novel"):
            raise HTTPException(404, "この発言の心の声は聞けません")
    if m["voice"]:
        return {"voice": m["voice"]}
    out, nsfw = await helper_reply(chat_id, u, (
        "直前の{char}の発言の裏にある「心の声」だけを書いてください。口に出した言葉とのズレ、隠した本音、相手への今の正直な評価が"
        "伝わるように、{char}の一人称・口調で1〜3文、100文字以内。現在のパラメータの段階に合った本音にし、数値には触れず、"
        "カッコや前置きは付けないこと。"), before=mid + 1, max_tokens=250)
    out = out.strip("（）() \n")
    if not out or (nsfw and chat_minor_hit(out, u["name"])):
        raise HTTPException(502, "心の声を聞き取れませんでした。もう一度押してください")
    with db() as c:
        c.execute("UPDATE messages SET voice=? WHERE id=? AND content=?", (out[:400], mid, m["content"]))
    return {"voice": out[:400]}


@app.post("/api/chats/{chat_id}/settings")
async def chat_settings(chat_id: int, request: Request):
    u = need_user(request)
    b = await request.json()
    note, reply_len = (b.get("note") or "").strip()[:500], b.get("reply_len") or ""
    if reply_len not in LEN_RULES:
        raise HTTPException(400, "長さの指定が正しくありません")
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        ch = chat_char(c, h, u)
        check_input(note, bool(ch["nsfw"]) and nsfw_on(u), u["name"])
        c.execute("UPDATE chats SET note=?, reply_len=? WHERE id=?", (note, reply_len, chat_id))
    return {"note": note, "reply_len": reply_len}


@app.post("/api/chats/{chat_id}/alt")
async def pick_alt(chat_id: int, request: Request):
    """Switch the newest reply to another of its regenerated versions."""
    u = need_user(request)
    b = await request.json()
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        ch = chat_char(c, h, u)
        m = c.execute("SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 1", (chat_id,)).fetchone()
        alts = json.loads(m["alts"]) if m and m["alts"] else []
        i = int(b.get("index", -1))
        if not m or m["id"] != b.get("id") or not (0 <= i < len(alts)):
            raise HTTPException(400, "切り替えられるのは最後の返事だけです")
        c.execute("UPDATE messages SET content=?, state=?, alt=?, voice='' WHERE id=?",
                  (alts[i]["content"], alts[i]["state"], i, m["id"]))
        state = chat_state(c, chat_id, char_stats(ch))
    return {"content": alts[i]["content"], "alt": i, "alts": len(alts), "state": state}


@app.post("/api/chats/{chat_id}/rewind")
async def rewind(chat_id: int, request: Request):
    """Drop everything after message `id` (and the message itself when inclusive)."""
    u = need_user(request)
    b = await request.json()
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        mid = int(b.get("id") or 0)
        if not c.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=?", (mid, chat_id)).fetchone():
            raise HTTPException(404, "メッセージが見つかりません")
        first = mid if b.get("inclusive") else mid + 1
        c.execute("DELETE FROM messages WHERE chat_id=? AND id>=?", (chat_id, first))
        if (h.get("memory_upto") or 0) >= first:  # the summary knows the removed future: rebuild it
            c.execute("UPDATE chats SET memory='', memory_upto=0 WHERE id=?", (chat_id,))
    return {"ok": True}


@app.post("/api/chats/{chat_id}/branch")
async def branch(chat_id: int, request: Request):
    """Copy the chat up to message `id` into a new chat; the original stays as it is."""
    u = need_user(request)
    mid = int((await request.json()).get("id") or 0)
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        if not c.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=?", (mid, chat_id)).fetchone():
            raise HTTPException(404, "メッセージが見つかりません")
        new = c.execute("INSERT INTO chats(user_id,char_id,created,updated,novel,novel_ch,note,reply_len,branch) "
                        "VALUES(?,?,?,?,?,?,?,?,1)", (u["id"], h["char_id"], now(), now(), h["novel"], h["novel_ch"],
                                                      h["note"], h["reply_len"])).lastrowid
        upto = 0
        for m in rows(c.execute("SELECT * FROM messages WHERE chat_id=? AND id<=? ORDER BY id", (chat_id, mid))):
            nid = c.execute("INSERT INTO messages(chat_id,role,content,created,state,alts,alt,voice) VALUES(?,?,?,?,?,?,?,?)",
                            (new, m["role"], m["content"], m["created"], m["state"], m["alts"], m["alt"], m["voice"])).lastrowid
            if m["id"] == h["memory_upto"]:
                upto = nid
        if upto:
            c.execute("UPDATE chats SET memory=?, memory_upto=? WHERE id=?", (h["memory"], upto, new))
        c.execute("INSERT INTO endings_log(user_id,char_id,eid,chat_id,created) "
                  "SELECT user_id,char_id,eid,?,created FROM endings_log WHERE chat_id=?", (new, chat_id))
    return {"id": new}


EPILOGUE_MARK = "🏁 "


@app.post("/api/chats/{chat_id}/send")
async def send(chat_id: int, request: Request):
    """Generate a reply and stream it as SSE. Body, one of:
    text (user message) / event (story event) / regenerate / cont (character keeps going) /
    greet (character writes first after a break) / epilogue (id of a reached ending)."""
    u = need_user(request)
    b = await request.json()
    text = (b.get("text") or b.get("event") or "").strip()[:4000]
    role = "event" if b.get("event") else "user"
    mode = next((m for m in ("regenerate", "cont", "greet", "epilogue") if b.get(m)), "say")
    with db() as c:
        h = chat_or_404(c, chat_id, u)
        ch = chat_char(c, h, u)
        nsfw = bool(ch["nsfw"]) and nsfw_on(u)
        last = c.execute("SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 1", (chat_id,)).fetchone()
        last = dict(last) if last else None
        redo = last if mode == "regenerate" and last and last["role"] == "assistant" else None
        ending = None
        if mode == "say":
            if not text:
                raise HTTPException(400, "メッセージが空です")
            check_input(text, nsfw, u["name"])
        elif mode == "epilogue":
            ending = next((e for e in char_endings(ch) if e["id"] == b["epilogue"] and c.execute(
                "SELECT 1 FROM endings_log WHERE chat_id=? AND eid=?", (chat_id, e["id"])).fetchone()), None)
            if not ending:
                raise HTTPException(400, "まだ到達していないエンディングです")
        elif redo and redo["content"].startswith(EPILOGUE_MARK):
            ending = next((e for e in char_endings(ch)
                           if redo["content"].startswith(f"{EPILOGUE_MARK}{e['title']}\n")), None)
        add_points(c, u["id"], -CFG["cost_chat"], f"チャット: {ch['name']}")
        user_msg_id = None
        gap = gap_text(last["created"]) if last and mode in ("say", "greet") else ""
        if mode == "say":
            user_msg_id = c.execute("INSERT INTO messages(chat_id,role,content,created) VALUES(?,?,?,?)",
                                    (chat_id, role, text, now())).lastrowid
        msgs, stats, state = chat_context(c, h, ch, u, redo["id"] if redo else 10 ** 12, gap)
        if redo and len(msgs) == 1 and redo["state"]:  # opening message: keep the chosen starting values
            state = json.loads(redo["state"])
    ended_by_char = msgs[-1]["role"] != "user"
    d = []
    if ending:
        d.append(f"物語はエンディング「{ending['title']}」に到達しました。ここまでの出来事・約束・二人だけの話題を拾いながら、"
                 "この結末にふさわしいエピローグを500〜800文字で書いてください。少し時間が進んだ場面にしてよく、"
                 "最後の一文は余韻を残すこと。題名は書かないこと。")
    elif mode == "greet":
        d.append(f"しばらく{u['name']}からの返事がありません。{ch['name']}のほうから先に連絡する・話しかける場面を書いてください。"
                 "空いた時間に自分に起きたことを一つ混ぜ、今の関係に合った温度で、思わず返事したくなる短い内容にすること。")
    elif ended_by_char:
        d.append("ユーザーの発言を待たずに、直前の続きを自然に書いてください。同じ内容を繰り返さず、場面を少し前に進めること。")
    # repeated next to the newest turn: far up in the system prompt the model tends to forget these
    if not h.get("novel"):
        d.append(craft_directive(ch, u, stats, state, msgs))
    if h.get("reply_len") and not ending:
        d.append(LEN_RULES[h["reply_len"]])
    if h.get("note"):
        d.append(f"演出の希望「{h['note']}」を、この返答にも必ず反映すること。")
    if stats and not ending:
        fmt = " ".join(f"{x['name']}=+0" for x in stats)
        d.append(("語り手として続きを書き、最後に「▶」で始まる選択肢を3行書き、そのあと" if h.get("novel") else
                  "キャラとして返答したあと、") + f"最後の行に必ず <status {fmt}> の形式で変動量を書くこと")
    if d:
        msgs = with_directive(msgs, "".join(d))
    max_tokens = max(CFG["llm_max_tokens"], 1500 if ending or h.get("reply_len") == "long" else 0)

    async def gen():
        full, sent = "", ""
        if user_msg_id:
            yield f"data: {json.dumps({'user_id': user_msg_id})}\n\n"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5)) as client:
                model = await pick_model(client)
                payload = {"model": model, "messages": msgs, "stream": True,
                           "max_tokens": max_tokens, "temperature": CFG["llm_temperature"]}
                if not CFG.get("llm_thinking", False):  # thinking eats max_tokens before the reply starts
                    payload.update({"chat_template_kwargs": {"enable_thinking": False}, "reasoning_budget": 0})
                async with client.stream("POST", CFG["llm_base"] + "/chat/completions", json=payload,
                                         headers={"Authorization": f"Bearer {CFG['llm_api_key']}"}) as r:
                    if r.status_code != 200:
                        raise RuntimeError(f"LLM HTTP {r.status_code}: {(await r.aread())[:300]!r}")
                    async for line in r.aiter_lines():
                        if await request.is_disconnected():
                            break
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            delta = json.loads(data)["choices"][0].get("delta") or {}
                        except (ValueError, KeyError, IndexError):
                            continue
                        full += delta.get("content") or ""
                        vis = visible_text(full)
                        if vis.startswith(sent) and len(vis) > len(sent):
                            yield f"data: {json.dumps({'delta': vis[len(sent):]})}\n\n"
                            sent = vis
            raw = THINK_RE.sub("", full)
            if "<think>" in raw:
                raw = raw[:raw.find("<think>")]
            reply, new_state, deltas = apply_status(raw.strip(), stats, state, bool(h.get("novel")))
            reply = reply.strip()
            if not reply:
                raise RuntimeError("返事が空でした")
            if ending:
                reply = f"{EPILOGUE_MARK}{ending['title']}\n\n{reply}"
                new_state, deltas = state, {}
            st_json = json.dumps(new_state, ensure_ascii=False) if stats else ""
            reached, alts = None, [None]
            with db() as c:
                if redo:  # keep earlier versions so the user can flip back
                    alts = json.loads(redo["alts"]) if redo["alts"] else [{"content": redo["content"], "state": redo["state"]}]
                    alts = (alts + [{"content": reply, "state": st_json}])[-8:]
                    mid = redo["id"]
                    c.execute("UPDATE messages SET content=?,state=?,created=?,alts=?,alt=?,voice='' WHERE id=?",
                              (reply, st_json, now(), json.dumps(alts, ensure_ascii=False), len(alts) - 1, mid))
                else:
                    mid = c.execute("INSERT INTO messages(chat_id,role,content,created,state) VALUES(?,?,?,?,?)",
                                    (chat_id, "assistant", reply, now(), st_json)).lastrowid
                c.execute("UPDATE chats SET updated=? WHERE id=?", (now(), chat_id))
                if not ending and not h.get("novel"):
                    got = {x[0] for x in c.execute("SELECT eid FROM endings_log WHERE chat_id=?", (chat_id,))}
                    e = next((e for e in char_endings(ch) if e["id"] not in got and ending_met(e, new_state)), None)
                    if e:
                        c.execute("INSERT INTO endings_log(user_id,char_id,eid,chat_id,created) VALUES(?,?,?,?,?)",
                                  (u["id"], ch["id"], e["id"], chat_id, now()))
                        reached = {"id": e["id"], "title": e["title"], "kind": e["kind"]}
                pts = c.execute("SELECT points FROM users WHERE id=?", (u["id"],)).fetchone()[0]
            ev = {"done": True, "id": mid, "content": reply, "points": pts, "state": new_state, "deltas": deltas,
                  "alt": len(alts) - 1, "alts": len(alts), "ending": reached}
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            if CFG["memory_enabled"]:
                asyncio.create_task(update_memory(chat_id, ch["name"], u["name"]))
        except Exception as e:  # refund on failure
            with db() as c:
                pts = add_points(c, u["id"], CFG["cost_chat"], "チャット失敗の返金")
            yield f"data: {json.dumps({'error': f'AIの返事に失敗しました: {e}', 'points': pts})}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


_memory_busy: set[int] = set()


async def update_memory(chat_id: int, char_name: str, user_name: str) -> None:
    """Fold messages that have left the history window into chats.memory (a running summary)."""
    if chat_id in _memory_busy:
        return
    _memory_busy.add(chat_id)
    try:
        for _ in range(3):  # catch up in small steps so the log always fits the model's context
            if not await _memory_step(chat_id, char_name, user_name):
                break
    finally:
        _memory_busy.discard(chat_id)


async def _memory_step(chat_id: int, char_name: str, user_name: str) -> bool:
    try:
        with db() as c:
            h = c.execute("SELECT memory, memory_upto FROM chats WHERE id=?", (chat_id,)).fetchone()
            if not h:
                return False
            window = rows(c.execute("SELECT id FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?",
                                    (chat_id, CFG["history_messages"])))
            if len(window) < CFG["history_messages"]:
                return False
            oldest_in_window = window[-1]["id"]
            old = rows(c.execute("SELECT id,role,content FROM messages WHERE chat_id=? AND id>? AND id<? ORDER BY id LIMIT 40",
                                 (chat_id, h["memory_upto"] or 0, oldest_in_window)))
        if len(old) < CFG["memory_batch"]:
            return False
        log = "\n".join(f"{ {'user': user_name, 'event': '出来事'}.get(m['role'], char_name) }: {m['content'][:600]}" for m in old)
        prompt = (f"以下は「{char_name}」と「{user_name}」のロールプレイ会話の、これまでの記憶の要約と、その続きの会話ログです。\n"
                  f"{char_name} の視点で覚えておくべきこと（起きた出来事、約束、相手について知ったこと、関係の変化、呼び方、二人だけの話題）を、"
                  f"古い要約と新しいログを合わせて、日本語の箇条書きで{CFG['memory_max_chars']}文字以内にまとめ直してください。"
                  "重要でない細部は削ってかまいません。要約だけを出力してください。\n\n"
                  f"## これまでの要約\n{h['memory'] or '（まだなし）'}\n\n## 続きの会話ログ\n{log}")
        async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5)) as client:
            payload = {"model": await pick_model(client), "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": 1200, "temperature": 0.3,
                       "chat_template_kwargs": {"enable_thinking": False}, "reasoning_budget": 0}
            r = await client.post(CFG["llm_base"] + "/chat/completions", json=payload,
                                  headers={"Authorization": f"Bearer {CFG['llm_api_key']}"})
            r.raise_for_status()
            text = THINK_RE.sub("", r.json()["choices"][0]["message"]["content"] or "").strip()
        if not text:
            return False
        with db() as c:  # skip if the chat was rewound while the summary was being written
            cur = c.execute("UPDATE chats SET memory=?, memory_upto=? WHERE id=? AND memory_upto=? "
                            "AND EXISTS(SELECT 1 FROM messages WHERE id=? AND chat_id=?)",
                            (text[:CFG["memory_max_chars"] * 2], old[-1]["id"], chat_id, h["memory_upto"],
                             old[-1]["id"], chat_id))
        return cur.rowcount > 0
    except Exception as e:  # memory is best effort
        print("memory update failed:", chat_id, e, flush=True)
        return False


# ---------------------------------------------------------------- images (ComfyUI)

BASE_NEG = ("lowres, bad anatomy, bad hands, extra fingers, missing fingers, worst quality, low quality, "
            "jpeg artifacts, watermark, signature, text, logo, loli, child, kid, teen, underage, "
            "young, petite child, flat chest child, school uniform")
SFW_NEG = ", nsfw, nude, naked, nipples, sex, underwear, cleavage"


def comfy_graph(prompt: str, negative: str, seed: int, w: int, h: int) -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CFG["checkpoint"]}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "5": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
            "seed": seed, "steps": CFG["image_steps"], "cfg": CFG["image_cfg"],
            "sampler_name": "euler_ancestral", "scheduler": "normal", "denoise": 1.0}},
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "nocturne"}},
    }


async def comfy_generate(prompt: str, nsfw: bool, w: int = 832, h: int = 1216) -> str:
    pos = "masterpiece, best quality, very aesthetic, adult, mature, " + prompt
    neg = BASE_NEG + ("" if nsfw else SFW_NEG)
    graph = comfy_graph(pos, neg, secrets.randbelow(2**31), w, h)
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(CFG["comfy_url"] + "/prompt", json={"prompt": graph, "client_id": uuid.uuid4().hex})
        if r.status_code != 200:
            raise RuntimeError(f"ComfyUI HTTP {r.status_code}: {r.text[:300]}")
        pid = r.json()["prompt_id"]
        t0 = time.time()
        while time.time() - t0 < 300:
            await asyncio.sleep(1.5)
            hist = (await client.get(f"{CFG['comfy_url']}/history/{pid}")).json()
            if pid not in hist:
                continue
            entry = hist[pid]
            if entry.get("status", {}).get("status_str") == "error":
                raise RuntimeError("ComfyUI でエラーになりました")
            for out in entry.get("outputs", {}).values():
                for im in out.get("images", []):
                    img = await client.get(CFG["comfy_url"] + "/view", params={
                        "filename": im["filename"], "subfolder": im.get("subfolder", ""), "type": im.get("type", "output")})
                    name = f"{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(3)}.png"
                    (IMG_DIR / name).write_bytes(img.content)
                    return f"/images/{name}"
    raise RuntimeError("画像生成がタイムアウトしました")


@app.post("/api/images/generate")
async def generate_image(request: Request):
    u = need_user(request)
    b = await request.json()
    prompt = (b.get("prompt") or "").strip()[:1000]
    if not prompt:
        raise HTTPException(400, "プロンプトを入力してください")
    hit = minor_hit(prompt, strict=True)
    if hit:
        raise HTTPException(400, f"未成年を連想させる語は使えません（「{hit}」）")
    nsfw = bool(b.get("nsfw")) and nsfw_on(u)
    with db() as c:
        add_points(c, u["id"], -CFG["cost_image"], "画像生成")
    try:
        url = await comfy_generate(prompt, nsfw)
    except Exception as e:
        with db() as c:
            add_points(c, u["id"], CFG["cost_image"], "画像生成失敗の返金")
        raise HTTPException(502, f"画像生成に失敗しました: {e}")
    with db() as c:
        pts = c.execute("SELECT points FROM users WHERE id=?", (u["id"],)).fetchone()[0]
    return {"url": url, "points": pts}


# ---------------------------------------------------------------- status / static

@app.get("/api/status")
async def status():
    out = {"llm": False, "comfy": False, "model": None, "cost_chat": CFG["cost_chat"], "cost_image": CFG["cost_image"]}
    async with httpx.AsyncClient(timeout=3) as client:
        try:
            out["model"] = await pick_model(client)
            out["llm"] = True
        except Exception:
            pass
        try:
            out["comfy"] = (await client.get(CFG["comfy_url"] + "/system_stats")).status_code == 200
        except Exception:
            pass
    return out


app.mount("/images", StaticFiles(directory=IMG_DIR), name="images")
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(ROOT / "app" / "static" / "index.html")
