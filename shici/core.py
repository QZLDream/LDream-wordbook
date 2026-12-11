"""程序核心：用户数据库、每日队列、复习调度、词库管理、统计。

界面通过 Core.call("方法名", 参数字典) 调用这里所有以 api_ 开头的方法，
返回值都是可以直接转成 JSON 的字典。
"""
from __future__ import annotations

import base64
import csv
import io
import json
import lzma
import random
import re
import sqlite3
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from . import APP_NAME, __version__
from .dictionary import Dictionary
from .importer import detect_lang, parse_file
from .paths import user_data_dir
from .scheduler import LEARNING, NEW, RELEARNING, REVIEW, Card, Srs, State, utc
from .voice import VoiceBank
from .fonts import FontStore

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
    id INTEGER PRIMARY KEY,
    lang TEXT NOT NULL,              -- en / ja
    term TEXT NOT NULL,
    reading TEXT,                    -- 音标或假名；NULL 表示用内置词典的
    definition TEXT,                 -- 释义；NULL 表示用内置词典的
    note TEXT NOT NULL DEFAULT '',   -- 自己写的助记
    examples TEXT NOT NULL DEFAULT '[]',  -- 自己加的例句 [{en, zh}]
    prio INTEGER NOT NULL DEFAULT 1, -- 0 = 自己添加或导入的词（优先学），1 = 词书里的词
    rank INTEGER NOT NULL DEFAULT 0, -- 词频排名，越小越常用
    shuffle INTEGER NOT NULL DEFAULT 0,
    added_at INTEGER NOT NULL,
    suspended INTEGER NOT NULL DEFAULT 0,
    UNIQUE(lang, term)
);
CREATE TABLE IF NOT EXISTS item_sources(
    item_id INTEGER NOT NULL, source TEXT NOT NULL,   -- book:toefl / list:名称 / manual
    PRIMARY KEY(item_id, source)
);
CREATE INDEX IF NOT EXISTS idx_sources ON item_sources(source);
CREATE TABLE IF NOT EXISTS cards(
    item_id INTEGER PRIMARY KEY,
    state INTEGER NOT NULL,          -- 1 学习中 / 2 复习中 / 3 重新学习
    due INTEGER NOT NULL,            -- 下次复习时间（Unix 秒）
    stability REAL, difficulty REAL,
    data TEXT NOT NULL,              -- py-fsrs Card 的 JSON
    reps INTEGER NOT NULL DEFAULT 0, lapses INTEGER NOT NULL DEFAULT 0,
    first_review INTEGER, last_review INTEGER
);
CREATE INDEX IF NOT EXISTS idx_cards_due ON cards(state, due);
CREATE TABLE IF NOT EXISTS logs(
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL, ts INTEGER NOT NULL, rating INTEGER NOT NULL,
    mode TEXT NOT NULL DEFAULT 'recall',   -- recall 回忆 / spell 拼写
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    state_before INTEGER NOT NULL DEFAULT 0, was_new INTEGER NOT NULL DEFAULT 0,
    prev TEXT                               -- 复习前的卡片状态，用于撤销
);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs(ts);
CREATE INDEX IF NOT EXISTS idx_logs_item ON logs(item_id);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
-- 局域网同步用的“事件”：删掉的词、移出计划的词书 / 词表、撤销掉的复习、清空进度。
-- 两台设备合并进度时靠它知道哪些东西是被故意删掉的，免得又从对方那里同步回来。
-- 自己建的词表（空的也要记住）；paused 暂停学习
CREATE TABLE IF NOT EXISTS user_lists(source TEXT PRIMARY KEY, created INTEGER NOT NULL);
-- 收藏的例句（存句子本身：自己写的例句没有编号）
CREATE TABLE IF NOT EXISTS fav_examples(id INTEGER PRIMARY KEY, lang TEXT NOT NULL, term TEXT NOT NULL, en TEXT NOT NULL,
  zh TEXT NOT NULL DEFAULT '', ts INTEGER NOT NULL, UNIQUE(lang, en));
-- 用户隐藏掉的例句（翻得不好、用法不对）：词典里的句子编号
CREATE TABLE IF NOT EXISTS hidden_examples(lang TEXT NOT NULL, sid INTEGER NOT NULL, PRIMARY KEY(lang, sid));
CREATE TABLE IF NOT EXISTS sync_events(
    kind TEXT NOT NULL,   -- item 词条 / source 词书或词表 / undo 撤销的复习 / reset 清空进度
    key TEXT NOT NULL,    -- item: 语言\t单词；source: book:toefl 这类；undo: 语言\t单词\t复习时间；reset: 空
    val INTEGER NOT NULL, -- source: 1 加入 / 0 移出；其他: 0
    ts INTEGER NOT NULL,
    PRIMARY KEY(kind, key)
);
"""

DEFAULTS = {
    "new_per_day": 20,      # 每天新词数
    "hide_kana": False,     # 日语词复习时先不显示假名读音，翻开答案再显示
    "extra_new": [0, 0],    # 今天额外多学的新词：[哪天（这一天开始的时间戳）, 多少个]
    "review_per_day": 200,  # 每天复习上限，0 = 不限
    "retention": 0.90,      # 期望记忆保持率
    "order": "freq",        # 新词顺序：freq 常用优先 / random 随机 / alpha 字母序
    "autoplay": True,       # 出现单词时自动朗读
    "autoplay_example": False,  # 显示答案时自动朗读第一条例句（单词读完之后）
    "voice_rate": 1.0,      # 语速：0.6~1.3 倍，内置 / 在线 / 例句 / 系统语音都按这个速度读（不变调）
    "voice": "builtin",     # builtin 内置语音包（离线）/ online 在线真人发音 / system 系统语音
    "online_fallback": True,  # 内置语音包里没有的词（自己加的生词）联网取发音并缓存
    "accent": "us",         # 在线发音口音 us / uk
    "show_examples": True,
    "theme": "light",       # light / dark / auto
    "palette": "silver",    # 配色：silver 简约白（默认）/ vermilion 朱橙
    "motion": "full",       # full / reduced
    "font_title": "",       # 标题和单词的字体："" 跟随配色 / builtin:serif / builtin:sans / system:<字体名> / user:<id>
    "font_body": "",        # 正文字体，取值同上
    "haptic": False,        # 震动反馈（安卓版，默认关闭）
    "sfx": True,            # 按键音效（默认打开，木质）
    "sfx_set": "wood",      # wood 木质 / felt 毛毡 / stone 石子 / keys 键盘 / glass 玻璃
    "sfx_volume": 60,
    "day_start": 4,         # 一天从凌晨几点开始算
    "gloss_en": "zh",       # 英语词的释义：zh 英中 / ja 日英
    "gloss_ja": "zh",       # 日语词的释义：zh 中日 / en 英日
    "show_domain": False,
    "show_roots": False,    # 英语单词显示词根拆分和同根词
    "show_related": False,  # 英语单词显示近义词、反义词   # 显示「[计]」「[医]」这类专业领域释义
    "update_check": True,   # 启动时联网检查有没有新版本（只访问 GitHub 的发布页接口）
    "render": "auto",       # 画面渲染方式（Windows 桌面版）：auto 自动（N 卡 / A 卡用 OpenGL）/ d3d11 / opengl
    "gpu": "auto",          # 渲染用哪张显卡（Windows 双显卡）：auto 系统决定 / high 高性能 / low 省电
    "lcd_text": False,      # 清晰文字（Windows 桌面版，实验）：让网页引擎用 ClearType 式的彩色抗锯齿画字
    "lan_sync": False,      # 局域网同步：同一个 Wi-Fi 下的手机和电脑自动合并进度
    "sync_code": "",        # 同步码：两台设备填一样的才会互相同步
}
RELEASES_API = "https://api.github.com/repos/QZLDream/LDream-wordbook/releases/latest"
LINKS = {
    "github": "https://github.com/QZLDream/LDream-wordbook",
    "releases": "https://github.com/QZLDream/LDream-wordbook/releases/latest",
    "bilibili": "https://space.bilibili.com/397075230",
    "netdisk": "https://pan.baidu.com/s/1FHgXzc63Vxhqn1hGDLpuLQ?pwd=2922",
    "netdisk_code": "2922",
}
MATURE_DAYS = 21  # 稳定度超过 21 天算“已掌握”
KEY_PREFIX = "XMCS1."  # 进度密钥的开头：小梦词书，第 1 版格式
FILE_MAGIC = b"XMDB1\n"  # 进度文件（.xmdb）的开头，后面紧跟和密钥同样的压缩数据
STUDY_KEYS = ("new_per_day", "review_per_day", "retention", "order", "day_start")  # 随密钥带走的学习设置


class ApiError(Exception):
    pass


def dictation_html(words: list[dict], title: str, mode: str, answers: bool, when: datetime) -> str:
    """听写纸：A4 竖版，两栏，每页 40 题（左栏 1~20、右栏 21~40），每题一行横线；附答案时后面是答案页（每页 50 个）。
    分页在这里算好：浏览器打印多栏内容跨页时不会先填满右栏。"""
    from html import escape as e

    def gloss(w: dict, n: int) -> str:
        lines = [x.strip() for x in (w["definition"] or "").split("\n") if x.strip()]
        text = "；".join(lines[:2]) or "（无释义）"
        return text if len(text) <= n else text[:n - 1] + "…"

    def answer(w: dict) -> str:
        r = w.get("reading") or ""
        return e(w["term"]) + (f' <span class="rd">{e(r)}</span>' if w["lang"] == "ja" and r and r != w["term"] else "")

    items = []
    for n, w in enumerate(words, 1):
        if mode == "zh":
            items.append(f'<li><span class="no">{n}</span><span class="q">{e(gloss(w, 30))}</span><span class="blank"></span></li>')
        else:
            items.append(f'<li class="w"><span class="no">{n}</span><span class="q term" lang="{w["lang"]}">{e(w["term"])}</span>'
                         f'<span class="blank"></span></li>')
    keys = [f'<li><span class="no">{n}</span>{answer(w)}<span class="g">{e(gloss(w, 40))}</span></li>' for n, w in enumerate(words, 1)]
    head = (f'<header><div><b>{e(title)}</b><span>小梦的词书 · 听写纸 · {when:%Y.%m.%d} · 共 {len(words)} 题 · '
            f'{"看释义写单词" if mode == "zh" else "看单词写释义"}</span></div>'
            '<div class="who">姓名 <i></i> 得分 <i></i></div></header>')
    foot = '<footer>小梦的词书 · github.com/QZLDream/LDream-wordbook</footer>'
    pages = []
    for i in range(0, len(items), 40):
        pages.append(f'<section class="page">{head if i == 0 else ""}<ol class="sheet">{"".join(items[i:i + 40])}</ol>{foot}</section>')
    if answers:
        for i in range(0, len(keys), 50):
            kh = f'<header><div><b>{e(title)} · 答案</b><span>共 {len(words)} 题</span></div></header>' if i == 0 else ""
            pages.append(f'<section class="page key">{kh}<ol class="keys">{"".join(keys[i:i + 50])}</ol></section>')
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>{e(title)}</title><style>
@font-face {{ font-family: "Shici Serif"; src: url("/fonts/serif.woff2") format("woff2"); }}
@page {{ size: A4; margin: 0; }}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; background: #fff; color: #111; }}
body {{ font: 13px/1.45 "Inter", "Noto Sans SC", "Microsoft YaHei", "PingFang SC", sans-serif; -webkit-print-color-adjust: exact; }}
.page {{ width: 210mm; height: 297mm; padding: 13mm 14mm 10mm; overflow: hidden; display: flex; flex-direction: column; break-after: page; }}
.page:last-child {{ break-after: auto; }}
header {{ display: flex; justify-content: space-between; align-items: flex-end; gap: 10mm; padding-bottom: 3mm; border-bottom: 1.5px solid #111; margin-bottom: 3mm; }}
header b {{ display: block; font: 700 20px/1.2 "Shici Serif", "Noto Serif SC", "SimSun", serif; }}
header span {{ display: block; margin-top: 4px; font-size: 10.5px; color: #666; letter-spacing: .04em; }}
.who {{ font-size: 12px; color: #333; white-space: nowrap; }}
.who i {{ display: inline-block; width: 26mm; border-bottom: 1px solid #333; margin: 0 4mm 0 2mm; }}
ol {{ list-style: none; margin: 0; padding: 0; display: grid; grid-auto-flow: column; column-gap: 9mm; grid-template-columns: 1fr 1fr; }}
ol.sheet {{ grid-template-rows: repeat(20, auto); }}
ol.keys {{ grid-template-rows: repeat(25, auto); }}
li {{ display: grid; grid-template-columns: 7mm minmax(0, 1fr); align-items: end; padding-top: 1.6mm; min-width: 0; }}
li .no {{ font: 600 10.5px/1.6 "Inter", sans-serif; color: #888; grid-row: span 2; align-self: start; padding-top: 1px; }}
li .q {{ font-size: 11.5px; line-height: 1.35; color: #222; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
li .blank {{ height: 6.6mm; border-bottom: 1px solid #999; }}
li.w {{ grid-template-columns: 7mm 30mm minmax(0, 1fr); padding-top: 2.4mm; }}
li.w .no {{ grid-row: auto; align-self: end; padding-bottom: 1.5mm; }}
li.w .term {{ font: 600 15px/1.3 "Shici Serif", serif; padding-bottom: 1.5mm; }}
li.w .term:lang(ja) {{ font-family: "Noto Serif JP", "Yu Mincho", serif; }}
li.w .blank {{ height: 8.2mm; }}
.keys li {{ display: block; padding: 1.2mm 0; border-bottom: 1px dotted #ccc; font: 600 13px/1.35 "Shici Serif", serif; white-space: nowrap; overflow: hidden; }}
.keys li .no {{ display: inline-block; width: 8mm; font: 500 10px "Inter", sans-serif; color: #999; }}
.keys li .rd {{ font: 400 11px "Noto Sans JP", sans-serif; color: #555; margin-left: 2mm; }}
.keys li .g {{ display: block; margin-left: 8mm; font: 400 10.5px/1.4 "Noto Sans SC", sans-serif; color: #666; overflow: hidden; text-overflow: ellipsis; }}
footer {{ margin-top: auto; padding-top: 3mm; font-size: 9.5px; color: #aaa; text-align: right; }}
</style></head><body>{"".join(pages)}</body></html>"""


class Core:
    def __init__(self, data_dir: Path | str | None = None, dictionary: Dictionary | None = None, clock=time.time):
        self.dir = Path(data_dir) if data_dir else user_data_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.lock = threading.RLock()
        self.dict = dictionary or Dictionary()
        self.db = sqlite3.connect(self.dir / "user.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if "seq" not in {r[1] for r in self.db.execute("PRAGMA table_info(items)")}:
            # 1.1.5：自己导入 / 添加的词记下先后顺序（导入的词表按文件里的顺序学）
            self.db.execute("ALTER TABLE items ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
        if "dir" not in {r[1] for r in self.db.execute("PRAGMA table_info(items)")}:
            # 1.3.0：考察方式。0 看单词想意思 / 1 看释义拼写单词 / 2 两种轮流
            self.db.execute("ALTER TABLE items ADD COLUMN dir INTEGER NOT NULL DEFAULT 0")
        self.settings = dict(DEFAULTS)
        for r in self.db.execute("SELECT k, v FROM settings"):
            if r["k"] in DEFAULTS:
                self.settings[r["k"]] = json.loads(r["v"])
        if self.settings["render"] not in ("auto", "d3d11", "opengl"):  # 0.5.3 的「软件渲染」已去掉
            self.settings["render"] = "auto"
        self.srs = Srs(self.settings["retention"])
        self._apply_gloss()
        self._refresh_books()
        self._undo: list[int] = []
        self.voice = VoiceBank(self.dir / "audio-cache")
        self.fonts = FontStore(self.dir)
        self.system_fonts: list[str] = []  # 桌面外壳启动时填入系统里装的字体
        self.speaker = None  # 桌面外壳注入：speaker(text, lang, 音频文件路径或空串) 负责出声
        self.clipboard = None  # 桌面外壳注入：clipboard(text) 写入系统剪贴板
        self.voice_langs: set[str] | None = None  # 系统语音支持的语言；None = 还不知道
        self.opener = None   # 桌面外壳注入：opener(path) 在文件管理器里打开
        self.restarter = None      # 桌面外壳注入：restarter() 重启程序（换渲染方式后用）
        self.android = False       # 安卓版外壳设置
        self.file_saver = None     # 安卓版注入：file_saver(路径) 把导出的文件存到手机的“下载”文件夹，返回给人看的位置
        self.render_trial = False  # 桌面外壳设置：这次是不是刚换了渲染方式、等用户确认画面正常
        self.render_confirm = None # 桌面外壳注入：用户确认新的渲染方式没问题
        self.display_ok = None     # 桌面外壳注入：界面已经正常画出来（参数：网页用的显卡名）
        self.look_changed = None   # 桌面外壳注入：主题 / 明暗变了（参数：是否暗色, 是否简约白），用来同步窗口底色
        self.display_reverted = False  # 上次的画面设置没能正常打开，这次已自动换回默认
        self.url_opener = None  # 桌面外壳注入：url_opener(url) 用系统浏览器打开网页
        self.pdf_maker = None   # 桌面外壳注入：pdf_maker(html) -> PDF 文件内容（听写纸用网页引擎排版后存成 PDF）
        self.device_name = ""   # 局域网同步时给对方看的设备名；空 = 用电脑名
        from .lansync import LanSync
        self.sync = LanSync(self)

    # ------------------------------------------------------------ 调度入口
    def call(self, name: str, params: dict | None = None):
        fn = getattr(self, "api_" + name, None)
        if not fn:
            raise ApiError(f"未知接口: {name}")
        if name in ("speak", "sync_status"):  # 朗读可能要联网取音频、同步状态随时要看：不占用数据库锁，免得卡住别的操作
            return fn(params or {})
        with self.lock:
            try:
                return fn(params or {})
            except Exception:
                self.db.rollback()
                raise

    def _refresh_books(self) -> None:
        """词典更新后（词书里加了词、词换了词书），把已加入计划的词书补齐。只在词典版本变了时做一次。"""
        rev = self.dict.revision()
        row = self.db.execute("SELECT v FROM settings WHERE k='_dict_rev'").fetchone()
        if row and json.loads(row["v"]) == rev:
            return
        for (src,) in self.db.execute("SELECT DISTINCT source FROM item_sources WHERE source LIKE 'book:%'").fetchall():
            if self.dict.book(src[5:]):
                lang, words = self.dict.book_words(src[5:])
                self._insert_items(lang, [{"term": w, "rank": r} for w, r in words], src, prio=1)
        self.db.execute("REPLACE INTO settings(k, v) VALUES('_dict_rev', ?)", (json.dumps(rev),))
        self.db.commit()

    # ------------------------------------------------------------ 同步事件
    def _event(self, kind: str, key: str, val: int = 0, ts: int | None = None) -> None:
        self.db.execute("REPLACE INTO sync_events(kind, key, val, ts) VALUES(?,?,?,?)",
                        (kind, key, val, int(self.clock()) if ts is None else ts))

    # ------------------------------------------------------------ 时间
    def _day_start(self, ts: float | None = None) -> float:
        h = int(self.settings["day_start"])
        d = datetime.fromtimestamp(self.clock() if ts is None else ts) - timedelta(hours=h)
        return (datetime(d.year, d.month, d.day) + timedelta(hours=h)).timestamp()

    def _day(self, ts: float) -> date:
        return (datetime.fromtimestamp(ts) - timedelta(hours=int(self.settings["day_start"]))).date()

    # ------------------------------------------------------------ 词条
    def _resolve(self, it: sqlite3.Row, full: bool = False) -> dict:
        """把用户词条和内置词典合并成界面要显示的内容。"""
        entry = None
        if it["reading"] is None or it["definition"] is None or full:
            entry = self.dict.lookup(it["lang"], it["term"])
            if entry and entry["word"].lower() != it["term"].lower():
                entry = dict(entry, phonetic="")  # 查到的是原形，音标不通用
        out = {
            "id": it["id"], "lang": it["lang"], "term": it["term"],
            "reading": it["reading"] if it["reading"] is not None else (entry or {}).get("phonetic", ""),
            "definition": it["definition"] if it["definition"] is not None else (entry or {}).get("translation", ""),
            "auto_def": it["definition"] is None and bool((entry or {}).get("auto")),
            "note": it["note"], "suspended": bool(it["suspended"]), "dir": it["dir"],
        }
        if full:
            mine = json.loads(it["examples"] or "[]")
            out["my_examples"] = mine
            out["examples"] = mine + self._examples(it["lang"], (entry or {}).get("word", it["term"]))
            out["custom_definition"] = it["definition"] is not None
            out["sources"] = self._source_titles(it["id"])
            if it["lang"] == "en":
                base = (entry or {}).get("word", it["term"])
                if self.settings.get("show_roots"):
                    out["roots"] = self.dict.morph(base)
                if self.settings.get("show_related"):
                    out["related"] = self.dict.related(base)
        return out

    def _source_titles(self, item_id: int) -> list[str]:
        titles = []
        books = {b["id"]: b["title"] for b in self.dict.books()}
        for r in self.db.execute("SELECT source FROM item_sources WHERE item_id=? ORDER BY source", (item_id,)):
            kind, _, name = r["source"].partition(":")
            titles.append(books.get(name, name) if kind == "book" else (name if kind == "list" else "自己添加"))
        return titles

    @staticmethod
    def _status(card: sqlite3.Row | None, suspended: bool) -> str:
        if suspended:
            return "suspended"
        if card is None or card["state"] is None:
            return "new"
        if card["state"] != REVIEW:
            return "learning"
        return "mature" if (card["stability"] or 0) >= MATURE_DAYS else "young"

    def _card_payload(self, it: sqlite3.Row, card: sqlite3.Row | None, now: float) -> dict:
        out = self._resolve(it, full=True)
        out.update({
            "is_new": card is None,
            "state": card["state"] if card else NEW,
            "reps": card["reps"] if card else 0,
            "lapses": card["lapses"] if card else 0,
            "intervals": self.srs.preview(card["data"] if card else None, now),
        })
        return out

    def _insert_items(self, lang: str, rows: list[dict], source: str, prio: int) -> tuple[int, int]:
        """rows: [{term, reading?, definition?, rank?}]，返回 (新增数, 已存在数)。"""
        now = int(self.clock())
        before = self.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        self.db.executemany(
            "INSERT OR IGNORE INTO items(lang, term, reading, definition, prio, rank, shuffle, added_at) VALUES(?,?,?,?,?,?,?,?)",
            [(lang, r["term"], r.get("reading") or None, r.get("definition") or None, prio,
              int(r.get("rank") or 0), random.getrandbits(30), now) for r in rows],
        )
        added = self.db.execute("SELECT COUNT(*) FROM items").fetchone()[0] - before
        self.db.executemany(
            "INSERT OR IGNORE INTO item_sources(item_id, source) SELECT id, ? FROM items WHERE lang=? AND term=?",
            [(source, lang, r["term"]) for r in rows],
        )
        if prio == 0:  # 自己加的词即使原来在词书里，也提到前面学；并按导入 / 添加的先后排好（词表文件里的顺序）
            base = self.db.execute("SELECT MAX(MAX(seq), MAX(id)) FROM items").fetchone()[0] or 0
            self.db.executemany("UPDATE items SET prio=0, seq=? WHERE lang=? AND term=?",
                                [(base + 1 + n, lang, r["term"]) for n, r in enumerate(rows)])
        return added, len(rows) - added

    # ------------------------------------------------------------ 队列
    def _counts(self, now: float) -> dict:
        start, end = self._day_start(now), self._day_start(now) + 86400
        q = lambda sql, *a: self.db.execute(sql, a).fetchone()[0]  # noqa: E731
        alive = "JOIN items i ON i.id=c.item_id AND i.suspended=0"
        learning = q(f"SELECT COUNT(*) FROM cards c {alive} WHERE c.state IN (?,?) AND c.due<?", LEARNING, RELEARNING, end)
        review_due = q(f"SELECT COUNT(*) FROM cards c {alive} WHERE c.state=? AND c.due<?", REVIEW, end)
        new_done = q("SELECT COUNT(*) FROM logs WHERE was_new=1 AND ts>=?", start)
        review_done = q("SELECT COUNT(*) FROM logs WHERE state_before=? AND ts>=?", REVIEW, start)
        unseen = q("SELECT COUNT(*) FROM items i LEFT JOIN cards c ON c.item_id=i.id WHERE c.item_id IS NULL AND i.suspended=0")
        cap = int(self.settings["review_per_day"])
        review = review_due if cap <= 0 else min(review_due, max(0, cap - review_done))
        day, extra = (self.settings.get("extra_new") or [0, 0])[:2]
        extra = int(extra) if int(day) == int(start) else 0
        new = min(unseen, max(0, int(self.settings["new_per_day"]) + extra - new_done))
        done = q("SELECT COUNT(*) FROM logs WHERE ts>=?", start)
        return {"new": new, "learning": learning, "review": review, "done": done,
                "total": new + learning + review, "unseen": unseen}

    def _pick(self, now: float, last: int | None = None) -> tuple[sqlite3.Row, sqlite3.Row | None] | None:
        end = self._day_start(now) + 86400
        counts = self._counts(now)
        join = "FROM cards c JOIN items i ON i.id=c.item_id AND i.suspended=0"
        pair = lambda c: (self.db.execute("SELECT * FROM items WHERE id=?", (c["item_id"],)).fetchone(), c)  # noqa: E731
        # 1. 到时间的学习中卡片
        c = self.db.execute(f"SELECT c.* {join} WHERE c.state IN (?,?) AND c.due<=? ORDER BY c.due LIMIT 1",
                            (LEARNING, RELEARNING, now)).fetchone()
        if c:
            return pair(c)
        # 2. 今天到期的复习
        if counts["review"] > 0:
            c = self.db.execute(f"SELECT c.* {join} WHERE c.state=? AND c.due<? ORDER BY c.due LIMIT 1", (REVIEW, end)).fetchone()
            if c:
                return pair(c)
        # 3. 新词
        if counts["new"] > 0:
            # 常用词优先：词书里的词按常用度；自己导入 / 添加的词按导入的先后（词表文件里的顺序）
            order = {"random": "i.shuffle", "alpha": "i.term COLLATE NOCASE"}.get(
                self.settings["order"], "CASE WHEN i.prio=0 THEN (CASE WHEN i.seq>0 THEN i.seq ELSE i.id END) ELSE i.rank END")
            it = self.db.execute(
                "SELECT i.* FROM items i LEFT JOIN cards c ON c.item_id=i.id "
                f"WHERE c.item_id IS NULL AND i.suspended=0 ORDER BY i.prio, {order}, i.id LIMIT 1").fetchone()
            if it:
                return it, None
        # 4. 还没到时间的学习中卡片（提前学完，不让人干等）
        rows = self.db.execute(f"SELECT c.* {join} WHERE c.state IN (?,?) AND c.due<? ORDER BY c.due LIMIT 2",
                               (LEARNING, RELEARNING, end)).fetchall()
        if rows:
            c = rows[1] if len(rows) > 1 and rows[0]["item_id"] == last else rows[0]
            return pair(c)
        return None

    def api_next(self, p: dict) -> dict:
        now = self.clock()
        picked = self._pick(now, p.get("last"))
        card = self._card_payload(picked[0], picked[1], now) if picked else None
        self._prefetch_examples([card])
        return {"card": card, "counts": self._counts(now), "can_undo": bool(self._undo)}

    def api_answer(self, p: dict) -> dict:
        item_id, rating = int(p["id"]), int(p["rating"])
        if rating not in (1, 2, 3, 4):
            raise ApiError("评分必须是 1~4")
        if not self.db.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
            raise ApiError("词条不存在")
        now = self.clock()
        row = self.db.execute("SELECT * FROM cards WHERE item_id=?", (item_id,)).fetchone()
        state_before = row["state"] if row else NEW
        card = self.srs.review(row["data"] if row else None, rating, now)
        lapses = (row["lapses"] if row else 0) + (1 if rating == 1 and state_before == REVIEW else 0)
        self.db.execute(
            "REPLACE INTO cards(item_id, state, due, stability, difficulty, data, reps, lapses, first_review, last_review) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (item_id, int(card.state), int(card.due.timestamp()), card.stability, card.difficulty, card.to_json(),
             (row["reps"] if row else 0) + 1, lapses, row["first_review"] if row else int(now), int(now)),
        )
        cur = self.db.execute(
            "INSERT INTO logs(item_id, ts, rating, mode, elapsed_ms, state_before, was_new, prev) VALUES(?,?,?,?,?,?,?,?)",
            (item_id, int(now), rating, p.get("mode") or "recall", min(int(p.get("elapsed_ms") or 0), 120000),
             state_before, 0 if row else 1, json.dumps(dict(row)) if row else None),
        )
        self.db.commit()
        self._undo = (self._undo + [cur.lastrowid])[-50:]
        return self.api_next({"last": item_id})

    def api_undo(self, p: dict) -> dict:
        if not self._undo:
            return {"undone": False}
        log = self.db.execute("SELECT * FROM logs WHERE id=?", (self._undo.pop(),)).fetchone()
        if not log:
            return {"undone": False}
        it0 = self.db.execute("SELECT lang, term FROM items WHERE id=?", (log["item_id"],)).fetchone()
        if it0:
            self._event("undo", f"{it0['lang']}\t{it0['term']}\t{log['ts']}")
        if log["prev"]:
            prev = json.loads(log["prev"])
            cols = ",".join(prev)
            self.db.execute(f"REPLACE INTO cards({cols}) VALUES({','.join('?' * len(prev))})", list(prev.values()))
        else:
            self.db.execute("DELETE FROM cards WHERE item_id=?", (log["item_id"],))
        self.db.execute("DELETE FROM logs WHERE id=?", (log["id"],))
        self.db.commit()
        now = self.clock()
        it = self.db.execute("SELECT * FROM items WHERE id=?", (log["item_id"],)).fetchone()
        card = self.db.execute("SELECT * FROM cards WHERE item_id=?", (log["item_id"],)).fetchone()
        return {"undone": True, "card": self._card_payload(it, card, now), "counts": self._counts(now),
                "can_undo": bool(self._undo)}

    # 自由拼写的范围：学过的 / 今天学的 / 最近 7 天 / 容易错的 / 还没学的 / 全部
    PRACTICE_SCOPES = ("learned", "today", "week", "weak", "spell", "new", "all")

    def _practice_where(self, scope: str, source: str | None) -> tuple[str, list]:
        now = self.clock()
        conds = {
            "learned": "c.item_id IS NOT NULL",
            "today": "c.item_id IS NOT NULL AND c.last_review >= ?",
            "week": "c.item_id IS NOT NULL AND c.last_review >= ?",
            "weak": "c.item_id IS NOT NULL AND (c.lapses > 0 OR c.difficulty >= 7 OR c.state IN (%d,%d))" % (LEARNING, RELEARNING),
            "spell": "i.dir>0",
            "new": "c.item_id IS NULL",
            "all": "1=1",
        }
        where, args = ["i.suspended=0", conds.get(scope, conds["learned"])], []
        if scope == "today":
            args.append(self._day_start(now))
        elif scope == "week":
            args.append(self._day_start(now) - 6 * 86400)
        if source:
            where.append("i.id IN (SELECT item_id FROM item_sources WHERE source=?)")
            args.append(source)
        return f"FROM items i LEFT JOIN cards c ON c.item_id=i.id WHERE {' AND '.join(where)}", args

    def api_practice_options(self, p: dict) -> dict:
        """自由拼写的选择页：可选的词书 / 词表，以及所选词书里每种范围各有多少个词。"""
        src = p.get("source") or None
        counts = {}
        for sc in self.PRACTICE_SCOPES:
            base, args = self._practice_where(sc, src)
            counts[sc] = self.db.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
        titles = {b["id"]: b["title"] for b in self.dict.books()}
        sources = []
        for r in self.db.execute("SELECT s.source, COUNT(*) n FROM item_sources s JOIN items i ON i.id=s.item_id "
                                 "WHERE i.suspended=0 GROUP BY s.source ORDER BY s.source"):
            k = r["source"]
            t = titles.get(k[5:], k[5:]) if k.startswith("book:") else (k.split(":", 1)[1] if ":" in k else "自己添加的词")
            sources.append({"id": k, "title": t, "count": r["n"]})
        return {"counts": counts, "sources": sources}

    def api_practice(self, p: dict) -> dict:
        """自由拼写练习：按选的范围抽词，不影响复习安排。
        ids：词库里选中的词；否则 scope（见 PRACTICE_SCOPES）+ source（某本词书 / 词表）；
        或者 lib=True 时用词库当前的筛选条件（q / filter / source）。n=0 表示范围里的全部（最多 500 个）。"""
        n = int(p.get("n") if p.get("n") is not None else 20)
        n = 500 if n <= 0 else max(1, min(500, n))
        now = self.clock()
        ids = [int(i) for i in (p.get("ids") or [])][:2000]
        if ids:
            marks = ",".join("?" * len(ids))
            rows = self.db.execute(f"SELECT i.* FROM items i WHERE i.id IN ({marks}) AND i.suspended=0", ids).fetchall()
        elif p.get("lib"):
            base, args = self._items_where(p)
            rows = self.db.execute(f"SELECT i.* {base} AND i.suspended=0", args).fetchall()
        else:
            scope = p.get("scope") if p.get("scope") in self.PRACTICE_SCOPES else "learned"
            base, args = self._practice_where(scope, p.get("source") or None)
            if scope == "weak":  # 容易错的：忘得多、难度高的排前面，再在前面一段里打乱
                rows = self.db.execute(f"SELECT i.* {base} ORDER BY c.lapses DESC, c.difficulty DESC LIMIT ?", args + [n * 2]).fetchall()
            else:
                rows = self.db.execute(f"SELECT i.* {base} ORDER BY random() LIMIT ?", args + [n]).fetchall()
        rows = list(rows)
        random.shuffle(rows)
        rows = rows[:n]
        return {"cards": [self._card_payload(it, None, now) | {"is_new": False} for it in rows]}

    def api_ambient(self, p: dict) -> dict:
        """闲时看词：学过的词里，快忘了的（到期早的、忘过的）排前面，再掺一些随机的；还没学过词时从新词里取。"""
        n = max(10, min(300, int(p.get("n") or 120)))
        now = int(self.clock())
        risky = self.db.execute(
            "SELECT i.* FROM items i JOIN cards c ON c.item_id=i.id WHERE i.suspended=0 "
            "ORDER BY (c.due - ?) / (COALESCE(c.stability, 1) + 1.0) + (CASE WHEN c.lapses > 0 THEN -1 ELSE 0 END) LIMIT ?",
            (now, n // 2)).fetchall()
        seen = {r["id"] for r in risky}
        rest = [r for r in self.db.execute(
            "SELECT i.* FROM items i JOIN cards c ON c.item_id=i.id WHERE i.suspended=0 ORDER BY random() LIMIT ?", (n,)).fetchall()
            if r["id"] not in seen][: n - len(risky)]
        rows, learned = risky + rest, True
        if not rows:
            learned = False
            rows = self.db.execute(
                "SELECT i.* FROM items i LEFT JOIN cards c ON c.item_id=i.id WHERE c.item_id IS NULL AND i.suspended=0 "
                "ORDER BY i.prio, i.shuffle LIMIT ?", (n,)).fetchall()
        random.shuffle(rows)
        out = []
        for it in rows:
            w = self._resolve(it, full=True)
            ex = next((e for e in (w.get("examples") or []) if e.get("en") and e.get("zh") and len(e["en"]) <= 90), None)
            out.append({"id": w["id"], "term": w["term"], "lang": w["lang"], "reading": w.get("reading") or "",
                        "definition": w.get("definition") or "", "example": ex})
        return {"words": out, "learned": learned}

    # ------------------------------------------------------------ 首页
    def api_home(self, p: dict) -> dict:
        now = self.clock()
        s = self._stats_core(now)
        nxt = self.db.execute(
            "SELECT MIN(c.due) FROM cards c JOIN items i ON i.id=c.item_id AND i.suspended=0").fetchone()[0]
        # 打开首页时，在后台把今天要复习的词的例句发音先下好（最多 60 个词），复习时就不用等
        due = self.db.execute("SELECT i.lang, i.term, i.examples FROM cards c JOIN items i ON i.id=c.item_id AND i.suspended=0 "
                              "WHERE c.due < ? ORDER BY c.due LIMIT 60", (self._day_start(now) + 86400,)).fetchall()
        self._prefetch_examples([{"lang": r["lang"], "examples": json.loads(r["examples"] or "[]") + self._examples(r["lang"], r["term"])}
                                 for r in due])
        return {"counts": self._counts(now), "streak": s["streak"], "today": s["today"], "states": s["states"],
                "retention": s["retention"], "forecast": s["forecast"][:7], "next_due": nxt, "now": int(now),
                "has_items": self.db.execute("SELECT 1 FROM items LIMIT 1").fetchone() is not None}

    # ------------------------------------------------------------ 词书与词表
    def api_books(self, p: dict) -> dict:
        stat = {}
        for r in self.db.execute(
            "SELECT s.source, COUNT(*) n, SUM(c.item_id IS NOT NULL) learned, "
            "SUM(c.state=? AND c.stability>=?) mature "
            "FROM item_sources s JOIN items i ON i.id=s.item_id LEFT JOIN cards c ON c.item_id=s.item_id GROUP BY s.source",
                (REVIEW, MATURE_DAYS)):
            stat[r["source"]] = {"in_plan": r["n"], "learned": r["learned"] or 0, "mature": r["mature"] or 0}
        books = []
        for b in self.dict.books():
            st = stat.get("book:" + b["id"])
            books.append(dict(b, enabled=st is not None, **(st or {"in_plan": 0, "learned": 0, "mature": 0})))
        for (k,) in self.db.execute("SELECT source FROM user_lists"):
            stat.setdefault(k, {"in_plan": 0, "learned": 0, "mature": 0})
        paused = {r[0]: r[1] for r in self.db.execute(
            "SELECT s.source, MIN(i.suspended) FROM item_sources s JOIN items i ON i.id=s.item_id GROUP BY s.source")}
        lists = [dict(id=k, title=self._list_title(k), paused=bool(paused.get(k)), **v)
                 for k, v in sorted(stat.items(), key=lambda kv: (kv[0] != "manual", kv[0])) if not k.startswith("book:")]
        return {"books": books, "lists": lists}

    @staticmethod
    def _list_title(src: str) -> str:
        return src.split(":", 1)[1] if src.startswith("list:") else "自己添加的词"

    # ------------------------------------------------------------ 我的词表：新建、重命名、复制、合并、删除、暂停、加词 / 移出
    def _list_id(self, p: dict, key: str = "id") -> str:
        src = p.get(key) or ""
        if src != "manual" and not src.startswith("list:"):
            raise ApiError("只能操作自己的词表")
        return src

    def _list_name(self, name: str) -> str:
        name = " ".join((name or "").split())[:40]
        if not name:
            raise ApiError("请输入词表名称")
        if name == "自己添加的词":
            raise ApiError("这个名字留给「自己添加的词」了，换一个吧")
        src = "list:" + name
        if self.db.execute("SELECT 1 FROM item_sources WHERE source=? UNION SELECT 1 FROM user_lists WHERE source=?", (src, src)).fetchone():
            raise ApiError(f"已经有叫「{name}」的词表了")
        return src

    def _list_items(self, src: str) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT item_id FROM item_sources WHERE source=?", (src,))]

    def _member_event(self, ids: list[int], src: str, val: int) -> None:
        ts = int(self.clock())
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows = self.db.execute(f"SELECT lang, term FROM items WHERE id IN ({','.join('?' * len(chunk))})", chunk).fetchall()
            self.db.executemany("REPLACE INTO sync_events(kind, key, val, ts) VALUES('member', ?, ?, ?)",
                                [(f"{r['lang']}\t{r['term']}\t{src}", val, ts) for r in rows])

    def _adopt_orphans(self, ids: list[int]) -> int:
        """这些词里已经不在任何词书 / 词表里的（还没被删掉的），放回「自己添加的词」，免得在词库里找不到"""
        n = 0
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            n += self.db.execute(f"INSERT OR IGNORE INTO item_sources(item_id, source) SELECT i.id, 'manual' FROM items i "
                                 f"WHERE i.id IN ({','.join('?' * len(chunk))}) "
                                 "AND NOT EXISTS (SELECT 1 FROM item_sources s WHERE s.item_id=i.id)", chunk).rowcount
        return n

    def api_list_create(self, p: dict) -> dict:
        src = self._list_name(p.get("name"))
        self.db.execute("INSERT OR IGNORE INTO user_lists(source, created) VALUES(?,?)", (src, int(self.clock())))
        self._event("source", src, 1)
        self.db.commit()
        return {"id": src, "title": self._list_title(src)}

    def _copy_members(self, frm: str, to: str) -> int:
        n = self.db.execute("INSERT OR IGNORE INTO item_sources(item_id, source) SELECT item_id, ? FROM item_sources WHERE source=?",
                            (to, frm)).rowcount
        self._member_event(self._list_items(to), to, 1)
        return n

    def api_list_rename(self, p: dict) -> dict:
        old = self._list_id(p)
        new = self._list_name(p.get("name"))
        self._copy_members(old, new)
        self.db.execute("DELETE FROM item_sources WHERE source=?", (old,))
        self.db.execute("DELETE FROM user_lists WHERE source=?", (old,))
        self.db.execute("INSERT OR IGNORE INTO user_lists(source, created) VALUES(?,?)", (new, int(self.clock())))
        self._event("source", old, 0)
        self._event("source", new, 1)
        self.db.commit()
        return {"id": new, "title": self._list_title(new)}

    def api_list_copy(self, p: dict) -> dict:
        """复制词表；也可以把一本内置词书复制成自己的词表（之后可以随便增删）"""
        frm = p.get("id") or ""
        if not (frm == "manual" or frm.startswith("list:") or frm.startswith("book:")):
            raise ApiError("没有这个词表")
        new = self._list_name(p.get("name"))
        self.db.execute("INSERT OR IGNORE INTO user_lists(source, created) VALUES(?,?)", (new, int(self.clock())))
        n = self._copy_members(frm, new)
        self.db.execute(f"UPDATE items SET prio=0 WHERE id IN (SELECT item_id FROM item_sources WHERE source=?)", (new,))
        self._event("source", new, 1)
        self.db.commit()
        return {"id": new, "title": self._list_title(new), "count": n}

    def api_list_merge(self, p: dict) -> dict:
        frm, to = self._list_id(p), self._list_id(p, "into")
        if frm == to:
            raise ApiError("不能合并到自己")
        n = self._copy_members(frm, to)
        self.db.execute("DELETE FROM item_sources WHERE source=?", (frm,))
        self.db.execute("DELETE FROM user_lists WHERE source=?", (frm,))
        self._event("source", frm, 0)
        self.db.commit()
        return {"moved": n, "into": to, "title": self._list_title(to)}

    def api_list_delete(self, p: dict) -> dict:
        """删除词表。words=keep：词留着，放进「自己添加的词」；words=delete：没学过的词一起删掉，学过的留着"""
        src = self._list_id(p)
        keep = p.get("words") != "delete"
        ids = self._list_items(src)
        self.db.execute("DELETE FROM user_lists WHERE source=?", (src,))
        if keep:
            self.db.execute("DELETE FROM item_sources WHERE source=?", (src,))
            if src != "manual":
                self._adopt_orphans(ids)
            self._event("source", src, 0)
            self.db.commit()
            return {"removed": 0, "kept": len(ids)}
        self._event("source", src, 0)
        r = self._remove_source(src)
        if src != "manual":
            self._adopt_orphans(ids)  # 学过的词不丢：放进「自己添加的词」
        self.db.commit()
        return r

    def api_list_pause(self, p: dict) -> dict:
        """暂停 / 继续学一个词表：把里面的词搁置起来（不出新词、也不复习），词和进度都留着"""
        src = p.get("id") or ""
        on = bool(p.get("paused"))
        ids = self._list_items(src)
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            self.db.execute(f"UPDATE items SET suspended=? WHERE id IN ({','.join('?' * len(chunk))})", [1 if on else 0] + chunk)
        self.db.commit()
        return {"count": len(ids), "paused": on}

    def api_list_members(self, p: dict) -> dict:
        """把选中的词加入（op=add）或移出（op=remove）一个词表。移出后不在任何词书 / 词表里的词放进「自己添加的词」，不会被删掉"""
        src = p.get("id") or ""
        if p.get("new_name"):
            src = self.api_list_create({"name": p["new_name"]})["id"]
        src = self._list_id({"id": src})
        ids = [int(i) for i in (p.get("ids") or [])][:50000]
        op = p.get("op") or "add"
        n = 0
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            m = ",".join("?" * len(chunk))
            if op == "add":
                n += self.db.execute(f"INSERT OR IGNORE INTO item_sources(item_id, source) SELECT id, ? FROM items WHERE id IN ({m})",
                                     [src] + chunk).rowcount
                self.db.execute(f"UPDATE items SET prio=0 WHERE id IN ({m})", chunk)
            else:
                n += self.db.execute(f"DELETE FROM item_sources WHERE source=? AND item_id IN ({m})", [src] + chunk).rowcount
        self._member_event(ids, src, 1 if op == "add" else 0)
        if op != "add":
            self._adopt_orphans(ids)
        self.db.commit()
        return {"count": n, "id": src, "title": self._list_title(src)}

    # ------------------------------------------------------------ 考察方式：看单词想意思 / 看释义拼写 / 两种轮流
    def api_items_dir(self, p: dict) -> dict:
        d = int(p.get("dir") or 0)
        if d not in (0, 1, 2):
            raise ApiError("不认识的考察方式")
        ids = [int(i) for i in (p.get("ids") or [])][:50000]
        ts = int(self.clock())
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            m = ",".join("?" * len(chunk))
            self.db.execute(f"UPDATE items SET dir=? WHERE id IN ({m})", [d] + chunk)
            rows = self.db.execute(f"SELECT lang, term FROM items WHERE id IN ({m})", chunk).fetchall()
            self.db.executemany("REPLACE INTO sync_events(kind, key, val, ts) VALUES('dir', ?, ?, ?)",
                                [(f"{r['lang']}\t{r['term']}", d, ts) for r in rows])
        self.db.commit()
        return {"count": len(ids), "dir": d}

    # ------------------------------------------------------------ 今天再学一组新词
    def api_extra_new(self, p: dict) -> dict:
        now = self.clock()
        start = int(self._day_start(now))
        n = max(1, min(500, int(p.get("n") or self.settings["new_per_day"] or 20)))
        day, extra = (self.settings.get("extra_new") or [0, 0])[:2]
        extra = (int(extra) if int(day) == start else 0) + n
        self.settings["extra_new"] = [start, extra]
        self.db.execute("REPLACE INTO settings(k, v) VALUES('extra_new', ?)", (json.dumps([start, extra]),))
        self.db.commit()
        return {"extra": extra, "counts": self._counts(now)}

    # ------------------------------------------------------------ 快速过词书：认识的直接标掉，不认识的优先学
    def api_quick_list(self, p: dict) -> dict:
        src = p.get("source") or None
        n = max(10, min(200, int(p.get("n") or 50)))
        where, args = ["c.item_id IS NULL", "i.suspended=0"], []
        if src:
            where.append("i.id IN (SELECT item_id FROM item_sources WHERE source=?)")
            args.append(src)
        skip = [int(x) for x in (p.get("skip") or [])][:5000]
        if skip:  # 这次已经过过的（不认识的那些还是新词）
            where.append(f"i.id NOT IN ({','.join(map(str, skip))})")
        order = {"random": "i.shuffle", "alpha": "i.term COLLATE NOCASE"}.get(
            self.settings["order"], "CASE WHEN i.prio=0 THEN (CASE WHEN i.seq>0 THEN i.seq ELSE i.id END) ELSE i.rank END")
        base = f"FROM items i LEFT JOIN cards c ON c.item_id=i.id WHERE {' AND '.join(where)}"
        total = self.db.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
        rows = self.db.execute(f"SELECT i.* {base} ORDER BY i.prio, {order}, i.id LIMIT ?", args + [n]).fetchall()
        return {"total": total, "words": [{k: v for k, v in self._resolve(r).items() if k in ("id", "lang", "term", "reading", "definition")}
                                          for r in rows]}

    def api_quick_mark(self, p: dict) -> dict:
        """known=True：认识，当作已经掌握，过一段时间（几周后）再复习确认；known=False：不认识，排到前面先学。
        这里记的不算“今天学的新词”。"""
        item_id = int(p["id"])
        if not self.db.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
            raise ApiError("词条不存在")
        if not p.get("known"):
            base = self.db.execute("SELECT MAX(MAX(seq), MAX(id)) FROM items").fetchone()[0] or 0
            self.db.execute("UPDATE items SET prio=0, seq=? WHERE id=? AND prio!=0", (base + 1, item_id))
            self.db.commit()
            return {"ok": True}
        if self.db.execute("SELECT 1 FROM cards WHERE item_id=?", (item_id,)).fetchone():
            return {"ok": True}
        now = self.clock()
        card = self.srs.review(None, 4, now)
        self.db.execute(
            "REPLACE INTO cards(item_id, state, due, stability, difficulty, data, reps, lapses, first_review, last_review) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (item_id, int(card.state), int(card.due.timestamp()), card.stability, card.difficulty, card.to_json(), 1, 0, int(now), int(now)))
        cur = self.db.execute(
            "INSERT INTO logs(item_id, ts, rating, mode, elapsed_ms, state_before, was_new, prev) VALUES(?,?,?,?,?,?,?,?)",
            (item_id, int(now), 4, "check", 0, NEW, 0, None))
        self.db.commit()
        self._undo = (self._undo + [cur.lastrowid])[-50:]
        return {"ok": True, "due": int(card.due.timestamp())}

    def api_book_enable(self, p: dict) -> dict:
        b = self.dict.book(p.get("id", ""))
        if not b:
            raise ApiError("没有这本词书")
        lang, words = self.dict.book_words(b["id"])
        added, existed = self._insert_items(lang, [{"term": w, "rank": r} for w, r in words], "book:" + b["id"], prio=1)
        self._event("source", "book:" + b["id"], 1)
        self.db.commit()
        return {"added": added, "existed": existed}

    def api_source_remove(self, p: dict) -> dict:
        """把一本词书或一个词表移出学习计划：没学过的词删除，学过的保留。"""
        src = p.get("id", "")
        if ":" not in src and src != "manual":
            src = "book:" + src
        self._event("source", src, 0)
        return self._remove_source(src)

    def _remove_source(self, src: str) -> dict:
        ids = [r[0] for r in self.db.execute("SELECT item_id FROM item_sources WHERE source=?", (src,))]
        self.db.execute("DELETE FROM item_sources WHERE source=?", (src,))
        removed = self.db.execute(
            "DELETE FROM items WHERE id IN (SELECT i.id FROM items i LEFT JOIN cards c ON c.item_id=i.id "
            "LEFT JOIN item_sources s ON s.item_id=i.id WHERE c.item_id IS NULL AND s.item_id IS NULL)").rowcount
        self.db.commit()
        return {"removed": removed, "kept": len(ids) - removed}

    def _items_where(self, p: dict) -> tuple[str, list]:
        """词库列表的筛选条件。filter 可以是一个状态，也可以是几个状态的列表（满足任意一个即可）。"""
        where, args = ["1=1"], []
        q = (p.get("q") or "").strip()
        if q:
            where.append("i.term LIKE ?")
            args.append(f"%{q}%")
        conds = {
            "new": "c.item_id IS NULL AND i.suspended=0",
            "learning": f"c.state IN ({LEARNING},{RELEARNING}) AND i.suspended=0",
            "young": f"c.state={REVIEW} AND c.stability<{MATURE_DAYS} AND i.suspended=0",
            "mature": f"c.state={REVIEW} AND c.stability>={MATURE_DAYS} AND i.suspended=0",
            "suspended": "i.suspended=1",
            "learned": "c.item_id IS NOT NULL",
            "spell": "i.dir>0",
        }
        f = p.get("filter") or "all"
        picked = [conds[k] for k in ([f] if isinstance(f, str) else f) if k in conds]
        if picked:
            where.append("(" + " OR ".join(f"({c})" for c in picked) + ")")
        src = p.get("source")
        if src:
            where.append("i.id IN (SELECT item_id FROM item_sources WHERE source=?)")
            args.append(src)
        return f"FROM items i LEFT JOIN cards c ON c.item_id=i.id WHERE {' AND '.join(where)}", args

    def api_items(self, p: dict) -> dict:
        base, args = self._items_where(p)
        total = self.db.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
        order = {"due": "c.due IS NULL, c.due, i.term COLLATE NOCASE", "added": "i.added_at DESC, i.id DESC",
                 "hard": "c.difficulty IS NULL, c.difficulty DESC"}.get(p.get("sort"), "i.term COLLATE NOCASE")
        limit, offset = max(1, min(200, int(p.get("limit") or 60))), max(0, int(p.get("offset") or 0))
        rows = self.db.execute(
            f"SELECT i.*, c.state, c.due, c.stability, c.last_review, c.reps, c.lapses {base} ORDER BY {order} LIMIT ? OFFSET ?",
            args + [limit, offset]).fetchall()
        now = self.clock()
        items = []
        for r in rows:
            d = self._resolve(r)
            d["definition"] = d["definition"].split("\n")[0][:80]
            d.update(status=self._status(r if r["state"] is not None else None, bool(r["suspended"])), due=r["due"],
                     stability=r["stability"], reps=r["reps"] or 0,
                     recall=round(self.srs.recall(r["stability"], (now - r["last_review"]) / 86400), 3)
                     if r["state"] == REVIEW else None)
            items.append(d)
        return {"items": items, "total": total}

    def api_item_ids(self, p: dict) -> dict:
        """符合当前筛选条件的全部词条编号（多选里的“全选”用）。"""
        base, args = self._items_where(p)
        return {"ids": [r[0] for r in self.db.execute(f"SELECT i.id {base} LIMIT 50000", args)]}

    def api_items_bulk(self, p: dict) -> dict:
        """对一批词做同一个操作：prioritize 优先学 / suspend 搁置 / resume 恢复 / reset 重新学 / delete 删除。"""
        ids = [int(i) for i in (p.get("ids") or [])][:50000]
        action = p.get("action")
        sql = {
            "prioritize": ["UPDATE items SET prio=0, suspended=0 WHERE id IN ({m})"],
            "suspend": ["UPDATE items SET suspended=1 WHERE id IN ({m})"],
            "resume": ["UPDATE items SET suspended=0 WHERE id IN ({m})"],
            "reset": ["DELETE FROM cards WHERE item_id IN ({m})"],
            "delete": ["DELETE FROM cards WHERE item_id IN ({m})", "DELETE FROM logs WHERE item_id IN ({m})",
                       "DELETE FROM item_sources WHERE item_id IN ({m})", "DELETE FROM items WHERE id IN ({m})"],
        }.get(action)
        if not sql:
            raise ApiError("不认识的操作")
        for i in range(0, len(ids), 500):  # SQLite 一条语句的参数个数有限，分批执行
            chunk = ids[i:i + 500]
            for stmt in sql:
                self.db.execute(stmt.format(m=",".join("?" * len(chunk))), chunk)
        self.db.commit()
        if action in ("reset", "delete"):
            self._undo.clear()
        return {"count": len(ids)}

    def api_item(self, p: dict) -> dict:
        it = self.db.execute("SELECT * FROM items WHERE id=?", (int(p["id"]),)).fetchone()
        if not it:
            raise ApiError("词条不存在")
        now = self.clock()
        card = self.db.execute("SELECT * FROM cards WHERE item_id=?", (it["id"],)).fetchone()
        out = self._resolve(it, full=True)
        out["status"] = self._status(card, bool(it["suspended"]))
        if card:
            elapsed = (now - card["last_review"]) / 86400
            span = max(7.0, (card["due"] - card["last_review"]) / 86400 * 1.8, elapsed * 1.2)
            out["card"] = {
                "state": card["state"], "due": card["due"], "last_review": card["last_review"],
                "stability": card["stability"], "difficulty": card["difficulty"], "reps": card["reps"], "lapses": card["lapses"],
                "recall": round(self.srs.recall(card["stability"], elapsed), 4), "elapsed_days": round(elapsed, 3),
                "due_days": round((card["due"] - card["last_review"]) / 86400, 3),
                "curve": self.srs.curve(card["stability"], span), "span": round(span, 2), "retention": self.srs.retention,
            }
        out["logs"] = [dict(r) for r in self.db.execute(
            "SELECT ts, rating, mode, was_new FROM logs WHERE item_id=? ORDER BY id DESC LIMIT 30", (it["id"],))]
        return out

    def api_item_update(self, p: dict) -> dict:
        item_id = int(p["id"])
        it = self.db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if not it:
            raise ApiError("词条不存在")
        sets, args = [], []
        for key in ("definition", "reading"):
            if key in p:  # 传空字符串 = 恢复使用内置词典
                sets.append(f"{key}=?")
                args.append((p[key] or "").strip() or None)
        if "note" in p:
            sets.append("note=?")
            args.append((p["note"] or "").strip())
        if "examples" in p:
            ex = [{"en": (e.get("en") or "").strip(), "zh": (e.get("zh") or "").strip()} for e in p["examples"] or []]
            sets.append("examples=?")
            args.append(json.dumps([e for e in ex if e["en"]], ensure_ascii=False))
        if "suspended" in p:
            sets.append("suspended=?")
            args.append(1 if p["suspended"] else 0)
        if "dir" in p:
            self.api_items_dir({"ids": [item_id], "dir": p["dir"]})
        if sets:
            self.db.execute(f"UPDATE items SET {','.join(sets)} WHERE id=?", args + [item_id])
        if p.get("reset"):
            self.db.execute("DELETE FROM cards WHERE item_id=?", (item_id,))
        self.db.commit()
        return self.api_item({"id": item_id})

    def api_item_delete(self, p: dict) -> dict:
        ids = [int(i) for i in p.get("ids") or []]
        marks = ",".join("?" * len(ids))
        for r in self.db.execute(f"SELECT lang, term FROM items WHERE id IN ({marks})", ids).fetchall():
            self._event("item", f"{r['lang']}\t{r['term']}")
        for table, col in (("cards", "item_id"), ("logs", "item_id"), ("item_sources", "item_id"), ("items", "id")):
            self.db.execute(f"DELETE FROM {table} WHERE {col} IN ({marks})", ids)
        self.db.commit()
        return {"deleted": len(ids)}

    def api_lookup(self, p: dict) -> dict:
        term = (p.get("term") or "").strip()
        lang = p.get("lang") or "auto"
        if lang == "auto":
            lang = detect_lang(term)
        entry = self.dict.lookup(lang, term)
        exists = bool(term) and self.db.execute(
            "SELECT 1 FROM items WHERE lang=? AND term=? COLLATE NOCASE", (lang, term)).fetchone() is not None
        return {"lang": lang, "entry": entry, "exists": exists,
                "examples": self._examples(lang, entry["word"]) if entry else [],
                "suggest": self.dict.suggest(lang, term, 6) if len(term) >= 2 else []}

    def _examples(self, lang: str, word: str, limit: int = 3) -> list[dict]:
        """词典例句，去掉用户隐藏的"""
        hidden = {r[0] for r in self.db.execute("SELECT sid FROM hidden_examples WHERE lang=?", (lang,))}
        if not hidden:
            return self.dict.examples(lang, word, limit)
        return [e for e in self.dict.examples(lang, word, limit + 6) if e.get("sid") not in hidden][:limit]

    def api_example_hide(self, p: dict) -> dict:
        lang, sid = p.get("lang"), p.get("sid")
        if lang not in ("en", "ja") or not isinstance(sid, int):
            raise ApiError("这条例句不能隐藏")
        self.db.execute("INSERT OR IGNORE INTO hidden_examples(lang, sid) VALUES(?,?)", (lang, sid))
        self.db.commit()
        return self.api_examples_hidden({})

    def api_examples_hidden(self, p: dict) -> dict:
        return {"count": self.db.execute("SELECT COUNT(*) FROM hidden_examples").fetchone()[0]}

    # ------------------------------------------------------------ 收藏的例句
    def api_fav_toggle(self, p: dict) -> dict:
        lang, en = p.get("lang") or "en", (p.get("en") or "").strip()
        if not en:
            raise ApiError("没有例句")
        if self.db.execute("DELETE FROM fav_examples WHERE lang=? AND en=?", (lang, en)).rowcount:
            self.db.commit()
            return {"fav": False}
        self.db.execute("INSERT INTO fav_examples(lang, term, en, zh, ts) VALUES(?,?,?,?,?)",
                        (lang, (p.get("term") or "").strip(), en, (p.get("zh") or "").strip(), int(self.clock())))
        self.db.commit()
        return {"fav": True}

    def api_favs(self, p: dict) -> dict:
        rows = self.db.execute("SELECT id, lang, term, en, zh, ts FROM fav_examples ORDER BY ts DESC, id DESC").fetchall()
        return {"items": [dict(r) for r in rows]}

    def api_fav_remove(self, p: dict) -> dict:
        self.db.execute("DELETE FROM fav_examples WHERE id=?", (int(p["id"]),))
        self.db.commit()
        return self.api_favs({})

    def api_fav_export(self, p: dict) -> dict:
        """导出收藏的例句：txt（一句原文一句译文）或 csv（Excel 能直接打开）"""
        rows = self.db.execute("SELECT lang, term, en, zh, ts FROM fav_examples ORDER BY ts, id").fetchall()
        if not rows:
            raise ApiError("还没有收藏的例句")
        fmt = p.get("format") or "txt"
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["单词", "例句", "译文", "收藏时间"])
            for r in rows:
                w.writerow([r["term"], r["en"], r["zh"], datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d")])
            data = ("\ufeff" + buf.getvalue()).encode("utf-8")  # 带 BOM，Excel 打开不乱码
        else:
            lines = [f"小梦的词书 · 收藏的例句（{len(rows)} 句）", ""]
            for i, r in enumerate(rows, 1):
                lines += [f"{i}. {r['en']}", f"   {r['zh']}" if r["zh"] else None, f"   —— {r['term']}" if r["term"] else None, ""]
            data = "\r\n".join(x for x in lines if x is not None).encode("utf-8-sig")
        name = f"收藏的例句-{datetime.now():%Y%m%d}.{fmt}"
        return {"filename": name, "data": base64.b64encode(data).decode(), "count": len(rows)}

    def api_examples_unhide(self, p: dict) -> dict:
        self.db.execute("DELETE FROM hidden_examples")
        self.db.commit()
        return {"count": 0}

    def api_peek(self, p: dict) -> dict:
        """例句里长按一个词：查它是什么词（英语会顺带给出原形），给气泡显示。"""
        lang = p.get("lang") or "en"
        out = []
        entries, span = self.dict.peek(lang, str(p.get("text") or "")[:400], int(p.get("index") or 0))
        for e in entries:
            have = self.db.execute("SELECT 1 FROM items WHERE lang=? AND term=? COLLATE NOCASE", (lang, e["word"])).fetchone()
            out.append({"word": e["word"], "phonetic": e.get("phonetic") or "", "translation": "\n".join(e["translation"].split("\n")[:3]),
                        "exists": have is not None})
        return {"lang": lang, "entries": out, "span": span}

    def api_add_word(self, p: dict) -> dict:
        term = (p.get("term") or "").strip()
        if not term:
            raise ApiError("请输入单词")
        lang = p.get("lang") or "auto"
        if lang == "auto":
            lang = detect_lang(term)
        entry = self.dict.lookup(lang, term)
        if entry and entry["word"].lower() == term.lower():
            term = entry["word"]
        definition = (p.get("definition") or "").strip()
        reading = (p.get("reading") or "").strip()
        same = lambda a, b: (a or "").strip() == (b or "").strip()  # noqa: E731
        row = {"term": term,
               "definition": None if entry and same(definition, entry["translation"]) else definition,
               "reading": None if entry and same(reading, entry["phonetic"]) else reading,
               "rank": entry["rank"] if entry else 0}
        if not entry and not definition:
            raise ApiError("词典里没有这个词，请填写释义")
        target = p.get("list") or "manual"
        if target != "manual" and not target.startswith("list:"):
            target = "manual"
        old = self.db.execute("SELECT * FROM items WHERE lang=? AND term=? COLLATE NOCASE", (lang, term)).fetchone()
        conflict = None
        if old and row["definition"]:  # 词库里已经有这个词，而且这次填的释义和它现在用的不一样：交给界面问一下保留哪个
            cur = old["definition"] if old["definition"] is not None else (entry or {}).get("translation", "")
            if not same(cur, row["definition"]):
                conflict = {"id": old["id"], "current": cur, "given": row["definition"]}
        if old:
            term = old["term"]
            row["term"] = term
        added, _ = self._insert_items(lang, [row], target, prio=0)
        self._event("source", target, 1)
        if target != "manual":
            self.db.execute("INSERT OR IGNORE INTO user_lists(source, created) VALUES(?,?)", (target, int(self.clock())))
        self._event("item", f"{lang}\t{term}", 1)  # 删掉过又加回来：告诉其他设备这个词又要了
        if p.get("note"):
            self.db.execute("UPDATE items SET note=? WHERE lang=? AND term=?", (p["note"].strip(), lang, term))
        self.db.commit()
        it = self.db.execute("SELECT id FROM items WHERE lang=? AND term=?", (lang, term)).fetchone()
        return {"added": bool(added), "id": it["id"], "term": term, "conflict": conflict, "list": self._list_title(target)}

    def api_import_preview(self, p: dict) -> dict:
        try:
            rows = parse_file(p.get("filename", ""), base64.b64decode(p.get("data") or ""))
        except ValueError as e:
            raise ApiError(str(e)) from e
        except Exception as e:  # 文件损坏等
            raise ApiError(f"读不了这个文件：{e}") from e
        force = p.get("lang") or "auto"
        rows = self._split_lines(rows, force)
        out, found, missing, existing = [], 0, 0, 0
        for r in rows:
            lang = detect_lang(r["term"]) if force == "auto" else force
            entry = self.dict.lookup(lang, r["term"])
            has = self.db.execute("SELECT 1 FROM items WHERE lang=? AND term=? COLLATE NOCASE", (lang, r["term"])).fetchone()
            row = {"term": r["term"], "lang": lang, "definition": r["definition"], "reading": r["reading"],
                   "dict": (entry["translation"].split("\n")[0][:60] if entry else ""), "exists": bool(has)}
            row["ok"] = bool(r["definition"] or entry)
            found += row["ok"]
            missing += not row["ok"]
            existing += row["exists"]
            out.append(row)
        return {"rows": out, "total": len(out), "found": found, "missing": missing, "existing": existing}

    def _split_lines(self, rows: list[dict], force: str) -> list[dict]:
        """一行写了好几个词（“abandon abroad absence …”、“瓦、紙、本”）：词典里查不到整行、拆开后大多查得到，就拆成一个个词。
        以前这种词表整行被当成一个“词”，300 个词只导进来十几行，每天也就只能学十几个。"""
        out, seen = [], set()
        for r in rows:
            parts = [r]
            t = r["term"]
            if not r["definition"] and not r["reading"] and re.search(r"[\s,，、/;；|]", t):
                lang = detect_lang(t) if force == "auto" else force
                if not self.dict.lookup(lang, t):
                    toks = [re.sub(r"^\d+[.、)）]?", "", x).strip(" .") for x in re.split(r"[\s,，、/;；|]+", t)]
                    toks = [x for x in toks if x]
                    hit = sum(1 for x in toks if self.dict.lookup(detect_lang(x) if force == "auto" else force, x))
                    # 只用空格隔开的两三个词可能是词组（give up、take care of），至少四个才拆；用逗号、顿号等隔开的两个就拆
                    need = 2 if re.search(r"[,，、/;；|]", t) else 4
                    if len(toks) >= need and hit >= max(2, len(toks) * 0.6):
                        parts = [{"term": x, "definition": "", "reading": ""} for x in toks]
            for q in parts:
                k = q["term"].lower()
                if k not in seen:
                    seen.add(k)
                    out.append(q)
        return out

    def api_import_commit(self, p: dict) -> dict:
        name = (p.get("name") or "").strip() or "导入的词表"
        by_lang: dict[str, list] = {}
        for r in p.get("rows") or []:
            term = (r.get("term") or "").strip()
            if not term:
                continue
            lang = r.get("lang") or detect_lang(term)
            entry = self.dict.lookup(lang, term)
            if entry and entry["word"].lower() == term.lower():
                term = entry["word"]
            by_lang.setdefault(lang, []).append({
                "term": term, "definition": (r.get("definition") or "").strip() or (None if entry else ""),
                "reading": (r.get("reading") or "").strip() or (None if entry else ""),
                "rank": entry["rank"] if entry else 0})
        added = existed = 0
        for lang, rows in by_lang.items():
            a, e = self._insert_items(lang, rows, "list:" + name, prio=0)
            added, existed = added + a, existed + e
        self._event("source", "list:" + name, 1)
        ts = int(self.clock())
        self.db.executemany("REPLACE INTO sync_events(kind, key, val, ts) VALUES('item', ?, 1, ?)",
                            [(f"{lang}\t{r['term']}", ts) for lang, rows in by_lang.items() for r in rows])
        self.db.commit()
        return {"added": added, "existed": existed, "name": name}

    # ------------------------------------------------------------ 统计
    def _stats_core(self, now: float) -> dict:
        start = self._day_start(now)
        today = self._day(now)
        logs = self.db.execute("SELECT ts, rating, was_new, state_before, elapsed_ms FROM logs WHERE ts>=?",
                               (start - 400 * 86400,)).fetchall()
        per_day: dict[date, dict] = {}
        for r in logs:
            d = per_day.setdefault(self._day(r["ts"]), {"new": 0, "review": 0, "ms": 0, "right": 0})
            d["new" if r["was_new"] else "review"] += 1
            d["ms"] += r["elapsed_ms"]
            d["right"] += r["rating"] > 1
        streak, d = 0, today if today in per_day else today - timedelta(days=1)
        while d in per_day:
            streak, d = streak + 1, d - timedelta(days=1)
        t = per_day.get(today, {"new": 0, "review": 0, "ms": 0, "right": 0})
        n_today = t["new"] + t["review"]
        mature_logs = [r for r in logs if r["state_before"] == REVIEW and r["ts"] >= start - 30 * 86400]
        retention = {"n": len(mature_logs),
                     "rate": round(sum(r["rating"] > 1 for r in mature_logs) / len(mature_logs), 4) if mature_logs else None}
        forecast = [0] * 30
        for r in self.db.execute("SELECT c.due FROM cards c JOIN items i ON i.id=c.item_id AND i.suspended=0"):
            idx = max(0, min(29, int((r["due"] - start) // 86400))) if r["due"] < start + 30 * 86400 else None
            if idx is not None:
                forecast[idx] += 1
        st = self.db.execute(
            "SELECT SUM(i.suspended=0 AND c.item_id IS NULL) unseen, "
            f"SUM(i.suspended=0 AND c.state IN ({LEARNING},{RELEARNING})) learning, "
            f"SUM(i.suspended=0 AND c.state={REVIEW} AND c.stability<{MATURE_DAYS}) young, "
            f"SUM(i.suspended=0 AND c.state={REVIEW} AND c.stability>={MATURE_DAYS}) mature, "
            "SUM(i.suspended=1) suspended, COUNT(*) total FROM items i LEFT JOIN cards c ON c.item_id=i.id").fetchone()
        return {
            "per_day": per_day, "streak": streak,
            "today": {"reviews": n_today, "new": t["new"], "minutes": round(t["ms"] / 60000, 1),
                      "accuracy": round(t["right"] / n_today, 3) if n_today else None},
            "retention": retention,
            "forecast": [{"date": (today + timedelta(days=i)).isoformat(), "count": c} for i, c in enumerate(forecast)],
            "states": {k: st[k] or 0 for k in ("unseen", "learning", "young", "mature", "suspended", "total")},
        }

    def api_stats(self, p: dict) -> dict:
        now = self.clock()
        s = self._stats_core(now)
        today, per_day = self._day(now), s.pop("per_day")
        day = lambda i: today - timedelta(days=i)  # noqa: E731
        zero = {"new": 0, "review": 0, "ms": 0}
        s["daily"] = [dict(date=day(i).isoformat(), new=per_day.get(day(i), zero)["new"], review=per_day.get(day(i), zero)["review"])
                      for i in range(29, -1, -1)]
        weeks = 52
        span = weeks * 7 + today.weekday()  # 对齐到周一
        s["heatmap"] = [dict(date=day(i).isoformat(), count=sum(per_day.get(day(i), zero)[k] for k in ("new", "review")))
                        for i in range(span, -1, -1)]
        offset = datetime.fromtimestamp(now).astimezone().utcoffset().total_seconds()
        tot = self.db.execute("SELECT COUNT(*) n, COALESCE(SUM(elapsed_ms),0) ms, COUNT(DISTINCT item_id) items FROM logs").fetchone()
        s["totals"] = {"reviews": tot["n"], "hours": round(tot["ms"] / 3600000, 1), "items": tot["items"],
                       "days": self.db.execute("SELECT COUNT(*) FROM (SELECT DISTINCT CAST((ts + ?) / 86400 AS INT) FROM logs)",
                                               (int(offset) - int(self.settings["day_start"]) * 3600,)).fetchone()[0]}
        stabs = sorted(r[0] for r in self.db.execute("SELECT stability FROM cards WHERE state=? AND stability IS NOT NULL", (REVIEW,)))
        median = stabs[len(stabs) // 2] if stabs else None
        s["memory"] = {"median_stability": round(median, 2) if median else None, "retention": self.srs.retention,
                       "curve": self.srs.curve(median, max(14.0, median * 3)) if median else None,
                       "example_curve": self.srs.curve(10.0, 30.0)}
        return s

    # ------------------------------------------------------------ 设置与数据
    def api_bootstrap(self, p: dict) -> dict:
        return {"app": APP_NAME, "version": __version__, "settings": self.settings, "data_dir": str(self.dir), "links": LINKS,
                "desktop": self.speaker is not None,
                "can_restart": self.restarter is not None, "android": self.android, "pdf": self.pdf_maker is not None, "platform": sys.platform, "render_trial": self.render_trial, "display_reverted": self.display_reverted, "voice_packs": self.voice.pack_langs(), "user_fonts": self.fonts.list()}

    # ------------------------------------------------------------ 字体
    def api_fonts(self, p: dict) -> dict:
        return {"user": self.fonts.list(), "system": self.system_fonts}

    def api_font_import(self, p: dict) -> dict:
        try:
            entry = self.fonts.add(p.get("filename") or "", base64.b64decode(p.get("data") or ""))
        except ValueError as e:
            raise ApiError(str(e)) from e
        return {"font": entry, "user": self.fonts.list()}

    def api_font_delete(self, p: dict) -> dict:
        fid = str(p.get("id") or "")
        self.fonts.remove(fid)
        reset = {k: "" for k in ("font_title", "font_body") if self.settings[k] == "user:" + fid}
        if reset:
            self.api_settings_set(reset)
        return {"user": self.fonts.list(), "settings": self.settings}

    def api_restart(self, p: dict) -> dict:
        """重启程序（桌面版）。浏览器里打开的没法自己重启。"""
        if not self.restarter:
            return {"restarting": False}
        self.restarter()
        return {"restarting": True}

    def api_look(self, p: dict) -> dict:
        if self.look_changed:
            self.look_changed(bool(p.get("dark")), p.get("palette") == "silver")
        return {"ok": True}

    def api_display_ok(self, p: dict) -> dict:
        if self.display_ok:
            self.display_ok(str(p.get("renderer") or "")[:200])
        return {"ok": True}

    def api_render_confirm(self, p: dict) -> dict:
        self.render_trial = False
        if self.render_confirm:
            self.render_confirm()
        return {"ok": True}

    def api_settings_set(self, p: dict) -> dict:
        ranges = {"new_per_day": (0, 500), "review_per_day": (0, 5000), "day_start": (0, 12)}
        ranges["sfx_volume"] = (0, 100)
        choices = {"order": ("freq", "random", "alpha"), "voice": ("builtin", "online", "system"), "accent": ("us", "uk"),
                   "theme": ("light", "dark", "auto"), "motion": ("full", "reduced"), "palette": ("vermilion", "silver"),
                   "sfx_set": ("wood", "felt", "stone", "keys", "glass"), "gloss_en": ("zh", "ja"), "gloss_ja": ("zh", "en"),
                   "render": ("auto", "d3d11", "opengl"), "gpu": ("auto", "high", "low")}
        for k, v in p.items():
            if k not in DEFAULTS:
                continue
            if k in ranges:
                v = max(ranges[k][0], min(ranges[k][1], int(v)))
            elif k == "retention":
                v = max(0.70, min(0.97, round(float(v), 2)))
            elif k == "voice_rate":
                v = max(0.6, min(1.3, round(float(v), 2)))
            elif k in choices:
                if v not in choices[k]:
                    raise ApiError(f"{k} 的取值不对")
            elif k == "sync_code":
                v = re.sub(r"[^0-9A-Z]", "", str(v or "").upper())
                if not 6 <= len(v) <= 16:
                    raise ApiError("同步码要 6~16 位字母或数字")
            elif k in ("font_title", "font_body"):
                v = str(v or "")[:120]
                kind, _, val = v.partition(":")
                if v and not ((kind == "builtin" and val in ("serif", "sans")) or (kind == "system" and val)
                              or (kind == "user" and any(f["id"] == val for f in self.fonts.list()))):
                    raise ApiError("没有这个字体")
            else:
                v = bool(v)
            self.settings[k] = v
            self.db.execute("REPLACE INTO settings(k, v) VALUES(?,?)", (k, json.dumps(v)))
        self.db.commit()
        if "retention" in p:
            self.srs.set_retention(self.settings["retention"])
        self._apply_gloss()
        if "lan_sync" in p or "sync_code" in p:
            if self.settings["lan_sync"] and not self.settings["sync_code"]:
                self.settings["sync_code"] = self.sync.new_code()
                self.db.execute("REPLACE INTO settings(k, v) VALUES(?,?)", ("sync_code", json.dumps(self.settings["sync_code"])))
                self.db.commit()
            self.sync.apply()
        return {"settings": self.settings}

    def _apply_gloss(self) -> None:
        self.dict.gloss = {"en": self.settings["gloss_en"], "ja": self.settings["gloss_ja"]}
        self.dict.show_domain = bool(self.settings["show_domain"])

    def api_open_url(self, p: dict) -> dict:
        url = str(p.get("url") or "")
        if not re.match(r"^https://[\w.-]+(/|$)", url):
            raise ApiError("链接不对")
        if self.url_opener:
            self.url_opener(url)
            return {"opened": True}
        return {"opened": False}

    # ------------------------------------------------------------ 检查更新
    @staticmethod
    def _ver(v: str) -> tuple:
        n = [int(x) for x in re.findall(r"\d+", v or "")[:3]]
        return tuple(n + [0] * (3 - len(n)))  # 补齐三段：GitHub 上写 v1.0 也当作 1.0.0

    def api_update_check(self, p: dict) -> dict:
        """问 GitHub 最新发布的版本号。联网失败不报错，只返回 ok=False。"""
        import urllib.request
        req = urllib.request.Request(RELEASES_API, headers={"Accept": "application/vnd.github+json",
                                                            "User-Agent": f"LDream-wordbook/{__version__}"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8"))
        except Exception as e:  # 没网、被墙、GitHub 限流
            return {"ok": False, "current": __version__, "error": str(e)[:120], "links": LINKS}
        latest = (d.get("tag_name") or "").lstrip("vV")
        return {"ok": True, "current": __version__, "latest": latest,
                "newer": self._ver(latest) > self._ver(__version__),
                "url": d.get("html_url") or LINKS["releases"], "name": d.get("name") or "",
                "notes": (d.get("body") or "")[:1500], "links": LINKS}

    def api_speak(self, p: dict) -> dict:
        """朗读一个词。按设置的来源依次尝试，前一个没有就用下一个，保证尽量能出声。

        返回 handled=True 表示已经由桌面程序播放；否则界面自己播放 audio（base64 的 MP3），
        两者都没有时界面退回浏览器自带的朗读。
        web=True：界面要自己播放音频文件（用 Web Audio，带淡入淡出，不会断续爆音），即使在桌面版也把音频传回去；
        系统语音仍由桌面程序朗读。
        """
        text, lang = (p.get("text") or "").strip(), p.get("lang") or "en"
        if not text:
            return {"handled": True}
        s = self.settings
        native = self.speaker if not p.get("web") else None
        if p.get("kind") == "sentence":
            return self._speak_sentence(text, lang, native)
        order = {"online": ("online", "builtin", "system"), "system": ("system", "builtin", "online")}.get(
            s["voice"], ("builtin", "online", "system"))
        for src in order:
            data = None
            if src == "builtin":
                data = self.voice.pack(lang, text)
            elif src == "online" and (s["voice"] == "online" or s["online_fallback"]):
                data = self.voice.online(lang, self._say_as(lang, text), s["accent"])
            elif src == "system":
                if self.speaker is None:
                    return {"handled": False, "source": "browser"}
                if self.voice_langs is None or lang in self.voice_langs:
                    self.speaker(text, lang, "")
                    return {"handled": True, "source": "system"}
            if data:
                if native:
                    native(text, lang, str(self.voice.as_file(src, lang, text, data)))
                    return {"handled": True, "source": src}
                return {"handled": False, "source": src, "audio": base64.b64encode(data).decode("ascii")}
        return {"handled": True, "missing": lang}

    def _say_as(self, lang: str, text: str) -> str:
        """在线发音要发给网站的文字。日语用读音（假名）：网站拿到单个汉字时常常读错（比如「木」读成「もく」甚至读不出来），
        词书里的读音才是这个词该有的读法。"""
        if lang != "ja":
            return text
        row = self.db.execute("SELECT reading FROM items WHERE lang='ja' AND term=?", (text,)).fetchone()
        reading = row["reading"] if row and row["reading"] else (self.dict.lookup("ja", text) or {}).get("phonetic") or ""
        reading = re.split(r"[;；,，、/／]", reading)[0].strip()
        return reading if reading and re.fullmatch(r"[\u3040-\u30ffー・ ]+", reading) else text

    def _online_ok(self) -> bool:
        return self.settings["voice"] == "online" or bool(self.settings["online_fallback"])

    def _speak_sentence(self, text: str, lang: str, native=None) -> dict:
        """例句：缓存 → 联网取（允许联网时）→ 系统语音 → 浏览器朗读。选了“系统语音”时系统语音优先。"""
        s = self.settings
        accent = s["accent"]
        data = self.voice.sentence_cached(lang, text, accent)
        system_ok = self.speaker is not None and (self.voice_langs is None or lang in self.voice_langs)
        if not data and s["voice"] == "system" and system_ok:
            self.speaker(text, lang, "")
            return {"handled": True, "source": "system"}
        if not data and self._online_ok():
            data = self.voice.sentence(lang, text, accent)
        if data:
            if native:
                native(text, lang, str(self.voice.as_file("sent", lang, text, data)))
                return {"handled": True, "source": "online"}
            return {"handled": False, "source": "online", "audio": base64.b64encode(data).decode("ascii")}
        if system_ok:
            self.speaker(text, lang, "")
            return {"handled": True, "source": "system"}
        if self.speaker is None:
            return {"handled": False, "source": "browser"}
        return {"handled": True, "missing": lang, "kind": "sentence"}

    def _prefetch_examples(self, cards: list[dict]) -> None:
        """后台提前下载这些卡片要显示的例句发音（最多两句），断网时什么也不做。"""
        if not self._online_ok() or not self.settings["show_examples"]:
            return
        jobs = [(c["lang"], ex["en"], self.settings["accent"]) for c in cards if c for ex in (c.get("examples") or [])[:2] if ex.get("en")]
        if jobs:
            self.voice.prefetch(jobs)

    def api_backup(self, p: dict) -> dict:
        out = self.dir / "backups"
        out.mkdir(exist_ok=True)
        path = out / f"user-{datetime.fromtimestamp(self.clock()):%Y%m%d-%H%M%S}.db"
        dst = sqlite3.connect(path)
        self.db.backup(dst)
        dst.close()
        return {"path": self._shown(path)}

    def _shown(self, path: Path) -> str:
        """导出的文件：安卓版再复制一份到手机的“下载”文件夹（程序自己的数据文件夹用户看不到）"""
        if self.file_saver:
            try:
                return self.file_saver(str(path)) or str(path)
            except Exception:
                pass
        return str(path)

    # ------------------------------------------------------------ 听写纸
    def _dictation(self, p: dict) -> tuple[list[dict], str]:
        """要印在听写纸上的词：选中的那些（ids），或者词库当前的筛选结果（和列表同样的顺序）。"""
        ids = [int(i) for i in (p.get("ids") or [])][:2000]
        if ids:
            marks = ",".join("?" * len(ids))
            rows = self.db.execute(f"SELECT i.* FROM items i WHERE i.id IN ({marks})", ids).fetchall()
            order = {v: n for n, v in enumerate(ids)}
            rows = sorted(rows, key=lambda r: order[r["id"]])
        else:
            base, args = self._items_where(p)
            sort = {"due": "c.due IS NULL, c.due, i.term COLLATE NOCASE", "added": "i.added_at DESC, i.id DESC",
                    "hard": "c.difficulty IS NULL, c.difficulty DESC"}.get(p.get("sort"), "i.term COLLATE NOCASE")
            rows = self.db.execute(f"SELECT i.* {base} ORDER BY {sort} LIMIT 2000", args).fetchall()
        words = [self._resolve(r) for r in rows]
        if p.get("shuffle"):
            random.shuffle(words)
        n = int(p.get("count") or 0)
        if n > 0:
            words = words[:n]
        title = (p.get("title") or "").strip()[:40] or "单词听写"
        return words, title

    def api_dictation(self, p: dict) -> dict:
        """生成听写纸（A4 网页，打印或存成 PDF）。mode：zh 看释义写单词 / word 看单词写释义。"""
        words, title = self._dictation(p)
        if not words:
            raise ApiError("没有可以听写的词")
        mode = p.get("mode") if p.get("mode") in ("zh", "word") else "zh"
        html = dictation_html(words, title, mode, bool(p.get("answers", True)), datetime.fromtimestamp(self.clock()))
        name = f"听写纸-{title}-{datetime.fromtimestamp(self.clock()):%m%d-%H%M}.pdf"
        return {"html": html, "count": len(words), "filename": re.sub(r'[\\/:*?"<>|]+', "-", name)}

    def api_dictation_pdf(self, p: dict) -> dict:
        """桌面版：直接排成 PDF 交给界面保存（安卓版用系统的打印 / 另存为 PDF）。"""
        if not self.pdf_maker:
            raise ApiError("这个版本不能直接生成 PDF")
        r = self.api_dictation(p)
        data = self.pdf_maker(r["html"])
        if not data:
            raise ApiError("PDF 生成失败")
        return {"filename": r["filename"], "count": r["count"], "data": base64.b64encode(data).decode("ascii")}

    def api_export(self, p: dict) -> dict:
        out = self.dir / "exports"
        out.mkdir(exist_ok=True)
        path = out / f"shici-{datetime.fromtimestamp(self.clock()):%Y%m%d-%H%M%S}.csv"
        names = {"new": "未学", "learning": "学习中", "young": "复习中", "mature": "已掌握", "suspended": "已搁置"}
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["单词", "读音", "释义", "助记", "状态", "下次复习", "稳定度(天)", "复习次数", "遗忘次数"])
            for r in self.db.execute("SELECT i.*, c.state, c.due, c.stability, c.reps, c.lapses FROM items i "
                                     "LEFT JOIN cards c ON c.item_id=i.id ORDER BY i.term COLLATE NOCASE"):
                d = self._resolve(r)
                w.writerow([d["term"], d["reading"], d["definition"].replace("\n", "; "), d["note"],
                            names[self._status(r if r["state"] is not None else None, bool(r["suspended"]))],
                            f"{datetime.fromtimestamp(r['due']):%Y-%m-%d}" if r["due"] else "",
                            round(r["stability"], 1) if r["stability"] else "", r["reps"] or 0, r["lapses"] or 0])
        return {"path": self._shown(path)}

    # ------------------------------------------------------------ 进度密钥
    def api_progress_export(self, p: dict) -> dict:
        """把学习进度打包成一串可以复制的文字（压缩后的 JSON），在另一台设备上粘贴即可继承。

        密钥里有：学过的词和它们的记忆状态、复习记录、自己加的词/助记/例句/释义、计划里的词书、学习设置。
        没学过的词书单词不放进去（新设备上有同样的内置词典），所以密钥长度只跟学过多少有关。
        """
        payload = self._progress_payload()
        items, logs = payload["items"], payload["logs"]
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        packed = lzma.compress(raw, preset=9)
        stats = {"words": sum(1 for it in items if it[9]), "logs": len(logs["i"])}
        if p.get("as_file"):  # 进度文件：同样的数据，不转成文字，开头加一个标记
            name = f"小梦的词书-进度-{datetime.fromtimestamp(self.clock()):%Y%m%d-%H%M}.xmdb"
            data = FILE_MAGIC + packed
            return {"filename": name, "data": base64.b64encode(data).decode("ascii"), "bytes": len(data), **stats}
        key = KEY_PREFIX + base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")
        return {"key": key, "chars": len(key), **stats}

    def _progress_payload(self) -> dict:
        """进度数据（密钥、进度文件、局域网同步共用）。

        "x" 是 1.0.2 加的补充信息（词条加入时间、删除 / 撤销 / 清空这些事件），旧版本读到会忽略。
        """
        rows = self.db.execute(
            "SELECT i.*, c.state, c.due, c.stability, c.difficulty, c.data, c.reps, c.lapses, c.first_review, c.last_review "
            "FROM items i LEFT JOIN cards c ON c.item_id=i.id WHERE c.item_id IS NOT NULL OR i.prio=0 OR i.note!='' "
            "OR i.examples!='[]' OR i.definition IS NOT NULL OR i.reading IS NOT NULL OR i.suspended=1 ORDER BY i.id").fetchall()
        index = {r["id"]: n for n, r in enumerate(rows)}
        src: dict[int, list[str]] = {}
        books = set()
        for r in self.db.execute("SELECT item_id, source FROM item_sources"):
            if r["source"].startswith("book:"):
                books.add(r["source"][5:])
            elif r["item_id"] in index:
                src.setdefault(r["item_id"], []).append(r["source"])
        items = []
        for r in rows:
            card = None
            if r["state"] is not None:
                card = [r["state"], json.loads(r["data"]).get("step"), round(r["stability"] or 0, 4), round(r["difficulty"] or 0, 4),
                        r["due"], r["last_review"], r["reps"], r["lapses"], r["first_review"]]
            items.append([r["lang"], r["term"], r["reading"], r["definition"], r["note"], json.loads(r["examples"] or "[]"),
                          r["prio"], r["suspended"], src.get(r["id"], []), card])
        logs = {"i": [], "t": [], "r": [], "m": [], "e": [], "s": [], "n": []}
        last = 0
        for r in self.db.execute("SELECT item_id, ts, rating, mode, elapsed_ms, state_before, was_new FROM logs ORDER BY ts, id"):
            if r["item_id"] not in index:
                continue
            logs["i"].append(index[r["item_id"]]); logs["t"].append(r["ts"] - last); last = r["ts"]
            logs["r"].append(r["rating"]); logs["m"].append(1 if r["mode"] == "spell" else 0)
            logs["e"].append(r["elapsed_ms"] // 100); logs["s"].append(r["state_before"]); logs["n"].append(r["was_new"])
        events = [[r["kind"], r["key"], r["val"], r["ts"]] for r in self.db.execute("SELECT * FROM sync_events")]
        return {"v": 1, "app": APP_NAME, "t": int(self.clock()), "settings": {k: self.settings[k] for k in STUDY_KEYS},
                "books": sorted(books), "items": items, "logs": logs,
                "x": {"added": [r["added_at"] for r in rows], "events": events}}

    @staticmethod
    def _decode_progress(p: dict) -> dict:
        """读出进度：p["file"] 是进度文件（base64），p["key"] 是进度密钥文字。文件里装的是密钥文字也认。"""
        if p.get("file"):
            try:
                blob = base64.b64decode(p["file"])
            except Exception as e:
                raise ApiError("读不了这个文件") from e
            if blob.startswith(FILE_MAGIC):
                return Core._unpack(blob[len(FILE_MAGIC):], "进度文件不完整或已损坏，请重新导出一次")
            text = blob[:30_000_000].decode("utf-8", "ignore").strip()
            if not text.startswith(KEY_PREFIX):
                raise ApiError("这不是小梦的词书的进度文件（.xmdb）")
            p = {"key": text}
        key = "".join((p.get("key") or "").split())
        if not key.startswith(KEY_PREFIX):
            raise ApiError("这不是小梦的词书的进度密钥（应该以 XMCS1. 开头）")
        if len(key) > 20_000_000:
            raise ApiError("密钥太长了")
        body = key[len(KEY_PREFIX):]
        try:
            packed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        except Exception as e:
            raise ApiError("密钥不完整或已损坏，请重新复制一次（要从头到尾完整复制）") from e
        return Core._unpack(packed, "密钥不完整或已损坏，请重新复制一次（要从头到尾完整复制）")

    @staticmethod
    def _unpack(packed: bytes, broken: str) -> dict:
        try:
            dec = lzma.LZMADecompressor()
            raw = dec.decompress(packed, max_length=200_000_000)
            assert dec.eof  # 没读到结尾 = 被截断了
            data = json.loads(raw.decode("utf-8"))
            assert data.get("v") == 1 and isinstance(data["items"], list) and isinstance(data["logs"]["i"], list)
        except Exception as e:
            raise ApiError(broken) from e
        return data

    def api_progress_inspect(self, p: dict) -> dict:
        d = self._decode_progress(p)
        titles = {b["id"]: b["title"] for b in self.dict.books()}
        local = self.db.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        return {"exported_at": d["t"], "words": sum(1 for it in d["items"] if it[9]), "custom": sum(1 for it in d["items"] if it[6] == 0),
                "logs": len(d["logs"]["i"]), "books": [titles.get(b, b) for b in d["books"]], "local_words": local}

    def api_progress_import(self, p: dict) -> dict:
        """导入进度文件或进度密钥并和本机进度合并：每个词以最近复习过的那一边为准，复习记录取并集。导入前自动备份。"""
        d = self._decode_progress(p)
        backup = self.api_backup({})["path"]
        res = self._merge_progress(d)
        if p.get("settings", True):
            self.api_settings_set({k: v for k, v in d.get("settings", {}).items() if k in STUDY_KEYS})
        self._undo.clear()
        return dict(res, backup=backup)

    def _merge_progress(self, d: dict) -> dict:
        """把另一台设备的进度合并进来（导入进度和局域网同步共用）。

        规则：每个词的记忆状态以最近复习过的那一边为准；复习记录取并集；
        对方删掉的词、移出计划的词书、撤销掉的复习、清空进度，按“谁后做的算谁”同步过来。
        """
        now = int(self.clock())
        x = d.get("x") or {}
        # ---- 事件：两边各取最新的那条
        mine = {(r["kind"], r["key"]): (r["val"], r["ts"]) for r in self.db.execute("SELECT * FROM sync_events")}
        fresh = []  # 对方比本机新的事件，下面逐条照做
        for kind, key, val, ts in x.get("events") or []:
            if (kind, key) not in mine or ts > mine[(kind, key)][1]:
                mine[(kind, key)] = (val, ts)
                self._event(kind, key, val, ts)
                fresh.append((kind, key, val, ts))
        reset_ts = mine.get(("reset", ""), (0, 0))[1]
        undone = {key for (kind, key) in mine if kind == "undo"}
        gone_src = {key for (kind, key), (val, _) in mine.items() if kind == "source" and val == 0}
        gone_items = {key for (kind, key), (val, _) in mine.items() if kind == "item" and val == 0}
        gone_member = {key for (kind, key), (val, _) in mine.items() if kind == "member" and val == 0}
        dirs = {key: val for (kind, key), (val, _) in mine.items() if kind == "dir"}
        item_id_of = lambda key: (lambda r: r["id"] if r else None)(  # noqa: E731
            self.db.execute("SELECT id FROM items WHERE lang=? AND term=?", tuple(key.split("\t")[:2])).fetchone())
        revert: set[int] = set()  # 本机还停在“被撤销的那次复习”上的词，要换回对方的状态
        for kind, key, val, ts in fresh:
            if kind == "reset":
                self.db.execute("DELETE FROM cards WHERE last_review<=?", (ts,))
                self.db.execute("DELETE FROM logs WHERE ts<=?", (ts,))
                self._undo.clear()
            elif kind == "source" and val == 0:
                ids0 = self._list_items(key)
                self._remove_source(key)
                self.db.execute("DELETE FROM user_lists WHERE source=?", (key,))
                if key.startswith("list:"):
                    self._adopt_orphans(ids0)
            elif kind == "source" and val == 1 and key.startswith("list:"):
                self.db.execute("INSERT OR IGNORE INTO user_lists(source, created) VALUES(?,?)", (key, ts))
            elif kind == "member" and val == 0:
                lang_, term_, src_ = (key.split("\t") + ["", "", ""])[:3]
                iid = item_id_of(f"{lang_}\t{term_}")
                if iid:
                    self.db.execute("DELETE FROM item_sources WHERE item_id=? AND source=?", (iid, src_))
                    self._adopt_orphans([iid])
            elif kind == "dir":
                iid = item_id_of(key)
                if iid:
                    self.db.execute("UPDATE items SET dir=? WHERE id=?", (val, iid))
            elif kind == "item" and val == 0:
                iid = item_id_of(key)
                row = iid and self.db.execute("SELECT i.added_at, c.last_review FROM items i LEFT JOIN cards c ON c.item_id=i.id "
                                              "WHERE i.id=?", (iid,)).fetchone()
                if row and row["added_at"] < ts and (row["last_review"] or 0) < ts:
                    for table, col in (("cards", "item_id"), ("logs", "item_id"), ("item_sources", "item_id"), ("items", "id")):
                        self.db.execute(f"DELETE FROM {table} WHERE {col}=?", (iid,))
            elif kind == "undo":
                iid = item_id_of(key)
                if iid:
                    t = int(key.split("\t")[2])
                    self.db.execute("DELETE FROM logs WHERE item_id=? AND ts=?", (iid, t))
                    if self.db.execute("SELECT 1 FROM cards WHERE item_id=? AND last_review=?", (iid, t)).fetchone():
                        revert.add(iid)
        # ---- 词书
        for bid in d["books"]:
            if "book:" + bid not in gone_src and self.dict.book(bid):
                lang, words = self.dict.book_words(bid)
                self._insert_items(lang, [{"term": w, "rank": r} for w, r in words if f"{lang}\t{w}" not in gone_items],
                                   "book:" + bid, prio=1)
        # ---- 词条和记忆状态
        added_at = x.get("added") or []
        ids: list[int | None] = []
        added = updated = kept = 0
        for n, (lang, term, reading, definition, note, examples, prio, suspended, sources, card) in enumerate(d["items"]):
            key = f"{lang}\t{term}"
            if card and (card[5] <= reset_ts or f"{key}\t{card[5]}" in undone):
                card = None  # 对方这个状态是清空进度之前的，或者是被撤销掉的那次复习
            row = self.db.execute("SELECT * FROM items WHERE lang=? AND term=?", (lang, term)).fetchone()
            if not row:
                dead = mine.get(("item", key))
                born = max(added_at[n] if n < len(added_at) else 0, card[5] if card else 0)
                if dead and dead[0] == 0 and dead[1] >= born:  # 这个词在本机（或第三台设备上）被删掉了，而且是在对方加入 / 复习之后
                    ids.append(None)
                    continue
                entry = self.dict.lookup(lang, term)
                self.db.execute("INSERT INTO items(lang, term, prio, rank, shuffle, added_at) VALUES(?,?,?,?,?,?)",
                                (lang, term, prio, entry["rank"] if entry else 0, random.getrandbits(30),
                                 added_at[n] if n < len(added_at) and added_at[n] else now))
                row = self.db.execute("SELECT * FROM items WHERE lang=? AND term=?", (lang, term)).fetchone()
                added += 1
            item_id = row["id"]
            ids.append(item_id)
            for s in sources:
                if s not in gone_src and f"{key}\t{s}" not in gone_member:
                    self.db.execute("INSERT OR IGNORE INTO item_sources VALUES(?,?)", (item_id, s))
            if key in dirs:
                self.db.execute("UPDATE items SET dir=? WHERE id=?", (dirs[key], item_id))
            local = self.db.execute("SELECT last_review FROM cards WHERE item_id=?", (item_id,)).fetchone()
            stuck = item_id in revert or (local is not None and f"{key}\t{local['last_review']}" in undone)
            newer = local is None or stuck or (card is not None and card[5] > local["last_review"])
            if newer:  # 对方的更新（或本机没学过）：词条内容和记忆状态都用对方的
                self.db.execute("UPDATE items SET reading=?, definition=?, note=?, examples=?, prio=MIN(prio, ?), suspended=? WHERE id=?",
                                (reading, definition, note or row["note"], json.dumps(examples or json.loads(row["examples"]), ensure_ascii=False),
                                 prio, suspended, item_id))
                if card:
                    state, step, stab, diff, due, last, reps, lapses, first = card
                    fc = Card(card_id=item_id, state=State(state), step=step, stability=stab or None, difficulty=diff or None,
                              due=utc(due), last_review=utc(last))
                    self.db.execute("REPLACE INTO cards(item_id, state, due, stability, difficulty, data, reps, lapses, first_review, last_review) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?)", (item_id, state, due, stab, diff, fc.to_json(), reps, lapses, first, last))
                    updated += 1
                elif stuck:  # 对方撤销后这个词回到了没学过
                    self.db.execute("DELETE FROM cards WHERE item_id=?", (item_id,))
                    updated += 1
            else:
                kept += 1
                if note and not row["note"]:
                    self.db.execute("UPDATE items SET note=? WHERE id=?", (note, item_id))
        for iid in revert - set(ids):  # 对方撤销的是这个词的第一次复习，对方那边它已经回到没学过（进度里没有它）
            self.db.execute("DELETE FROM cards WHERE item_id=?", (iid,))
            updated += 1
        # ---- 复习记录取并集：同一个词、同一秒、同一评分算同一条，本机已有几条就少插几条
        lg, t, logs_added = d["logs"], 0, 0
        have: dict[tuple, int] = {}
        for r in self.db.execute("SELECT item_id, ts, rating FROM logs"):
            k = (r["item_id"], r["ts"], r["rating"])
            have[k] = have.get(k, 0) + 1
        for n in range(len(lg["i"])):
            t += lg["t"][n]
            iid = ids[lg["i"][n]]
            if iid is None or t <= reset_ts:
                continue
            it = d["items"][lg["i"][n]]
            if f"{it[0]}\t{it[1]}\t{t}" in undone:
                continue
            rec = (iid, t, lg["r"][n])
            if have.get(rec, 0) > 0:
                have[rec] -= 1
                continue
            self.db.execute("INSERT INTO logs(item_id, ts, rating, mode, elapsed_ms, state_before, was_new) VALUES(?,?,?,?,?,?,?)",
                            (*rec, "spell" if lg["m"][n] else "recall", lg["e"][n] * 100, lg["s"][n], lg["n"][n]))
            logs_added += 1
        self.db.commit()
        return {"added": added, "updated": updated, "kept": kept, "logs_added": logs_added}

    def api_sync_status(self, p: dict) -> dict:
        return self.sync.status()

    def api_sync_firewall(self, p: dict) -> dict:
        return {"started": self.sync.open_firewall()}

    def api_clipboard_copy(self, p: dict) -> dict:
        if self.clipboard and p.get("text"):
            self.clipboard(p["text"])
            return {"copied": True}
        return {"copied": False}

    def api_reset_progress(self, p: dict) -> dict:
        """清空全部学习记录（词库保留）。清空前自动备份。"""
        if p.get("confirm") != "RESET":
            raise ApiError("需要确认")
        backup = self.api_backup({})
        self.db.execute("DELETE FROM cards")
        self.db.execute("DELETE FROM logs")
        self._event("reset", "", 0)
        self.db.commit()
        self._undo.clear()
        return backup

    def api_open_data_dir(self, p: dict) -> dict:
        path = str(self.dir)
        if self.opener:
            self.opener(path)
            return {"opened": True, "path": path}
        return {"opened": False, "path": path}

    def close(self) -> None:
        self.sync.stop()
        with self.lock:
            self.db.commit()
            self.db.close()
