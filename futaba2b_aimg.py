#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""futaba2b_aimg.py  ─  あいもげ（二次元裏@αimg・nijiurachan.net）対応

あいもげは公開APIを持つ（https://api.nijiurachan.net・JSON・スレの ID は UUID）。
2BP の画面（カタログ・スレ・自動更新・NG・引用・保存…）は、ふたばの
「板の URL」「res/{No}.htm」「/src/・/thumb/ の画像」「スレの htm」を前提に
作られている。あいもげの板も、2BP の中ではこれと同じ形に置き換えて扱う。

  板の URL     https://nijiurachan.net/b/{slug}/futaba.htm
               （base_url は https://nijiurachan.net/b/{slug}/）
  スレの URL   https://nijiurachan.net/b/{slug}/res/{No}.htm
               No はスレ本文（OP）の通し番号（postSequenceNo）。
               本当のスレの ID（UUID）は、この No から引く表を持つ
  画像の URL   https://nijiurachan.net/b/{slug}/src/{…}   ← 本画像
               https://nijiurachan.net/b/{slug}/thumb/{…} ← サムネ
               本当の置き場（storage.nijiurachan.net）へは real_image_url で戻す
  スレの htm   API の JSON から、ふたばの htm と同じ形のものを作って
               キャッシュに置き、ふたばと同じ読み方（_parse_thread）で読む

通信は FutabaFetcher のセッションを使う。読むだけの API は認証が要らない。
"""

from __future__ import annotations

import datetime
import html as _html
import json
import re
import threading
import time
import urllib.parse
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from typing import Optional

HOST     = "nijiurachan.net"
SITE     = "https://nijiurachan.net"
API      = "https://api.nijiurachan.net"
# 動かして確かめた API の版。latest が切り替わっても形が変わらないよう固定して送る
API_VER  = "2026-11-21"
STORAGE_HOST = "storage.nijiurachan.net"

# スレの No → UUID の表（あいもげのスレを No で開き直すため）
IDS_FILE    = Path("data/aimg_ids.json")
# 板の一覧（GET /boards の控え。起動時はこれを使い、無ければ下の既定）
BOARDS_FILE = Path("data/aimg_boards.json")
GROUP_NAME  = "あいもげ"
# 全板を混ぜた「総合」（あいもげのサイトの総合カタログと同じ）。2BP の中だけの板
MIX_SLUG    = "_mix"
MIX_NAME    = "あいもげ総合（全板）"

# 控えが無い時の板（2026-11-27 の GET /boards で defaultVisible の板）
DEFAULT_BOARDS = [
    ("aimg", "二次元裏"), ("ai2", "二次元AI裏"), ("news", "ニュー速"),
    ("long", "まったり"), ("dark", "ダーク"), ("keii", "敬意"),
    ("tough", "TOUGH"), ("touhou", "東方裏"), ("live", "実況"),
    ("cat", "ねこ"), ("bl", "二次元腐"), ("operations", "運営"),
]

# サムネを出す大きさ（ふたばと同じ。スレ本文は 250、レスは 125 に収める）
_OP_THUMB_MAX  = 250
_RES_THUMB_MAX = 125

_JST = datetime.timezone(datetime.timedelta(hours=9))
_WEEK = "月火水木金土日"

_BASE_RE = re.compile(r"^https?://(?:www\.)?nijiurachan\.net/b/([A-Za-z0-9_-]+)/")
_IMG_RE  = re.compile(r"^https?://(?:www\.)?nijiurachan\.net/b/([A-Za-z0-9_-]+)/(src|thumb)/(.+)$")
_RES_RE  = re.compile(r"/res/(\d+)\.htm")
_WEB_THREAD_RE = re.compile(
    r"^https?://(?:www\.)?nijiurachan\.net/b/([A-Za-z0-9_-]+)/thread/([0-9a-fA-F-]{36})")


# ══════════════════════════════════════════════════════════════════════════════
# URL
# ══════════════════════════════════════════════════════════════════════════════

def is_aimg_url(url: str) -> bool:
    """あいもげの板・スレ・画像の URL（2BP の中での形）か"""
    return bool(url) and bool(_BASE_RE.match(url))


def is_aimg_board(board) -> bool:
    return board is not None and is_aimg_url(getattr(board, "url", "") or "")


def slug_of(url: str) -> str:
    m = _BASE_RE.match(url or "")
    return m.group(1) if m else ""


def is_mix(board_or_slug) -> bool:
    """全板を混ぜた「総合」の板か"""
    s = board_or_slug if isinstance(board_or_slug, str) else slug_of(getattr(board_or_slug, "base_url", "") or "")
    return s == MIX_SLUG


def mix_slugs() -> list:
    """総合に混ぜる板（板の一覧に出ている板。てすと板は入れない）"""
    return [s for s, _n in board_list()]


def board_name(slug: str) -> str:
    return dict(board_list()).get(slug, slug)


def board_url(slug: str) -> str:
    return f"{SITE}/b/{slug}/futaba.htm"


def base_url(slug: str) -> str:
    return f"{SITE}/b/{slug}/"


def thread_url(slug: str, no: int) -> str:
    return f"{SITE}/b/{slug}/res/{int(no)}.htm"


def web_thread_url(url: str) -> str:
    """2BP の中のスレの URL を、あいもげのサイトで開ける URL にする。
    UUID が分からない時は板の URL を返す。"""
    slug = slug_of(url)
    if not slug:
        return url
    m = _RES_RE.search(url)
    uid = lookup_uuid(slug, int(m.group(1))) if m else ""
    return f"{SITE}/b/{slug}/thread/{uid}" if uid else f"{SITE}/b/{slug}"


def parse_web_thread_url(url: str) -> tuple:
    """あいもげのサイトのスレの URL → (slug, uuid)。違えば ("", "")"""
    m = _WEB_THREAD_RE.match(url or "")
    return (m.group(1), m.group(2).lower()) if m else ("", "")


def to_virtual_image(real: str, slug: str, kind: str) -> str:
    """storage の本当の URL → 2BP の中の形（kind は "src" か "thumb"）。

    storage.nijiurachan.net/{slug}/attachments/… は src/…、/thumbnails/… は
    thumb/… にする。この形でない置き場は src/_/{ホスト}/{パス} と書いて戻せるようにする。"""
    if not real:
        return ""
    p = urllib.parse.urlparse(real)
    sub = "attachments" if kind == "src" else "thumbnails"
    pre = f"/{slug}/{sub}/"
    if p.hostname == STORAGE_HOST and p.path.startswith(pre):
        rest = p.path[len(pre):]
    else:
        rest = f"_/{p.hostname or ''}{p.path}"
    if p.query:
        rest += "?" + p.query
    return f"{SITE}/b/{slug}/{kind}/{rest}"


def real_image_url(url: str) -> str:
    """2BP の中の画像の URL → 本当の置き場の URL。あいもげの画像でなければそのまま"""
    m = _IMG_RE.match(url or "")
    if not m:
        return url
    slug, kind, rest = m.group(1), m.group(2), m.group(3)
    if rest.startswith("_/"):
        return "https://" + rest[2:]
    sub = "attachments" if kind == "src" else "thumbnails"
    return f"https://{STORAGE_HOST}/{slug}/{sub}/{rest}"


def is_aimg_image(url: str) -> bool:
    return bool(_IMG_RE.match(url or ""))


# ══════════════════════════════════════════════════════════════════════════════
# スレの No → UUID の表
# ══════════════════════════════════════════════════════════════════════════════

_ids_lock = threading.Lock()
_ids: Optional[dict] = None          # {slug: {"No": "uuid"}}
_IDS_MAX_PER_BOARD = 40000


def _ids_load() -> dict:
    global _ids
    if _ids is None:
        try:
            _ids = json.loads(IDS_FILE.read_text(encoding="utf-8"))
            if not isinstance(_ids, dict):
                _ids = {}
        except Exception:
            _ids = {}
    return _ids


def remember_ids(slug: str, pairs) -> None:
    """(No, uuid) の組を覚える。新しい物があった時だけ書き出す。"""
    if not slug:
        return
    changed = False
    with _ids_lock:
        d = _ids_load().setdefault(slug, {})
        for no, uid in pairs:
            if not no or not uid:
                continue
            k = str(int(no))
            if d.get(k) != uid:
                d.pop(k, None)      # 入れ直して新しい側（後ろ）へ回す
                d[k] = uid
                changed = True
        if len(d) > _IDS_MAX_PER_BOARD:
            for k in list(d.keys())[:len(d) - _IDS_MAX_PER_BOARD]:
                del d[k]
        if changed:
            try:
                IDS_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = IDS_FILE.with_name(IDS_FILE.name + ".tmp")
                tmp.write_text(json.dumps(_ids, ensure_ascii=False), encoding="utf-8")
                tmp.replace(IDS_FILE)
            except Exception as e:
                print(f"[AIMG] スレの表を書けません: {e}")


def lookup_uuid(slug: str, no: int) -> str:
    with _ids_lock:
        return (_ids_load().get(slug) or {}).get(str(int(no)), "")


# ══════════════════════════════════════════════════════════════════════════════
# 板の一覧
# ══════════════════════════════════════════════════════════════════════════════

def board_list() -> list:
    """[(slug, 板名)]。控え（GET /boards）があればそれ、無ければ既定。
    R18 や非表示の板も、控えにあれば並べる（defaultVisible の物を先に）。"""
    try:
        data = json.loads(BOARDS_FILE.read_text(encoding="utf-8"))
        boards = data.get("boards") or []
        vis = [b for b in boards if (b.get("presentation") or {}).get("defaultVisible", True)]
        out = [(b["slug"], b.get("boardName") or b["slug"]) for b in vis
               if b.get("slug") and not str(b["slug"]).startswith("test")]
        if out:
            # API は名前の順。よく使う板（既定の並び）を先にする
            order = {s: i for i, (s, _n) in enumerate(DEFAULT_BOARDS)}
            out.sort(key=lambda sn: order.get(sn[0], len(order)))
            return out
    except Exception:
        pass
    return list(DEFAULT_BOARDS)


_icon_cache: dict = {"mtime": None, "map": {}}


def board_icon(slug: str) -> str:
    """板のアイコンの URL（GET /boards の presentation.imageUrl。総合のカタログでスレの板を見せる）。
    控えに無い・空の時は、サイトの決まり assets/icon_board-{板}.webp（無ければ描く側で消す）"""
    try:
        mt = BOARDS_FILE.stat().st_mtime
    except OSError:
        mt = None
    if mt != _icon_cache["mtime"]:
        mp = {}
        try:
            data = json.loads(BOARDS_FILE.read_text(encoding="utf-8"))
            for b in data.get("boards") or []:
                u = str(((b.get("presentation") or {}).get("imageUrl")) or "")
                p = urllib.parse.urlsplit(u)
                host = (p.hostname or "").lower()
                if p.scheme == "https" and (host == "nijiurachan.net" or host.endswith(".nijiurachan.net")):
                    mp[b.get("slug")] = u
        except Exception:
            pass
        _icon_cache["mtime"], _icon_cache["map"] = mt, mp
    return _icon_cache["map"].get(slug) or f"{SITE}/assets/icon_board-{slug}.webp"


def refresh_board_list(session) -> bool:
    """GET /boards を取って控えを更新する（次の起動から使う）。"""
    try:
        r = session.get(f"{API}/boards", headers=api_headers(), timeout=15)
        if not r.ok:
            return False
        data = r.json()
        if not isinstance(data, dict) or not data.get("boards"):
            return False
        BOARDS_FILE.parent.mkdir(parents=True, exist_ok=True)
        BOARDS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception as e:
        print(f"[AIMG] 板の一覧を取れません: {e}")
        return False


# ══════════════════════════════════════════════════════════════════════════════
# 通信
# ══════════════════════════════════════════════════════════════════════════════

def api_headers(slug: str = "") -> dict:
    h = {
        "X-Api-Version": API_VER,
        "Accept": "application/json",
        # ふたば向けのナビゲーション用ヘッダは送らない
        "Upgrade-Insecure-Requests": None,
        "Referer": None,
    }
    if slug:
        h["X-Board-Key"] = slug
    return h


def _err_text(r) -> str:
    """API のエラー応答 → '404 Not Found' のような文字（先頭は必ず状態番号）"""
    msg = ""
    try:
        e = (r.json() or {}).get("error") or {}
        msg = e.get("message") or e.get("code") or ""
    except Exception:
        pass
    return f"{r.status_code} {r.reason or ''}".strip() + (f" ({msg})" if msg else "")


def _get_json(session, path: str, slug: str, timeout: float, params=None, headers=None):
    """GET して (JSON, 応答, エラー文字)。502/503/504 は少し待って2回まで取り直す（GET だけ）"""
    url = API + path
    r = None
    h = api_headers(slug)
    if headers:
        h.update(headers)
    for wait in (0.0, 1.0, 2.0):
        if wait:
            time.sleep(wait)
        r = session.get(url, headers=h, params=params, timeout=timeout)
        if r.status_code not in (502, 503, 504):
            break
        print(f"[AIMG] {r.status_code} → 取り直す  {url}")
    if not r.ok:
        return None, r, _err_text(r)
    try:
        return r.json(), r, ""
    except Exception as e:
        return None, r, f"応答を読めません: {e}"


def _server_now(r) -> float:
    try:
        return parsedate_to_datetime(r.headers.get("Date", "")).timestamp()
    except Exception:
        return time.time()


# ══════════════════════════════════════════════════════════════════════════════
# 時刻
# ══════════════════════════════════════════════════════════════════════════════

def _parse_iso(s: str) -> Optional[datetime.datetime]:
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def futaba_datetime(iso: str) -> str:
    """'2026-11-26T20:11:46.563Z' → '26/11/27(金)05:11:46'（日本時間・ふたばの書き方）"""
    d = _parse_iso(iso)
    if d is None:
        return ""
    d = d.astimezone(_JST)
    return f"{d:%y/%m/%d}({_WEEK[d.weekday()]}){d:%H:%M:%S}"


def _expiry_text(iso: str, now: float) -> str:
    d = _parse_iso(iso)
    if d is None:
        return ""
    j = d.astimezone(_JST)
    if d.timestamp() - now > 20 * 3600:
        return f"{j:%m/%d %H:%M}頃消えます"
    return f"{j:%H:%M}頃消えます"


# ══════════════════════════════════════════════════════════════════════════════
# 本文
# ══════════════════════════════════════════════════════════════════════════════

# 本文の飾り（capabilities の pua-styled-body-v1）。私用領域の文字で
#   U+E000 U+E1xx …… U+E001 U+E1xx      （中の区切りは U+E200）
# と囲む。種類（U+E1xx）ごとに見せ方を変える（あいもげの告知の「専ブラ作る方むけ」による）:
#   U+E102 ふりがな   「地球 U+E200 ほし」→ 地球（ほし）。読みは薄い色
#   U+E103 クイズの成績 「Score : 1/2 U+E200 ⭕️✖️」→ ［Score : 1/2 ⭕️✖️］を薄い色
#   それ以外（U+E100 ダイスの結果など）→ ふたばの赤字と同じ見え方
# 赤字は <font color="#ff0000"> にすると「削除されたレス」と読まれるので <s>（描画は赤字）にする。
_PUA_OPEN  = ""
_PUA_CLOSE = ""
_PUA_SEP   = ""
_PUA_RUBY  = ""
_PUA_SCORE = ""
_PUA_DIM   = '<font color="#8a8fb0">'


def _pua_html(escaped: str) -> str:
    out = []
    stack = []                       # 開いている飾りの種類（[種類, 区切りを見たか]）
    i = 0
    n = len(escaped)
    while i < n:
        c = escaped[i]
        if c in (_PUA_OPEN, _PUA_CLOSE):
            kind = ""
            if i + 1 < n and "" <= escaped[i + 1] <= "":
                kind = escaped[i + 1]
                i += 1
            if c == _PUA_OPEN:
                stack.append([kind, False])
                if kind == _PUA_SCORE:
                    out.append(_PUA_DIM + "［")
                elif kind != _PUA_RUBY:
                    out.append("<s>")
            elif stack:
                k, sep = stack.pop()
                if k == _PUA_RUBY:
                    if sep:
                        out.append("）</font>")
                elif k == _PUA_SCORE:
                    out.append("］</font>")
                else:
                    out.append("</s>")
        elif c == _PUA_SEP and stack:
            top = stack[-1]
            if top[0] == _PUA_RUBY and not top[1]:
                out.append(_PUA_DIM + "（")
                top[1] = True
            elif top[0] == _PUA_SCORE:
                out.append(" ")
        elif "" <= c <= "":
            pass                       # 知らない飾りの文字は出さない
        else:
            out.append(c)
        i += 1
    while stack:                       # 閉じ忘れは閉じておく
        k, sep = stack.pop()
        out.append(("）</font>" if sep else "") if k == _PUA_RUBY else
                   "］</font>" if k == _PUA_SCORE else "</s>")
    return "".join(out)


def body_to_blockquote(body: str, extra_lines=()) -> str:
    """本文（素の文字）→ ふたばの htm と同じ形の <blockquote>…</blockquote>。
    「>」で始まる行は引用の色（<font color="#789922">）にする。"""
    lines = (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines += [l for l in extra_lines if l]
    parts = []
    for ln in lines:
        e = _pua_html(_html.escape(ln, quote=False))
        if ln.startswith(">"):
            parts.append(f'<font color="#789922">{e}</font>')
        else:
            parts.append(e)
    return "<blockquote>" + "<br>".join(parts) + "</blockquote>"


def _extra_lines(post: dict) -> list:
    """2枚目からの添付・アンケートなど、ふたばの形に無い物を本文の後ろへ足す行"""
    out = []
    atts = [a for a in (post.get("attachments") or []) if a]
    for i, a in enumerate(atts[1:], start=2):
        if a.get("originalUrl"):
            _note_animated(a)
            out.append(f"[添付{i}] {a['originalUrl']}")
    out += news_lines(post.get("news"))
    poll = post.get("poll")
    if isinstance(poll, dict) and poll.get("options"):
        out += poll_lines(poll, post.get("_pollState"))
    out += [x for x in (post.get("_relayLines") or []) if isinstance(x, str)]
    return out


def news_lines(news) -> list:
    """ニュースの記事（ニュー速の自動ニューススレなど）: 配信元・ジャンル・日時と記事の URL"""
    if not isinstance(news, dict):
        return []
    url = str(news.get("articleUrl") or "")
    if not url.startswith("https://"):
        return []
    head = [str(news.get(k) or "").strip() for k in ("publisher", "genre")]
    d = _parse_iso(news.get("publishedAt", ""))
    if d is not None:
        head.append(f"{d.astimezone(_JST):%m/%d %H:%M}")
    return ["【ニュース】" + "・".join(x for x in head if x), url]


def poll_closed(poll: dict, state: Optional[dict] = None, now: Optional[float] = None) -> bool:
    """アンケートが締め切られたか（クイズは期限でなく、スレが閉じる・落ちるまで受け付ける）"""
    if state and state.get("isClosed"):
        return True
    if poll.get("isQuiz"):
        return False
    c = _parse_iso(poll.get("closesAt", ""))
    return c is not None and c.timestamp() <= (now if now is not None else time.time())


def poll_lines(poll: dict, state: Optional[dict] = None) -> list:
    """アンケートを本文の後ろに出す行。結果が届いていれば票数・自分の回答も出す"""
    state = state if isinstance(state, dict) else {}
    head = "【クイズ】" if poll.get("isQuiz") else "【アンケート】"
    if poll_closed(poll, state):
        head += "（締め切りました）"
    elif not poll.get("isQuiz"):
        c = _parse_iso(poll.get("closesAt", ""))
        if c is not None:
            head += f"（{c.astimezone(_JST):%m/%d %H:%M}まで）"
    out = [head]
    res = state.get("results") if isinstance(state.get("results"), dict) else {}
    counts = {}
    for o in res.get("options") or []:
        try:
            counts[o.get("optionId")] = int(o.get("voteCount") or 0)
        except (TypeError, ValueError):
            pass
    try:
        total = int(res.get("totalVotes") or 0)
    except (TypeError, ValueError):
        total = 0
    correct = set(state.get("correctOptionIds") or [])
    sel = state.get("selectedOptionId")
    for i, o in enumerate(poll.get("options") or [], start=1):
        line = f"　{i}. {o.get('label', '')}"
        oid = o.get("id")
        if res:
            n = counts.get(oid, 0)
            line += f"　{n}票" + (f"（{round(n * 100 / total)}%）" if total else "")
        if oid in correct:
            line += "　○正解"
        if sel and oid == sel:
            line += "　←回答済み"
        out.append(line)
    if res:
        out.append(f"　計{total}票")
    return out


def _fit(w, h, box: int) -> tuple:
    try:
        w = int(w or 0); h = int(h or 0)
    except (TypeError, ValueError):
        return 0, 0
    if w <= 0 or h <= 0:
        return box, box
    s = min(1.0, box / max(w, h))
    return max(1, round(w * s)), max(1, round(h * s))


# 動く添付（kind=animated・GIF）の本当の置き場の URL。スレを描く時に覚えておき、
# 「スレの動く画像を動かす」設定で、その画像を元の画像に差し替えるのに使う
ANIMATED_REAL: set = set()


def _note_animated(a: Optional[dict]) -> None:
    if a and a.get("originalUrl") and (
            str(a.get("kind") or "") == "animated" or str(a.get("mime") or "").lower() == "image/gif"):
        ANIMATED_REAL.add(a["originalUrl"])


def is_animated_attachment(url: str) -> bool:
    """スレを描いた時に、動く添付だと分かっている画像か（2BP の中の形でも本当の URL でも）"""
    return bool(url) and (url in ANIMATED_REAL or real_image_url(url) in ANIMATED_REAL)


def _first_attachment(post: dict) -> Optional[dict]:
    atts = [a for a in (post.get("attachments") or []) if a]
    if atts:
        return atts[0]
    a = post.get("attachment")
    return a if isinstance(a, dict) else None


def _media_html(post: dict, slug: str, box: int) -> str:
    a = _first_attachment(post)
    if not a or not a.get("originalUrl"):
        return ""
    _note_animated(a)
    src = to_virtual_image(a["originalUrl"], slug, "src")
    th  = to_virtual_image(a.get("thumbnailUrl") or a["originalUrl"], slug, "thumb")
    name = src.rsplit("/", 1)[-1].split("?", 1)[0]
    w, h = _fit(a.get("width"), a.get("height"), box)
    se = _html.escape(src); te = _html.escape(th)
    return (f'<a href="{se}" target="_blank">{_html.escape(name)}</a><br>'
            f'<a href="{se}" target="_blank"><img src="{te}" border="0" align="left" '
            f'width="{w}" height="{h}" hspace="20" alt="" loading="lazy"></a>')


def _info_html(post: dict, no: int, show_id: bool, is_op: bool = False) -> str:
    """日時・ID・No.・そうだね（ふたばの cnw / cno / sod と同じ形）。
    ID表示で立てたスレ（forceDisplayId）のスレ主は、ふたばのID表示スレと同じく
    日時を <a href="mailto:id表示"> で囲み、ID はその外に出す。
    （メール欄が無いと「IDが出ちゃったスレ」と見られ、タブがピンクになっていた）"""
    dt = futaba_datetime(post.get("createdAt", ""))
    did = post.get("displayId")
    id_part = f" ID:{did}" if did and (show_id or post.get("displayIdSource")) else ""
    if is_op and show_id:
        dt_e = f'<a href="mailto:id表示">{_html.escape(dt)}</a>{_html.escape(id_part)}'
    elif post.get("sage"):
        dt_e = f'<a href="mailto:sage">{_html.escape(dt + id_part)}</a>'
    else:
        dt_e = _html.escape(dt + id_part)
    sd = int(post.get("sodaneCount") or 0)
    sod = f"そうだねx{sd}" if sd > 0 else "+"
    owner = ' <span class="aimg-owner">[スレ主]</span>' if post.get("showThreadOwner") else ""
    return (f'<input type="checkbox" name="{no}" value="delete" id="delcheck{no}">'
            f'<span class="cnw">{dt_e}</span>{owner}<span class="cno">No.{no}</span> '
            f'<a class="sod" id="sd{no}" href="javascript:void(0)">{sod}</a>')


def _post_no(post: dict) -> int:
    try:
        return int(post.get("postSequenceNo") or 0)
    except (TypeError, ValueError):
        return 0


def res_table_html(post: dict, slug: str, show_id: bool,
                   deleted_reason: str = "") -> str:
    """レス1件 → ふたばの返信と同じ形の <table>（1行で書く。古い控えから拾い直せるように）"""
    no = _post_no(post)
    seq = int(post.get("seq") or 0)
    bq = body_to_blockquote(post.get("body", ""), _extra_lines(post))
    if deleted_reason:
        bq = bq.replace("<blockquote>",
                        f'<blockquote><font color="#ff0000">{_html.escape(deleted_reason)}</font><br>', 1)
    return (f'<table border="0" class="aimg-res" data-seq="{seq}" data-pid="{post.get("id", "")}">'
            f'<tr><td class="rts">…</td><td class="rtd">'
            f'<span class="rsc">{seq}</span> {_info_html(post, no, show_id)}<br>'
            f'{_media_html(post, slug, _RES_THUMB_MAX)}{bq}</td></tr></table>\n')


_ROW_RE = re.compile(r'<table border="0" class="aimg-res" data-seq="(\d+)"[^\n]*</table>')


def tag_names(d: dict) -> list:
    """スレのタグ（［ゲーム］［R18］など）の名前"""
    return [str(g.get("name")) for g in (d or {}).get("tags") or []
            if isinstance(g, dict) and isinstance(g.get("name"), str) and g.get("name")]


def ai_show_flags(settings) -> tuple:
    """設定［あいもげ］で、スレ本文の下に出す物（タグ, AIのタイトル, AIの要約）。
    あいもげの全部の板で共通（v0.9.592 から。それまでは板ごとの設定だった）。読めなければ全部出す"""
    # 既定はタグだけ出す（v0.9.593 から。AIのタイトル・要約は既定で出さない）
    return (bool(getattr(settings, "aimg_show_tags", True)),
            bool(getattr(settings, "aimg_show_ai_title", False)),
            bool(getattr(settings, "aimg_show_ai_summary", False)))


def _ai_lines_html(data: dict, show=(True, True, True)) -> str:
    """スレのタグ・AIのタイトル・AIの要約を、スレ本文の下に薄い色で出す HTML（無ければ空）。
    show は (タグ, AIのタイトル, AIの要約) を出すか（板の設定［あいもげ］）"""
    lines = []
    tags = tag_names(data) if show[0] else []
    if tags:
        lines.append("【タグ】" + " ".join(tags))
    for key, label, on in (("aiTitle", "AIのタイトル", show[1]), ("aiSummary", "AIの要約", show[2])):
        if not on:
            continue
        v = data.get(key)
        t = (v.get("text") if isinstance(v, dict) else "") or ""
        t = t.strip()
        if t:
            lines.append(f"【{label}】" + t)
    if not lines:
        return ""
    # 1行ずつ別の <font> にして <br> でつなぐ。<font> の中に <br> を入れると、スレを描く所
    # （futaba2b_html._comment_html）が中の文字だけを取り出すので、改行も色も落ちて
    # 「【タグ】ゲーム【AIのタイトル】…」と1行につながっていた（v0.9.592 まで）
    rows = []
    for l in lines:
        for sub in l.split("\n"):
            if sub.strip():
                rows.append(f'<font color="#8a8fb0">{_html.escape(sub)}</font>')
    return "<br>".join(rows)


def build_thread_html(data: dict, board, no: int, now: float,
                      old_html: str = "", show=(True, True, True)) -> str:
    """GET /thread の JSON → ふたばのスレの htm と同じ形の文字。

    old_html（前回作った物）にあって今回の一覧から消えたレスは、
    「削除されました」を付けて残す（ふたばで削除されたレスと同じ見え方）。"""
    slug = slug_of(board.base_url)
    posts = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
    posts.sort(key=lambda p: int(p.get("seq") or 0))
    op = next((p for p in posts if int(p.get("seq") or 0) == 0), posts[0] if posts else {})
    show_id = bool(data.get("forceDisplayId"))
    exp = data.get("expiresAt")
    out = [
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">",
        f"<title>{_html.escape(board.name or slug)}</title>",
    ]
    # 残り時間が短い（1時間未満か、寿命の1割未満）スレは、ふたばと同じ
    # 「消えます」を赤くする JS を入れる（2BP はこれで落ちかけと見る）
    if exp and not data.get("isPermanent"):
        _e = _parse_iso(exp); _c = _parse_iso(data.get("createdAt", ""))
        if _e is not None:
            left = _e.timestamp() - now
            life = (_e - _c).total_seconds() if _c is not None else 0
            if left < 3600 or (life > 0 and left < life * 0.1):
                out.append('<script>if(document.getElementById("contdisp")!=null)'
                           '{document.getElementById("contdisp").style.color="#ff0000"};</script>')
    out.append("</head><body>")
    out.append(f'<div class="thre" data-res="{no}" data-tid="{data.get("id", "")}" '
               f'data-pid="{op.get("id", "")}">')
    out.append(_media_html(op, slug, _OP_THUMB_MAX))
    out.append(_info_html(op, no, show_id, is_op=True))
    _bq = body_to_blockquote(op.get("body", ""), _extra_lines(op))
    _ai = _ai_lines_html(data, show)
    if _ai:
        # 本文との間は1行あける
        _bq = _bq[:-len("</blockquote>")] + "<br><br>" + _ai + "</blockquote>"
    out.append(_bq)
    if exp and not data.get("isPermanent"):
        out.append(f'<span class="cntd" id="contdisp">{_html.escape(_expiry_text(exp, now))}</span>')
    if data.get("closedAt"):
        out.append('<span class="maxres">このスレは閉じられました</span>')
    out.append("\n")
    # 今回の一覧に無い（消えた）レスは、前回の控えから拾って削除扱いで残す
    old_rows = {}
    if old_html:
        for m in _ROW_RE.finditer(old_html):
            old_rows[int(m.group(1))] = m.group(0)
    cur = {int(p.get("seq") or 0): p for p in posts}
    seqs = sorted(set(cur) | set(old_rows))
    for seq in seqs:
        if seq == 0:
            continue
        p = cur.get(seq)
        if p is not None:
            out.append(res_table_html(p, slug, show_id))
        else:
            row = old_rows[seq]
            if "削除されました" not in row:
                row = row.replace("<blockquote>",
                                  '<blockquote><font color="#ff0000">削除されました</font><br>', 1)
            out.append(row + "\n")
    out.append("</div>")
    # 返信フォーム（2BP はここから「レスに画像を付けられるか」「添付の上限」を読む）
    out.append('<form id="fm" action="#">')
    out.append('<input type="hidden" name="MAX_FILE_SIZE" value="20971520">')
    if data.get("allowImageReplies", True):
        out.append('<input type="file" name="upfile">')
    out.append("</form></body></html>\n")
    return "".join(out)


# ── レスの No → あいもげの書き込み（そうだね・del・削除で使う）────────────
# そうだね等は「投稿の UUID」で送る。2BP からは板と No しか渡ってこないので、
# 作った htm（data-pid / data-seq / No.）から引けるようにしておく。

_refs_lock = threading.Lock()
_refs: dict = {}              # (slug, No) → (投稿のUUID, スレのUUID, seq)
_REFS_MAX = 60000
_THRE_RE = re.compile(r'<div class="thre" data-res="(\d+)" data-tid="([^"]*)"(?: data-pid="([^"]*)")?')
_ROWREF_RE = re.compile(r'data-seq="(\d+)" data-pid="([^"]*)".*?<span class="cno">No\.(\d+)</span>')


def index_refs(slug: str, html: str) -> None:
    """作った htm から (No → 投稿・スレ・seq) を覚える"""
    m = _THRE_RE.search(html or "")
    if not m or not m.group(2):
        return
    tid = m.group(2)
    with _refs_lock:
        if m.group(3):
            _refs[(slug, int(m.group(1)))] = (m.group(3), tid, 0)
        for r in _ROWREF_RE.finditer(html):
            if r.group(2):
                _refs[(slug, int(r.group(3)))] = (r.group(2), tid, int(r.group(1)))
        if len(_refs) > _REFS_MAX:
            for k in list(_refs.keys())[:len(_refs) - _REFS_MAX]:
                del _refs[k]


def _index_posts(slug: str, tid: str, posts) -> None:
    with _refs_lock:
        for p in posts:
            n = _post_no(p)
            if n and p.get("id"):
                _refs[(slug, n)] = (p["id"], tid, int(p.get("seq") or 0))


# ── アンケート（右クリックの「アンケートに答える」で使う）──────────────────
_polls_lock = threading.Lock()
_polls: dict = {}             # (slug, No) → {"pid", "tid", "seq", "poll", "state"}
_POLLS_MAX = 3000


def _remember_polls(slug: str, tid: str, posts) -> None:
    with _polls_lock:
        for p in posts:
            n = _post_no(p)
            pl = p.get("poll")
            if not n or not isinstance(pl, dict) or not pl.get("options"):
                continue
            _old = _polls.get((slug, n)) or {}
            _polls[(slug, n)] = {"pid": p.get("id", ""), "tid": tid or p.get("threadId", ""),
                                 "seq": int(p.get("seq") or 0), "poll": pl,
                                 "state": p.get("_pollState") or _old.get("state")}
        if len(_polls) > _POLLS_MAX:
            for k in list(_polls.keys())[:len(_polls) - _POLLS_MAX]:
                del _polls[k]


def poll_of(slug: str, no: int) -> Optional[dict]:
    """そのレスのアンケート（無ければ None）"""
    with _polls_lock:
        v = _polls.get((slug, int(no or 0)))
        return dict(v) if v else None


def set_poll_state(slug: str, no: int, state: dict) -> None:
    with _polls_lock:
        v = _polls.get((slug, int(no or 0)))
        if v is not None and isinstance(state, dict):
            v["state"] = state


_bad_tokens: set = set()      # 読む時に断られた資格（期限切れ等）。付け続けると毎回2回読むことになる


def viewer_headers(fetcher, slug: str) -> dict:
    """本人向けの表示（アンケートの自分の回答など）に使う、許可の資格と削除キー"""
    h = {}
    try:
        import futaba2b_aimg_post as _ap
        _cs, tok = _ap.credential_for(slug)
        if tok and tok not in _bad_tokens:
            h["x-aimg-token"] = tok
    except Exception:
        pass
    dk = (getattr(getattr(fetcher, "_settings", None), "delete_key", "") or "")[:64]
    if dk:
        h["x-aimg-delete-key"] = urllib.parse.quote(dk, safe="")
    return h


# ── スレの状態（スレ主か・閉じたか・次スレの自動作成）──────────────────────
# 返信の窓の「スレ主として書く」、右クリックの「スレを閉じる」等で使う。
# canShowThreadOwner は本人向け（資格・削除キーを付けて読んだ時だけ正しい）
_meta_lock = threading.Lock()
_meta: dict = {}              # (slug, スレNo) → {"owner", "closed", "relay", "tid"}


def _remember_meta(slug: str, no: int, d: dict, tid: str = "") -> None:
    if not no or not isinstance(d, dict):
        return
    with _meta_lock:
        m = dict(_meta.get((slug, int(no))) or {})
        if "canShowThreadOwner" in d:
            m["owner"] = bool(d.get("canShowThreadOwner"))
        if "closedAt" in d:
            m["closed"] = bool(d.get("closedAt"))
        if "archivedAt" in d:
            m["archived"] = bool(d.get("archivedAt"))
        if "threadRelay" in d:
            m["relay"] = d.get("threadRelay") if isinstance(d.get("threadRelay"), dict) else None
        if tid or d.get("id"):
            m["tid"] = tid or d.get("id")
        _meta[(slug, int(no))] = m
        if len(_meta) > 3000:
            for k in list(_meta.keys())[:len(_meta) - 3000]:
                del _meta[k]


def thread_meta(slug: str, no: int) -> dict:
    """スレの状態（知らなければ空）。owner=スレ主として書ける / closed / relay=threadRelay"""
    with _meta_lock:
        return dict(_meta.get((slug, int(no or 0))) or {})


def relay_running(meta: dict) -> bool:
    """次スレの自動作成が、まだ止められる状態か"""
    rl = (meta or {}).get("relay") or {}
    return bool(rl.get("enabled")) and rl.get("state") in ("WAITING", "PENDING")


# ── スレの保持期間の上限・R-18 スレを立てられるか（GET /thread-limits）────────
_LIMITS_TTL = 60              # 時間帯で変わるので1分ごとに引き直す
_limits: dict = {}            # slug → (時刻, dict)


def thread_limits(fetcher, slug: str, fresh: bool = False) -> Optional[dict]:
    """{durationHours, minimumMinutes, inputMode, allowR18ThreadCreation, …}。取れなければ None"""
    with _info_lock:
        c = _limits.get(slug)
    if c and not fresh and time.time() - c[0] < _LIMITS_TTL:
        return dict(c[1])
    try:
        d, _r, err = _get_json(fetcher.session, f"/thread-limits/{slug}", slug, 15)
    except Exception as e:
        d, err = None, str(e)
    if not isinstance(d, dict):
        print(f"[AIMG] 保持期間の上限を取れません [{slug}]: {err}")
        return dict(c[1]) if c and not fresh else None
    with _info_lock:
        _limits[slug] = (time.time(), d)
    return dict(d)


def default_duration_minutes(lim) -> int:
    """保持期間の既定（分）。サイトのスレ立てと同じく、今の上限の半分（最小より短くはしない）。
    例: 上限 45.6 時間 → 22:48。上限が分からなければ 0"""
    try:
        hi = float((lim or {}).get("durationHours") or 0)
        lo = int((lim or {}).get("minimumMinutes") or 0)
    except (TypeError, ValueError):
        return 0
    if hi <= 0:
        return 0
    return max(int(hi * 60 // 2), lo)


# 検閲の設定（サイトのスレ立てと同じ既定。何も送らないと、あいもげは全部「禁止」で立てる）
MODERATION_LEVELS = (("off", "無効"), ("lenient", "弱"), ("standard", "標準"), ("strict", "強"))


def default_moderation() -> dict:
    return {"text": {"sexual": "on", "exclusion": "standard", "abuse": "lenient"},
            "image": {"nsfw": "on"}}


def _get_viewer(fetcher, path: str, slug: str, timeout: float, params=None):
    """本人向けに読む GET（スレ・差分・束）。自分の保留中の書き込みも返ってくる。

    あいもげは、確認待ちなどで保留になった書き込みを、書いた本人（同じ資格か、
    同じ削除キーの持ち主）にだけ見せる。以前は何も付けずに読んでいたので、
    ブラウザでは見える自分のレスが 2BP では出なかった。
    資格が古くて断られた（401/422）時は、付けずに読み直す（GET なので送り直してよい）。"""
    h = viewer_headers(fetcher, slug)
    data, r, err = _get_json(fetcher.session, path, slug, timeout, params=params, headers=h)
    if data is None and h and r is not None and r.status_code in (401, 422):
        print(f"[AIMG] 本人向けの読み込みを断られた（{r.status_code}）→ 付けずに読み直す {path}")
        if h.get("x-aimg-token"):
            # この資格は以後の読み込みに付けない（書き込みで許可し直せば新しい資格になる）
            _bad_tokens.add(h["x-aimg-token"])
            h2 = {k: v for k, v in h.items() if k != "x-aimg-token"}
        else:
            h2 = {}
        data, r, err = _get_json(fetcher.session, path, slug, timeout, params=params, headers=h2 or None)
        if data is None and h2 and r is not None and r.status_code in (401, 422):
            data, r, err = _get_json(fetcher.session, path, slug, timeout, params=params)
    return data, r, err


# ── あいもげの告知（GET /announcements）──────────────────────────────────
# 運営から外部アプリへのお願い: アプリの中で告知を読めるように、重要・緊急の告知は
# 目に留まるように（2026-11-18 の告知）。あいもげの板を開いた時に10分おきに見て、
# 新しい重要・緊急の告知は窓で、ふつうの告知は下の欄で知らせる。
announce_hook = None          # MainWindow が入れる: (窓で出す告知の一覧, 新しい告知の数)
_ANN_CHECK_SEC = 600
_ann_lock = threading.Lock()
_ann_last = 0.0


def _ann_file() -> Path:
    return Path(IDS_FILE).with_name("aimg_announce.json")


def fetch_announcements(session, limit: int = 50) -> tuple:
    """(告知の一覧（新しい順）, エラー文)。取れなければ (None, 訳)"""
    try:
        d, _r, err = _get_json(session, "/announcements", "", 15, params={"limit": int(limit)})
    except Exception as e:
        return None, f"接続エラー: {e}"
    if not isinstance(d, dict):
        return None, err or "告知を取れませんでした"
    return [a for a in d.get("announcements") or [] if isinstance(a, dict) and a.get("id") is not None], ""


def _ann_load() -> Optional[dict]:
    try:
        return json.loads(_ann_file().read_text(encoding="utf-8"))
    except Exception:
        return None


def mark_announcements_seen(anns) -> None:
    """告知を読んだ（知らせた）事にする"""
    with _ann_lock:
        d = _ann_load() or {}
        seen = d.get("seen") or {}
        for a in anns or []:
            seen[str(a.get("id"))] = str(a.get("updatedAt") or "")
        d["seen"] = dict(list(seen.items())[-500:])
        try:
            _ann_file().parent.mkdir(parents=True, exist_ok=True)
            _ann_file().write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print(f"[AIMG] 告知の控えを書けません: {e}")


def check_announcements(session, force: bool = False, now: Optional[float] = None) -> None:
    """新しい告知があれば announce_hook で知らせる（10分に1回まで。どのスレッドからでも呼べる）"""
    global _ann_last
    with _ann_lock:
        t = time.time() if now is None else now
        if not force and t - _ann_last < _ANN_CHECK_SEC:
            return
        _ann_last = t
    try:
        anns, err = fetch_announcements(session)
        if anns is None:
            print(f"[AIMG] 告知: {err}")
            return
        first = _ann_load() is None
        seen = (_ann_load() or {}).get("seen") or {}
        new = [a for a in anns if seen.get(str(a.get("id"))) != str(a.get("updatedAt") or "")]
        if not new:
            return
        loud = [a for a in new if a.get("level") in ("important", "emergency")]
        if first:
            # 初めての時は、ここ2日の重要・緊急の告知だけ窓で出す（古い物までは出さない）
            lim = t - 2 * 86400
            loud = [a for a in loud
                    if (_parse_iso(a.get("publishedAt") or a.get("updatedAt") or "") or
                        datetime.datetime.fromtimestamp(0, _JST)).timestamp() >= lim]
        mark_announcements_seen(new)
        print(f"[AIMG] 告知: 新しく{len(new)}件（窓で出す {len(loud)}件）")
        hook = announce_hook
        if hook:
            hook(loud, 0 if first else len(new))
    except Exception as e:
        print(f"[AIMG] 告知を確かめられません: {e}")


# ── 支援バナー（ads.nijiurachan.net）─────────────────────────────────────
# 運営のお願い（2026-11-18 の告知）とサイトの作りに合わせる:
#   ・枠は default。R18 の板（allowR18ThreadCreation）は category=r18、ほかは safe
#   ・取った時に表示1回と数えられるので、出さないバナーを取らない（カタログを取った時に1枚）
#   ・画像は https だけ・Referer を送らない。リンク先は nijiurachan.net（とその下）だけ
ADS = "https://ads.nijiurachan.net"
_banner_lock = threading.Lock()
_banners: dict = {}           # 板 → (取った時刻, バナー or None)


def banner_category(slug: str) -> str:
    """その板の支援バナーの種類（R18 の板は r18。総合や分からない板は safe）"""
    if slug == MIX_SLUG:
        return "safe"
    try:
        data = json.loads(BOARDS_FILE.read_text(encoding="utf-8"))
        for b in data.get("boards") or []:
            if b.get("slug") == slug:
                return "r18" if b.get("allowR18ThreadCreation") else "safe"
    except Exception:
        pass
    return "safe"


def _banner_click_ok(u) -> str:
    try:
        p = urllib.parse.urlsplit(str(u or "").strip())
    except ValueError:
        return ""
    host = (p.hostname or "").lower()
    if p.scheme == "https" and not p.port and (host == "nijiurachan.net" or host.endswith(".nijiurachan.net")):
        return p.geturl()
    return ""


def _banner_image_ok(u) -> str:
    try:
        p = urllib.parse.urlsplit(str(u or "").strip())
    except ValueError:
        return ""
    if p.scheme == "https" and p.hostname and not p.username and not p.password:
        return p.geturl()
    return ""


def parse_banner(d, category: str) -> Optional[dict]:
    """/ads/serve の応答 → 出すバナー1枚（サイトと同じ確かめ方。合わなければ None）"""
    allowed = {"safe": ("safe",), "r18": ("safe", "r18")}.get(category, ("safe",))
    if not isinstance(d, dict) or d.get("category") != category or not isinstance(d.get("ads"), list):
        return None
    out = []
    for a in d["ads"]:
        if not isinstance(a, dict) or a.get("category") not in allowed:
            return None
        if a.get("kind") not in ("regular", "house", "placeholder") or not isinstance(a.get("image_url"), str):
            return None
        w, h = a.get("image_width"), a.get("image_height")
        for v in (w, h):
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 0 < v <= 4096):
                return None
        img = _banner_image_ok(a.get("image_url"))
        if not img:
            return None
        out.append({"id": str(a.get("id") or ""), "image_url": img, "image_width": w, "image_height": h,
                    "image_alt": a.get("image_alt") if isinstance(a.get("image_alt"), str) else "",
                    "title": a.get("title") if isinstance(a.get("title"), str) else "",
                    "click_url": _banner_click_ok(a.get("click_url")) if a.get("click_url") else ""})
    return out[0] if out else None


def fetch_banner_one(session, slug: str) -> Optional[dict]:
    """その板の支援バナーを1枚取る（控えには入れない。無ければ None）。
    スレの中に出す分（スレを開いた時に1枚）もこれで取る"""
    cat = banner_category(slug)
    try:
        r = session.get(f"{ADS}/ads/serve", params={"slot": "default", "category": cat, "n": "1"},
                        headers={"Accept": "application/json", "Referer": None, "Origin": None,
                                 "Upgrade-Insecure-Requests": None}, timeout=10)
        if r.status_code == 200:
            return parse_banner(r.json(), cat)
    except Exception as e:
        print(f"[AIMG] 支援バナーを取れません: {e}")
    return None


def fetch_banner(session, slug: str) -> None:
    """その板の支援バナーを1枚取って控える（無ければ None を控える）。カタログを取った時に呼ぶ"""
    ban = fetch_banner_one(session, slug)
    with _banner_lock:
        _banners[slug] = (time.time(), ban)


def banner_for(slug: str) -> Optional[dict]:
    """控えてある支援バナー（無ければ None）"""
    with _banner_lock:
        v = _banners.get(slug)
    return dict(v[1]) if v and v[1] else None


def banner_html(ban: Optional[dict]) -> str:
    """カタログの頭に出す支援バナーの HTML（無ければ空）"""
    if not ban or not ban.get("image_url"):
        return ""
    w = ban.get("image_width") or 468
    h = ban.get("image_height") or 60
    alt = _html.escape(ban.get("image_alt") or ban.get("title") or "支援バナー")
    img = (f'<img src="{_html.escape(ban["image_url"])}" alt="{alt}" referrerpolicy="no-referrer" '
           f'style="max-width:min({int(w)}px,100%);max-height:120px;width:auto;height:auto;'
           f'aspect-ratio:{int(w)}/{int(h)};vertical-align:middle;">')
    cu = ban.get("click_url") or ""
    if cu:
        js = cu.replace("\\", "\\\\").replace("'", "\\'")
        img = (f'<a href="{_html.escape(cu)}" title="{alt}" '
               f'onclick="if(window.bridge)bridge.openUrl(\'{_html.escape(js)}\');return false;">{img}</a>')
    return ('<div class="aimg-banner" style="text-align:center;margin:4px 0 6px;">' + img +
            '<div style="font-size:8pt;opacity:.55;">支援バナー</div></div>')


# ── 本人への知らせ（検閲で書き込みが消された）─────────────────────────────
notice_hook = None            # MainWindow が入れる: 文字を受け取って画面に出す（どのスレッドからでも呼ばれる）
_notice_lock = threading.Lock()
_notices_seen: Optional[set] = None


def _notices_file() -> Path:
    return Path(IDS_FILE).with_name("aimg_notices.json")


def _check_notices(slug: str, st: dict) -> None:
    """差分（state）にある「検閲で消した」知らせのうち、まだ見せていない物を知らせる"""
    global _notices_seen
    ids = [str(n.get("id")) for n in (st or {}).get("censorshipNotices") or []
           if isinstance(n, dict) and n.get("id")]
    if not ids:
        return
    with _notice_lock:
        if _notices_seen is None:
            try:
                _notices_seen = set(json.loads(_notices_file().read_text(encoding="utf-8")))
            except Exception:
                _notices_seen = set()
        new = [i for i in ids if i not in _notices_seen]
        if not new:
            return
        _notices_seen.update(new)
        try:
            _notices_file().parent.mkdir(parents=True, exist_ok=True)
            _notices_file().write_text(json.dumps(sorted(_notices_seen)[-500:]), encoding="utf-8")
        except Exception as e:
            print(f"[AIMG] 知らせの控えを書けません: {e}")
    text = (f"あいもげ（{slug}）で、あなたの書き込み{len(new)}件が、詳しい確認の結果削除されました。\n"
            "（どの書き込みかは、あいもげは知らせてくれません）")
    print(f"[AIMG] 検閲の知らせ {len(new)}件 [{slug}]")
    hook = notice_hook
    if hook:
        try:
            hook(text)
        except Exception as e:
            print(f"[AIMG] 知らせを出せません: {e}")


def poll_states(fetcher, slug: str, uid: str) -> dict:
    """スレのアンケートの今の状態（票数・自分の回答）。{seq: 状態}"""
    st, _r, err = _get_viewer(fetcher, f"/threads/{uid}/state", slug, fetcher.timeout)
    out = {}
    for s in (st or {}).get("postStates") or []:
        if isinstance(s, dict) and isinstance(s.get("poll"), dict):
            try:
                out[int(s.get("seq") or 0)] = s["poll"]
            except (TypeError, ValueError):
                pass
    if st is None:
        print(f"[AIMG] アンケートの状態を取れません: {err}")
    return out


def post_ref(fetcher, slug: str, no: int):
    """(投稿のUUID, スレのUUID, seq)。覚えていなければ手元の控えの htm から探す"""
    with _refs_lock:
        ref = _refs.get((slug, int(no)))
    if ref:
        return ref
    # 控えの htm を探す（このレスを含むスレ）。まずスレ本文の No として
    try:
        base = fetcher._cache_path(thread_url(slug, 1)).parent
        cands = sorted(base.glob("*.htm"), key=lambda p: p.stat().st_mtime, reverse=True)[:200]
        pat = f"No.{int(no)}</span>"
        for p in cands:
            t = p.read_text(encoding="utf-8", errors="replace")
            if pat in t:
                index_refs(slug, t)
                break
    except Exception as e:
        print(f"[AIMG] 控えから書き込みを探せません: {e}")
    with _refs_lock:
        return _refs.get((slug, int(no)))


# ══════════════════════════════════════════════════════════════════════════════
# カタログ
# ══════════════════════════════════════════════════════════════════════════════

_SORTS = {0: "bump", 1: "new", 2: "old", 3: "replies", 4: "replies",
          6: "momentum", 8: "soudane"}


def fetch_catalog(fetcher, board, sort: int = 0):
    """あいもげのカタログ → [CatalogEntry]。失敗したら None（fetcher.last_fetch_error に理由）"""
    from futaba2b_models import CatalogEntry
    slug = slug_of(board.base_url)
    params = {"sort": _SORTS.get(sort, "bump")}
    mix = is_mix(slug)
    if mix:
        params["b"] = ",".join(mix_slugs())   # 総合: 全板を1つの並びで（GET /catalog-mix）
    try:
        data, r, err = _get_json(fetcher.session, "/catalog-mix" if mix else f"/catalog/{slug}",
                                 "" if mix else slug, fetcher.timeout, params=params)
    except Exception as e:
        fetcher.last_fetch_error = f"接続エラー: {e}"
        print(f"[AIMG] カタログを取れません [{slug}]: {e}")
        return None
    if data is None:
        fetcher.last_fetch_error = err
        print(f"[AIMG] カタログを取れません [{slug}]: {err}")
        return None
    fetcher.last_fetch_error = ""
    if announce_hook:
        # あいもげの告知（10分に1回まで。カタログの表示は待たせない）
        threading.Thread(target=check_announcements, args=(fetcher.session,), daemon=True).start()
    if not getattr(getattr(fetcher, "_settings", None), "aimg_banner_hidden", True):
        # 支援バナー（取った1枚を、このカタログを描く間ずっと出す。隠す設定なら取らない）。
        # カタログを並べる間に裏で取り、終わった所で少しだけ待つ（遅ければ次の描き直しで出る）
        _bt = threading.Thread(target=fetch_banner, args=(fetcher.session, slug), daemon=True)
        _bt.start()
    else:
        _bt = None
    now = _server_now(r)
    entries = []
    pairs = {}                  # 板 → [(No, UUID)]
    from futaba2b_models import BoardInfo
    _boards = {}
    for t in data.get("threads") or []:
        op = t.get("opPost") or {}
        no = _post_no(op)
        if not no or not t.get("id"):
            continue
        rs = (t.get("b") or "") if mix else slug      # このスレの板（総合では1つずつ違う）
        if not rs or rs == MIX_SLUG:
            continue
        pairs.setdefault(rs, []).append((no, t["id"]))
        a = _first_attachment(op)
        thumb = to_virtual_image((a or {}).get("thumbnailUrl") or "", rs, "thumb") if a else ""
        # 動く画像（GIF など）。サムネ（webp）は止まった絵で、あいもげのサイトのカタログは
        # 元の画像をそのまま出して動かしている。設定でそうする時に使う（anim_url）
        anim = ""
        if a and a.get("originalUrl") and (
                str(a.get("kind") or "") == "animated" or str(a.get("mime") or "").lower() == "image/gif"):
            anim = to_virtual_image(a["originalUrl"], rs, "src")
        text = op.get("body", "") or ""
        text = re.sub(r"[-]", "", text)
        first = next((l.strip() for l in text.splitlines() if l.strip()), "")
        is_red = False
        exp = _parse_iso(t.get("expiresAt", ""))
        if exp is not None and not t.get("isPermanent"):
            _c = _parse_iso(t.get("createdAt", ""))
            left = exp.timestamp() - now
            life = (exp - _c).total_seconds() if _c is not None else 0
            is_red = left < 3600 or (life > 0 and left < life * 0.1)
        tags = tag_names(t)
        disp_tags = list(tags)          # セルに出すタグ（板の名前は入れない）
        is_video = bool(a) and (str(a.get("kind") or "") == "video"
                                or str(a.get("mime") or "").lower().startswith("video/"))
        if mix:
            # どの板のスレかをタグの頭に入れる（ホバーに出る・検索欄で板名でも絞れる）
            tags = [board_name(rs)] + tags
            if rs not in _boards:
                _boards[rs] = BoardInfo(name=board_name(rs), url=board_url(rs))
        entries.append(CatalogEntry(
            no=no, thumb_url=thumb, res_count=int(t.get("replyCount") or 0),
            thread_url=thread_url(rs, no), title=first[:50],
            email="sage" if t.get("isSage") else "",
            op_id=(op.get("displayId") or "") if t.get("forceDisplayId") else "",
            is_red=is_red,
            # ホバーの本文の頭にタグを出す（セルの文字・NG は今まで通り title）
            op_comment=("".join(f"［{x}］" for x in tags) + "\n" if tags else "") + text,
            board=_boards.get(rs, board) if mix else board, tags=tags, anim_url=anim,
            is_video=is_video, disp_tags=disp_tags,
            # 総合（全板）の時だけ、どの板のスレかをアイコンで出す（GET /boards の板の画像）
            board_icon=(board_icon(rs) if mix else ""),
            board_label=(board_name(rs) if mix else "")))
    if sort == 4:       # 少順（API は多い順だけなので逆にする）
        entries.reverse()
    for rs, pl in pairs.items():
        remember_ids(rs, pl)
    if _bt is not None:
        _bt.join(3.0)
    board.current_saved = len(entries)
    return entries


# ══════════════════════════════════════════════════════════════════════════════
# スレ
# ══════════════════════════════════════════════════════════════════════════════

# 直前に読んだスレの中身（ThreadView はスレを読んだ直後に差分APIも呼んで
# そうだね数を取るので、その時は同じ物を返して通信を増やさない）
_recent_lock = threading.Lock()
_recent: dict = {}            # uuid → {"t": monotonic, "seq_no": {seq: No}, "sd": {...}, …}
_RECENT_REUSE_SEC = 5.0


def _remember_recent(uid: str, posts: list, data: dict, now: float, r) -> dict:
    seq_no = {}
    sd = {}
    for p in posts:
        no = _post_no(p)
        if not no:
            continue
        seq_no[int(p.get("seq") or 0)] = no
        sd[str(no)] = str(int(p.get("sodaneCount") or 0))
    rec = {"t": time.monotonic(), "seq_no": seq_no, "sd": sd,
           "data": data, "now": now}
    with _recent_lock:
        old = _recent.get(uid)
        if old:
            merged = dict(old.get("seq_no") or {}); merged.update(seq_no)
            rec["seq_no"] = merged
        # スレの中身（大きい）は使い回す間だけ持つ。古い物からは外す
        _lim = rec["t"] - _RECENT_REUSE_SEC
        for v in _recent.values():
            if v.get("t", 0) < _lim:
                v.pop("data", None)
        _recent[uid] = rec
        if len(_recent) > 300:
            for k in sorted(_recent, key=lambda k: _recent[k]["t"])[:100]:
                _recent.pop(k, None)
    return rec


def _resolve_uuid(fetcher, slug: str, no: int) -> str:
    uid = lookup_uuid(slug, no)
    if uid:
        return uid
    # 表に無い（初めて見るスレ・表が消えた）→ カタログから探す
    try:
        data, _r, _err = _get_json(fetcher.session, f"/catalog/{slug}", slug, fetcher.timeout)
        pairs = []
        for t in (data or {}).get("threads") or []:
            n = _post_no(t.get("opPost") or {})
            if n and t.get("id"):
                pairs.append((n, t["id"]))
        remember_ids(slug, pairs)
    except Exception as e:
        print(f"[AIMG] スレのIDを探せません [{slug} No.{no}]: {e}")
    return lookup_uuid(slug, no)


def _relay_lines(fetcher, slug: str, data: dict, posts: list) -> None:
    """次スレの自動作成をしたスレなら、前スレ・次スレの URL をスレ本文の後ろへ足す
    （スレ本文の dict に "_relayLines" として入れる）"""
    rl = data.get("threadRelay")
    if not isinstance(rl, dict):
        return
    op = next((p for p in posts if int(p.get("seq") or 0) == 0), None)
    if op is None:
        return
    lines = []
    for key, label in (("previousThreadId", "前スレ"), ("nextThreadId", "次スレ")):
        tid = str(rl.get(key) or "")
        # サイトのスレの URL（2BP ではタブで開く。No は開く時に調べる）
        if re.fullmatch(r"[0-9a-fA-F-]{36}", tid):
            lines.append(f"【{label}】 {SITE}/b/{slug}/thread/{tid.lower()}")
    st = rl.get("state")
    if rl.get("enabled") and st in ("WAITING", "PENDING") and not rl.get("nextThreadId"):
        lines.append("【次スレ】 期限で落ちた時、そうだねが10件以上なら自動で立ちます")
    if lines:
        op["_relayLines"] = lines


def fetch_thread(fetcher, board, no: int):
    """FutabaFetcher.fetch_thread と同じ約束で ThreadData を返す。

    ・取れたら、ふたばの形の htm を作ってキャッシュへ置き、ふたばと同じ読み方で読む
    ・期限が過ぎた（過去ログへ移った）スレは、最後の中身でキャッシュを更新してから
      「404 Not Found (キャッシュ表示)」にする（ふたばでスレが落ちた時と同じ扱い）
    ・取れない時はキャッシュ、それも無ければエラーだけの ThreadData"""
    from futaba2b_models import ThreadData
    slug = slug_of(board.base_url)
    url = thread_url(slug, no)
    now_str = datetime.datetime.now().strftime("%Y/%m/%d (%a) %H:%M:%S")

    def _from_cache(err: str):
        cached = fetcher._load_thread_cache(url)
        if cached:
            index_refs(slug, cached)
            th = fetcher._parse_thread(cached, board, no, url)
            fetcher._apply_sodane_sidecar(url, th)
            th.is_cached = True
            th.last_updated = now_str
            th.error = err if "キャッシュ表示" in err else f"{err}  (キャッシュ表示)"
            return th
        return ThreadData(no=no, board=board, title=f"No.{no} - {board.name}",
                          url=url, error=err)

    uid = _resolve_uuid(fetcher, slug, no)
    print(f"[AIMG] fetch_thread  {slug} No.{no}  id={uid or '(不明)'}")
    if not uid:
        # カタログにも無い＝もう板に無い。手元にあればそれを出す
        return _from_cache("404 Not Found")
    try:
        data, r, err = _get_viewer(fetcher, f"/thread/{uid}", slug, fetcher.timeout)
    except Exception as e:
        print(f"[AIMG] fetch_thread  接続エラー: {e}")
        return _from_cache(f"接続エラー (キャッシュ表示): {e}")
    if data is None:
        return _from_cache(err)
    now = _server_now(r)
    _remember_meta(slug, no, data, uid)
    posts = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
    if any(isinstance(p.get("poll"), dict) for p in posts):
        # アンケートの票数・自分の回答は、スレの中身とは別（本人向けの状態）に取る。
        # 過去ログのスレは中身に最後の状態が入っている
        ps = {}
        for s in data.get("postStates") or []:
            if isinstance(s, dict) and isinstance(s.get("poll"), dict):
                ps[int(s.get("seq") or 0)] = s["poll"]
        if not ps:
            try:
                ps = poll_states(fetcher, slug, uid)
            except Exception as e:
                print(f"[AIMG] アンケートの状態: {e}")
        for p in posts:
            if isinstance(p.get("poll"), dict) and int(p.get("seq") or 0) in ps:
                p["_pollState"] = ps[int(p.get("seq") or 0)]
        _remember_polls(slug, uid, posts)
    # 次スレの自動作成（スレ立ての選択）。前スレ・次スレがあればスレ本文の後ろに出す
    try:
        _relay_lines(fetcher, slug, data, posts)
    except Exception as e:
        print(f"[AIMG] 前スレ・次スレ: {e}")
    _remember_recent(uid, posts, data, now, r)
    old = fetcher._load_thread_cache(url) or ""
    html = build_thread_html(data, board, no, now, old_html=old,
                             show=ai_show_flags(getattr(fetcher, "_settings", None)))
    fetcher._save_thread_cache(url, html)
    fetcher._clear_diff_sidecar(url)
    index_refs(slug, html)
    th = fetcher._parse_thread(html, board, no, url)
    # 板の注意事項・添付の上限・見ている人数（返信の窓・下の欄で使う。控えがあれば通信しない）
    try:
        apply_board_info(fetcher, board)
    except Exception as e:
        print(f"[AIMG] 板の情報: {e}")
    th.last_updated = now_str
    th.received_count = len(th.res_list)
    th.is_full = bool(data.get("closedAt"))
    exp = _parse_iso(data.get("expiresAt", ""))
    if exp is not None and not data.get("isPermanent"):
        th.die_time = exp.astimezone(_JST).strftime("%H:%M")
        if exp.timestamp() <= now:
            # 期限切れ＝板からは消えて過去ログにある。ふたばでスレが落ちた時と同じにする
            th.is_cached = True
            th.error = "404 Not Found  (キャッシュ表示)"
    print(f"[AIMG] fetch_thread  ok  res={len(th.res_list)}  full={th.is_full}  err={th.error!r}")
    return th


def _diff_result() -> dict:
    return {"new_res": [], "rsc": 0, "is_full": False, "is_dead": False,
            "die": "", "dielong": "", "nowtime": 0, "sd": {}, "error": ""}


def _fill_life(result: dict, d: dict, now: float) -> None:
    exp = _parse_iso(d.get("expiresAt", ""))
    if exp is not None and not d.get("isPermanent"):
        result["die"] = exp.astimezone(_JST).strftime("%H:%M")
        result["dielong"] = format_datetime(exp.astimezone(datetime.timezone.utc), usegmt=True)
    result["nowtime"] = int(now)
    result["is_full"] = bool(d.get("closedAt"))
    result["is_dead"] = bool(d.get("archivedAt")) or (
        exp is not None and not d.get("isPermanent") and exp.timestamp() <= now)


def _posts_to_res(fetcher, board, posts: list, show_id: bool, tid: str = "") -> list:
    """新しいレス（API の形）→ [ResData]。htm の1行を作ってふたばと同じ読み方で読む"""
    from bs4 import BeautifulSoup
    slug = slug_of(board.base_url)
    if tid:
        _index_posts(slug, tid, posts)    # そうだね等で使う（No → 投稿の UUID）
        _remember_polls(slug, tid, posts)
    out = []
    for p in posts:
        if not _post_no(p):
            continue
        soup = BeautifulSoup(res_table_html(p, slug, show_id), "html.parser")
        rtd = soup.find("td", class_="rtd")
        res = fetcher._parse_res_node(rtd, board) if rtd else None
        if res is not None:
            res.res_idx = int(p.get("seq") or 0)
            out.append(res)
    return out


def fetch_thread_diff(fetcher, board, no: int, start_no: int, timeout=None) -> dict:
    """FutabaFetcher.fetch_thread_diff と同じ約束の dict を返す。

    GET /threads/{id}/state でレス数・そうだね数・期限を見て、増えていれば
    増えた所の「100件ずつの塊」（GET /threads/{id}/chunks/{n}）だけ取る。"""
    result = _diff_result()
    slug = slug_of(board.base_url)
    uid = _resolve_uuid(fetcher, slug, no)
    if not uid:
        result["error"] = "404 Not Found"
        return result
    to = timeout or fetcher.timeout
    with _recent_lock:
        rec = dict(_recent.get(uid) or {})
    seq_no = dict(rec.get("seq_no") or {})

    # スレを読んだ直後（ThreadView がそうだね数を取りに来る）なら、その中身で答える
    if rec and time.monotonic() - rec.get("t", 0) < _RECENT_REUSE_SEC and rec.get("data"):
        d = rec["data"]
        _fill_life(result, d, rec.get("now") or time.time())
        result["sd"] = dict(rec.get("sd") or {})
        result["rsc"] = max(seq_no) if seq_no else 0
        show_id = bool(d.get("forceDisplayId"))
        new_posts = [p for p in (d.get("posts") or []) if _post_no(p) >= start_no]
        result["new_res"] = _posts_to_res(fetcher, board, new_posts, show_id, uid)
        return result

    try:
        st, r, err = _get_viewer(fetcher, f"/threads/{uid}/state", slug, to)
    except Exception as e:
        result["error"] = str(e)
        return result
    if st is None:
        result["error"] = err
        return result
    now = _server_now(r)
    _check_notices(slug, st)
    _remember_meta(slug, no, st, uid)
    _fill_life(result, st, now)
    states =[s for s in (st.get("postStates") or []) if isinstance(s, dict)]
    max_seq = max((int(s.get("seq") or 0) for s in states), default=0)
    last_seq = max(seq_no) if seq_no else -1
    show_id = bool(st.get("forceDisplayId"))
    new_posts = []
    if not seq_no:
        # どのレスがどの No か分からない（再起動の直後など）→ 全部取る
        try:
            d, r2, err2 = _get_viewer(fetcher, f"/thread/{uid}", slug, to)
        except Exception as e:
            result["error"] = str(e)
            return result
        if d is None:
            result["error"] = err2
            return result
        posts = [p for p in (d.get("posts") or []) if isinstance(p, dict)]
        rec2 = _remember_recent(uid, posts, d, now, r2)
        seq_no = rec2["seq_no"]
        new_posts = [p for p in posts if _post_no(p) >= start_no]
    else:
        # 呼んだ側が持っているのは start_no の手前まで。知っているレスのうち
        # start_no 以降の最初の物から取る（表示が古くて間が抜けている時のため）
        known_ge = [s for s, n in seq_no.items() if n >= start_no]
        first_seq = min(known_ge) if known_ge else last_seq + 1
        got = []
        if max_seq < first_seq:
            first_seq = None
        for n in (range(first_seq // 100, max_seq // 100 + 1) if first_seq is not None else ()):
            try:
                ch, _r3, err3 = _get_viewer(fetcher, f"/threads/{uid}/chunks/{n}", slug, to)
            except Exception as e:
                result["error"] = str(e)
                return result
            if ch is None:
                result["error"] = err3
                return result
            got += [p for p in ch if isinstance(p, dict) and _post_no(p)]
        for p in got:
            seq_no[int(p.get("seq") or 0)] = _post_no(p)
        with _recent_lock:
            cur = _recent.get(uid)
            if cur is not None:
                cur.setdefault("seq_no", {}).update(seq_no)
            else:
                _recent[uid] = {"t": 0.0, "seq_no": dict(seq_no), "sd": {}}
        new_posts = [p for p in got if _post_no(p) >= start_no]
    sd = {}
    for s in states:
        if s.get("status") != "public":
            continue
        n = seq_no.get(int(s.get("seq") or 0))
        if n:
            sd[str(n)] = str(int((s.get("reactions") or {}).get("up") or 0))
    result["sd"] = sd
    result["rsc"] = max_seq
    new_posts.sort(key=lambda p: int(p.get("seq") or 0))
    result["new_res"] = _posts_to_res(fetcher, board, new_posts, show_id, uid)
    return result


# ══════════════════════════════════════════════════════════════════════════════
# 板の情報（見ている人数・書き込みの条件・板の注意事項）
# ══════════════════════════════════════════════════════════════════════════════

_INFO_TTL = 3600            # 書き込みの条件・注意事項は1時間ごとに引き直す
_ONLINE_TTL = 60            # 見ている人数は1分ごと
_info_lock = threading.Lock()
_info: dict = {}            # slug → {"t", "policy", "terms_text", "terms_html"}
_online: dict = {}          # slug → (時刻, 人数)


def _terms_to_text_html(md: str) -> tuple:
    """板の注意事項（Markdown。<span class="highlight"> が混じる）→ (素の文字, 簡単な HTML)"""
    texts, htmls = [], []
    for raw in (md or "").replace("\r\n", "\n").split("\n"):
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        s = raw.strip()
        head = s.startswith("#")
        if head:
            s = s.lstrip("#").strip()
        item = s.startswith(("- ", "* "))
        if item:
            s = s[2:].strip()
        plain = re.sub(r"<[^>]+>", "", s)
        e = _html.escape(s, quote=False)
        # 目立たせる所（highlight）だけは色を付けて残す
        e = re.sub(r'&lt;span class="highlight"&gt;(.*?)&lt;/span&gt;',
                   r'<span style="color:#ff8080">\1</span>', e)
        e = re.sub(r"&lt;/?[a-zA-Z][^&]*?&gt;", "", e)
        pad = "　" * (indent // 4 + (1 if item else 0))
        mark = "・" if item else ""
        texts.append(("【" + plain + "】") if head else (pad + mark + plain))
        htmls.append(f"<b>{e}</b>" if head else f"{pad}{mark}{e}")
    return "\n".join(texts), "<div>" + "<br>".join(htmls) + "</div>" if htmls else ""


def _info_for(fetcher, slug: str) -> dict:
    """書き込みの条件（GET /client-policy）と注意事項（GET /boards/{slug}/terms）。
    取れなかった物は前の控えのまま。"""
    now = time.time()
    with _info_lock:
        rec = dict(_info.get(slug) or {})
    if rec and now - rec.get("t", 0) < _INFO_TTL:
        return rec
    rec["t"] = now
    try:
        pol, _r, _e = _get_json(fetcher.session, "/client-policy", slug, 15)
        if isinstance(pol, dict):
            rec["policy"] = pol
    except Exception as e:
        print(f"[AIMG] 書き込みの条件を取れません [{slug}]: {e}")
    try:
        tm, _r, _e = _get_json(fetcher.session, f"/boards/{slug}/terms", slug, 15)
        if isinstance(tm, dict) and tm.get("termsMarkdown"):
            rec["terms_text"], rec["terms_html"] = _terms_to_text_html(tm["termsMarkdown"])
    except Exception as e:
        print(f"[AIMG] 板の注意事項を取れません [{slug}]: {e}")
    with _info_lock:
        _info[slug] = rec
    return rec


def policy_for(fetcher, slug: str) -> dict:
    """書き込みの条件（maxBodyLength・maxFileSizeBytes・allowedMimeTypes など）。無ければ {}"""
    try:
        return dict(_info_for(fetcher, slug).get("policy") or {})
    except Exception:
        return {}


def apply_board_info(fetcher, board, online: bool = True) -> None:
    """板の情報を board に入れる（ふたばの futaba.htm から読む物の代わり）。
    見ている人数（直近30分）・添付の上限・板の注意事項。"""
    slug = slug_of(getattr(board, "base_url", "") or "")
    if not slug or slug == MIX_SLUG:
        return
    rec = _info_for(fetcher, slug)
    pol = rec.get("policy") or {}
    try:
        if int(pol.get("maxFileSizeBytes") or 0) > 0:
            board.max_file_bytes = int(pol["maxFileSizeBytes"])
    except (TypeError, ValueError):
        pass
    if rec.get("terms_text"):
        board.board_rules_text = rec["terms_text"]
        board.board_rules_html = rec.get("terms_html") or ""
    if not online:
        return
    now = time.time()
    with _info_lock:
        t, cnt = _online.get(slug, (0.0, -1))
    if now - t >= _ONLINE_TTL:
        try:
            d, _r, _e = _get_json(fetcher.session, "/online-users", slug, 10)
            if isinstance(d, dict) and d.get("count") is not None:
                cnt = int(d["count"])
        except Exception as e:
            print(f"[AIMG] 見ている人数を取れません [{slug}]: {e}")
        with _info_lock:
            _online[slug] = (now, cnt)
    if cnt >= 0:
        board.viewers = cnt


# ══════════════════════════════════════════════════════════════════════════════
# 板内検索
# ══════════════════════════════════════════════════════════════════════════════

_SEARCH_OP_LOOKUP_MAX = 30      # スレの No が分からない時に、1回の検索で問い合わせる上限


def uuid_to_no(slug: str, uid: str) -> int:
    """No→UUID の表を逆に引く。無ければ 0"""
    if not uid:
        return 0
    with _ids_lock:
        for k, v in (_ids_load().get(slug) or {}).items():
            if v == uid:
                try:
                    return int(k)
                except ValueError:
                    return 0
    return 0


def _op_no_of(fetcher, slug: str, uid: str) -> int:
    """スレの最初の100件の束を引いて、スレ本文（seq 0）の No を知る"""
    try:
        data, _r, _e = _get_json(fetcher.session, f"/threads/{uid}/chunks/0", slug, 20)
        # 束は投稿の配列で返る（念のため {"posts": [...]} の形も読む）
        items = data if isinstance(data, list) else (data or {}).get("posts") or []
        for p in items:
            if not isinstance(p, dict):
                continue
            if int(p.get("seq") if p.get("seq") is not None else -1) == 0:
                no = _post_no(p)
                if no:
                    remember_ids(slug, [(no, uid)])
                return no
    except Exception as e:
        print(f"[AIMG] 検索: スレの No を引けません {uid}: {e}")
    return 0


def _search_com_html(body: str) -> str:
    """ふたばの検索結果の com と同じ形（<br> 区切り・引用は緑）"""
    b = body_to_blockquote(body)
    return b[len("<blockquote>"):-len("</blockquote>")]


def search_board(fetcher, board, keyword: str, scope: str = "all"):
    """FutabaFetcher.search_board と同じ約束で SearchResult を返す（GET /search）。
    あいもげの検索は板の公開投稿を新しい順に返す。返信は「どのスレのレスか」を
    スレの UUID で返すので、2BP のスレの No（スレ本文の No）に引き直す。"""
    from futaba2b_models import SearchResult, SearchHit
    kw = (keyword or "").strip()
    slug = slug_of(board.base_url)
    res = SearchResult(keyword=kw, board_url=board.base_url, source="aimg")
    if not kw:
        res.error = "検索する語を入れてください"
        return res
    if len(kw) > 100:
        res.error = "検索する語が長すぎます（あいもげは100字まで）"
        return res
    mix = is_mix(slug)
    params = {"q": kw, "scope": scope}
    if mix:
        params["b"] = ",".join(mix_slugs())     # 総合: 全板をまとめて（GET /search-mix）
    try:
        data, r, err = _get_json(fetcher.session, "/search-mix" if mix else "/search",
                                 "" if mix else slug, fetcher.timeout, params=params)
    except Exception as e:
        res.error = f"接続エラー: {e}"
        return res
    if data is None:
        res.error = err or "検索に失敗しました"
        return res
    try:
        res.server_now = datetime.datetime.fromtimestamp(
            _server_now(r), _JST).strftime("%H:%M:%S")
    except Exception:
        pass
    posts = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
    if mix:
        posts = [p for p in posts if p.get("b") and p.get("b") != MIX_SLUG]
    _ps = (lambda p: p.get("b")) if mix else (lambda p: slug)     # その投稿の板
    # スレの UUID → スレ本文の No
    op_no: dict = {}
    for p in posts:
        if p.get("seq") == 0 and _post_no(p):
            op_no[p.get("threadId")] = _post_no(p)
            remember_ids(_ps(p), [(_post_no(p), p.get("threadId"))])
    asked = 0
    unknown = 0
    for p in posts:
        tid = p.get("threadId") or ""
        no = _post_no(p)
        rs = _ps(p)
        if not no or not tid:
            continue
        if tid not in op_no:
            n = uuid_to_no(rs, tid)
            if not n and asked < _SEARCH_OP_LOOKUP_MAX:
                asked += 1
                n = _op_no_of(fetcher, rs, tid)
            op_no[tid] = n
        tno = op_no.get(tid) or 0
        if not tno:
            unknown += 1
            continue
        body = p.get("body") or ""
        a = _first_attachment(p)
        img = th = name = ""
        tw = thh = 0
        if a and a.get("originalUrl"):
            img = to_virtual_image(a["originalUrl"], rs, "src")
            th = to_virtual_image(a.get("thumbnailUrl") or a["originalUrl"], rs, "thumb")
            name = img.rsplit("/", 1)[-1].split("?", 1)[0]
            tw, thh = _fit(a.get("width"), a.get("height"), _RES_THUMB_MAX)
        res.hits.append(SearchHit(
            no=no,
            resto=0 if no == tno else tno,
            datetime_str=futaba_datetime(p.get("createdAt", "")),
            email="sage" if p.get("sage") else "",
            subject=f"［{board_name(rs)}］" if mix else "",
            comment_html=_search_com_html(body),
            comment_text=body,
            image_url=img, thumb_url=th, image_name=name,
            thumb_w=tw, thumb_h=thh,
            board_base=base_url(rs) if mix else "",
        ))
    if unknown:
        print(f"[AIMG] 検索: どのスレか分からないレス {unknown}件は出していません")
    res.hits.sort(key=lambda h: h.no)
    print(f"[AIMG] 検索 [{slug}] {kw!r} → {len(res.hits)}件（問い合わせ {asked}）")
    return res


ARCHIVE_LIMIT = 30              # 過去ログを1回に出す数（スレの No を1つずつ引くので多くしない）


def search_archive(fetcher, board, keyword: str = "", page: int = 1):
    """あいもげの過去ログ（GET /archive/{slug}）→ SearchResult（source="aimg_archive"）。
    語が空なら、新しく過去ログへ入った順に出す。語はスレ本文だけを探す。
    一覧にはスレ本文の No が無いので、知らないスレは最初の束を引いて No を知る。"""
    from futaba2b_models import SearchResult, SearchHit
    from concurrent.futures import ThreadPoolExecutor
    kw = (keyword or "").strip()
    slug = slug_of(board.base_url)
    res = SearchResult(keyword=kw, board_url=board.base_url, source="aimg_archive")
    if len(kw) > 100:
        res.error = "検索する語が長すぎます（あいもげは100字まで）"
        return res
    params = {"page": max(1, int(page or 1)), "limit": ARCHIVE_LIMIT}
    if kw:
        params["q"] = kw
        params["scope"] = "op"
    mix = is_mix(slug)
    if mix:
        params["b"] = ",".join(mix_slugs())     # 総合: 全板の過去ログを1つの並びで
    try:
        data, r, err = _get_json(fetcher.session, "/archive-mix" if mix else f"/archive/{slug}",
                                 "" if mix else slug, fetcher.timeout, params=params)
    except Exception as e:
        res.error = f"接続エラー: {e}"
        return res
    if data is None:
        res.error = err or "過去ログを取れませんでした"
        return res
    try:
        res.server_now = datetime.datetime.fromtimestamp(
            _server_now(r), _JST).strftime("%H:%M:%S")
    except Exception:
        pass
    pg = data.get("pagination") or {}
    try:
        res.scanned = int(pg.get("total") or 0)   # 全部で何スレか
    except (TypeError, ValueError):
        res.scanned = 0
    # 何ページ目か（板内検索の「前の30件・次の30件」で使う）
    try:
        res.page = max(1, int(pg.get("page") or params["page"]))
        res.total_pages = max(res.page, int(pg.get("totalPages") or 0))
    except (TypeError, ValueError):
        res.page, res.total_pages = params["page"], params["page"]
    threads = [t for t in (data.get("threads") or []) if isinstance(t, dict) and t.get("threadId")]
    if mix:
        threads = [t for t in threads if t.get("b") and t.get("b") != MIX_SLUG]
    tslug = {t["threadId"]: (t.get("b") if mix else slug) for t in threads}   # スレの板
    nos = {u: uuid_to_no(rs, u) for u, rs in tslug.items()}
    todo = [u for u, n in nos.items() if not n]
    if todo:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for u, n in zip(todo, ex.map(lambda u: _op_no_of(fetcher, tslug[u], u), todo)):
                nos[u] = n
    unknown = 0
    for t in threads:
        no = nos.get(t["threadId"]) or 0
        if not no:
            unknown += 1
            continue
        rs = tslug[t["threadId"]]
        th = to_virtual_image(t["thumbnailUrl"], rs, "thumb") if t.get("thumbnailUrl") else ""
        tags = [str(g.get("name")) for g in (t.get("tags") or [])
                if isinstance(g, dict) and isinstance(g.get("name"), str)]
        arc = _parse_iso(t.get("archivedAt", ""))
        sub = (f"［{board_name(rs)}］" if mix else "") + f"レス{int(t.get('replyCount') or 0)}件"
        if arc is not None:
            sub += f"・{arc.astimezone(_JST):%m/%d %H:%M}に過去ログへ"
        if tags:
            sub += "　" + " ".join(f"［{x}］" for x in tags)
        body = t.get("opExcerpt") or ""
        res.hits.append(SearchHit(
            no=no, resto=0,
            datetime_str=futaba_datetime(t.get("archivedAt", "")),
            subject=sub,
            comment_html=_search_com_html(body),
            comment_text=body,
            image_url=th, thumb_url=th,
            image_name=th.rsplit("/", 1)[-1] if th else "",
            board_base=base_url(rs) if mix else "",
        ))
    if unknown:
        print(f"[AIMG] 過去ログ: No の分からないスレ {unknown}件は出していません")
    print(f"[AIMG] 過去ログ [{slug}] {kw!r} p{params['page']} → {len(res.hits)}件 / 全{res.scanned}"
          f"（問い合わせ {len(todo)}）")
    return res


_IMG_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp")


def save_archive_images(fetcher, board, no: int, folder: str, progress=None) -> tuple:
    """過去ログのスレの画像を、あいもげが配っている ZIP でまとめて取り、folder に置く。
    (成功したか, 文)。同じ名前のファイルがあれば飛ばす（上書きしない）。動画は ZIP に入らない。"""
    import os
    import tempfile
    import zipfile
    slug = slug_of(board.base_url)
    uid = _resolve_uuid(fetcher, slug, int(no))
    if not uid:
        return False, "このスレがあいもげのどのスレか分かりません"
    url = f"{API}/archive/{slug}/threads/{uid}/images.zip"
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as e:
        return False, f"フォルダを作れません: {e}"
    tmp = None
    try:
        r = fetcher.session.get(url, headers=api_headers(slug), params={"apiVersion": API_VER},
                                timeout=(15, 300), stream=True)
        if r.status_code != 200:
            return False, f"ZIP を取れませんでした（{_err_text(r)}）"
        fd, tmp = tempfile.mkstemp(suffix=".zip")
        got = 0
        with os.fdopen(fd, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                if chunk:
                    f.write(chunk)
                    got += len(chunk)
                    if progress:
                        progress(got)
        ok = skip = 0
        with zipfile.ZipFile(tmp) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                # 置き場所は名前だけ使う（ZIP の中のフォルダ・「..」は使わない）
                name = os.path.basename(info.filename.replace("\\", "/"))
                if not name or not name.lower().endswith(_IMG_EXTS):
                    continue
                dest = os.path.join(folder, name)
                if os.path.exists(dest):
                    skip += 1
                    continue
                with z.open(info) as src, open(dest, "wb") as out:
                    while True:
                        b = src.read(1 << 16)
                        if not b:
                            break
                        out.write(b)
                ok += 1
        print(f"[AIMG] 過去ログの画像 ZIP [{slug} No.{no}] {got // 1024}KB → {ok}件保存・{skip}件は既にある")
        msg = f"{ok}件保存しました" + (f"（同じ名前があった{skip}件は飛ばしました）" if skip else "")
        return True, msg
    except zipfile.BadZipFile:
        return False, "ZIP が壊れていました"
    except Exception as e:
        return False, f"保存できませんでした: {type(e).__name__}: {e}"
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def fetch_raw_thread_html(fetcher, board, no: int) -> Optional[str]:
    """ログ保存用: スレを取り直して、キャッシュの htm（ふたばの形）を返す"""
    slug = slug_of(board.base_url)
    try:
        fetch_thread(fetcher, board, no)
    except Exception as e:
        print(f"[AIMG] fetch_raw_thread_html error: {e}")
    return fetcher._load_thread_cache(thread_url(slug, no))


def resolve_web_thread(fetcher, url: str) -> str:
    """あいもげのサイトのスレの URL → 2BP の中のスレの URL（取れなければ ""）"""
    slug, uid = parse_web_thread_url(url)
    if not uid:
        return ""
    try:
        data, _r, err = _get_viewer(fetcher, f"/thread/{uid}", slug, fetcher.timeout)
    except Exception as e:
        print(f"[AIMG] スレを開けません {url}: {e}")
        return ""
    if not data:
        print(f"[AIMG] スレを開けません {url}: {err}")
        return ""
    op = next((p for p in data.get("posts") or [] if int(p.get("seq") or 0) == 0), None)
    no = _post_no(op or {})
    if not no:
        return ""
    remember_ids(slug, [(no, uid)])
    return thread_url(slug, no)
