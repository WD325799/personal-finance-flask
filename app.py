# -*- coding: utf-8 -*-
"""
个人财务记账系统 —— Python(Flask) 版
在 PyCharm 里直接右键运行 app.py 即可（无需 Tomcat、无需 Java）。
接口与 Java 版完全一致，前端页面直接复用。
"""
import csv
import hashlib
import hmac
import io
import json
import math
import os
import random
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, Response, g, jsonify, redirect, request,
                   send_from_directory, session)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "finance.db")

os.makedirs(DATA_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(BASE_DIR, "config.env")


def load_config_file(path=CONFIG_PATH):
    """读取同目录下的 config.env（每行 KEY=VALUE，# 开头为注释）。

    已经存在的系统环境变量优先，所以服务器上由 systemd 注入的配置不会被文件覆盖。
    这样部署时既可以「改配置文件」，也可以「设环境变量」，二选一即可。
    """
    if not os.path.exists(path):
        return 0
    loaded = 0
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
                loaded += 1
    if loaded:
        print("[config] 已读取配置文件 %s（%d 项）" % (os.path.basename(path), loaded))
    return loaded


load_config_file()

app = Flask(__name__, static_folder=None)

# ---- 账号体系：注册 / 登录 / 退出 + 角色（管理员、普通用户），登录态用 Flask 会话
#      环境变量 FV_USER / FV_PASSWORD 只用于「首次初始化时创建管理员」，
#      之后一律在页面里登录；FV_SECRET 可固定会话密钥，不设则自动生成并保存在 data/secret.key
APP_USER = os.environ.get("FV_USER") or "admin"
APP_PASS = os.environ.get("FV_PASSWORD") or ""
_db_ready = False


def _secret_key():
    env = os.environ.get("FV_SECRET")
    if env:
        return env
    path = os.path.join(DATA_DIR, "secret.key")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            return key
    key = os.urandom(24).hex()
    with open(path, "w", encoding="utf-8") as f:
        f.write(key)
    return key


app.secret_key = _secret_key()
try:
    _sess_days = int(os.environ.get("FV_SESSION_DAYS") or 7)
except ValueError:
    _sess_days = 7
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=max(1, _sess_days)),
)

ROLE_NAMES = {"admin": "管理员", "user": "普通用户"}


def hash_pwd(pwd, salt=None):
    """PBKDF2-SHA256，格式：pbkdf2$轮数$盐$摘要，数据库里不存明文。"""
    salt = salt or os.urandom(8).hex()
    rounds = 120000
    dk = hashlib.pbkdf2_hmac("sha256", str(pwd).encode("utf-8"), salt.encode("utf-8"), rounds).hex()
    return "pbkdf2$%d$%s$%s" % (rounds, salt, dk)


def check_pwd(pwd, stored):
    try:
        _, rounds, salt, dk = str(stored).split("$")
        calc = hashlib.pbkdf2_hmac("sha256", str(pwd).encode("utf-8"),
                                   salt.encode("utf-8"), int(rounds)).hex()
        return hmac.compare_digest(calc, dk)
    except Exception:
        return False


def user_brief(u):
    return {"id": u["id"], "username": u["username"],
            "display": u["display_name"] or u["username"],
            "role": u["role"], "roleText": ROLE_NAMES.get(u["role"], u["role"]),
            "note": u["note"] or "", "created": u["created"] or "",
            "lastLogin": u["last_login"] or ""}


def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    u = get_db().execute("SELECT * FROM t_user WHERE id=?", (uid,)).fetchone()
    if not u or u["status"] != 1:
        session.clear()
        return None
    return u


def _deny(msg, code):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "msg": msg}), code
    return redirect("/login")


def login_required(fn):
    @wraps(fn)
    def wrap(*a, **kw):
        if current_user() is None:
            return _deny("请先登录", 401)
        return fn(*a, **kw)
    return wrap


def admin_required(fn):
    @wraps(fn)
    def wrap(*a, **kw):
        u = current_user()
        if u is None:
            return _deny("请先登录", 401)
        if u["role"] != "admin":
            return jsonify({"ok": False, "msg": "只有管理员可以做这个操作"}), 403
        return fn(*a, **kw)
    return wrap


OPEN_PATHS = ("/login", "/favicon.ico")
OPEN_PREFIX = ("/css/", "/js/", "/api/auth/")


@app.before_request
def _guard():
    global _db_ready
    if not _db_ready:                 # 用 gunicorn 直接导入 app:app 时也能自动建表
        init_db()
        _db_ready = True
    p = request.path
    if p in OPEN_PATHS or p.startswith(OPEN_PREFIX):
        return None
    if current_user() is None:
        return _deny("请先登录", 401)
    return None

DEFAULT_CATS = {
    2: ["餐饮", "交通", "购物", "居住", "娱乐", "医疗", "学习", "人情", "话费", "其他", "强制存款"],
    1: ["工资", "兼职", "奖学金", "理财", "其他"],
}

# 强制存款模式下自动记账用的分类：只进「记一笔」和统计，不参与三种消费方式的额度计算
FORCE_CAT = "强制存款"


# ---------------------------------------------------------------- 数据库
def get_db():
    if "db" not in g:
        # timeout：多线程 / 多 worker 同时写时先排队等锁，别直接抛 database is locked
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")      # 读写可以并行，减少 database is locked
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS t_transaction(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tx_date TEXT NOT NULL,
        tx_type INTEGER NOT NULL,
        category TEXT NOT NULL,
        amount REAL NOT NULL,
        note TEXT DEFAULT '')""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tx_date ON t_transaction(tx_date)")
    c.execute("""CREATE TABLE IF NOT EXISTS t_category(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        kind INTEGER NOT NULL,
        sort INTEGER DEFAULT 0,
        UNIQUE(name, kind))""")
    c.execute("""CREATE TABLE IF NOT EXISTS t_budget(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month TEXT NOT NULL,
        category TEXT NOT NULL,
        amount REAL NOT NULL,
        UNIQUE(month, category))""")
    # ---- 强制存款模式 ----
    c.execute("""CREATE TABLE IF NOT EXISTS t_force_config(
        id INTEGER PRIMARY KEY CHECK(id=1),
        target REAL DEFAULT 0,
        updated TEXT DEFAULT '')""")
    c.execute("""CREATE TABLE IF NOT EXISTS t_force_month(
        month TEXT PRIMARY KEY,
        target REAL DEFAULT 0,
        deposit REAL DEFAULT 0,
        settled INTEGER DEFAULT 0,
        net REAL DEFAULT 0,
        reward REAL DEFAULT 0,
        created TEXT DEFAULT '')""")
    c.execute("""CREATE TABLE IF NOT EXISTS t_force_bucket(
        month TEXT NOT NULL,
        bucket TEXT NOT NULL,
        base REAL DEFAULT 0,
        elastic REAL DEFAULT 0,
        shrink REAL DEFAULT 0,
        PRIMARY KEY(month, bucket))""")
    c.execute("""CREATE TABLE IF NOT EXISTS t_force_ledger(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        ym TEXT DEFAULT '',
        pool TEXT NOT NULL,
        kind TEXT NOT NULL,
        amount REAL NOT NULL,
        note TEXT DEFAULT '')""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_force_ledger_pool ON t_force_ledger(pool)")
    c.execute("""CREATE TABLE IF NOT EXISTS t_force_goal(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        price REAL NOT NULL,
        periods INTEGER DEFAULT 0,
        status TEXT DEFAULT 'active',
        created TEXT DEFAULT '',
        finished TEXT DEFAULT '')""")
    c.execute("INSERT OR IGNORE INTO t_force_config(id,target,updated) VALUES(1,0,'')")
    # ---- 账号：注册 / 登录 / 角色 ----
    c.execute("""CREATE TABLE IF NOT EXISTS t_user(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        display_name TEXT DEFAULT '',
        role TEXT NOT NULL DEFAULT 'user',
        status INTEGER NOT NULL DEFAULT 1,
        pwd TEXT NOT NULL DEFAULT '',
        note TEXT DEFAULT '',
        created TEXT DEFAULT '',
        last_login TEXT DEFAULT '')""")
    # 老库迁移：给资金流水补 goal_id（记录「买目标 / 还分期」用的是哪个目标）
    cols = [r[1] for r in c.execute("PRAGMA table_info(t_force_ledger)").fetchall()]
    if "goal_id" not in cols:
        c.execute("ALTER TABLE t_force_ledger ADD COLUMN goal_id INTEGER DEFAULT 0")
    for kind, names in DEFAULT_CATS.items():
        for i, name in enumerate(names):
            c.execute("INSERT OR IGNORE INTO t_category(name,kind,sort) VALUES(?,?,?)", (name, kind, i))
    # 空库时创建第一个管理员，避免装完进不去
    if c.execute("SELECT COUNT(*) FROM t_user").fetchone()[0] == 0:
        init_pwd = APP_PASS or "admin12345"
        c.execute("INSERT INTO t_user(username,display_name,role,status,pwd,note,created)"
                  " VALUES(?,?,?,?,?,?,?)",
                  (APP_USER, "账本主人", "admin", 1, hash_pwd(init_pwd),
                   "初始化创建，请到「用户管理」里修改密码",
                   datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        print("[init] 已创建管理员账号 %s，初始密码 %s，请登录后立即修改"
              % (APP_USER, init_pwd))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- 工具
def month_of(d):
    return d.strftime("%Y-%m")


def today_str():
    return date.today().isoformat()


def cur_month():
    return month_of(date.today())


def prev_month(m):
    y, mm = int(m[:4]), int(m[5:7])
    return f"{y - 1}-12" if mm == 1 else f"{y}-{mm - 1:02d}"


def next_month(m):
    y, mm = int(m[:4]), int(m[5:7])
    return f"{y + 1}-01" if mm == 12 else f"{y}-{mm + 1:02d}"


def days_in_month(m):
    y, mm = int(m[:4]), int(m[5:7])
    nxt = date(y + 1, 1, 1) if mm == 12 else date(y, mm + 1, 1)
    return (nxt - date(y, mm, 1)).days


def days_elapsed(m):
    if m == cur_month():
        return min(date.today().day, days_in_month(m))
    return days_in_month(m)


def r2(v):
    return round(float(v) + 1e-9, 2)


def money(v):
    return "¥{:,.2f}".format(float(v))


def pct(v):
    return "{:.1f}%".format(float(v))


def label(month):
    return "{}年{}月".format(month[:4], int(month[5:7]))


def body_json():
    if request.is_json:
        return request.get_json(silent=True) or {}
    return {k: v for k, v in request.form.items()}


def fail(msg, code=400):
    return jsonify({"ok": False, "msg": msg}), code


def norm_date(s):
    """把 2026/12/1、2026年12月1日、20261201 这类写法统一成 2026-12-01；认不出来就返回 None。"""
    raw = str(s or "").strip()
    if not raw:
        return today_str()
    t = raw.replace("/", "-").replace(".", "-").replace("年", "-").replace("月", "-").replace("日", " ")
    t = t.split(" ")[0]
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", t)      # 20261201
    if m:
        t = "%s-%s-%s" % (m.group(1), m.group(2), m.group(3))
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


# ---------------------------------------------------------------- 数据访问
def cats_of(kind):
    rows = get_db().execute("SELECT name FROM t_category WHERE kind=? ORDER BY sort,id", (kind,)).fetchall()
    return [r["name"] for r in rows]


def all_months():
    rows = get_db().execute("SELECT DISTINCT substr(tx_date,1,7) m FROM t_transaction ORDER BY m DESC").fetchall()
    months = [r["m"] for r in rows]
    if cur_month() not in months:
        months.insert(0, cur_month())
    return months


def tx_rows(month=None, type_=0, cat=None, kw=None, start=None, end=None):
    db = get_db()
    sql = "SELECT id, tx_date, tx_type, category, amount, note FROM t_transaction WHERE 1=1"
    args = []
    if month:
        sql += " AND substr(tx_date,1,7)=?"
        args.append(month)
    elif start and end:
        sql += " AND substr(tx_date,1,7)>=? AND substr(tx_date,1,7)<=?"
        args += [start, end]
    if type_ in (1, 2):
        sql += " AND tx_type=?"
        args.append(type_)
    if cat:
        sql += " AND category=?"
        args.append(cat)
    if kw:
        sql += " AND note LIKE ?"
        args.append("%" + kw + "%")
    sql += " ORDER BY tx_date DESC, id DESC"
    rows = db.execute(sql, args).fetchall()
    return [dict(id=r["id"], date=r["tx_date"], type=r["tx_type"], cat=r["category"],
                 amount=r2(r["amount"]), note=r["note"] or "") for r in rows]


def sums(month):
    rows = get_db().execute(
        "SELECT tx_type, SUM(amount) s FROM t_transaction WHERE substr(tx_date,1,7)=? GROUP BY tx_type",
        (month,)).fetchall()
    inc = exp = 0.0
    for r in rows:
        if r["tx_type"] == 1:
            inc = r["s"] or 0
        else:
            exp = r["s"] or 0
    return r2(inc), r2(exp)


def by_cat(month, kind):
    rows = get_db().execute(
        "SELECT category, SUM(amount) s, COUNT(*) c FROM t_transaction"
        " WHERE substr(tx_date,1,7)=? AND tx_type=? GROUP BY category ORDER BY s DESC",
        (month, kind)).fetchall()
    return [{"cat": r["category"], "amount": r2(r["s"]), "count": r["c"], "type": kind} for r in rows]


def daily_expense(month):
    rows = get_db().execute(
        "SELECT CAST(substr(tx_date,9,2) AS INTEGER) d, SUM(amount) s FROM t_transaction"
        " WHERE substr(tx_date,1,7)=? AND tx_type=2 GROUP BY d", (month,)).fetchall()
    mp = {r["d"]: r2(r["s"]) for r in rows}
    return [{"d": i, "amount": mp.get(i, 0.0)} for i in range(1, days_in_month(month) + 1)]


def get_budget(month):
    rows = get_db().execute("SELECT category, amount FROM t_budget WHERE month=?", (month,)).fetchall()
    total = 0.0
    cats = {}
    for r in rows:
        if r["category"] == "#total":
            total = r2(r["amount"])
        else:
            cats[r["category"]] = r2(r["amount"])
    return {"month": month, "total": total, "cats": cats}


def save_budget(month, total, cats):
    db = get_db()
    db.execute("DELETE FROM t_budget WHERE month=?", (month,))
    db.execute("INSERT OR REPLACE INTO t_budget(month,category,amount) VALUES(?,?,?)",
               (month, "#total", float(total or 0)))
    for k, v in (cats or {}).items():
        v = float(v or 0)
        if v > 0:
            db.execute("INSERT OR REPLACE INTO t_budget(month,category,amount) VALUES(?,?,?)",
                       (month, k, v))
    db.commit()


def tx_type_num(v):
    """前端传来的类型可能是 1/2，也可能是 'expense'/'income'/'支出'/'收入'，统一成 1=收入 2=支出。"""
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("expense", "支出", "out", "spend"):
            return 2
        if s in ("income", "收入", "in", "earn"):
            return 1
    try:
        t = int(v)
    except (TypeError, ValueError):
        return 2
    return 1 if t == 1 else 2


def insert_tx(d, type_, cat, amount, note):
    db = get_db()
    cur = db.execute("INSERT INTO t_transaction(tx_date,tx_type,category,amount,note) VALUES(?,?,?,?,?)",
                     (d, tx_type_num(type_), cat, float(amount), note or ""))
    db.commit()
    return cur.lastrowid


# ---------------------------------------------------------------- 页面
@app.route("/")
def index():
    return send_from_directory(WEB_DIR, "index.html")


@app.route("/css/<path:p>")
def css(p):
    return send_from_directory(os.path.join(WEB_DIR, "css"), p)


@app.route("/js/<path:p>")
def js(p):
    return send_from_directory(os.path.join(WEB_DIR, "js"), p)


@app.route("/favicon.ico")
def favicon():
    return "", 204


@app.route("/login")
def login_page():
    return send_from_directory(WEB_DIR, "login.html")


# ---------------------------------------------------------------- API
@app.route("/api/meta")
def api_meta():
    dates = [r["tx_date"] for r in get_db().execute("SELECT DISTINCT tx_date FROM t_transaction").fetchall()]
    today = today_str()
    streak = 0
    probe = date.today() if today in dates else date.today() - timedelta(days=1)
    while probe.isoformat() in dates:
        streak += 1
        probe -= timedelta(days=1)
    return jsonify({
        "today": today,
        "month": cur_month(),
        "cats": {"expense": cats_of(2), "income": cats_of(1)},
        "months": all_months(),
        "db": "sqlite",
        "streak": streak,
        "todayDone": today in dates,
        "totalCount": get_db().execute("SELECT COUNT(*) c FROM t_transaction").fetchone()["c"],
    })


@app.route("/api/tx", methods=["GET", "POST", "PUT", "DELETE"])
def api_tx():
    if request.method == "GET":
        month = request.args.get("month") or None
        type_ = 0 if str(request.args.get("type") or 0) in ("0", "", "all") else tx_type_num(request.args.get("type"))
        cat = request.args.get("cat") or None
        kw = request.args.get("kw") or None
        rows = tx_rows(month, type_, cat, kw)
        inc = sum(r["amount"] for r in rows if r["type"] == 1)
        exp = sum(r["amount"] for r in rows if r["type"] == 2)
        return jsonify({"rows": rows, "count": len(rows), "income": r2(inc), "expense": r2(exp),
                        "balance": r2(inc - exp)})

    data = body_json()
    if request.method == "POST":
        try:
            d = norm_date(data.get("date"))
            if not d:
                return fail("日期看不懂，请按 2026-12-01 填写")
            t = tx_type_num(data.get("type") if data.get("type") not in (None, "") else 2)
            cat = str(data.get("cat") or "其他").strip() or "其他"
            amt = float(data.get("amount") or 0)
            if amt <= 0:
                return fail("金额必须大于 0")
            new_id = insert_tx(d, t, cat, amt, str(data.get("note") or ""))
            return jsonify({"ok": True, "id": new_id})
        except Exception as e:
            return fail("保存失败：" + str(e))

    if request.method == "PUT":
        try:
            d = norm_date(data.get("date"))
            if not d:
                return fail("日期看不懂，请按 2026-12-01 填写")
            db = get_db()
            db.execute("UPDATE t_transaction SET tx_date=?,tx_type=?,category=?,amount=?,note=? WHERE id=?",
                       (d, tx_type_num(data.get("type")), data.get("cat"),
                        float(data.get("amount")), data.get("note") or "", int(data.get("id"))))
            db.commit()
            return jsonify({"ok": True})
        except Exception as e:
            return fail("修改失败：" + str(e))

    tid = request.args.get("id")
    db = get_db()
    db.execute("DELETE FROM t_transaction WHERE id=?", (int(tid or 0),))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/stats")
def api_stats():
    m = request.args.get("month") or cur_month()
    inc, exp = sums(m)
    cats = by_cat(m, 2)
    inc_cats = by_cat(m, 1)
    for c in cats:
        c["share"] = r2(c["amount"] / exp * 100) if exp else 0.0
    top = cats[0] if cats else None
    return jsonify({
        "month": m, "income": inc, "expense": exp, "balance": r2(inc - exp),
        "avgDaily": r2(exp / max(days_elapsed(m), 1)),
        "days": days_elapsed(m), "daysTotal": days_in_month(m),
        "topCat": top["cat"] if top else "—", "topAmount": top["amount"] if top else 0,
        "byCat": cats, "incByCat": inc_cats, "daily": daily_expense(m),
    })


@app.route("/api/trend")
def api_trend():
    end = request.args.get("end") or cur_month()
    n = int(request.args.get("months") or 6)
    out = []
    months = []
    m = end
    for _ in range(n):
        months.append(m)
        m = prev_month(m)
    for mm in reversed(months):
        i, e = sums(mm)
        out.append({"ym": mm, "income": i, "expense": e})
    return jsonify(out)


@app.route("/api/budget", methods=["GET", "POST"])
def api_budget():
    if request.method == "GET":
        return jsonify(get_budget(request.args.get("month") or cur_month()))
    data = body_json()
    save_budget(data.get("month") or cur_month(), data.get("total"), data.get("cats") or {})
    return jsonify({"ok": True})


@app.route("/api/category", methods=["GET", "POST"])
def api_category():
    if request.method == "GET":
        return jsonify({"expense": cats_of(2), "income": cats_of(1)})
    data = body_json()
    name = (data.get("name") or "").strip()
    kind = int(data.get("kind") or 2)
    if not name:
        return fail("分类名不能为空")
    db = get_db()
    if db.execute("SELECT 1 FROM t_category WHERE name=? AND kind=?", (name, kind)).fetchone():
        return fail("分类已存在")
    db.execute("INSERT INTO t_category(name,kind,sort) VALUES(?,?,99)", (name, kind))
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 分析
def analyze(month):
    inc, exp = sums(month)
    cats = by_cat(month, 2)
    inc_cats = by_cat(month, 1)
    budget = get_budget(month)
    total = budget["total"]
    prev_i, prev_e = sums(prev_month(month))
    daily = daily_expense(month)
    days = days_elapsed(month)

    saving_rate = (inc - exp) / inc * 100 if inc > 0 else (-100 if exp > 0 else 0)
    mom = (exp - prev_e) / prev_e * 100 if prev_e > 0 else 0
    top_cat = cats[0]["cat"] if cats else "—"
    top_share = cats[0]["amount"] / exp * 100 if exp > 0 and cats else 0
    budget_used = exp / total * 100 if total > 0 else 0
    tx_count = sum(c["count"] for c in cats)
    avg_daily = exp / max(days, 1)
    biggest = None
    all_rows = tx_rows(month, 2)
    if all_rows:
        b = max(all_rows, key=lambda x: x["amount"])
        biggest = {"cat": b["cat"], "amount": r2(b["amount"]), "date": b["date"],
                   "note": b["note"], "share": r2(b["amount"] / exp * 100 if exp else 0)}

    metrics = {
        "income": inc, "expense": exp, "balance": r2(inc - exp),
        "savingRate": r2(saving_rate), "expenseMoM": r2(mom), "prevExpense": prev_e,
        "budgetTotal": total, "budgetUsed": r2(budget_used), "budgetLeft": r2(total - exp),
        "topCat": top_cat, "topShare": r2(top_share), "txCount": tx_count,
        "avgDaily": r2(avg_daily), "days": days,
    }
    if biggest:
        metrics["biggest"] = biggest

    insights = []
    suggestions = []

    def add_ins(level, title, text):
        insights.append({"level": level, "title": title, "text": text})

    def add_sug(title, detail, effect):
        suggestions.append({"title": title, "detail": detail, "effect": effect})

    # 规则 1：储蓄率
    if inc <= 0 and exp > 0:
        add_ins("warn", "本月没有收入记录", f"支出 {money(exp)}，但收入为 0，若并非真实情况请补记收入。")
    elif inc > 0:
        if saving_rate >= 30:
            add_ins("good", f"储蓄率 {pct(saving_rate)}，处于健康区间",
                    f"本月结余 {money(inc - exp)}，每 100 元收入存下 {saving_rate:.1f} 元，高于 30% 的健康线。")
        elif saving_rate >= 10:
            add_ins("info", f"储蓄率 {pct(saving_rate)}，偏低但为正",
                    f"结余 {money(inc - exp)}，想更稳一点可以先定一个 20% 的小目标。")
        else:
            add_ins("warn", f"储蓄率仅 {pct(saving_rate)}",
                    f"结余只剩 {money(inc - exp)}，抗风险能力弱，优先压缩弹性支出。")

    # 规则 2：环比
    if prev_e > 0:
        chg = mom
        if abs(chg) >= 20:
            add_ins("warn" if chg > 0 else "good", f"支出环比{'上涨' if chg > 0 else '下降'} {abs(chg):.1f}%",
                    f"本月 {money(exp)}，上月 {money(prev_e)}。")
        else:
            add_ins("info", f"支出环比基本持平（{chg:+.1f}%）",
                    f"本月 {money(exp)}，上月 {money(prev_e)}，消费节奏稳定。")

    # 规则 3：结构集中度
    if cats and top_share >= 40:
        rigid = top_cat == "居住"
        add_ins("info" if rigid else "warn", f"「{top_cat}」占支出的 {pct(top_share)}",
                f"该分类花费 {money(cats[0]['amount'])}，"
                + ("属于刚性居住成本，可优化空间有限。" if rigid else "弹性支出占比偏高，有压缩空间。"))

    # 规则 4：预算
    if total > 0:
        if exp > total:
            add_ins("over", f"预算已超支 {pct(budget_used)}", f"支出 {money(exp)}，预算 {money(total)}，超出 {money(exp - total)}。")
        elif budget_used >= 80:
            add_ins("warn", f"预算执行已到 {pct(budget_used)}", f"只剩 {money(total - exp)}，接下来要收着花。")
        else:
            add_ins("good", f"预算执行正常（{pct(budget_used)}）", f"剩余 {money(total - exp)}，节奏健康。")
    else:
        add_ins("info", "还没有设置预算", "没有参照线就看不出超支，建议在「预算设置」里填一个数。")

    # 规则 5：大额单笔
    if biggest and biggest["share"] >= 15:
        add_ins("info", f"本月有一笔大额支出 {money(biggest['amount'])}",
                f"占月支出的 {pct(biggest['share'])}（{biggest['cat']}，{biggest['date']}）。单笔大额会把月度数据拉高，建议看趋势时剔除。")

    # 规则 6：高频小额
    for c in cats:
        if c["cat"] in ("餐饮", "交通") and c["count"] >= 12 and c["amount"] / c["count"] <= 35:
            add_ins("warn", f"「{c['cat']}」属于高频小额消费",
                    f"共 {c['count']} 笔，均价 {money(c['amount'] / c['count'])}，单笔不痛但累计 {money(c['amount'])}。")

    # 规则 7：收入结构
    if inc > 0 and inc_cats:
        salary = sum(c["amount"] for c in inc_cats if c["cat"] == "工资")
        if salary / inc >= 0.9:
            add_ins("info", "收入高度依赖工资（100.0%）",
                    f"工资占 {money(salary)}，单一来源意味着抗风险能力弱，可尝试培养一项副业收入。")

    # 建议
    if cats:
        top = cats[0]
        if top["cat"] == "居住":
            cap = inc * 0.3
            if cap > 0 and top["amount"] > cap:
                save = top["amount"] - cap
                add_sug("先盯住最大的一块刚性支出",
                        f"居住类支出 {money(top['amount'])}，占收入 {top['amount'] / inc * 100:.1f}%。"
                        f"经验线是 30% 以内（约 {money(cap)}），超出可考虑换租、合租或缩短通勤距离。",
                        f"压到 30% 每月可释放 {money(save)}")
            else:
                add_sug("居住成本在可控范围",
                        f"居住支出 {money(top['amount'])}，占收入 {top['amount'] / inc * 100:.1f}%（经验线 30%）。",
                        "保持现有租约，把精力放在弹性支出上")
        elif top_share >= 35:
            save = top["amount"] * 0.2
            add_sug(f"先压缩「{top['cat']}」这类弹性支出",
                    f"该分类占支出 {pct(top_share)}，是最大的一块。先设一个单月上限，超了就停手。",
                    f"砍掉 20% 每月可省 {money(save)}")

    if inc > 0 and inc - exp > 0:
        bal = inc - exp
        add_sug("结余按 5:3:2 分掉",
                f"把 {money(bal)} 拆成储蓄 {money(bal * 0.5)}、学习提升 {money(bal * 0.3)}、奖励自己 {money(bal * 0.2)}。",
                "有去向的结余才留得住，避免月底被动消费")
        add_sug("把结余做成应急金",
                f"目标存够 3-6 个月支出（约 {money(exp * 3)} - {money(exp * 6)}），放货币基金或活期理财。",
                "应急金到位后可显著降低突发支出压力")

    # 健康分
    sr_score = min(max(saving_rate, 0) / 30, 1) * 40
    if total <= 0:
        bud_score = 15
    elif budget_used <= 80:
        bud_score = 30
    elif budget_used <= 100:
        bud_score = 30 * (100 - budget_used) / 20
    else:
        bud_score = max(0, 30 - (budget_used - 100) * 0.6)
    struct_score = 30 - min(max(top_share - 35, 0) / 65, 1) * 20
    score = int(round(sr_score + bud_score + struct_score))
    score = max(0, min(100, score))
    level = "优秀" if score >= 85 else "良好" if score >= 70 else "需关注" if score >= 55 else "有风险"

    return {
        "month": month, "score": score, "level": level, "engine": "规则引擎 · Python 版",
        "metrics": metrics, "insights": insights, "suggestions": suggestions,
        "aiText": None,
    }


@app.route("/api/analysis")
def api_analysis():
    return jsonify(analyze(request.args.get("month") or cur_month()))


@app.route("/api/simulate")
def api_simulate():
    month = request.args.get("month") or cur_month()
    cat = request.args.get("cat") or ""
    cut = float(request.args.get("cut") or 20)
    a = analyze(month)
    m = a["metrics"]
    cats = by_cat(month, 2)
    cat_amount = next((c["amount"] for c in cats if c["cat"] == cat), 0.0)
    saved = cat_amount * cut / 100
    new_exp = m["expense"] - saved
    inc = m["income"]
    total = m["budgetTotal"]
    new_sr = (inc - new_exp) / inc * 100 if inc > 0 else 0
    new_used = new_exp / total * 100 if total > 0 else 0

    # 重新算分
    sr_score = min(max(new_sr, 0) / 30, 1) * 40
    if total <= 0:
        bud_score = 15
    elif new_used <= 80:
        bud_score = 30
    elif new_used <= 100:
        bud_score = 30 * (100 - new_used) / 20
    else:
        bud_score = max(0, 30 - (new_used - 100) * 0.6)
    new_share = 0
    if new_exp > 0 and cats:
        rest = max(c["amount"] for c in cats if c["cat"] != cat) if any(c["cat"] != cat for c in cats) else 0
        new_share = rest / new_exp * 100
    struct_score = 30 - min(max(new_share - 35, 0) / 65, 1) * 20
    new_score = int(round(sr_score + bud_score + struct_score))
    new_score = max(0, min(100, new_score))
    new_level = "优秀" if new_score >= 85 else "良好" if new_score >= 70 else "需关注" if new_score >= 55 else "有风险"

    return jsonify({
        "month": month, "cat": cat, "catAmount": r2(cat_amount), "cutPct": cut,
        "saved": r2(saved), "oldExpense": m["expense"], "newExpense": r2(new_exp),
        "oldScore": a["score"], "newScore": new_score,
        "oldLevel": a["level"], "newLevel": new_level,
        "oldSavingRate": m["savingRate"], "newSavingRate": r2(new_sr),
        "oldBudgetUsed": m["budgetUsed"], "newBudgetUsed": r2(new_used),
        "yearSaving": r2(saved * 12),
    })


# ---------------------------------------------------------------- 报表
@app.route("/api/report")
def api_report():
    start = request.args.get("start") or (all_months()[-1] if all_months() else cur_month())
    end = request.args.get("end") or cur_month()
    fmt = request.args.get("format") or "csv"
    rows = tx_rows(start=start, end=end)

    if fmt == "json":
        return jsonify({"rows": rows, "count": len(rows), "start": start, "end": end})

    inc = sum(r["amount"] for r in rows if r["type"] == 1)
    exp = sum(r["amount"] for r in rows if r["type"] == 2)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["个人财务记账报表", f"{start} ~ {end}"])
    w.writerow(["收入合计", r2(inc), "支出合计", r2(exp), "结余", r2(inc - exp), "记录条数", len(rows)])
    w.writerow([])
    agg = {}
    for t in rows:
        k = (t["type"], t["cat"])
        a = agg.setdefault(k, {"amount": 0, "count": 0})
        a["amount"] += t["amount"]
        a["count"] += 1
    w.writerow(["分类汇总"])
    w.writerow(["分类", "类型", "金额", "笔数", "占比"])
    for (typ, cat), v in sorted(agg.items(), key=lambda x: -x[1]["amount"]):
        base = inc if typ == 1 else exp
        w.writerow([cat, "收入" if typ == 1 else "支出", r2(v["amount"]), v["count"],
                    "{}%".format(round(v["amount"] / base * 100, 1) if base else 0)])
    w.writerow([])
    w.writerow(["流水明细"])
    w.writerow(["日期", "类型", "分类", "金额", "备注"])
    for t in rows:
        w.writerow([t["date"], "收入" if t["type"] == 1 else "支出", t["cat"], r2(t["amount"]), t["note"]])
    data = "\ufeff" + buf.getvalue()
    return Response(data, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=finance_report.csv"})


# ---------------------------------------------------------------- 一句话记账
EXPENSE_RULES = [
    ("餐饮", ["早餐", "早饭", "午餐", "午饭", "晚餐", "晚饭", "吃饭", "食堂", "外卖", "奶茶", "咖啡", "聚餐", "宵夜", "零食"]),
    ("交通", ["公交", "地铁", "打车", "出租", "滴滴", "高铁", "火车", "加油", "停车", "骑车"]),
    ("购物", ["购物", "买", "衣服", "鞋", "日用品", "超市", "淘宝", "京东", "快递"]),
    ("居住", ["房租", "水电", "物业", "宽带", "燃气"]),
    ("娱乐", ["电影", "游戏", "KTV", "唱歌", "演出", "健身", "旅游"]),
    ("医疗", ["药", "看病", "医院", "挂号", "体检"]),
    ("学习", ["书", "教材", "网课", "课程", "培训", "考试"]),
    ("人情", ["红包", "礼物", "随礼", "请客"]),
    ("话费", ["话费", "流量", "充话费"]),
]
INCOME_RULES = [
    ("工资", ["工资", "薪水", "发薪"]),
    ("兼职", ["兼职", "家教", "外快", "实习"]),
    ("奖学金", ["奖学金", "助学金"]),
    ("理财", ["利息", "理财", "分红"]),
]


@app.route("/api/quick", methods=["POST"])
def api_quick():
    text = str(body_json().get("text") or "").strip()
    if not text:
        return fail("先说一句，比如「午饭25」")
    m = re.search(r"(\d+(?:\.\d{1,2})?)", text)
    if not m:
        return jsonify({"ok": False, "msg": "没识别出金额，试着说「打车18」"})
    amount = float(m.group(1))
    if amount <= 0:
        return jsonify({"ok": False, "msg": "金额要大于 0"})

    type_ = 2
    cat = "其他"
    matched = ""
    for c, kws in INCOME_RULES:
        for kw in kws:
            if kw in text:
                type_, cat, matched = 1, c, kw
                break
        if matched:
            break
    if not matched:
        for c, kws in EXPENSE_RULES:
            for kw in kws:
                if kw in text:
                    cat, matched = c, kw
                    break
            if matched:
                break

    d = date.today()
    if "前天" in text:
        d -= timedelta(days=2)
    elif "昨天" in text:
        d -= timedelta(days=1)
    else:
        md = re.search(r"(\d{1,2})月(\d{1,2})[日号]", text)
        if md:
            try:
                d = date(date.today().year, int(md.group(1)), int(md.group(2)))
            except ValueError:
                pass

    note = re.sub(r"\d+(?:\.\d{1,2})?", "", text)
    note = note.replace("元", "").replace("块", "").replace("昨天", "").replace("前天", "").strip(" ，,。")
    return jsonify({
        "ok": True,
        "parsed": {"date": d.isoformat(), "type": type_, "cat": cat, "amount": r2(amount), "note": note},
        "matched": matched or "金额",
        "confidence": "高" if matched else "中",
        "msg": "已识别，确认后入库",
    })


# ---------------------------------------------------------------- 导入
P_DATE = re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")


def split_csv(line):
    """支持引号包裹、逗号、转义双引号（""）的 CSV 单行拆分。"""
    out, buf, quote = [], [], False
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if quote:
            if ch == '"':
                if i + 1 < n and line[i + 1] == '"':
                    buf.append('"')
                    i += 2
                    continue
                quote = False
            else:
                buf.append(ch)
        else:
            if ch == '"':
                quote = True
            elif ch in ",，":
                out.append("".join(buf).strip())
                buf = []
            elif ch == "\t":
                out.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        i += 1
    out.append("".join(buf).strip())
    return out


def decode_bill_bytes(raw):
    """微信导出的账单可能是 UTF-8，也可能是 GBK，逐个尝试。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="ignore")


def parse_date(raw):
    s = (raw or "").strip().replace('"', "")
    if not s:
        return None
    s = s.split(" ")[0].split("T")[0]
    m = P_DATE.search(s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return None
    if re.fullmatch(r"\d{8}", s):
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:])).isoformat()
        except ValueError:
            return None
    return None


def parse_amount(raw):
    s = str(raw or "").replace('"', "").replace(",", "").replace("¥", "").replace("￥", "")
    s = s.replace("元", "").replace(" ", "").strip()
    try:
        return abs(float(s))
    except ValueError:
        return 0.0


def norm_type(raw, cat=""):
    s = str(raw or "").strip()
    if s in ("收入", "收", "1", "入") or "收入" in s:
        return 1
    if s in ("支出", "支", "2", "0", "出") or "支出" in s:
        return 2
    if "工资" in (cat or "") or "转入" in (cat or ""):
        return 1
    return 2


def normalize_cat(cat):
    mapping = ["餐饮", "交通", "购物", "居住", "娱乐", "医疗", "学习", "人情", "话费", "工资", "兼职", "奖学金", "理财"]
    for k in mapping:
        if k in cat:
            return k
    return cat


# 微信账单没有「分类」列，只能靠交易对方 + 商品 + 交易类型猜
CAT_KEYWORDS = [
    ("餐饮", ["美团", "饿了么", "餐饮", "饭店", "食堂", "外卖", "奶茶", "咖啡", "火锅", "烧烤", "小吃",
             "面馆", "麦当劳", "肯德基", "瑞幸", "蜜雪", "早餐", "午餐", "晚餐", "零食", "水果"]),
    ("交通", ["滴滴", "出行", "地铁", "公交", "铁路", "12306", "航空", "机票", "加油", "中石化", "中石油",
             "停车", "高德", "青桔", "哈啰", "单车", "打车", "火车", "高速", "快车", "专车", "优享"]),
    ("购物", ["京东", "淘宝", "天猫", "拼多多", "超市", "便利店", "百货", "商场", "商城", "优衣库",
             "小米", "华为", "苹果", "日用品", "文具"]),
    ("居住", ["房租", "物业", "水电", "燃气", "宽带", "房东", "公寓", "供暖", "电费", "水费"]),
    ("娱乐", ["电影", "影院", "游戏", "KTV", "演出", "剧院", "视频会员", "音乐", "健身", "旅游", "酒店",
             "门票", "网吧", "台球"]),
    ("医疗", ["医院", "药房", "药店", "诊所", "体检", "挂号", "口腔", "医疗"]),
    ("学习", ["书店", "图书", "教育", "学费", "培训", "课程", "网课", "考试", "学校"]),
    ("人情", ["红包", "礼金", "随礼", "亲属卡", "转账"]),
    ("话费", ["中国移动", "中国联通", "中国电信", "话费", "通信", "流量"]),
    ("工资", ["工资", "薪资", "代发"]),
    ("兼职", ["兼职", "稿费", "劳务", "家教", "辅导"]),
    ("奖学金", ["奖学金", "助学金"]),
    ("理财", ["理财", "利息", "分红", "基金"]),
]


def guess_cat(*parts):
    blob = " ".join(str(p or "") for p in parts)
    for cat, kws in CAT_KEYWORDS:
        for kw in kws:
            if kw in blob:
                return cat
    return ""


def parse_bill_text(text):
    """解析账单文本，返回 (rows, errors, invalid, skipped, source)。

    兼容：
    - 通用 CSV（日期,类型,分类,金额,备注，可带表头）
    - 微信支付账单导出 CSV（前面有多行说明，列名是 交易时间/交易类型/交易对方/商品/收/支/金额(元)/...）
    """
    all_lines = [ln.strip().lstrip("\ufeff") for ln in re.split(r"\r\n|\n|\r", text)]
    lines = [ln for ln in all_lines if ln.strip()]

    idx = {"date": 0, "type": 1, "cat": 2, "amount": 3, "note": 4, "note2": 4,
           "payee": -1, "status": -1, "order": -1, "has_cat": False}
    source = "generic"
    header_at = -1

    # 找真正的表头：微信账单前面有 10 行左右说明，表头不在第一行
    for n, ln in enumerate(lines[:60]):
        cells = split_csv(ln)
        joined = "".join(cells)
        if ("金额" in joined and ("交易时间" in joined or "交易日期" in joined)
                and ("收/支" in joined or "收支" in joined or "收入" in joined)):
            header_at = n
            break

    if header_at >= 0:
        head = split_csv(lines[header_at])
        for i, h in enumerate(head):
            v = h.replace(" ", "").replace("（", "(").replace("）", ")")
            if "交易时间" in v or "交易日期" in v or v == "日期" or v == "时间":
                idx["date"] = i
            elif "收/支" in v or v == "收支" or v == "类型":
                idx["type"] = i
            elif "交易分类" in v or v == "分类" or "类别" in v:
                idx["cat"] = i
                idx["has_cat"] = True
            elif "金额" in v:
                idx["amount"] = i
            elif "当前状态" in v or v == "状态" or "交易状态" in v:
                idx["status"] = i
            elif "交易单号" in v or "订单号" in v or "商户单号" in v:
                idx["order"] = i
            elif "商品说明" in v or "交易说明" in v or "商品" in v or "摘要" in v or "描述" in v:
                idx["note"] = i
            elif "备注" in v:
                idx["note2"] = i
            elif "交易对方" in v or v == "对方" or ("商户" in v and "单号" not in v) or "收/付款方" in v:
                idx["payee"] = i
        # 微信特征：有「交易对方 / 当前状态」，或列里有交易类型但没有交易分类
        if (idx["payee"] >= 0 or idx["status"] >= 0
                or ("交易类型" in lines[header_at] and not idx["has_cat"])):
            source = "wechat"
        lines = lines[header_at + 1:]

    rows, errors, invalid, skipped = [], [], 0, 0
    today = date.today().isoformat()

    for n, raw in enumerate(lines):
        f = split_csv(raw)
        if len(f) < 2 or not raw.strip():
            skipped += 1
            continue

        def get(k):
            i = idx[k]
            return f[i] if 0 <= i < len(f) else ""

        ds = parse_date(get("date"))
        if not ds:
            # 表头说明、底部汇总、分隔线都不算错误；像数据的行才算错误
            if re.match(r"^\d{4}[-/.]?\d{1,2}", raw.strip()):
                invalid += 1
                if len(errors) < 10:
                    errors.append(f"第 {n + 1} 条日期无法识别：{raw[:60]}")
            else:
                skipped += 1
            continue

        status = get("status")
        if status and ("全额退款" in status or "支付失败" in status or "交易关闭" in status):
            skipped += 1
            continue

        raw_type = get("type")
        if "不计收支" in raw_type or "中性交易" in raw_type:
            skipped += 1
            continue

        amt = parse_amount(get("amount"))
        if amt <= 0 or ds > today:
            invalid += 1
            if len(errors) < 10:
                errors.append(f"第 {n + 1} 条金额或日期不合法：{raw[:60]}")
            continue

        type_ = norm_type(raw_type, get("cat"))
        payee = get("payee")
        product = get("note")
        memo = get("note2")

        if source == "wechat":
            cat = get("cat").strip() if idx["has_cat"] else ""
            if not cat:
                cat = guess_cat(payee, product, raw_type, memo) or "其他"
            clean = [p for p in (payee, product, memo) if p and p != "/"]
            note = " · ".join(dict.fromkeys(clean))
        else:
            cat = get("cat").strip() or normalize_cat(guess_cat(payee, product, memo) or "其他")
            clean = [p for p in (payee, product, memo) if p and p != "/"]
            note = " ".join(dict.fromkeys(clean))

        note = re.sub(r"\s+", " ", note).strip()[:60]
        rows.append({"date": ds, "type": type_, "cat": normalize_cat(cat),
                     "amount": r2(amt), "note": note})
    return rows, errors, invalid, skipped, source


def existing_keys():
    rows = get_db().execute("SELECT tx_date,tx_type,category,amount,note FROM t_transaction").fetchall()
    return {"{}|{}|{}|{:.2f}|{}".format(r["tx_date"], r["tx_type"], r["category"], r["amount"], r["note"] or "")
            for r in rows}


@app.route("/api/import", methods=["POST"])
@app.route("/api/push", methods=["POST"])
def api_import():
    path_is_push = request.path.endswith("/push")
    text = ""
    commit = None

    if request.files.get("file"):
        raw = request.files["file"].read()
        text = decode_bill_bytes(raw)
        commit = request.form.get("commit", "true") != "false"
    else:
        data = body_json()
        if isinstance(data.get("rows"), list):
            text = "日期,类型,分类,金额,备注\n"
            for r in data["rows"]:
                cells = []
                for k in ("date", "type", "cat", "amount", "note"):
                    v = str(r.get(k, "")).replace('"', '""')
                    cells.append('"' + v + '"' if ("," in v or '"' in v) else v)
                text += ",".join(cells) + "\n"
        else:
            text = str(data.get("text") or "")
        if data.get("commit") is None:
            commit = path_is_push
        else:
            commit = bool(data.get("commit"))

    text = text.replace("\ufeff", "").replace("\u00a0", " ")
    if not text.strip():
        return fail("没有读到文件内容，请确认选择的是 CSV 文件")
    if len(text) > 10 * 1024 * 1024:
        return fail("文件太大（超过 10MB），请按月份拆分后再导入")

    rows, errors, invalid, skipped, source = parse_bill_text(text)
    keys = existing_keys()
    dup = 0
    keep = []
    for r in rows:
        k = "{}|{}|{}|{:.2f}|{}".format(r["date"], r["type"], r["cat"], r["amount"], r["note"])
        if k in keys:
            dup += 1
            continue
        keys.add(k)
        keep.append(r)

    inserted = 0
    if commit:
        for r in keep:
            insert_tx(r["date"], r["type"], r["cat"], r["amount"], r["note"])
            inserted += 1

    return jsonify({
        "ok": True, "commit": bool(commit), "source": source,
        "total": len(rows) + dup + invalid + skipped, "valid": len(keep), "duplicate": dup,
        "invalid": invalid, "skipped": skipped, "inserted": inserted,
        "errors": errors, "rows": keep[:50],
        "msg": (f"导入完成：新增 {inserted} 条，跳过重复 {dup} 条" if commit
                else ("微信账单识别完成，确认后写入数据库" if source == "wechat" else "识别完成，确认后写入数据库")),
    })


# ---------------------------------------------------------------- AI 对话
def detect_month(text):
    if "上个月" in text or "上月" in text:
        d = date.today().replace(day=1) - timedelta(days=1)
        return month_of(d)
    m = re.search(r"(\d{1,2})\s*月", text)
    if m:
        mon = int(m.group(1))
        if 1 <= mon <= 12:
            year = date.today().year
            if mon > date.today().month:
                year -= 1
            return f"{year}-{mon:02d}"
    return cur_month()


@app.route("/api/chat", methods=["POST"])
def api_chat():
    msg = str(body_json().get("message") or "").strip()
    if not msg:
        return fail("说点什么吧，比如「这个月钱花哪了」")
    month = detect_month(msg)
    a = analyze(month)
    m = a["metrics"]
    cats = by_cat(month, 2)

    def num(k):
        return float(m.get(k) or 0)

    if any(k in msg for k in ("你好", "你是谁", "能做什么", "帮助")):
        reply = ("我是你的记账助手，能直接用真实账目回答：\n"
                 "· 这个月花了多少、钱花在哪\n· 预算还剩多少、会不会超支\n"
                 "· 怎么省、先砍哪一类\n· 结余和储蓄率怎么样\n直接问就行。")
    elif any(k in msg for k in ("强制存款", "存款库", "自由消费", "存钱目标")):
        ov = force_overview(month)
        goal = ov.get("goal")
        lines = [
            "存款库 %s，自由消费库 %s。" % (money(ov["vault"]), money(ov["free"])),
            "%s目标 %s，已存 %s。" % (label(month),
                                   money(ov["target"]) if ov["target"] > 0 else "还没设置",
                                   money(ov["deposit"])),
        ]
        if ov["plan"]:
            p = ov["plan"]
            lines.append("本月净存款预估 %s%s。" % (money(p.get("previewNet") or 0),
                                              "（已结算）" if p["settled"] else "（未结算）"))
        if goal:
            lines.append("目标「%s」%s，进度 %.1f%%，建议：%s" % (
                goal["name"], money(goal["price"]), goal["progress"], goal["recommend"]["title"]))
        lines.append("规则：结算时净存款 ≥ 目标 + 100，就从存款库扣 100，随机 1~100 元进自由消费库。")
        reply = "\n".join(lines)
    elif "预算" in msg:
        if num("budgetTotal") <= 0:
            reply = label(month) + "还没设置总预算。去「预算设置」填一个数，我就能帮你盯进度。"
        else:
            left = num("budgetTotal") - num("expense")
            reply = (label(month) + f"预算 {money(num('budgetTotal'))}，已用 {pct(num('budgetUsed'))}，"
                     + (f"已经超支 {money(-left)}。" if left < 0 else f"还剩 {money(left)}。") + "\n"
                     + ("建议先把弹性支出压一压。" if left < 0 else
                        "已经进入预警区，接下来每笔都先看一眼余额。" if left < num("budgetTotal") * 0.2
                        else f"节奏还算健康，保持日均 {money(num('avgDaily'))} 就行。"))
    elif any(k in msg for k in ("省", "怎么改", "建议", "控制")):
        sug = a["suggestions"][:2]
        reply = "按你的账目，优先做这两件事：\n" + "\n".join(
            f"{i + 1}. {s['title']}：{s['detail']}（{s['effect']}）" for i, s in enumerate(sug)
        ) if sug else "这个月数据还太少，先记几笔我再给建议。"
    elif ("哪" in msg and ("多" in msg or "花" in msg)) or "分类" in msg or "结构" in msg:
        if not cats:
            reply = label(month) + "还没有支出记录。"
        else:
            exp = num("expense")
            lines = "\n".join(
                f"{i + 1}. {c['cat']} {money(c['amount'])}（{c['amount'] / exp * 100:.1f}%）"
                for i, c in enumerate(cats[:4]))
            reply = (label(month) + f"支出 {money(exp)}，排前面的是：\n" + lines +
                     f"\n最大的一类占了 {pct(num('topShare'))}，想省钱就从这一类下手最有效。")
    elif "收入" in msg or "工资" in msg:
        reply = (label(month) + f"收入 {money(num('income'))}，支出 {money(num('expense'))}，"
                 f"结余 {money(num('balance'))}。\n" + (
                     f"储蓄率 {pct(num('savingRate'))}，"
                     + ("属于健康区间。" if num("savingRate") >= 30 else "离 30% 的健康线还有距离。")
                     if num("income") > 0 else "还没有记录收入。"))
    elif "大额" in msg or "最贵" in msg or "单笔" in msg:
        b = m.get("biggest")
        reply = (f"本月最大一笔是 {b['date']} 的「{b['cat']}」{money(b['amount'])}，占月支出的 {pct(b['share'])}。"
                 if b else label(month) + "还没有支出记录。")
    elif "趋势" in msg or "环比" in msg or "上月" in msg or "上个月" in msg:
        reply = (label(month) + f"支出 {money(num('expense'))}，上月 {money(num('prevExpense'))}，环比 "
                 + ("上涨 " if num("expenseMoM") >= 0 else "下降 ") + pct(abs(num("expenseMoM"))) + "。")
    elif "花" in msg or "支出" in msg or "消费" in msg:
        reply = (label(month) + f"支出 {money(num('expense'))}，共 {int(num('txCount'))} 笔，"
                 f"日均 {money(num('avgDaily'))}。\n最大的是「{m['topCat']}」占 {pct(num('topShare'))}。"
                 + (f"预算已用 {pct(num('budgetUsed'))}。" if num("budgetTotal") > 0 else ""))
    else:
        reply = (label(month) + f"概况：收入 {money(num('income'))}、支出 {money(num('expense'))}、"
                 f"结余 {money(num('balance'))}。\n支出最多的是「{m['topCat']}」（{pct(num('topShare'))}），"
                 f"日均 {money(num('avgDaily'))}。"
                 + (f"预算已用 {pct(num('budgetUsed'))}。" if num("budgetTotal") > 0 else "")
                 + "\n可以继续问「哪里花得多」「怎么省」「预算还剩多少」。")

    return jsonify({"ok": True, "reply": reply, "month": month, "source": "rule"})


# ---------------------------------------------------------------- 演示数据
@app.route("/api/demo", methods=["POST"])
def api_demo():
    force = bool(body_json().get("force"))
    if not force and get_db().execute("SELECT COUNT(*) c FROM t_transaction").fetchone()["c"] > 0:
        return fail("已有数据，如需追加演示数据请传 force=true")

    rnd = random
    cats = [("餐饮", [18, 32, 15, 26, 9.9, 22, 45], ["食堂", "外卖", "奶茶", "聚餐AA"]),
            ("交通", [8, 15, 26, 4], ["公交", "地铁", "打车"]),
            ("购物", [99, 168, 59, 299], ["日用品", "衣服", "文具"]),
            ("居住", [1200], ["房租+水电"]),
            ("娱乐", [45, 68, 128], ["电影", "KTV", "游戏"]),
            ("学习", [58, 120], ["网课", "教材"]),
            ("医疗", [36], ["感冒药"]),
            ("人情", [200], ["生日红包"])]
    today = date.today()
    added = 0
    for i in range(6, -1, -1):
        first = (today.replace(day=1) - timedelta(days=i * 28)).replace(day=1)
        ym = month_of(first)
        if sums(ym)[1] <= 0:
            days = days_in_month(ym)
            max_day = today.day if ym == cur_month() else days
            insert_tx(ym + "-01", 1, "工资", 3500 + rnd.randint(0, 300), "每月工资")
            added += 1
            if rnd.random() > 0.45:
                insert_tx(f"{ym}-{min(max_day, 10 + rnd.randint(0, 9)):02d}", 1, "兼职",
                          120 + rnd.randint(0, 300), "兼职收入")
                added += 1
            for name, base, notes in cats:
                for v in base:
                    if rnd.random() > 0.78:
                        continue
                    day = 1 + rnd.randint(0, max(0, max_day - 1))
                    amt = round(v * (0.85 + rnd.random() * 0.35), 2)
                    insert_tx(f"{ym}-{day:02d}", 2, name, amt, notes[rnd.randrange(len(notes))])
                    added += 1
            save_budget(ym, 3000, {"餐饮": 900, "交通": 200, "购物": 500, "娱乐": 300})
    # 最近 4 天补齐，让连续打卡有内容
    have = {r["tx_date"] for r in get_db().execute("SELECT DISTINCT tx_date FROM t_transaction").fetchall()}
    fill = [("餐饮", 26), ("交通", 4), ("购物", 39), ("娱乐", 58)]
    k = 0
    for d in range(4):
        day = today - timedelta(days=d)
        ds = day.isoformat()
        if ds not in have:
            insert_tx(ds, 2, fill[k % 4][0], fill[k % 4][1], "日常")
            k += 1
            added += 1

    return jsonify({"ok": True, "added": added,
                    "total": get_db().execute("SELECT COUNT(*) c FROM t_transaction").fetchone()["c"]})


# ---------------------------------------------------------------- 注册 / 登录 / 个人资料
def _name_ok(name):
    return bool(re.match(r"^[\w\u4e00-\u9fa5.-]{2,20}$", name or ""))


def _stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _admin_count(db):
    return db.execute("SELECT COUNT(*) FROM t_user WHERE role='admin' AND status=1").fetchone()[0]


@app.route("/api/auth/me")
def api_auth_me():
    u = current_user()
    return jsonify({"ok": True, "user": user_brief(u) if u else None, "roles": ROLE_NAMES})


@app.route("/api/auth/register", methods=["POST"])
def api_auth_register():
    data = body_json()
    name = str(data.get("username") or "").strip()
    pwd = str(data.get("password") or "")
    disp = str(data.get("display") or "").strip()[:20] or name
    if not _name_ok(name):
        return fail("用户名 2~20 位，可用中文、字母、数字、下划线、点")
    if len(pwd) < 6:
        return fail("密码至少 6 位")
    db = get_db()
    if db.execute("SELECT 1 FROM t_user WHERE username=?", (name,)).fetchone():
        return fail("用户名「%s」已被占用" % name)
    role = "admin" if db.execute("SELECT COUNT(*) FROM t_user").fetchone()[0] == 0 else "user"
    now = _stamp()
    db.execute("INSERT INTO t_user(username,display_name,role,status,pwd,note,created,last_login)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (name, disp, role, 1, hash_pwd(pwd), "", now, now))
    db.commit()
    uid = db.execute("SELECT id FROM t_user WHERE username=?", (name,)).fetchone()["id"]
    session.permanent = True
    session["uid"] = uid
    u = db.execute("SELECT * FROM t_user WHERE id=?", (uid,)).fetchone()
    return jsonify({"ok": True, "user": user_brief(u)})


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    data = body_json()
    name = str(data.get("username") or "").strip()
    pwd = str(data.get("password") or "")
    db = get_db()
    u = db.execute("SELECT * FROM t_user WHERE username=?", (name,)).fetchone()
    if not u or not check_pwd(pwd, u["pwd"]):
        return fail("用户名或密码不对")
    if u["status"] != 1:
        return fail("这个账号已被管理员停用")
    db.execute("UPDATE t_user SET last_login=? WHERE id=?", (_stamp(), u["id"]))
    db.commit()
    session.permanent = True
    session["uid"] = u["id"]
    return jsonify({"ok": True, "user": user_brief(u)})


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/auth/profile", methods=["POST"])
def api_auth_profile():
    u = current_user()
    if not u:
        return fail("请先登录", 401)
    data = body_json()
    disp = str(data.get("display") or "").strip()[:20] or u["username"]
    note = str(data.get("note") or "").strip()[:60]
    db = get_db()
    db.execute("UPDATE t_user SET display_name=?, note=? WHERE id=?", (disp, note, u["id"]))
    db.commit()
    return jsonify({"ok": True, "user": user_brief(
        db.execute("SELECT * FROM t_user WHERE id=?", (u["id"],)).fetchone())})


@app.route("/api/auth/password", methods=["POST"])
def api_auth_password():
    u = current_user()
    if not u:
        return fail("请先登录", 401)
    data = body_json()
    old = str(data.get("old") or "")
    new = str(data.get("new") or "")
    if not check_pwd(old, u["pwd"]):
        return fail("原密码不对")
    if len(new) < 6:
        return fail("新密码至少 6 位")
    if new == old:
        return fail("新密码不能和原密码一样")
    db = get_db()
    db.execute("UPDATE t_user SET pwd=? WHERE id=?", (hash_pwd(new), u["id"]))
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 成员管理（仅管理员）
@app.route("/api/user", methods=["GET", "POST", "PUT", "DELETE"])
@admin_required
def api_user():
    db = get_db()
    if request.method == "GET":
        rows = db.execute("SELECT * FROM t_user ORDER BY status DESC, role='admin' DESC, id").fetchall()
        items = []
        for r in rows:
            d = user_brief(r)
            d["status"] = r["status"]
            items.append(d)
        return jsonify({"rows": items, "count": len(items),
                        "admin": sum(1 for i in items if i["role"] == "admin"),
                        "active": sum(1 for i in items if i["status"] == 1),
                        "roles": ROLE_NAMES})

    data = body_json()
    if request.method == "POST":
        name = str(data.get("username") or "").strip()
        pwd = str(data.get("password") or "")
        disp = str(data.get("display") or "").strip()[:20] or name
        role = str(data.get("role") or "user")
        note = str(data.get("note") or "").strip()[:60]
        if not _name_ok(name):
            return fail("用户名 2~20 位，可用中文、字母、数字、下划线、点")
        if len(pwd) < 6:
            return fail("初始密码至少 6 位")
        if role not in ROLE_NAMES:
            return fail("角色只能是管理员或普通用户")
        if db.execute("SELECT 1 FROM t_user WHERE username=?", (name,)).fetchone():
            return fail("用户名「%s」已被占用" % name)
        db.execute("INSERT INTO t_user(username,display_name,role,status,pwd,note,created)"
                   " VALUES(?,?,?,?,?,?,?)",
                   (name, disp, role, 1, hash_pwd(pwd), note, _stamp()))
        db.commit()
        return jsonify({"ok": True})

    if request.method == "PUT":
        uid = int(data.get("id") or 0)
        cur = db.execute("SELECT * FROM t_user WHERE id=?", (uid,)).fetchone()
        if not cur:
            return fail("成员不存在")
        role = str(data.get("role") or cur["role"])
        if role not in ROLE_NAMES:
            return fail("角色只能是管理员或普通用户")
        status = cur["status"]
        if "status" in data and str(data.get("status")) != "":
            status = 1 if str(data.get("status")) in ("1", "true", "on") else 0
        disp = str(data.get("display") if data.get("display") is not None
                   else cur["display_name"]).strip()[:20]
        note = str(data.get("note") if data.get("note") is not None
                   else cur["note"]).strip()[:60]
        losing_admin = (cur["role"] == "admin" and cur["status"] == 1) and (role != "admin" or status != 1)
        if losing_admin and _admin_count(db) <= 1:
            return fail("至少要保留一个启用的管理员")
        db.execute("UPDATE t_user SET display_name=?, role=?, status=?, note=? WHERE id=?",
                   (disp, role, status, note, uid))
        db.commit()
        return jsonify({"ok": True})

    uid = int(request.args.get("id") or 0)
    cur = db.execute("SELECT * FROM t_user WHERE id=?", (uid,)).fetchone()
    if not cur:
        return fail("成员不存在")
    if uid == session.get("uid"):
        return fail("不能删除当前登录的账号")
    if cur["role"] == "admin" and cur["status"] == 1 and _admin_count(db) <= 1:
        return fail("至少要保留一个启用的管理员")
    db.execute("DELETE FROM t_user WHERE id=?", (uid,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/user/pwd", methods=["POST"])
@admin_required
def api_user_pwd():
    data = body_json()
    uid = int(data.get("id") or 0)
    pwd = str(data.get("password") or "")
    if len(pwd) < 6:
        return fail("新密码至少 6 位")
    db = get_db()
    if not db.execute("SELECT 1 FROM t_user WHERE id=?", (uid,)).fetchone():
        return fail("成员不存在")
    db.execute("UPDATE t_user SET pwd=? WHERE id=?", (hash_pwd(pwd), uid))
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 强制存款模式
"""
规则（页面「强制存款」里也有同样一份说明）：

1. 资金分两个库
   存款库   —— 强制存下的钱，只进不出（抽奖扣 100、买目标才能取）
   自由消费库 —— 达标抽奖得到的钱，可以自由花

2. 存入即分配
   用户设置「每月强制存款目标 S」，再输入「本次存入 D」。
   D 全额进入存款库，同时系统按近 3 个月消费结构，把 D 拆成
   生存型 / 生活型 / 成长型 三份固定额度展示，并按同一结构给出
   三个消费方式的「本月固定消费额度」。

3. 弹性收缩
   每个消费方式都可以在往月数据基础上向下收缩，
   可收缩上限 = 近 3 个月「学习」类月均支出的 10%（库里没有学习支出时按总支出 1% 兜底，最低 5 元）。
   收缩掉的部分立刻从「可花」锁进存款库，等于当月主动多存。

4. 月度结算
   本月净存款 = 存入 D + 各消费方式收缩额 + 各消费方式结余 − 各消费方式超支
   净存款 > 0 时沉淀进存款库；净存款 ≥ 预设目标 + 100 时触发一次抽奖：
   存款库 −100，随机函数生成 1~100 的整数，存入自由消费库。
"""
FORCE_BUCKETS = [
    ("must", "生存型消费", ["餐饮", "交通", "居住", "医疗", "话费"], "刚性支出，压缩空间最小"),
    ("life", "生活型消费", ["购物", "娱乐", "人情", "其他"], "弹性最大，优先从这里挤"),
    ("grow", "成长型消费", ["学习"], "学习投入，弹性收缩的基准"),
]
FORCE_BUCKET_NAMES = {k: n for k, n, _c, _t in FORCE_BUCKETS}
FORCE_REWARD = 100.0          # 触发抽奖时从存款库扣除的金额
FORCE_REWARD_EXTRA = 100.0    # 需要比预设目标多存多少才触发
FORCE_HABIT_MONTHS = 3        # 用最近几个月的数据做习惯分析


def bucket_of(cat):
    for key, _name, cats, _tip in FORCE_BUCKETS:
        if cat in cats:
            return key
    return "life"


def force_config():
    row = get_db().execute("SELECT target FROM t_force_config WHERE id=1").fetchone()
    return {"target": r2(row["target"] or 0) if row else 0.0}


def set_force_target(v):
    db = get_db()
    db.execute("INSERT INTO t_force_config(id,target,updated) VALUES(1,?,?) "
               "ON CONFLICT(id) DO UPDATE SET target=excluded.target, updated=excluded.updated",
               (float(v), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    db.commit()


def force_balance(pool):
    row = get_db().execute("SELECT SUM(amount) s FROM t_force_ledger WHERE pool=?", (pool,)).fetchone()
    return r2(row["s"] or 0)


def force_log(pool, kind, amount, month="", note="", goal_id=0):
    get_db().execute("INSERT INTO t_force_ledger(ts,ym,pool,kind,amount,note,goal_id)"
                     " VALUES(?,?,?,?,?,?,?)",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), month, pool, kind,
                      float(amount), note or "", int(goal_id or 0)))
    get_db().commit()


def force_goal_paid(goal_id):
    """某个愿望目标已经通过结算从存款库付掉了多少钱。"""
    if not goal_id:
        return 0.0
    row = get_db().execute(
        "SELECT SUM(amount) s FROM t_force_ledger WHERE kind IN ('goal','undo') AND goal_id=?",
        (int(goal_id),)).fetchone()
    return r2(-(row["s"] or 0.0))


def add_months(d, n):
    y = d.year + (d.month - 1 + n) // 12
    m = (d.month - 1 + n) % 12 + 1
    return date(y, m, min(d.day, days_in_month("%04d-%02d" % (y, m))))


def force_habit(month, n=FORCE_HABIT_MONTHS):
    """近 n 个月的消费习惯：三类的月均支出、月均可存能力、弹性收缩基准。"""
    months, m = [], prev_month(month)
    for _ in range(n):
        months.append(m)
        m = prev_month(m)
    months.reverse()                       # 旧 → 新

    active = []
    bucket_total = {k: 0.0 for k, *_ in FORCE_BUCKETS}
    inc_sum = exp_sum = 0.0
    detail = []
    for mm in months:
        inc, _exp_all = sums(mm)
        rows = get_db().execute(
            "SELECT category, SUM(amount) s FROM t_transaction"
            " WHERE substr(tx_date,1,7)=? AND tx_type=2 AND category<>? GROUP BY category",
            (mm, FORCE_CAT)).fetchall()
        exp = sum((r["s"] or 0.0) for r in rows)      # 强制存款不算消费，不能影响习惯分析
        if inc <= 0 and exp <= 0:
            continue                        # 整月没记录 / 只有强制存款，不能当成“没花钱”
        active.append(mm)
        inc_sum += inc
        exp_sum += exp
        bsum = {k: 0.0 for k, *_ in FORCE_BUCKETS}
        for r in rows:
            bsum[bucket_of(r["category"])] += (r["s"] or 0.0)
        for k in bsum:
            bucket_total[k] += bsum[k]
        detail.append({"month": mm, "income": r2(inc), "expense": r2(exp),
                       "buckets": {k: r2(v) for k, v in bsum.items()}})

    cnt = max(len(active), 1)
    avg = {k: r2(v / cnt) for k, v in bucket_total.items()}
    income_avg = r2(inc_sum / cnt)
    expense_avg = r2(exp_sum / cnt)
    study_avg = avg["grow"]

    # 弹性收缩额度 = 学习类月均 × 10%；没有学习支出时按总支出的 1% 兜底
    if study_avg > 0:
        elasticity = r2(study_avg * 0.10)
    else:
        elasticity = r2(max(5.0, expense_avg * 0.01))

    capacity = r2(max(0.0, income_avg - expense_avg))
    if capacity <= 0 and expense_avg > 0:
        capacity = r2(expense_avg * 0.10)   # 没有结余时，按可压缩 10% 估算

    return {
        "months": active, "detail": detail, "count": len(active),
        "avg": avg, "avgTotal": r2(sum(avg.values())),
        "incomeAvg": income_avg, "expenseAvg": expense_avg,
        "studyAvg": study_avg, "elasticity": elasticity, "capacity": capacity,
    }


def force_spent_by_bucket(month):
    rows = get_db().execute(
        "SELECT category, SUM(amount) s FROM t_transaction"
        " WHERE substr(tx_date,1,7)=? AND tx_type=2 AND category<>? GROUP BY category",
        (month, FORCE_CAT)).fetchall()
    out = {k: 0.0 for k, *_ in FORCE_BUCKETS}
    for r in rows:
        out[bucket_of(r["category"])] += (r["s"] or 0.0)
    return out


def force_plan_row(month):
    return get_db().execute("SELECT * FROM t_force_month WHERE month=?", (month,)).fetchone()


def force_bucket_rows(month):
    rows = get_db().execute("SELECT * FROM t_force_bucket WHERE month=?", (month,)).fetchall()
    return {r["bucket"]: r for r in rows}


def ensure_plan(month):
    """本月计划不存在就按消费习惯建一张，存在就直接返回。"""
    row = force_plan_row(month)
    if row:
        return row
    db = get_db()
    cfg = force_config()
    habit = force_habit(month)
    base = dict(habit["avg"])
    if sum(base.values()) <= 0:            # 完全没有历史：按预算或 1000 元的 55/30/15 兜底
        total = get_budget(month)["total"] or 1000.0
        base = {"must": r2(total * 0.55), "life": r2(total * 0.30), "grow": r2(total * 0.15)}
    db.execute("INSERT INTO t_force_month(month,target,deposit,settled,net,reward,created)"
               " VALUES(?,?,0,0,0,0,?)",
               (month, float(cfg["target"]), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    for k, *_ in FORCE_BUCKETS:
        db.execute("INSERT OR REPLACE INTO t_force_bucket(month,bucket,base,elastic,shrink)"
                   " VALUES(?,?,?,?,0)",
                   (month, k, float(base.get(k, 0.0)), float(habit["elasticity"])))
    db.commit()
    return force_plan_row(month)


def force_cat_avg(months):
    if not months:
        return []
    q = ",".join(["?"] * len(months))
    rows = get_db().execute(
        "SELECT category, SUM(amount) s FROM t_transaction WHERE tx_type=2"
        " AND category<>? AND substr(tx_date,1,7) IN (%s) GROUP BY category" % q,
        [FORCE_CAT] + list(months)).fetchall()
    n = max(len(months), 1)
    return sorted([{"cat": r["category"], "avg": r2((r["s"] or 0.0) / n)} for r in rows],
                  key=lambda x: -x["avg"])


def force_methods(habit):
    """根据往月数据给出可执行的存钱方法。"""
    out = []
    avg_cats = force_cat_avg(habit["months"])
    life = next((c for c in avg_cats if bucket_of(c["cat"]) == "life" and c["avg"] >= 30), None)
    if life:
        cut = r2(life["avg"] * 0.20)
        out.append({
            "title": "先压「%s」这类弹性支出" % life["cat"],
            "detail": "近 %d 个月「%s」月均 %s，是生活型里最大的一块。给它设个月度上限，超了就停手。"
                      % (habit["count"], life["cat"], money(life["avg"])),
            "effect": "砍 20%% 每月多存 %s" % money(cut),
        })
    must = next((c for c in avg_cats if c["cat"] in ("餐饮", "交通") and c["avg"] >= 80), None)
    if must:
        cut = r2(must["avg"] * 0.15)
        out.append({
            "title": "把「%s」换成更便宜的方案" % must["cat"],
            "detail": "「%s」月均 %s，是高频小额里最大的一块，食堂 / 自炊 / 公共交通替换能立刻见效。"
                      % (must["cat"], money(must["avg"])),
            "effect": "压 15%% 每月多存 %s" % money(cut),
        })
    if habit["studyAvg"] > 0:
        out.append({
            "title": "成长型按弹性上限收缩",
            "detail": "学习类月均 %s，按规则可弹性收缩 10%%，也就是 %s，这部分结算时直接进存款库。"
                      % (money(habit["studyAvg"]), money(habit["elasticity"])),
            "effect": "每月多存 %s" % money(habit["elasticity"]),
        })
    out.append({
        "title": "发钱当天先存再花",
        "detail": "生活费 / 工资一到账先转进强制存款，剩下的才是可花的钱，别等月底剩多少存多少。",
        "effect": "成功率最高的强制储蓄法",
    })
    return out


def force_goal_analysis(goal, habit):
    """目标分析：进度 + 存钱方法 + 按用户选的期数给一份存钱 / 分期方案。

    只算用户选中的那一档，不再罗列 3/6/12/24 期，也不再做「可行 / 偏紧 / 不可行」判断。
    """
    vault = force_balance("vault")
    price = r2(goal["price"])
    paid = r2(min(force_goal_paid(goal["id"]), price))   # 已经通过结算付掉的钱（买断 / 已还期供）
    saved = r2(vault + paid)                             # 已存 + 已付 = 这个目标已经解决的部分
    remaining = r2(max(0.0, price - saved))
    progress = r2(min(100.0, saved / price * 100)) if price > 0 else 0.0
    power = r2(habit["capacity"])
    periods = int(goal["periods"] or 0)
    full_only = periods <= 1                     # 用户选了「不分期（全款）」
    if full_only:
        periods = 0
    periods = min(periods, 36) if periods else 0
    monthly_pay = r2(price / periods) if periods >= 2 else 0.0
    full_months = int(math.ceil(remaining / power)) if (power > 0 and remaining > 0) else (0 if remaining <= 0 else None)

    paid_periods = int(round(paid / monthly_pay)) if (periods >= 2 and monthly_pay > 0) else 0
    data = {
        "id": goal["id"], "kind": goal["kind"], "name": goal["name"], "price": price,
        "vault": vault, "remaining": remaining, "progress": progress,
        "paid": paid, "paidPeriods": paid_periods,
        "nextDue": r2(min(monthly_pay, remaining)) if periods >= 2 else r2(remaining),
        "power": power, "periods": periods, "instMonthly": monthly_pay,
        "fullOnly": full_only,
        "fullMonths": full_months,
        "eta": add_months(date.today(), full_months).isoformat() if full_months else "",
        "methods": force_methods(habit),
    }

    if remaining <= 0:
        if goal["kind"] == "money":
            data["recommend"] = {
                "mode": "full", "title": "目标已达成，可以结束了",
                "detail": "已存 %s + 已付 %s 已经覆盖目标金额 %s，达成后可以点「结束目标」，再立一个新的。"
                          % (money(vault), money(paid), money(price)),
                "months": 0, "monthly": 0,
            }
        elif paid >= price - 0.005:
            data["recommend"] = {
                "mode": "full", "title": "目标已付清",
                "detail": "已经通过结算从存款库付掉 %s，分 %d 期全部还完，可以点「结束目标」了。"
                          % (money(price), periods),
                "months": 0, "monthly": 0,
            }
        else:
            data["recommend"] = {
                "mode": "full", "title": "存款已够，可以全款拿下",
                "detail": "已存 %s + 已付 %s 已经覆盖目标价 %s，下次结算会直接全款买断、不背利息。"
                          % (money(vault), money(paid), money(price)),
                "months": 0, "monthly": 0,
            }
        return data

    if full_only:
        if power > 0 and full_months:
            months_txt = "约 %d 个月（%s）" % (full_months, data["eta"])
            detail = "每月可存 %s，还差 %s，%s 就能攒够。" % (money(power), money(remaining), months_txt)
        else:
            detail = "还差 %s，先补几笔收入和支出，系统才能估算每月能存多少。" % money(remaining)
        data["recommend"] = {
            "mode": "full",
            "title": "不分期（全款）：攒够一次付清",
            "detail": detail,
            "months": full_months, "monthly": power,
        }
        return data

    # 分期：只按用户选的期数算这一份，不再给别的期数做对比
    ratio_txt = ("，约占你月均可存能力的 %.0f%%" % (monthly_pay / power * 100)) if power > 0 else ""
    first_need = monthly_pay
    data["recommend"] = {
        "mode": "installment",
        "title": "分 %d 期：每月付 %s" % (periods, money(monthly_pay)),
        "detail": "总价 %s ÷ %d 期 = 每月 %s%s。先从存款库存够第一期 %s，之后每月从存款库扣 %s 还款。"
                  % (money(price), periods, money(monthly_pay), ratio_txt, money(first_need), money(monthly_pay)),
        "months": periods, "monthly": monthly_pay,
    }
    return data


def active_goal():
    return get_db().execute(
        "SELECT * FROM t_force_goal WHERE status='active' ORDER BY id DESC LIMIT 1").fetchone()


def force_overview(month):
    cfg = force_config()
    habit = force_habit(month)
    spent = force_spent_by_bucket(month)
    plan_row = force_plan_row(month)
    brow = force_bucket_rows(month)

    plan = None
    preview_net = 0.0
    deposit = 0.0
    buckets = []
    base_sum = sum(v for v in habit["avg"].values()) or 0.0
    # 没有历史月份可参考（新库 / 第一个月）：三桶额度先按本月实际支出当基准，
    # 这样不会出现「兜底预算 1000、实际花了 2300 → 结算把存款扣光」的假超支。
    no_base = not habit["months"]

    source = {k: dict(row) for k, row in brow.items()} if plan_row else {}
    for k, name, cats, tip in FORCE_BUCKETS:
        if plan_row and k in source:
            base = r2(source[k]["base"])
            elastic = r2(source[k]["elastic"])
            shrink = r2(source[k]["shrink"])
        else:                              # 还没存款：先按习惯给一份预估值
            base = r2(habit["avg"].get(k, 0.0))
            elastic = r2(habit["elasticity"])
            shrink = 0.0
        sp = r2(spent.get(k, 0.0))
        if no_base:
            # 没有历史：本月额度按实际支出定；收缩额要保留（钱已经锁进存款库了，
            # 不能又抹成 0 让滑块弹回去），但额度不因收缩下调，避免凭空冒出「假超支」
            base = sp
            ceiling = r2(base)
        else:
            ceiling = r2(max(0.0, base - shrink))
        left = r2(max(0.0, ceiling - sp))
        over = r2(max(0.0, sp - ceiling))
        used_pct = r2(min(100.0, sp / ceiling * 100)) if ceiling > 0 else (100.0 if sp > 0 else 0.0)
        buckets.append({
            "key": k, "name": name, "cats": cats, "tip": tip,
            "base": base, "elastic": elastic, "shrink": shrink, "ceiling": ceiling,
            "spent": sp, "left": left, "over": over,
            "usedPct": used_pct,
            "alloc": 0.0,                  # 存款拆分在下面按各方式额度占比统一分配
        })

    if plan_row:
        deposit = r2(plan_row["deposit"])
        base_total = sum(b["base"] for b in buckets)
        if base_total > 0:
            for b in buckets:
                b["alloc"] = r2(deposit * b["base"] / base_total)
        plan = {
            "month": plan_row["month"], "target": r2(plan_row["target"]),
            "deposit": deposit, "settled": bool(plan_row["settled"]),
            "net": r2(plan_row["net"]), "reward": r2(plan_row["reward"]),
            "created": plan_row["created"] or "",
        }
        if not plan["settled"]:
            shrink_sum = sum(b["shrink"] for b in buckets)
            left_sum = sum(b["left"] for b in buckets)
            over_sum = sum(b["over"] for b in buckets)
            preview_net = r2(deposit + shrink_sum + left_sum - over_sum)
            plan["previewNet"] = preview_net
        else:
            plan["previewNet"] = plan["net"]

        # 存款拆分必须严格等于存入金额：把四舍五入的零头并到占比最大的那一类
        diff = r2(deposit - sum(b["alloc"] for b in buckets))
        if abs(diff) >= 0.01 and buckets:
            big = max(buckets, key=lambda b: b["base"])
            big["alloc"] = r2(big["alloc"] + diff)

    target = r2(plan["target"] if plan else cfg["target"])
    vault_bal = force_balance("vault")
    left_all = r2(sum(b["left"] for b in buckets))
    over_all = r2(sum(b["over"] for b in buckets))
    shrink_all = r2(sum(b["shrink"] for b in buckets))
    credit = r2(left_all - over_all)          # 结算会加进 / 扣出存款库的「结余 − 超支」
    # 抽奖条件（按需求原文：完成预设存款且比预设多存 ≥ 100 元）：
    #   本月存入 ≥ 目标 + 100，且存款库里确实有 100 元可以拿出来抽
    can_reward = bool(plan and not plan["settled"] and target > 0
                      and deposit >= target + FORCE_REWARD_EXTRA and vault_bal >= FORCE_REWARD)
    if plan:
        plan["canReward"] = can_reward
        plan["leftSum"] = left_all
        plan["overSum"] = over_all
        plan["shrinkSum"] = shrink_all
        plan["credit"] = credit
        plan["vaultNow"] = vault_bal
        plan["noBase"] = no_base
        # 结算顺序：先扣抽奖 100，再用「结余 − 超支」加减存款库（超支最多扣到 0）
        take = FORCE_REWARD if can_reward else 0.0
        credit_eff = credit
        if credit_eff < 0:
            credit_eff = max(credit_eff, -(vault_bal - take))
        plan["creditEff"] = r2(credit_eff)
        plan["vaultAfter"] = r2(max(0.0, vault_bal - take + credit_eff))
        if not plan["settled"]:
            # 净存款 = 本月实际留在存款库里的钱（存入 + 收缩 + 有效结余 − 有效超支 − 抽奖）
            plan["previewNet"] = r2(deposit + shrink_all + credit_eff - take)
    goal_row = active_goal()
    goal = force_goal_analysis(dict(goal_row), habit) if goal_row else None

    logs = [dict(ts=r["ts"], ym=r["ym"], pool=r["pool"], kind=r["kind"],
                 amount=r2(r["amount"]), note=r["note"] or "")
            for r in get_db().execute(
                "SELECT * FROM t_force_ledger ORDER BY id DESC LIMIT 15").fetchall()]

    gp = get_db().execute(
        "SELECT amount, note FROM t_force_ledger WHERE kind='goal' AND ym=?"
        " ORDER BY id DESC LIMIT 1", (month,)).fetchone()

    return {
        "month": month,
        "vault": force_balance("vault"),
        "free": force_balance("free"),
        "target": target,
        "deposit": deposit,
        "plan": plan,
        "buckets": buckets,
        "habit": habit,
        "noBase": no_base,
        "goal": goal,
        "goalPay": ({"amount": r2(-(gp["amount"] or 0)), "note": gp["note"] or ""} if gp else None),
        "logs": logs,
        "rules": {
            "reward": FORCE_REWARD,
            "extra": FORCE_REWARD_EXTRA,
            "months": FORCE_HABIT_MONTHS,
        },
    }


@app.route("/api/force", methods=["GET"])
def api_force():
    return jsonify(force_overview(request.args.get("month") or cur_month()))


@app.route("/api/force/target", methods=["POST"])
def api_force_target():
    data = body_json()
    month = data.get("month") or cur_month()
    try:
        v = float(data.get("target") or 0)
    except (TypeError, ValueError):
        return fail("目标金额请填数字")
    if v < 0:
        return fail("目标金额不能为负")
    set_force_target(v)
    db = get_db()
    db.execute("UPDATE t_force_month SET target=? WHERE month=? AND settled=0", (v, month))
    db.commit()
    return jsonify({"ok": True, "overview": force_overview(month)})


@app.route("/api/force/deposit", methods=["POST"])
def api_force_deposit():
    data = body_json()
    month = data.get("month") or cur_month()
    try:
        amt = float(data.get("amount") or 0)
    except (TypeError, ValueError):
        return fail("存入金额请填数字")
    if amt <= 0:
        return fail("存入金额要大于 0")
    plan = ensure_plan(month)
    if plan["settled"]:
        return fail(label(month) + "已经结算过了，下个月再存（或先撤销结算）")
    db = get_db()
    db.execute("UPDATE t_force_month SET deposit=deposit+? WHERE month=?", (amt, month))
    db.commit()
    force_log("vault", "deposit", amt, month, "强制存款存入 " + label(month))
    # 同步在「记一笔」里记一条支出（分类「强制存款」），方便对账；这条不计入三种消费方式的额度
    db.execute("INSERT OR IGNORE INTO t_category(name,kind,sort) VALUES(?,?,?)", (FORCE_CAT, 2, 99))
    db.commit()
    tx_id = 0
    try:
        tx_id = insert_tx(today_str(), 2, FORCE_CAT, amt, "强制存款存入 " + label(month))
    except Exception:
        tx_id = 0                 # 记账失败不影响存款本身，前端只会少一条同步流水
    return jsonify({"ok": True, "txId": tx_id, "overview": force_overview(month)})


@app.route("/api/force/shrink", methods=["POST"])
def api_force_shrink():
    data = body_json()
    month = data.get("month") or cur_month()
    key = str(data.get("bucket") or "")
    if key not in FORCE_BUCKET_NAMES:
        return fail("没有这个消费方式")
    plan = ensure_plan(month)
    if plan["settled"]:
        return fail(label(month) + "已经结算，不能再调额度")
    row = get_db().execute("SELECT * FROM t_force_bucket WHERE month=? AND bucket=?",
                           (month, key)).fetchone()
    if not row:
        return fail("本月这张单还没有这个消费方式")
    try:
        v = float(data.get("shrink") or 0)
    except (TypeError, ValueError):
        return fail("收缩金额请填数字")
    old = r2(row["shrink"])
    v = max(0.0, min(v, r2(row["elastic"])))
    delta = r2(v - old)
    if delta < 0 and force_balance("vault") + delta < 0:
        return fail("存款库余额不足，这 %s 元已经被花掉了，没法放开" % money(-delta))
    db = get_db()
    db.execute("UPDATE t_force_bucket SET shrink=? WHERE month=? AND bucket=?", (v, month, key))
    db.commit()
    if abs(delta) >= 0.01:
        # 收缩掉的部分立刻从「可花」变成「已存」，直接锁进存款库；放开时按原路退回
        force_log("vault", "shrink", delta, month,
                  "弹性收缩：%s %s → %s" % (FORCE_BUCKET_NAMES[key], money(old), money(v)))
    return jsonify({"ok": True, "overview": force_overview(month)})


@app.route("/api/force/settle", methods=["POST"])
def api_force_settle():
    data = body_json()
    month = data.get("month") or cur_month()
    plan = ensure_plan(month)
    if plan["settled"]:
        return fail(label(month) + "已经结算过了")
    ov = force_overview(month)
    if ov["deposit"] <= 0 and sum(b["spent"] for b in ov["buckets"]) <= 0:
        return fail("本月还没有存入任何钱，先存一笔再结算")
    # 存入和弹性收缩在发生时就已经进了存款库，结算只结算「结余 / 超支」这一部分
    left_sum = r2(sum(b["left"] for b in ov["buckets"]))
    over_sum = r2(sum(b["over"] for b in ov["buckets"]))
    shrink_sum = r2(sum(b["shrink"] for b in ov["buckets"]))
    credit = r2(left_sum - over_sum)
    vault = force_balance("vault")
    target = r2(plan["target"])
    no_base = not ov["habit"]["months"]
    # 抽奖条件：本月存入 ≥ 目标 + 100（＝ 完成预设存款且多存 ≥ 100 元），且存款库够 100 元。
    # 先判奖、先把 100 元拿出来，再结算超支——否则一次大额超支会把存款库扣到 0，
    # 明明达标却抽不了奖（用户会以为抽奖坏了）。
    qualified = bool(target > 0 and ov["deposit"] >= target + FORCE_REWARD_EXTRA
                     and vault >= FORCE_REWARD)
    take = FORCE_REWARD if qualified else 0.0
    if credit < 0:
        credit = max(credit, -(vault - take))          # 存款库不透支成负数
    if abs(credit) >= 0.01:
        force_log("vault", "settle", credit, month,
                  "月度结算：结余 %s − 超支 %s" % (money(left_sum), money(over_sum)))
    else:
        # 记一条 0 元的结算标记，撤销结算时用它定位「最近一次」批次
        note = "月度结算：没有可结算的结余 / 超支"
        if no_base:
            note = "月度结算：本月还没有历史消费基准，不按超支扣减"
        force_log("vault", "settle", 0.0, month, note)

    reward, hit = 0.0, False
    if qualified:
        force_log("vault", "reward", -FORCE_REWARD, month, "达标抽奖：从存款库取出 100 元")
        reward = float(random.randint(1, 100))          # 随机函数：1~100 的整数
        force_log("free", "reward", reward, month, "达标抽奖：随机奖励进入自由消费库")
        back = r2(FORCE_REWARD - reward)                # 没抽到的部分退回存款库，不凭空消失
        if back > 0:
            force_log("vault", "rewardBack", back, month,
                      "达标抽奖：抽到 %s，剩余 %s 退回存款库" % (money(reward), money(back)))
        hit = True

    # 本月净存款 = 实际留在存款库里的钱：存入 + 收缩 + 有效结余 − 有效超支 − 抽到的金额
    net = r2(ov["deposit"] + shrink_sum + credit - reward)

    # 结算完再处理「心愿目标」：分期扣本期期供、不分期一次付清，钱都从存款库出
    goal_pay = None
    g = active_goal()
    if g:
        gid, gname, gprice = g["id"], g["name"], r2(g["price"])
        gpaid = r2(min(force_goal_paid(gid), gprice))
        gperiods = int(g["periods"] or 0)
        done_this_month = get_db().execute(
            "SELECT COALESCE(SUM(-amount), 0) s FROM t_force_ledger"
            " WHERE goal_id=? AND ym=? AND kind IN ('goal','undo')",
            (gid, month)).fetchone()["s"]
        if done_this_month:
            goal_pay = {"name": gname, "paid": 0.0, "skipped": True,
                        "detail": "本月已经为「%s」扣过款了，不重复扣" % gname}
        elif gprice - gpaid > 0.005:
            if gperiods >= 2:
                per = r2(gprice / gperiods)
                due = r2(min(per, gprice - gpaid))
                seq = int(round(gpaid / per)) + 1 if per > 0 else 1
                label_txt = "第 %d / %d 期" % (seq, gperiods)
                what = "分期还款"
            else:
                due = r2(gprice - gpaid)
                label_txt = "全款"
                what = "全款买下"
            bal = force_balance("vault")
            if due > 0 and bal + 1e-6 >= due:
                force_log("vault", "goal", -due, month,
                          "目标「%s」%s：%s %s" % (gname, label_txt, what, money(due)), goal_id=gid)
                gpaid = r2(gpaid + due)
                left = r2(max(0.0, gprice - gpaid))
                finished = left <= 0.005
                if finished:
                    get_db().execute("UPDATE t_force_goal SET status='done', finished=? WHERE id=?",
                                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), gid))
                    get_db().commit()
                goal_pay = {"name": gname, "paid": due, "label": label_txt, "what": what,
                            "left": left, "finished": finished,
                            "detail": "%s：%s 已从存款库扣 %s%s"
                                      % (gname, label_txt, money(due),
                                         "，目标已付清" if finished else "，还差 %s" % money(left))}
            else:
                goal_pay = {"name": gname, "paid": 0.0, "need": due, "short": r2(due - bal),
                            "label": label_txt,
                            "detail": "存款库只有 %s，不够「%s」本期 %s，这次没扣"
                                      % (money(bal), gname, money(due))}

    db = get_db()
    db.execute("UPDATE t_force_month SET settled=1, net=?, reward=? WHERE month=?",
               (net, reward, month))
    db.commit()
    return jsonify({"ok": True, "month": month, "net": net, "credit": r2(credit),
                    "deposit": r2(ov["deposit"]), "target": target,
                    "reward": reward, "hit": hit, "goalPay": goal_pay,
                    "rewardRule": FORCE_REWARD, "extraRule": FORCE_REWARD_EXTRA,
                    "overview": force_overview(month)})


@app.route("/api/force/unsettle", methods=["POST"])
def api_force_unsettle():
    month = (body_json().get("month") or cur_month())
    plan = force_plan_row(month)
    if not plan or not plan["settled"]:
        return fail("本月还没有结算记录")
    db = get_db()
    # 只冲回「最近一次」结算写入的流水（settle 在前、reward 在后），避免撤销多次后重复冲回
    last = db.execute("SELECT MAX(id) mid FROM t_force_ledger WHERE ym=? AND kind='settle'",
                      (month,)).fetchone()
    mid = (last["mid"] if last else 0) or 0
    rows = db.execute("SELECT id, pool, kind, amount, goal_id FROM t_force_ledger"
                      " WHERE ym=? AND kind IN ('settle','reward','rewardBack','goal') AND id>=?",
                      (month, mid)).fetchall()
    # 冲回前先确认两个库里的钱还在：奖励已经被花掉 / 结算加进存款库的钱已经被支取，就不许撤销
    back = {}
    for r in rows:
        back[r["pool"]] = back.get(r["pool"], 0.0) - float(r["amount"])
    for pool, delta in back.items():
        if delta < 0 and force_balance(pool) + delta < -0.005:
            if pool == "free":
                return fail("自由消费库里的抽奖奖励已经花掉了，没法撤销结算")
            return fail("结算加进存款库的钱已经被支取，没法撤销结算")
    for r in rows:
        db.execute("INSERT INTO t_force_ledger(ts,ym,pool,kind,amount,note,goal_id)"
                   " VALUES(?,?,?,?,?,?,?)",
                   (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), month, r["pool"], "undo",
                    -float(r["amount"]), "撤销结算冲回", r["goal_id"] or 0))
        if r["kind"] == "goal" and r["goal_id"]:
            # 目标这一期的钱退回来了，目标重新变回进行中
            db.execute("UPDATE t_force_goal SET status='active', finished=NULL"
                       " WHERE id=? AND status='done'", (r["goal_id"],))
    db.execute("UPDATE t_force_month SET settled=0, net=0, reward=0 WHERE month=?", (month,))
    db.commit()
    return jsonify({"ok": True, "overview": force_overview(month)})


@app.route("/api/force/free", methods=["POST"])
def api_force_free():
    data = body_json()
    month = data.get("month") or cur_month()
    try:
        amt = float(data.get("amount") or 0)
    except (TypeError, ValueError):
        return fail("金额请填数字")
    if amt <= 0:
        return fail("金额要大于 0")
    bal = force_balance("free")
    if amt > bal + 1e-6:
        return fail("自由消费库只有 %s，花不了 %s" % (money(bal), money(amt)))
    force_log("free", "spend", -amt, month, "自由消费：" + (str(data.get("note") or "") or "随手花"))
    return jsonify({"ok": True, "overview": force_overview(month)})


@app.route("/api/force/withdraw", methods=["POST"])
def api_force_withdraw():
    data = body_json()
    month = data.get("month") or cur_month()
    try:
        amt = float(data.get("amount") or 0)
    except (TypeError, ValueError):
        return fail("金额请填数字")
    if amt <= 0:
        return fail("金额要大于 0")
    bal = force_balance("vault")
    if amt > bal + 1e-6:
        return fail("存款库只有 %s" % money(bal))
    force_log("vault", "withdraw", -amt, month, "支取存款：" + (str(data.get("note") or "") or "买目标"))
    return jsonify({"ok": True, "overview": force_overview(month)})


@app.route("/api/force/goal/buy", methods=["POST"])
def api_force_goal_buy():
    """直接购买：存款库够全款时一次性扣掉，目标随即完成。"""
    data = body_json()
    month = data.get("month") or cur_month()
    try:
        gid = int(data.get("id") or 0)
    except (TypeError, ValueError):
        gid = 0
    g = get_db().execute("SELECT * FROM t_force_goal WHERE id=?", (gid,)).fetchone() if gid else active_goal()
    if not g or g["status"] != "active":
        return fail("当前没有进行中的目标")
    price = r2(g["price"])
    paid = r2(min(force_goal_paid(g["id"]), price))
    due = r2(price - paid)
    bal = force_balance("vault")
    if due <= 0.005:                       # 已经通过结算付清了，直接收尾
        get_db().execute("UPDATE t_force_goal SET status='done', finished=? WHERE id=?",
                         (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), g["id"]))
        get_db().commit()
        return jsonify({"ok": True, "paid": 0.0, "overview": force_overview(month)})
    if bal + 1e-6 < due:
        return fail("目标未达到：存款库只有 %s，还差 %s，攒够全款再来点直接购买"
                    % (money(bal), money(due - bal)))
    note = "直接购买「%s」：一次付清 %s" % (g["name"], money(due))
    if paid > 0:
        note += "（此前已付 %s）" % money(paid)
    force_log("vault", "goal", -due, month, note, goal_id=g["id"])
    get_db().execute("UPDATE t_force_goal SET status='done', finished=? WHERE id=?",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), g["id"]))
    get_db().commit()
    return jsonify({"ok": True, "paid": due, "overview": force_overview(month)})


@app.route("/api/force/goal", methods=["POST", "DELETE"])
def api_force_goal():
    db = get_db()
    if request.method == "DELETE":
        gid = int(request.args.get("id") or 0)
        if not gid:
            return fail("缺少目标 id")
        db.execute("UPDATE t_force_goal SET status='done', finished=? WHERE id=?",
                   (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), gid))
        db.commit()
        return jsonify({"ok": True, "overview": force_overview(body_json().get("month") or cur_month())})

    data = body_json()
    month = data.get("month") or cur_month()
    kind = "item" if str(data.get("kind")) == "item" else "money"
    name = str(data.get("name") or "").strip() or ("存款目标" if kind == "money" else "心愿物品")
    try:
        price = float(data.get("price") or 0)
    except (TypeError, ValueError):
        return fail("目标金额 / 价格请填数字")
    if price <= 0:
        return fail("目标金额 / 价格要大于 0")
    try:
        periods = int(data.get("periods") or 0)      # 0 或 1 = 不分期（全款）
    except (TypeError, ValueError):
        periods = 0
    periods = 0 if periods <= 1 else min(periods, 36)
    db.execute("UPDATE t_force_goal SET status='archived' WHERE status='active'")
    db.execute("INSERT INTO t_force_goal(kind,name,price,periods,status,created)"
               " VALUES(?,?,?,?,'active',?)",
               (kind, name, price, periods, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    db.commit()
    return jsonify({"ok": True, "overview": force_overview(month)})


# ---------------------------------------------------------------- 启动
def pick_port(start):
    import socket
    for p in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return start


def main():
    init_db()
    # 本机用：默认 5000 端口、只监听 127.0.0.1、自动开浏览器
    # 服务器用：设 FV_HOST=0.0.0.0（或直接给命令行多个参数）即可对外提供访问，不弹浏览器
    host = os.environ.get("FV_HOST") or "127.0.0.1"
    port = int(os.environ.get("FV_PORT") or 0) or 5000
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            pass
    if len(sys.argv) > 2:
        host = sys.argv[2]
    local_only = host in ("127.0.0.1", "localhost")
    if local_only:
        port = pick_port(port)
    print()
    print("=" * 58)
    print("   个人财务记账系统（Python 版）  启动成功")
    print("=" * 58)
    print(f"   访问地址： http://{host}:{port}/login")
    print(f"   配置文件： {CONFIG_PATH if os.path.exists(CONFIG_PATH) else '未找到 config.env（用环境变量或默认值）'}")
    print(f"   数据文件： {DB_PATH}")
    print("   登录方式： 用注册的账号登录；首次启动会创建管理员账号 %s" % APP_USER)
    print("   停止服务： 控制台点红色方块 / Ctrl+C")
    print("=" * 58)
    print()
    if local_only and not os.environ.get("FV_NO_BROWSER"):
        import threading
        import webbrowser
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}/login")).start()
    app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
