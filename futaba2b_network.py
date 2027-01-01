#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""futaba2b_network.py  ─  HTTP通信・HTML解析・画像キャッシュ"""

from __future__ import annotations
import datetime, gc, hashlib, json, re, sys, threading, time, traceback, urllib.parse, zlib
try:
    import psutil as _psutil
except ImportError:
    _psutil = None
    print('[MEM] psutil not installed. Run: pip install psutil')

try:
    import lxml  # noqa: F401
    _BS4_PARSER = "lxml"
except ImportError:
    _BS4_PARSER = "html.parser"

# BeautifulSoup の再帰スタックをデフォルト(1000)から拡張
if sys.getrecursionlimit() < 5000:
    sys.setrecursionlimit(5000)

# 大容量HTML（200KB超）のパースを同時1スレッドに制限するセマフォ
# 448KB スレを複数並行パースするとメモリが 600MB 超になりOSにkillされるため
_large_parse_sem = threading.Semaphore(1)


def _update_board_max_no(settings, board_base_url: str, no: int, source: str) -> None:
    """板別 global_max_no_by_board を更新（板をまたいだ汚染を防止）
    通常は単調増加。ただし保存値との差が著しく大きい場合は異常値とみなしてスキップする。
    """
    d = settings.global_max_no_by_board
    prev = d.get(board_base_url, 0)
    _RESET_THRESHOLD = 1_000_000  # この差を超えたら異常値とみなす
    if no > prev:
        if prev > 0 and (no - prev) > _RESET_THRESHOLD:
            # 急増しすぎ（広告URLや別ページのNoが混入した可能性）→ スキップ
            print(f'[o] {source}: 異常増加スキップ {prev} → {no} (差={no-prev})')
            return
        d[board_base_url] = no
        print(f'[o] {source}: {prev} → {no} (+{no-prev})')
    elif prev > no and (prev - no) > _RESET_THRESHOLD:
        # 保存値が異常に大きい（レスNoなどが混入した可能性）→ 強制リセット
        d[board_base_url] = no
        print(f'[o] {source}: 異常値リセット {prev} → {no} (差={prev-no})')
    else:
        print(f'[o] {source}: {no} <= {prev} (変化なし)')
from pathlib import Path
from typing import Callable, Optional

import requests
from requests.adapters import HTTPAdapter
try:
    from urllib3.util.retry import Retry
except ImportError:  # 古い requests 同梱の urllib3
    from requests.packages.urllib3.util.retry import Retry
from bs4 import BeautifulSoup, NavigableString, Comment


def _html_to_text(com_html: str) -> str:
    """mode=json / 検索モードが返す com（HTML断片）をプレーンテキストにする。
    改行になるのは <br> だけ。タグを外してから実体参照を戻す（順序を逆に
    すると、エスケープされた < > をタグと誤認して消してしまう）。"""
    import html as _html
    txt = re.sub(r"<br\s*/?>", "\n", com_html or "", flags=re.I)
    return _html.unescape(re.sub(r"<[^>]+>", "", txt)).strip()


def _blockquote_text(bq) -> str:
    """blockquote から本文のテキストを取り出す。改行にするのは <br> だけ。

    get_text(separator="\\n") は文字ノードの境目すべてに改行を入れるため、
    行の途中にリンクや <font> があると1行が複数行に割れてしまう。
    とくに「>https://…」のような引用行は、ふたば側で「>」とリンクが別の
    ノードになるので「>」だけの行とURLの行に分かれ、そのレスを引用すると
    「>>」が単独の行として入ってしまっていた。"""
    if bq is None:
        return ""
    parts = []
    for el in bq.descendants:
        if isinstance(el, Comment):
            continue
        if isinstance(el, NavigableString):
            parts.append(str(el))
        elif getattr(el, "name", "") == "br":
            parts.append("\n")
    return "".join(parts)


# ── レス毎パース用の事前コンパイル済みパターン（_parse_res_node / _parse_op）──
_THUMB_SRC_RE = re.compile(r"/thumb/")
_SRC_HREF_RE  = re.compile(r"/src/")
_RES_NO_RE    = re.compile(r"No\.(\d+)")
_TRIP_RE      = re.compile(r"[!◆★☆].+")
_SODANE_RE    = re.compile(r"そうだねx(\d+)")
# 生htm冒頭からOPのサムネイルURLを拾う（履歴表示で落ちたスレのサムネ復元用）
# ふたばのスレHTMLは <img src='/b/thumb/xxxs.jpg' …> とシングルクォート。
# ダブルクォートだけを見ていたため実データでは1件も拾えていなかった
# （実測: 実キャッシュ200件中 0件 → 200件）。引用符なしにも備える。
_OP_THUMB_SRC_RE = re.compile(
    r"""<img[^>]+src=(["']?)([^"'\s>]*/thumb/[^"'\s>]+)\1""", re.I)
_FSIZE_RE     = re.compile(r"[\-\(](\d+)\s*B")
# 直前が英数字でも拾えるようにする（\b だと "…08:25:24ID:xxxx" のように
# 区切りが失われた文字列で境界が成立せずマッチしなかった）
_RES_ID_RE    = re.compile(r"ID:(\S+)")
_RES_IP_RE    = re.compile(r"IP:(\S+)")


# 前の版（〜v0.9.550）は、mode=json の id の欄（「ID:xxxxxxxx」「IP:…」）を接頭辞ごと
# id_str に入れていた。そのレスを保存ログへ書き足すと、日時欄が「… ID:ID:xxxxxxxx」
# 「… ID:IP:…」になる。読む時に余分な「ID:」を落とす。
_DUP_IDIP_RE  = re.compile(r"ID:(?=I[DP]:)")


def _split_idip(text) -> tuple:
    """日時欄の文字から (整えた文字, id_str, ip_str) を取り出す。

    htm の日時欄は「26/07/19(日)08:25:24 ID:xxxxxxxx」「… IP:192.0.*(example.ne.jp)」
    の形で、ID / IP は日時の後ろに付く（無いレスは日時だけ）。id_str / ip_str は
    接頭辞（ID: / IP:）を外した中身。htm と mode=json で読み方が食い違わないよう、
    どちらもここを通す。"""
    text = _DUP_IDIP_RE.sub("", str(text or ""))
    id_m = _RES_ID_RE.search(text)
    ip_m = _RES_IP_RE.search(text)
    return text, (id_m.group(1) if id_m else ""), (ip_m.group(1) if ip_m else "")


def _json_idip(now: str, raw_id, raw_ip="") -> tuple:
    """mode=json の now（日時）と id の欄から (datetime_str, id_str, ip_str) を作る。

    id の欄には、htm で日時の後ろに出るのと同じ文字（「ID:xxxxxxxx」か
    「IP:192.0.*(example.ne.jp)」。無いレスは空）がそのまま入ってくる（自動更新で
    保存された差分で確認。ip という欄には入ってこない）。htm の日時欄と同じ
    「日時＋空白＋id」の形にして、htm と同じ読み方をする。

    以前は id の欄をそのまま id_str に入れていたため、自動更新で届いたレスだけ
    画面に「ID:ID:xxxxxxxx」と出て、同じ ID の数にも入らず、その ID を NG にしても
    htm で読んだ同じ ID のレスに当たらなかった。"""
    raw = str(raw_id or "").strip()
    ip0 = str(raw_ip or "")
    if not raw:
        return now, "", ip0
    dts, id_str, ip_str = _split_idip(f"{now} {raw}".strip())
    if not id_str and not ip_str:
        # ID: も IP: も付いていない知らない形は、今まで通り id として持つ
        return now, raw, ip0
    return dts, id_str, (ip_str or ip0)


def _fix_saved_res_idip(res) -> None:
    """前の版（〜v0.9.550）が保存した差分（.diff.json）のレスを、今の形に直す。
    id_str が「ID:xxxxxxxx」「IP:…」のままで、日時にはそれが付いていない。"""
    raw = str(getattr(res, "id_str", "") or "")
    if raw.startswith(("ID:", "IP:")):
        res.datetime_str, res.id_str, res.ip_str = _json_idip(
            str(res.datetime_str or ""), raw, getattr(res, "ip_str", ""))


from futaba2b_const import UA, BBSMENU_URL, FUTABA_ERROR_PATTERNS, SEC_CH_UA, SEC_CH_UA_MOBILE, SEC_CH_UA_PLATFORM
import futaba2b_aimg as _aimg   # あいもげ（nijiurachan.net）の板はこちらで扱う
import futaba2b_aimg_post as _aimg_post
from futaba2b_models import (
    BoardCategory, BoardInfo, CatalogEntry, ResData, ThreadData,
    SearchHit, SearchResult,
)

BBSMENU_CACHE   = Path("data/log/bbsmenu_cache.html")
THREAD_CACHE_DIR = Path("data/log")   # スレキャッシュ保存先
IMAGE_CACHE_DIR  = Path("data/img")   # 画像キャッシュ保存先
# スレッド履歴用のOPサムネ保管庫。data/img は保持日数(既定7日)で自動削除される
# ため、履歴のサムネがすぐ表示できなくなる。ここは自動削除の対象外にし、
# 履歴から外れたスレのぶんだけを掃除する（履歴の保持件数で自然に頭打ちになる）。
HISTORY_THUMB_DIR = Path("data/histthumb")
import os as _os
VIDEO_CACHE_DIR  = Path(              # 動画キャッシュ保存先（app_qt と同一パス）
    _os.environ.get("LOCALAPPDATA", _os.path.expanduser("~"))
) / "2BP" / "video_cache"
IMAGE_CACHE_MAX  = 120                # メモリキャッシュ最大件数（上限・副次）
IMAGE_CACHE_MAX_BYTES = 48 * 1024 * 1024  # メモリキャッシュ最大バイト数（主・48MB）
COOKIES_FILE   = Path("futaba2b_cookies.json")  # セッションクッキー永続化

# ── 日時欄の <!--AnimationGIF--> ────────────────────────────────────────────
# ふたばは、アニメーションGIFを貼ったレスの日時のすぐ後ろに
# <!--AnimationGIF--> を入れる。HTMLでは注釈なので画面に出ないが、
# JSON(mode=json)の now にはそのまま入っていて、自動更新で足したレスの
# 日時に「<!--AnimationGIF-->」と出ていた。日時からは取り除き、
# 「アニメGIFである」という情報だけ ResData.is_anime_gif に移す。
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_ANIME_GIF_MARK = "AnimationGIF"


def _clean_datetime_str(s: str) -> str:
    """日時欄からHTMLの注釈（<!--AnimationGIF--> など）を取り除く"""
    return _HTML_COMMENT_RE.sub("", str(s or "")).strip()


# ── サーバー側の一時エラー ──────────────────────────────────────────────────
# ふたばの中継サーバーは、混んでいる時などに 502 Proxy Error を返す事がある。
# 少し待って取り直すと取れる事が多いので、スレの取得(GET)ではこの3つだけ
# 取り直す。投稿(POST)は取り直さない（二重投稿になる恐れがあるため）。
_TRANSIENT_STATUS = (502, 503, 504)
_TRANSIENT_WAITS = (1.0, 2.0)   # 1回目の取り直しまで1秒、2回目まで2秒


def is_temporary_server_error(err: str) -> bool:
    """エラー文字列（'502 Proxy Error' など）が、サーバー側の一時エラー(5xx)か。
    404（スレが無い）や接続エラーは含めない。"""
    w = str(err or "").split()
    return bool(w) and w[0].isdigit() and 500 <= int(w[0]) <= 599


def cleanup_image_cache(max_days: int = 7) -> tuple[int, int]:
    """画像キャッシュから max_days 日より古いファイルを削除する。
    max_days==0 の場合は何もしない。
    Returns: (削除ファイル数, 削除バイト数)
    """
    if max_days <= 0 or not IMAGE_CACHE_DIR.exists():
        return 0, 0
    import time
    cutoff = time.time() - max_days * 86400
    deleted_count = 0
    deleted_bytes = 0
    for f in IMAGE_CACHE_DIR.rglob("*"):
        if not f.is_file():
            continue
        try:
            st = f.stat()
            if st.st_mtime < cutoff:
                sz = st.st_size
                f.unlink()
                deleted_count += 1
                deleted_bytes += sz
        except OSError:
            pass
    # 空ディレクトリを削除
    for d in sorted(IMAGE_CACHE_DIR.rglob("*"), reverse=True):
        if d.is_dir():
            try:
                d.rmdir()  # 空でなければ例外
            except OSError:
                pass
    return deleted_count, deleted_bytes


def cleanup_cache_dir(cache_dir, max_days: int = 0,
                      max_bytes: int = 0, keep=None) -> tuple[int, int]:
    """キャッシュディレクトリをクリーンアップする汎用関数。

    max_days  > 0: max_days日より古いファイルを削除
    max_bytes > 0: 日数削除後も合計がmax_bytesを超える場合、
                   古い順（mtime昇順=LRU）に超過分を削除
    両方0なら何もしない。
    keep: 消さないファイルのパス（開いたままの画像タブが見せているもの等）。
          容量の勘定には入れるが削除対象からは外す。
    Returns: (削除ファイル数, 削除バイト数)
    """
    from pathlib import Path
    cache_dir = Path(cache_dir)
    if (max_days <= 0 and max_bytes <= 0) or not cache_dir.exists():
        return 0, 0
    import time
    keep_set = set()
    for p in (keep or ()):
        try:
            keep_set.add(_os.path.normcase(_os.path.abspath(str(p))))
        except Exception:
            pass
    deleted_count = 0
    deleted_bytes = 0
    files: list[tuple[float, int, Path]] = []   # (mtime, size, path)
    kept: list[tuple[float, int, Path]] = []    # 残すぶん（容量の勘定だけに使う）
    for f in cache_dir.rglob("*"):
        if not f.is_file():
            continue
        try:
            st = f.stat()
            if keep_set and _os.path.normcase(_os.path.abspath(str(f))) in keep_set:
                kept.append((st.st_mtime, st.st_size, f))
                continue
            files.append((st.st_mtime, st.st_size, f))
        except OSError:
            pass

    # ① 日数超過分を削除
    if max_days > 0:
        cutoff = time.time() - max_days * 86400
        remain = []
        for mtime, size, f in files:
            if mtime < cutoff:
                try:
                    f.unlink()
                    deleted_count += 1
                    deleted_bytes += size
                except OSError:
                    remain.append((mtime, size, f))
            else:
                remain.append((mtime, size, f))
        files = remain

    # ② サイズ上限超過分を古い順に削除（LRU）
    if max_bytes > 0:
        total = sum(sz for _, sz, _ in files) + sum(sz for _, sz, _ in kept)
        if total > max_bytes:
            files.sort(key=lambda t: t[0])   # mtime昇順
            for mtime, size, f in files:
                if total <= max_bytes:
                    break
                try:
                    f.unlink()
                    total -= size
                    deleted_count += 1
                    deleted_bytes += size
                except OSError:
                    pass

    # ③ 空ディレクトリを削除
    for d in sorted(cache_dir.rglob("*"), reverse=True):
        if d.is_dir():
            try:
                d.rmdir()  # 空でなければ例外
            except OSError:
                pass
    return deleted_count, deleted_bytes


def purge_cache_dir(cache_dir, before_ts: float = 0.0,
                    dry_run: bool = False) -> tuple[int, int]:
    """キャッシュを手で片付ける用。保持日数の設定とは関係なく消す。

    before_ts > 0: その時刻より古いファイルだけを対象にする
    before_ts = 0: 全部
    dry_run=True なら数えるだけで消さない（確認ダイアログの件数表示用）。
    Returns: (対象/削除ファイル数, バイト数)
    """
    from pathlib import Path
    cache_dir = Path(cache_dir)
    if not cache_dir.exists():
        return 0, 0
    count = 0
    total = 0
    for f in cache_dir.rglob("*"):
        if not f.is_file():
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        if before_ts > 0 and st.st_mtime >= before_ts:
            continue
        if dry_run:
            count += 1
            total += st.st_size
            continue
        try:
            f.unlink()
            count += 1
            total += st.st_size
        except OSError:
            pass
    if not dry_run:
        # 空になったディレクトリを片付ける
        for d in sorted(cache_dir.rglob("*"), reverse=True):
            if d.is_dir():
                try:
                    d.rmdir()   # 空でなければ例外
                except OSError:
                    pass
    return count, total


def get_dir_size(cache_dir) -> tuple[int, int]:
    """ディレクトリの合計サイズを返す汎用関数。Returns: (ファイル数, バイト数)"""
    from pathlib import Path
    cache_dir = Path(cache_dir)
    if not cache_dir.exists():
        return 0, 0
    total_files = 0
    total_bytes = 0
    for f in cache_dir.rglob("*"):
        if f.is_file():
            try:
                total_bytes += f.stat().st_size
                total_files += 1
            except OSError:
                pass
    return total_files, total_bytes


def get_cache_size() -> tuple[int, int]:
    """画像キャッシュの合計サイズを返す。Returns: (ファイル数, バイト数)"""
    if not IMAGE_CACHE_DIR.exists():
        return 0, 0
    total_files = 0
    total_bytes = 0
    for f in IMAGE_CACHE_DIR.rglob("*"):
        if f.is_file():
            try:
                total_bytes += f.stat().st_size
                total_files += 1
            except OSError:
                pass
    return total_files, total_bytes


# ── 投稿の通信エラーをログで切り分けるための補助 ──────────────────────────────
# 投稿が「通信が切断されました」になった時、相手（ふたばのサーバーや途中の回線）に
# どう切られたのかを後から見られるようにする。requests の例外は
#   ConnectionError → urllib3 の ProtocolError('Connection aborted.', 元の例外)
# のように何重にも包まれているので、元の例外まで降りて種類を見る。

def _post_error_cause(e: BaseException) -> BaseException:
    """包まれた例外から元の原因を取り出す（取り出せなければ e 自身）"""
    cur = e
    seen: set = set()
    while id(cur) not in seen:
        seen.add(id(cur))
        nxt = getattr(cur, "reason", None)          # urllib3 の MaxRetryError
        if not isinstance(nxt, BaseException):
            nxt = next((a for a in reversed(getattr(cur, "args", ()) or ())
                        if isinstance(a, BaseException)), None)
        if nxt is None:
            nxt = cur.__cause__
        if not isinstance(nxt, BaseException):
            break
        cur = nxt
    return cur


def _post_error_gloss(cause: BaseException) -> str:
    """元の原因を「どちらがどう切ったか」の言葉にする"""
    import http.client as _hc, ssl as _ssl
    if isinstance(cause, _hc.RemoteDisconnected):   # ConnectionResetError の子なので先に見る
        return "相手が返事をせずに接続を閉じた"
    if isinstance(cause, ConnectionResetError):
        return "相手から強制的に切られた"
    if isinstance(cause, ConnectionAbortedError):
        return "このPCの側で接続が中止された"
    if isinstance(cause, BrokenPipeError):
        return "送っている途中で相手に閉じられた"
    if isinstance(cause, TimeoutError) or "timed out" in str(cause).lower():
        return "時間切れ（返事が来ない）"
    if isinstance(cause, _ssl.SSLError):
        return "暗号化の途中で切れた"
    if isinstance(cause, OSError):
        return "つなげなかった"
    return ""


def _post_req_size(req) -> str:
    """送った量（multipart の本体）。分からなければ空"""
    body = getattr(req, "body", None)
    if isinstance(body, (bytes, bytearray)):
        n = len(body)
        return f"送信量={n / 1024:.1f}KB" if n >= 1024 else f"送信量={n}B"
    return ""


def _log_post_failure(e: BaseException, t_send: float) -> None:
    """投稿の通信エラーを1行でログに出す（送り始めて何秒後に・どう切れたか・送った量）"""
    cause = _post_error_cause(e)
    code = getattr(cause, "winerror", None) or getattr(cause, "errno", None)
    kind = type(cause).__name__ + (f"({code})" if code else "")
    when = (f"送り始めて{time.perf_counter() - t_send:.1f}秒後" if t_send else "送る前")
    parts = ("[POST] 通信エラー", when, kind, _post_error_gloss(cause),
             _post_req_size(getattr(e, "request", None)), f"詳細={str(e)[:300]}")
    print("  ".join(p for p in parts if p))


# ── 通信が切れた投稿が載ったかの判断 ──────────────────────────────────────────
# 本文はそのままでは比べられない。ふたばは空白・改行の扱いが送った時と少し違う
# （行末の空白・最後の改行など）ので、空白類は全部取り除いて比べる。
# CP932 に無い字は、ふたばの側で近い字に置き換わる（〜→～ など）ので揃える。
_POST_TEXT_FOLD = str.maketrans({
    "〜": "～",   # 〜 → ～
    "−": "－",   # − → －
    "‖": "∥",   # ‖ → ∥
    "—": "―",   # — → ―
    "¢": "￠", "£": "￡", "¬": "￢",
})


def _norm_post_text(s: str) -> str:
    import html as _html
    s = _html.unescape(s or "").translate(_POST_TEXT_FOLD)
    return re.sub(r"\s+", "", s)


def judge_posted_res(res_list, after_no: int, comment: str, email: str,
                     has_image: bool, image_bytes: int) -> tuple[str, int]:
    """通信が切れた投稿が載ったかを、読み直したレスから判断する。

    after_no（投稿の直前に見えていた、いちばん新しいレス番号）より後ろだけを見る。
      found   : 自分の投稿と言える。画像つきは画像の大きさ（ふたばは送ったファイルを
                そのまま置き、バイト数を出す）と本文、本文だけの投稿は本文と
                メール欄が合うもの。合うのが1件だけの時
      similar : 似たレスがある（自分のものか言い切れない）
      absent  : それらしいレスが無い
    absent の時は「再投稿して大丈夫」と知らせるので、少しでも似ていれば similar に倒す。"""
    from difflib import SequenceMatcher
    a = _norm_post_text(comment)
    strong: list[int] = []
    weak: list[int] = []
    for r in res_list:
        if r.no <= after_no or r.is_op:
            continue
        b = re.sub(r"^\[[^\]]*\]", "", _norm_post_text(r.comment_text))   # 先頭の [IP] 等
        r_img = bool(r.image_url or r.image_name or r.file_size_bytes)
        size_eq = bool(has_image and image_bytes and r.file_size_bytes == image_bytes)
        text_eq = (a == b)
        ratio = SequenceMatcher(None, a, b).ratio() if (a and b) else 0.0
        if has_image:
            if size_eq and (not a or text_eq or ratio >= 0.9):
                strong.append(r.no)
                continue
        elif (a and text_eq and not r_img
              and _norm_post_text(r.email) == _norm_post_text(email)):
            strong.append(r.no)
            continue
        contains = len(a) >= 4 and len(b) >= 4 and (a in b or b in a)
        if size_eq or text_eq or contains or (len(a) >= 6 and ratio >= 0.6):
            weak.append(r.no)
    if len(strong) == 1:
        return "found", strong[0]
    if strong or weak:
        return "similar", (strong or weak)[0]
    return "absent", 0


class _AimgImageAdapter(HTTPAdapter):
    """あいもげの画像の仮の住所を、送る直前に本当の置き場（storage）へ差し替える。
    画像でない物（板・スレの仮の住所）はそのまま通す。置き場は別の所なので、
    nijiurachan.net 向けの Cookie・Referer・Origin は付けない。"""

    def send(self, request, **kw):
        try:
            if _aimg.is_aimg_image(request.url):
                request.url = _aimg.real_image_url(request.url)
                for _h in ("Cookie", "Referer", "Origin"):
                    request.headers.pop(_h, None)
                if "Sec-Fetch-Site" in request.headers:
                    request.headers["Sec-Fetch-Site"] = "cross-site"
        except Exception:
            pass
        return super().send(request, **kw)


_ACCEPT_ENCODING = None


def _accept_encoding() -> str:
    """送る Accept-Encoding。br（Brotli）は、ほどく部品（brotli / brotlicffi）がある時だけ頼む。

    部品が無いのに br を頼むと、br で返すサーバー（あいもげの API・Cloudflare）の応答を
    requests がほどけず、圧縮されたままの中身を受け取る。あいもげは板の一覧もカタログも
    「応答を読めません: Expecting value」になって何も出なかった（2026-11-27、サブ機の
    Python 3.14 には brotli が入っていなかった）。ふたばは br で返さないので気づかなかった"""
    global _ACCEPT_ENCODING
    if _ACCEPT_ENCODING is None:
        _br = False
        for _m in ("brotli", "brotlicffi"):
            try:
                __import__(_m)
                _br = True
                break
            except Exception:
                pass
        _ACCEPT_ENCODING = "gzip, deflate, br" if _br else "gzip, deflate"
        if not _br:
            print("[NET] Brotli の部品（brotli）が無いので、br 圧縮は頼みません（gzip で受け取ります）")
    return _ACCEPT_ENCODING


class FutabaFetcher:
    """
    ふたばへのHTTP通信とHTML解析を一手に担う。
    表示はブラウザが行うため、このクラスは主に:
      - 板一覧 (bbsmenu) の取得・パース
      - 投稿 (POST)
      - スレッド履歴用のメタ情報取得
    に使用する。
    """

    def __init__(self, settings=None) -> None:
        self._settings = settings
        self.session = requests.Session()
        # keep-alive の使い回し接続をサーバー/上流が先に閉じていると、送信時に
        # RemoteDisconnected('Remote end closed connection without response')
        # → ConnectionError('Connection aborted.') になり「通信エラー」表示になる。
        # urllib3 の Retry で透過的に張り直す。
        #   read=2: 応答受信中に切断された場合も再試行（stale-conn の実体はここ）
        #   allowed_methods=既定(冪等メソッドのみ): GET/HEAD 等は再試行、POST は再試行
        #     しない（POST 二重送信・投稿重複を避けるため）
        #   connect=2: 接続確立段階の失敗も再試行
        #   backoff_factor: 0.3s → 0.6s と待って再試行
        _retry = Retry(total=2, connect=2, read=2, redirect=0, status=0,
                       backoff_factor=0.3,
                       raise_on_status=False, raise_on_redirect=False)
        _adapter = HTTPAdapter(max_retries=_retry)
        self.session.mount("https://", _adapter)
        self.session.mount("http://", _adapter)
        # あいもげの画像は、2BP の中では nijiurachan.net/b/{slug}/src|thumb/… という仮の
        # 住所で持っている（そこには実物が無い）。画像タブの保存・動画・一括保存など、
        # この session で直に取りにいく所はどこでも、送る直前に本当の置き場へ差し替える
        _aimg_adapter = _AimgImageAdapter(max_retries=Retry(
            total=2, connect=2, read=2, redirect=0, status=0, backoff_factor=0.3,
            raise_on_status=False, raise_on_redirect=False))
        self.session.mount("https://nijiurachan.net/b/", _aimg_adapter)
        self.session.mount("https://www.nijiurachan.net/b/", _aimg_adapter)
        self._img_cache: dict[str, bytes] = {}  # url→bytes メモリキャッシュ
        self._img_cache_bytes: int = 0          # _img_cache の合計バイト数（上限管理用）
        self._prefetch_seen: set[str] = set()   # 先読み済み/投入済みURL（重複投入防止）
        self._prefetch_pool = None              # 本画像先読み用の小プール（遅延生成）
        self._prefetch_cancel: dict = {}        # group(スレURL)→Event（タブ閉じ時の一括中断）
        self._soon_pool = None                  # 新着の画像をNGで調べるための小プール（遅延生成）
        self.image_saved = None                 # 元の画像を控えに置いた直後に呼ぶ（裏のスレッドから url）
        import threading as _threading
        # いまディスクへ取り込み中の元の画像（url→Event）。先読みと画面の表示が
        # 同じ画像を同時に取りに行かないよう、後から来た方は終わるのを待つ
        self._dl_lock = _threading.Lock()
        self._dl_busy: dict = {}
        self._sd_lock = _threading.Lock()       # そうだね数の控え（.sd.json）の読み書き
        self._sd_saved: dict = {}               # スレURL→最後に控えたそうだね数 {No: 数}
        # CURL と同一のヘッダーセット (Edge 148)
        self.session.headers.update({
            "User-Agent":          UA,
            "sec-ch-ua":           SEC_CH_UA,
            "sec-ch-ua-mobile":    SEC_CH_UA_MOBILE,
            "sec-ch-ua-platform":  SEC_CH_UA_PLATFORM,
            "Accept":              "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language":     "ja,en;q=0.9,en-GB;q=0.8,en-US;q=0.7",
            "Accept-Encoding":     _accept_encoding(),
            "Upgrade-Insecure-Requests": "1",
        })
        self.timeout = 60   # タイムアウト固定60秒
        # 前回セッションのクッキーを復元 (ブラウザと同様の信頼関係を維持)
        self._load_cookies()

    def _get_cookie(self, name: str, default: str = "") -> str:
        """
        同名クッキーが複数ドメインに存在しても安全に取得する。
        requests の session.cookies.get() は CookieConflictError を出すため
        このメソッドを代わりに使用する。
        """
        return next(
            (c.value for c in self.session.cookies if c.name == name),
            default,
        )


    def get_cxyl(self) -> str:
        """cxyl クッキーを返す (例: \"14x6x6x0x0\")\n        cols x rows x chars x text_pos x img_size"""
        return self._get_cookie("cxyl", "14x6x6x0x0")

    # cxyl カラム数テーブル: cx インデックス → 実際の列数
    _CX_VALS = [4, 6, 8, 10, 14, 18, 22, 28, 36]

    def _clear_cxyl_cookies(self) -> None:
        """セッション内の cxyl cookie を全ドメイン/パスから除去する。
        大取得時のドメイン競合（.2chan.net と板ドメインの併存）を解消するため。"""
        jar = self.session.cookies
        for c in list(jar):
            if c.name == "cxyl":
                try:
                    jar.clear(c.domain, c.path, c.name)
                except Exception:
                    pass

    def set_cxyl_cookie(self, cxyl: str, board_domain: str = "") -> None:
        """cxyl 設定をセッションクッキーに上書きする。
        board_domain を指定すると板固有ドメイン（例: may.2chan.net）のみ更新。
        未指定の場合は .2chan.net 全体に設定（初期化用）。"""
        if board_domain:
            # 板固有ドメイン（例: may.2chan.net）と先頭ドットあり両方に設定
            for d in (board_domain, "." + board_domain.lstrip(".")):
                self.session.cookies.set("cxyl", cxyl, domain=d)
        else:
            for domain in (".2chan.net", "2chan.net"):
                self.session.cookies.set("cxyl", cxyl, domain=domain)

    def post_catset(self, board: "BoardInfo", settings) -> bool:
        """
        カタログ設定を futaba.php?mode=catset に POST してサーバー側 cxyl を更新する。
        サーバーが返す Set-Cookie（値の正規化・丸め）は無視し、
        ユーザー設定値を強制的にセッションクッキーに上書きする。
        """
        if _aimg.is_aimg_board(board):
            return True     # あいもげにはカタログの設定を送る先が無い
        try:
            cx = getattr(settings, "cat_cols",  14)
            cy = getattr(settings, "cat_rows",   6)
            cl = getattr(settings, "cat_chars",  4)
            _pos_map = {"下": 0, "右": 1, "0:下": 0, "1:右": 1, "左": 0, "上": 0}
            cm = _pos_map.get(getattr(settings, "cat_text_pos", "下"), 0)
            _img_map = {"小": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "大": 6,
                        "0:小": 0, "1:中": 2, "2:大": 6}
            ci = _img_map.get(getattr(settings, "cat_img_size_str", "小"), 0)

            # 板固有ドメイン（例: may.2chan.net）
            import urllib.parse as _up
            _bd = _up.urlparse(board.base_url).hostname or ""

            catset_url = board.base_url + "futaba.php?mode=catset"
            data = {"mode": "catset", "cx": str(cx), "cy": str(cy),
                    "cl": str(cl), "cm": str(cm), "ci": str(ci), "vh": "on"}
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": catset_url,
            }
            print(f"[Catset] POST {_bd} → {data}")
            r = self.session.post(catset_url, data=data,
                                  headers=headers, timeout=self.timeout)
            print(f"[Catset] response status={r.status_code}  "
                  f"Set-Cookie cxyl={r.cookies.get('cxyl', '(none)')}")
            if r.ok:
                forced_cxyl = f"{cx}x{cy}x{cl}x{cm}x{ci}"
                self.set_cxyl_cookie(forced_cxyl, board_domain=_bd)
                print(f"[Catset] 設定反映 domain={_bd} cxyl={forced_cxyl}")
                return True
            else:
                print(f"[Catset] POST 失敗: status={r.status_code}")
        except Exception as e:
            print(f"[Catset] エラー: {e}")
        return False

    def post_catset_bs(self, board, board_settings) -> bool:
        """BoardSettings を受け取る post_catset のエイリアス"""
        return self.post_catset(board, board_settings)

    # ── 板内検索（ふたばの検索モード）────────────────────────────────────

    # 応答HTMLの <script> に埋まっている検索結果。板のページはこれを
    # /bin/search.js でクライアント側に描画している。
    _SEARCH_RET_RE = re.compile(r'var\s+ret\s*=\s*(\{.*?\})\s*;?\s*</script>',
                                re.S)

    def search_board(self, board: "BoardInfo", keyword: str) -> SearchResult:
        """板の右上の検索窓と同じ検索（futaba.php に mode=search を POST）。

        投稿ではないが POST なので、失敗しても自動で再送はしない。
        戻りはレス単位。ふたば側は板の全部を走査せず途中で止めるため、
        どこまで見たかは呼び出し側が SearchResult の範囲で判断する。"""
        kw = (keyword or "").strip()
        if _aimg.is_aimg_board(board):
            return _aimg.search_board(self, board, kw)
        res = SearchResult(keyword=kw, board_url=board.base_url)
        if not kw:
            res.error = "検索する語を入れてください"
            return res
        # ふたばは Shift_JIS。変換できない文字は送っても化けるだけなので弾く。
        try:
            kw_bytes = kw.encode("cp932")
        except UnicodeEncodeError:
            res.error = "ふたばの検索に使えない文字が含まれています（Shift_JIS外）"
            return res

        url = board.base_url + "futaba.php?guid=on"
        try:
            r = self.session.post(
                url,
                files={"keyword": (None, kw_bytes), "mode": (None, "search")},
                headers={"Referer": board.base_url + "futaba.htm"},
                timeout=self.timeout,
            )
            r.raise_for_status()
        except requests.RequestException as e:
            _resp = getattr(e, "response", None)
            res.error = (f"{_resp.status_code} {_resp.reason}"
                         if _resp is not None else f"接続エラー: {e}")
            print(f"[Search] エラー [{board.base_url}] {kw!r}: {e}")
            return res

        res.server_now = self._date_header_jst(r.headers.get("Date", ""))
        html_text = r.content.decode("cp932", errors="replace")
        m = self._SEARCH_RET_RE.search(html_text)
        if not m:
            # 該当が無いときは var ret 自体が出ず、本文に「該当なし」とだけ出る
            if "該当なし" not in html_text:
                res.error = "検索結果を読み取れませんでした（ふたば側の仕様変更かも）"
            return res
        try:
            data = json.loads(m.group(1)).get("res", {}) or {}
        except ValueError as e:
            res.error = f"検索結果の解析に失敗しました: {e}"
            return res

        # src/thumb は "/b/src/xxx.jpg" のようにホスト直下からの絶対パスで来る。
        # 板URLに素で連結すると "/b/b/src/..." になるので urljoin で解決する。
        base = board.base_url
        for no_str, d in data.items():
            try:
                no = int(no_str)
            except (TypeError, ValueError):
                continue
            src   = str(d.get("src", "") or "")
            thumb = str(d.get("thumb", "") or "")
            ext   = str(d.get("ext", "") or "")
            com   = str(d.get("com", "") or "")
            res.hits.append(SearchHit(
                no=no,
                resto=int(d.get("resto", 0) or 0),
                datetime_str=_clean_datetime_str(d.get("now", "")),
                name=str(d.get("name", "") or ""),
                email=str(d.get("email", "") or ""),
                subject=str(d.get("sub", "") or ""),
                comment_html=com,
                comment_text=_html_to_text(com),
                # 画像が無いレスにも src/thumb は入っているが ext が空。
                # その場合は URL を持たせない（壊れた画像リンクになるため）。
                image_url=urllib.parse.urljoin(base, src) if (ext and src) else "",
                thumb_url=urllib.parse.urljoin(base, thumb) if (ext and thumb) else "",
                image_name=(str(d.get("tim", "") or "") + ext) if ext else "",
                image_size=int(d.get("fsize", 0) or 0),
                thumb_w=int(d.get("w", 0) or 0),
                thumb_h=int(d.get("h", 0) or 0),
            ))
        res.hits.sort(key=lambda h: h.no)
        print(f"[Search] {board.base_url} {kw!r} → {len(res.hits)}件 "
              f"({res.first_no}〜{res.last_no})")
        return res

    # ── 手元のスレHTMLキャッシュを全文検索 ───────────────────────────────

    # キャッシュのHTMLは「日時 → No. → （画像など）→ blockquote」の並びが
    # OPも返信も共通なので、これ1本でレスを切り出せる。
    # 日時の後ろに <!--AnimationGIF--> が入る事がある（アニメGIFのレス）。
    # これを見落とすとそのレスだけ切り出せず、検索に出てこなかった。
    _CACHE_RES_RE = re.compile(
        r'<span class="cnw">(?P<dt>[^<]*)(?:<!--.*?-->\s*)*</span>\s*'
        r'<span class="cno">No\.(?P<no>\d+)</span>'
        r'(?P<mid>.*?)'
        r'<blockquote[^>]*>(?P<com>.*?)</blockquote>', re.S)
    _CACHE_IMG_RE   = re.compile(r'''<img\s+src=['"]([^'"]*/thumb/[^'"]+)['"]''', re.I)
    _CACHE_SRC_RE   = re.compile(r'''href=['"]([^'"]*/src/[^'"]+)['"]''', re.I)
    _CACHE_TITLE_RE = re.compile(r'<title>(.*?)</title>', re.S | re.I)

    def search_cache(self, keyword: str, board: "BoardInfo",
                     max_hits: int = 1000) -> SearchResult:
        """開いたことのあるスレのHTMLキャッシュ(data/log)を全文検索する。

        ふたばの検索は板の全部を走査せず途中で打ち切るので、その先を
        手元で補うための経路。落ちたスレも、キャッシュが残っていれば拾える。
        逆にここに無いスレ（一度も開いていない）は当然出てこない。"""
        kw = (keyword or "").strip()
        res = SearchResult(keyword=kw, board_url=board.base_url, source="cache")
        if not kw:
            res.error = "検索する語を入れてください"
            return res

        p = urllib.parse.urlparse(board.base_url)
        root = THREAD_CACHE_DIR / (p.hostname or "") / p.path.strip("/") / "res"
        if not root.is_dir():
            res.error = "この板のキャッシュはまだありません"
            return res

        kw_b  = kw.encode("utf-8")
        kw_lo = kw.lower()
        try:
            # 新しいスレから見る。上限で打ち切られた時に残るのが最近のぶんに
            # なるようにする（古い方から埋まると、打ち切り＝昔しか出ない）。
            files = sorted(root.glob("*.htm"), key=lambda f: f.name, reverse=True)
        except OSError as e:
            res.error = f"キャッシュを読めませんでした: {e}"
            return res

        for f in files:
            res.scanned += 1
            try:
                raw = f.read_bytes()
            except OSError:
                continue
            # まず生バイトで素通しふるい。ほとんどのファイルはここで落ちる。
            if kw_b not in raw:
                continue
            try:
                html_text = raw.decode("utf-8", errors="replace")
            except Exception:
                continue
            try:
                th_no = int(f.stem)
            except ValueError:
                continue
            _tm = self._CACHE_TITLE_RE.search(html_text)
            title = _html_to_text(_tm.group(1)) if _tm else ""
            title = re.sub(r'\s*-\s*[^-]*＠ふたば\s*$', '', title).strip()
            prev_end = 0
            for m in self._CACHE_RES_RE.finditer(html_text):
                com  = m.group("com")
                text = _html_to_text(com)
                _head, prev_end = html_text[prev_end:m.start()], m.end()
                if kw_lo not in text.lower():
                    continue
                no  = int(m.group("no"))
                mid = m.group("mid")
                # 画像は No. と blockquote の間（返信）か、その手前（OP）にある。
                # 手前を見る範囲は「1つ前のレスの終わり」までに限る。広げると
                # 画像の無いレスに前のレスのサムネが付いてしまう。
                _im = (self._CACHE_IMG_RE.search(mid)
                       or self._CACHE_IMG_RE.search(_head))
                _sr = (self._CACHE_SRC_RE.search(mid)
                       or self._CACHE_SRC_RE.search(_head))
                res.hits.append(SearchHit(
                    no=no,
                    resto=(0 if no == th_no else th_no),
                    datetime_str=_clean_datetime_str(m.group("dt")),
                    subject=title,
                    comment_html=com,
                    comment_text=text,
                    thumb_url=(urllib.parse.urljoin(board.base_url, _im.group(1))
                               if _im else ""),
                    image_url=(urllib.parse.urljoin(board.base_url, _sr.group(1))
                               if _sr else ""),
                ))
                if len(res.hits) >= max_hits:
                    res.capped = True
                    break
            if res.capped:
                break
        res.hits.sort(key=lambda h: h.no)
        print(f"[Search/cache] {board.base_url} {kw!r} → {len(res.hits)}件 "
              f"/ {res.scanned}スレ走査"
              + ("（上限で打ち切り）" if res.capped else ""))
        return res

    @staticmethod
    def _date_header_jst(date_hdr: str) -> str:
        """応答の Date ヘッダ(GMT)を板の時刻(JST)の "HH:MM:SS" にする。
        端末の時計に頼らずに「今」を知るために使う。"""
        if not date_hdr:
            return ""
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(date_hdr)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            jst = dt.astimezone(datetime.timezone(datetime.timedelta(hours=9)))
            return jst.strftime("%H:%M:%S")
        except Exception:
            return ""

    def _load_cookies(self) -> None:
        """保存済みクッキーをセッションに復元する"""
        if not COOKIES_FILE.exists():
            return
        try:
            with open(COOKIES_FILE, encoding="utf-8") as f:
                cookies = json.load(f)
            for c in cookies:
                self.session.cookies.set(
                    c["name"], c["value"],
                    domain=c.get("domain", ""),
                    path=c.get("path", "/"),
                )
            print(f"[Cookies] {len(cookies)} 件のクッキーを復元しました")
        except Exception as e:
            print(f"[Cookies] 読み込みエラー: {e}")

    def save_cookies(self) -> None:
        """
        現在のセッションクッキーをファイルに保存する。
        投稿成功後・アプリ終了時に呼ぶことでブラウザと同様の
        セッション継続性を持たせる。
        """
        try:
            cookies = [
                {
                    "name":   c.name,
                    "value":  c.value,
                    "domain": c.domain,
                    "path":   c.path,
                }
                for c in self.session.cookies
                if c.value  # 空値のクッキーは除外
            ]
            with open(COOKIES_FILE, "w", encoding="utf-8") as f:
                json.dump(cookies, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[Cookies] 保存エラー: {e}")

    # ── スレキャッシュ ──────────────────────────────────────────────────────

    def _cache_path(self, url: str) -> Path:
        """URL → キャッシュファイルパス (data/log/host/b/res/NNNN.htm)"""
        p = urllib.parse.urlparse(url)
        # ホスト名を含めたパス: may.2chan.net/b/res/NNNN.htm
        return THREAD_CACHE_DIR / p.hostname / p.path.lstrip("/")

    # 削除レスの本文救出用。<blockquote>…</blockquote> と赤字の削除通知
    _BQ_RE      = re.compile(r"<blockquote[^>]*>(.*?)</blockquote>", re.S | re.I)
    _DELFONT_RE = re.compile(r'<font\s+color="#ff0000">(.*?)</font>', re.S | re.I)

    @staticmethod
    def _find_bq(html: str, start: int):
        """start以降の最初の <blockquote>…</blockquote> を (開始, 終了, 中身) で返す"""
        m = FutabaFetcher._BQ_RE.search(html, start)
        return (m.start(), m.end(), m.group(1)) if m else (-1, -1, "")

    def _restore_deleted_bodies(self, url: str, html: str) -> str:
        """削除されて本文が消えたレスに、1つ前のキャッシュにある本文を埋め戻す。

        ふたばは投稿者削除・削除依頼のレスを
          <blockquote><font color="#ff0000">理由</font></blockquote>
        だけにして本文を落とす。表示中なら前回のスレデータから引き継げるが
        （_carry_over_deleted_content）、アプリを開き直すと引き継ぎ元が無く
        本文が失われていた。上書き前のキャッシュから拾って本文を戻し、
        戻したHTMLをキャッシュにも書くので、次に開いた時も残る。"""
        if "削除されました" not in html and "隔離されました" not in html:
            return html
        try:
            old = self._load_thread_cache(url)
        except Exception:
            old = None
        if not old:
            return html
        try:
            # 旧HTMLの delcheck位置を1回だけ索引化する
            old_pos = {m.group(1): m.end()
                       for m in re.finditer(r'id="delcheck(\d+)"', old)}
            if not old_pos:
                return html
            out, cur, fixed = [], 0, 0
            for m in re.finditer(r'id="delcheck(\d+)"', html):
                no = m.group(1)
                bs, be, inner = self._find_bq(html, m.end())
                if bs < 0:
                    continue
                _f = self._DELFONT_RE.search(inner)
                if not _f:
                    continue                      # 削除されていない
                if self._DELFONT_RE.sub("", inner).strip(" 　<br/>\r\n"):
                    continue                      # 本文が残っている（スレあき削除等）
                op = old_pos.get(no)
                if op is None:
                    continue
                _obs, _obe, old_inner = self._find_bq(old, op)
                if _obs < 0 or not old_inner.strip():
                    continue
                _of = self._DELFONT_RE.search(old_inner)
                if _of:
                    # 旧側も削除通知付き。本文まで入っていれば丸ごと使う
                    if not self._DELFONT_RE.sub("", old_inner).strip(" 　<br/>\r\n"):
                        continue
                    _body = self._DELFONT_RE.sub("", old_inner).lstrip(" 　\r\n")
                    _body = re.sub(r"^(?:<br\s*/?>)+", "", _body, flags=re.I)
                else:
                    _body = old_inner
                out.append(html[cur:bs])
                out.append(f"<blockquote>{_f.group(0)}<br>{_body}</blockquote>")
                cur = be
                fixed += 1
            if not fixed:
                return html
            out.append(html[cur:])
            print(f"[NET] 削除レスの本文を{fixed}件戻した  url={url}")
            return "".join(out)
        except Exception as e:
            print(f"[NET] 削除レスの本文復元に失敗: {e}")
            return html

    def _save_thread_cache(self, url: str, html: str) -> None:
        try:
            p = self._cache_path(url)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(html, encoding="utf-8")
        except Exception as e:
            print(f"[Cache] 保存エラー: {e}")

    def _load_thread_cache(self, url: str) -> Optional[str]:
        try:
            p = self._cache_path(url)
            if p.exists():
                return p.read_text(encoding="utf-8")
        except Exception as e:
            print(f"[Cache] 読み込みエラー: {e}")
        return None

    # ── 履歴カタログ用のキャッシュ照会 ─────────────────────────────────────

    def has_thread_cache(self, url: str) -> bool:
        """スレHTMLキャッシュが残っているか（履歴表示の「キャ有」判定）。"""
        if not url:
            return False
        try:
            return self._cache_path(url).exists()
        except Exception:
            return False

    def _rescount_index(self) -> dict:
        """スレHTMLキャッシュのレス数インデックス {相対パス: [mtime, size, 件数]}。
        遅延読み込みしてプロセス内で保持する。"""
        idx = getattr(self, "_rescount_idx", None)
        if idx is None:
            idx = {}
            try:
                p = THREAD_CACHE_DIR / "_rescount.json"
                if p.exists():
                    _raw = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(_raw, dict):
                        idx = _raw
            except Exception:
                idx = {}
            self._rescount_idx = idx
        return idx

    def _save_rescount_index(self) -> None:
        idx = getattr(self, "_rescount_idx", None)
        if idx is None:
            return
        try:
            p = THREAD_CACHE_DIR / "_rescount.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
            _os.replace(tmp, p)
        except Exception as e:
            print(f"[Cache] レス数インデックス保存エラー: {e}")

    def cached_res_counts(self, urls: list) -> dict:
        """キャッシュ済み生htmから返信数（OP除く）をまとめて数える {url: 件数}。

        落ちたスレは thread_read_counts が掃除で消えることがあり、履歴表示の
        レス数が0になる。「キャ有」のスレはキャッシュから数えて埋める。
        返信は <input id="delcheckNNN" class="rsc"> を1件ずつ持つので rsc の
        出現数がそのまま返信数（OPには rsc が付かない）。diffサイドカーに
        HTML化されていない新着が溜まっている場合はその分を足す。

        数百件ぶんのHTMLを毎回読むとサブPCで体感が出るため、
        更新時刻とサイズをキーにインデックスへメモ化する（ワーカースレッドから
        呼ばれる前提）。"""
        out: dict = {}
        if not urls:
            return out
        idx = self._rescount_index()
        dirty = False
        for url in urls:
            if not url:
                continue
            try:
                p = self._cache_path(url)
                st = p.stat()
            except Exception:
                continue
            key = url
            ent = idx.get(key)
            if (isinstance(ent, list) and len(ent) == 3
                    and ent[0] == int(st.st_mtime) and ent[1] == st.st_size):
                out[url] = int(ent[2])
                continue
            try:
                s = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            n = s.count('class="rsc"')
            d = p.with_name(p.name + ".diff.json")
            if d.exists():
                try:
                    j = json.loads(d.read_text(encoding="utf-8"))
                    # htm に既に入っているレスは二重に数えない
                    n += sum(1 for k in j if f'"delcheck{k}"' not in s)
                except Exception:
                    pass
            out[url] = n
            idx[key] = [int(st.st_mtime), st.st_size, n]
            dirty = True
        if dirty:
            # 消えたキャッシュのぶんは残しておいても害が無いが、際限なく
            # 増えないよう問い合わせ対象に無い古い項目をここで間引く
            if len(idx) > 20000:
                for k in list(idx)[:len(idx) - 10000]:
                    idx.pop(k, None)
            self._save_rescount_index()
        return out

    # 拾い方を変えた時にインデックスを作り直すための版番号。
    # 上げると次回の読み込みで捨てられ、正しい値で入れ直される。
    _OPTHUMB_IDX_VER = 2

    def _opthumb_index(self) -> dict:
        """OPサムネURLのインデックス {url: [mtime, size, サムネURL]}。
        遅延読み込みしてプロセス内で保持する。"""
        idx = getattr(self, "_opthumb_idx", None)
        if idx is None:
            idx = {}
            try:
                p = THREAD_CACHE_DIR / "_opthumb.json"
                if p.exists():
                    _raw = json.loads(p.read_text(encoding="utf-8"))
                    if (isinstance(_raw, dict)
                            and _raw.get("__v") == self._OPTHUMB_IDX_VER):
                        idx = _raw
            except Exception:
                idx = {}
            idx["__v"] = self._OPTHUMB_IDX_VER
            self._opthumb_idx = idx
        return idx

    def _save_opthumb_index(self) -> None:
        idx = getattr(self, "_opthumb_idx", None)
        if idx is None:
            return
        try:
            p = THREAD_CACHE_DIR / "_opthumb.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f"{p.name}.{_os.getpid()}.tmp")
            tmp.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
            _os.replace(tmp, p)
        except Exception as e:
            print(f"[Cache] OPサムネインデックス保存エラー: {e}")

    def cached_op_thumbs(self, urls: list) -> dict:
        """キャッシュ済み生htmからOP（スレ主）のサムネイルURLをまとめて拾う。
        落ちたスレのサムネを履歴表示に出すために使う。

        OPは先頭にあるので冒頭8KBだけ読むが、それでも履歴数百件ぶんを毎回
        読むと数十秒かかる（実測: 302件で36秒。OSのファイルキャッシュが
        冷えていると1件60ms）。更新時刻とサイズをキーにインデックスへ
        メモ化し、変わっていないファイルは二度と読まない。
        サムネが見つからなかった時も「無い」ことを覚える（そうしないと、
        見つからないスレを毎回読み直すことになる）。"""
        out: dict = {}
        if not urls:
            return out
        idx = self._opthumb_index()
        dirty = False
        for url in urls:
            if not url or url in out:
                continue
            try:
                p = self._cache_path(url)
                st = p.stat()
            except Exception:
                # キャッシュが無い / URLが壊れている(hostname無し等)
                continue
            ent = idx.get(url)
            if (isinstance(ent, list) and len(ent) == 3
                    and ent[0] == int(st.st_mtime) and ent[1] == st.st_size):
                if ent[2]:
                    out[url] = str(ent[2])
                continue
            try:
                # バイナリで読んで必要な分だけ復号する（テキストモードより軽い）
                with p.open("rb") as f:
                    head = f.read(8192).decode("utf-8", errors="replace")
            except Exception:
                continue
            m = _OP_THUMB_SRC_RE.search(head)
            thumb = urllib.parse.urljoin(url, m.group(2)) if m else ""
            if thumb:
                out[url] = thumb
            idx[url] = [int(st.st_mtime), st.st_size, thumb]
            dirty = True
        if dirty:
            self._save_opthumb_index()
        return out

    def cached_op_thumb(self, url: str) -> str:
        """キャッシュ済み生htmからOPのサムネイルURLを1件取り出す。"""
        if not url:
            return ""
        return self.cached_op_thumbs([url]).get(url, "")

    def cached_image_file_url(self, url: str) -> str:
        """画像ディスクキャッシュに実体があれば file:// URL を返す（無ければ空）。
        落ちたスレはふたば側から画像も消えているため、キャッシュから復元する。"""
        if not url:
            return ""
        try:
            p = self._img_disk_path(url)
            if p.exists() and p.stat().st_size > 0:
                return p.resolve().as_uri()
        except Exception:
            pass
        return ""

    # ── 履歴用サムネ保管庫 ─────────────────────────────────────────────────

    @staticmethod
    def _hist_thumb_dir(thread_url: str) -> Optional[Path]:
        """スレURL → 履歴サムネの保存ディレクトリ (data/histthumb/<host>/<板>)"""
        try:
            p = urllib.parse.urlparse(thread_url)
            segs = [s for s in p.path.split("/") if s]
            if not p.hostname or not segs:
                return None
            return HISTORY_THUMB_DIR / p.hostname / segs[0]
        except Exception:
            return None

    @staticmethod
    def _thread_no_of(thread_url: str) -> str:
        try:
            return Path(urllib.parse.urlparse(thread_url).path).stem
        except Exception:
            return ""

    def save_history_thumb(self, thread_url: str, thumb_url: str,
                           data: Optional[bytes] = None) -> bool:
        """スレのOPサムネを履歴用に保存する（既にあれば何もしない）。
        data 省略時は fetch_image_bytes（メモリ→ディスク→HTTP）から取る。
        スレを開いた時にタブアイコン用として既に取得済みのことが多く、
        その場合は追加の通信は発生しない。"""
        d = self._hist_thumb_dir(thread_url)
        no = self._thread_no_of(thread_url)
        if d is None or not no or not thumb_url:
            return False
        ext = (Path(urllib.parse.urlparse(thumb_url).path).suffix or ".jpg").lower()
        dest = d / f"{no}{ext}"
        try:
            if dest.exists() and dest.stat().st_size > 0:
                return True
        except OSError:
            pass
        if data is None:
            try:
                data = self.fetch_image_bytes(thumb_url)
            except Exception:
                data = None
        if not data:
            return False
        try:
            import os
            d.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            return True
        except Exception as e:
            print(f"[HistThumb] 保存エラー: {e}")
            return False

    def history_thumb_map(self, board_base_url: str) -> dict:
        """板の履歴サムネ一覧 {スレNo(int): file:// URL} を返す。
        履歴表示は数百件を一度に組み立てるため、1件ずつ stat せず
        ディレクトリ走査1回でまとめて引けるようにする。"""
        import os
        d = self._hist_thumb_dir(board_base_url + "res/0.htm")
        out: dict = {}
        if d is None or not d.exists():
            return out
        try:
            with os.scandir(d) as it:
                for e in it:
                    if not e.is_file():
                        continue
                    stem = Path(e.name).stem
                    if not stem.isdigit():
                        continue
                    try:
                        if e.stat().st_size <= 0:
                            continue
                        out[int(stem)] = Path(e.path).resolve().as_uri()
                    except (OSError, ValueError):
                        continue
        except OSError:
            pass
        return out

    def prune_history_thumbs(self, keep_thread_urls) -> int:
        """履歴に残っていないスレのサムネを削除する。戻り値=削除件数。"""
        keep: set = set()
        for u in (keep_thread_urls or ()):
            d = self._hist_thumb_dir(u)
            no = self._thread_no_of(u)
            if d is not None and no:
                keep.add((str(d), no))
        if not HISTORY_THUMB_DIR.exists():
            return 0
        removed = 0
        try:
            for f in HISTORY_THUMB_DIR.rglob("*"):
                if not f.is_file():
                    continue
                if (str(f.parent), f.stem) in keep:
                    continue
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
        except OSError:
            pass
        return removed

    # ── diffサイドカー（JSON diff API由来レスの永続化） ─────────────────────
    # HTMLキャッシュは最後のフルGET時点の内容しか持たないため、
    # diff APIで追記されたレスを別ファイルに保存し、キャッシュ
    # フォールバック時（スレ落ち後の再表示等）にマージして末尾欠落を防ぐ。

    def _diff_sidecar_path(self, url: str) -> Path:
        p = self._cache_path(url)
        return p.with_name(p.name + ".diff.json")

    def append_diff_to_cache(self, url: str, res_list: list) -> None:
        """diff APIで取得した新着レスをサイドカーに追記保存する。"""
        if not res_list:
            return
        import json, os, dataclasses
        try:
            p = self._diff_sidecar_path(url)
            p.parent.mkdir(parents=True, exist_ok=True)
            data = {}
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            for r in res_list:
                data[str(r.no)] = dataclasses.asdict(r)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, p)
        except Exception as e:
            print(f"[Cache] diffサイドカー保存エラー: {e}")

    def _clear_diff_sidecar(self, url: str) -> None:
        try:
            self._diff_sidecar_path(url).unlink(missing_ok=True)
        except OSError:
            pass
        # フルGETした htm には今のそうだね数が入っているので、そうだね数の控えも要らない
        self._clear_sodane_sidecar(url)

    # ── そうだね数の控え ─────────────────────────────────────────────────────
    # 自動更新は差分（mode=json）だけを読み、届いたそうだね数は表示中のスレにしか
    # 入れていなかった。スレが落ちた後に開き直す・再起動すると、控えの htm（最後に
    # フルGETできた時点）から組み立て直すので、その後に付いたそうだね数が消えて
    # いた（自動保存のログはモデルの数を書き戻すので正しい）。差分で届いた数を
    # ここに残し、控えから組み立てる時に大きい方を使う。
    # 差分の控え（.diff.json）はレス数の集計にもキーを数えて使うので、混ぜずに別に置く。

    def _sd_sidecar_path(self, url: str) -> Path:
        p = self._cache_path(url)
        return p.with_name(p.name + ".sd.json")

    def save_sodane_to_cache(self, url: str, sd: dict) -> None:
        """差分などで届いたそうだね数（{レス番号: 数}）を控えに残す（裏のスレッドから呼ぶ）。
        前に残した数より増えた時だけ書く。控えの htm が無いスレには残さない。"""
        if not url or not sd:
            return
        import json, os
        try:
            with self._sd_lock:
                saved = self._sd_saved.get(url)
                p = self._sd_sidecar_path(url)
                if saved is None:
                    saved = {}
                    if p.exists():
                        try:
                            saved = {int(k): int(v) for k, v in
                                     json.loads(p.read_text(encoding="utf-8")).items()}
                        except Exception:
                            saved = {}
                changed = False
                merged = dict(saved)
                for k, v in sd.items():
                    try:
                        no, cnt = int(k), int(v)
                    except (TypeError, ValueError):
                        continue
                    if cnt > merged.get(no, 0):
                        merged[no] = cnt
                        changed = True
                self._sd_saved[url] = merged
                if not changed:
                    return
                if not self._cache_path(url).exists():
                    return
                tmp = p.with_name(p.name + ".tmp")
                tmp.write_text(json.dumps({str(k): v for k, v in merged.items()}),
                               encoding="utf-8")
                os.replace(tmp, p)
        except Exception as e:
            print(f"[Cache] そうだね数の控えの保存エラー: {e}")

    def _clear_sodane_sidecar(self, url: str) -> None:
        with self._sd_lock:
            self._sd_saved.pop(url, None)
            try:
                self._sd_sidecar_path(url).unlink(missing_ok=True)
            except OSError:
                pass

    def _apply_sodane_sidecar(self, url: str, thread) -> None:
        """控えから組み立てたスレに、残しておいたそうだね数を入れる（大きい方を使う）。"""
        import json
        try:
            p = self._sd_sidecar_path(url)
            if not p.exists():
                return
            sd = {int(k): int(v) for k, v in
                  json.loads(p.read_text(encoding="utf-8")).items()}
        except Exception as e:
            print(f"[Cache] そうだね数の控えの読込エラー: {e}")
            return
        n = 0
        for r in thread.res_list:
            cnt = sd.get(r.no, 0)
            if cnt > (r.sodane or 0):
                r.sodane = cnt
                n += 1
        if n:
            print(f"[Cache] そうだね数の控えから {n}件を戻した")

    def _merge_diff_sidecar(self, url: str, thread) -> None:
        """キャッシュフォールバック表示時にサイドカーのレスをマージする。"""
        import json, dataclasses as _dc
        try:
            p = self._diff_sidecar_path(url)
            if not p.exists():
                return
            data = json.loads(p.read_text(encoding="utf-8"))
            from futaba2b_models import ResData
            fields = {f.name for f in _dc.fields(ResData)}
            existing = {r.no for r in thread.res_list}
            added = []
            for k, d in data.items():
                try:
                    if int(k) in existing:
                        continue
                    _r = ResData(**{kk: vv for kk, vv in d.items()
                                    if kk in fields})
                    # 前の版で保存した差分は id_str が「ID:…」「IP:…」のまま
                    _fix_saved_res_idip(_r)
                    added.append(_r)
                except Exception:
                    continue
            added.sort(key=lambda r: r.no)
            for r in added:
                r.is_new = False
                r.res_idx = len(thread.res_list)
                thread.res_list.append(r)
            if added:
                thread.received_count = len(thread.res_list)
                print(f"[Cache] diffサイドカーから {len(added)}件を補完")
        except Exception as e:
            print(f"[Cache] diffサイドカー読込エラー: {e}")

    # ── 板一覧 ────────────────────────────────────────────────────────────────

    def fetch_board_menu(self) -> list[BoardCategory]:
        """bbsmenu_cache.html があればそれを使う（起動ごとの自動取得なし）。
        キャッシュがない場合のみネットから取得して保存する。"""
        if BBSMENU_CACHE.exists():
            html_text = self._load_bbsmenu_fallback()
        else:
            html_text = self._get_html(BBSMENU_URL)
            if html_text:
                try:
                    BBSMENU_CACHE.parent.mkdir(parents=True, exist_ok=True)
                    BBSMENU_CACHE.write_text(html_text, encoding="utf-8")
                except Exception:
                    pass
            else:
                html_text = self._load_bbsmenu_fallback()
        return self._parse_bbsmenu(html_text) if html_text else []

    def _load_bbsmenu_fallback(self) -> Optional[str]:
        candidates = [
            BBSMENU_CACHE,
            Path("bbsmenu.html"),
            Path(__file__).parent / "bbsmenu.html",
        ]
        for path in candidates:
            if path.exists():
                for enc in ("utf-8", "cp932"):
                    try:
                        return path.read_text(encoding=enc, errors="replace")
                    except Exception:
                        pass
        return None

    def _parse_bbsmenu(self, html_text: str) -> list[BoardCategory]:
        """
        bbsmenu.html のパース。
        板リンクは <body> 直下ではなく <font size="2"> の中にある。
        """
        soup = BeautifulSoup(html_text, "html.parser")

        font_tag = None
        best = 0
        for f in soup.find_all("font"):
            cnt = len(f.find_all("a"))
            if cnt > best:
                best, font_tag = cnt, f

        container = font_tag or soup.find("body")
        if not container:
            return []

        cats: list[BoardCategory] = []
        cur = BoardCategory(name="ふたば・ちゃんねる")

        for elem in container.children:
            tag = getattr(elem, "name", None)
            if tag == "b":
                if cur.boards:
                    cats.append(cur)
                cur = BoardCategory(name=elem.get_text(strip=True))
            elif tag == "a":
                href = elem.get("href", "")
                name = elem.get_text(strip=True)
                if "futaba.htm" in href and name:
                    if not href.startswith("http"):
                        href = urllib.parse.urljoin(BBSMENU_URL, href)
                    cur.boards.append(BoardInfo(name=name, url=href))

        if cur.boards:
            cats.append(cur)
        return cats

    # ── スレッドメタ取得 (タイトル・レス数など) ──────────────────────────────


    # ── 投稿 ─────────────────────────────────────────────────────────────────

    # ── Phase 2: 投稿完全対応 ──────────────────────────────────────────────────

    def fetch_post_form(self, board: BoardInfo, thread_no: int = 0,
                        info: dict | None = None) -> dict:
        """
        投稿フォームの hidden フィールドを取得する。

        フィールド取得元 (実HTMLで確認済み):
          hash / ptua / chrenc / baseform  → サーバーが HTML に埋め込む
          pthb / pthc / scsz              → 空欄。JavaScript が現在値をセット
          js                              → HTML では "off"。JS が "on" に変更

        手順: GET → HTML パース → JS フィールドを補完

        info を渡すと、このページで見えたいちばん新しいレス番号を info["max_no"] に
        入れる（通信が切れた投稿が、これより後ろに載ったかを探すため）。
        """
        if _aimg.is_aimg_board(board):
            return {}
        # GET でページを取得 → ptmt 等の認証クッキーをセッションに取得
        page_url = (board.base_url + f"res/{thread_no}.htm"
                    if thread_no else board.url)
        html = self._get_html(page_url, referer=board.url)

        fields: dict = {}

        if html:
            soup = BeautifulSoup(html, "html.parser")
            # 投稿フォームを特定: name="hash" を持つ hidden input があるフォーム
            form = next(
                (f for f in soup.find_all("form")
                 if f.find("input", attrs={"name": "hash"})),
                None,
            )
            if form:
                for inp in form.find_all("input", type="hidden"):
                    n = inp.get("name", "")
                    v = inp.get("value") or ""
                    if n:
                        fields[n] = v
            else:
                print("[PostForm] 投稿フォームが見つかりませんでした")
            if info is not None and thread_no:
                # 拾えなかった時は入れない（スレの番号を基準にするとスレ全体が
                # 対象になり、前に書かれた似たレスまで拾ってしまう）
                _nos = [int(m.group(1)) for _sp in soup.find_all("span", class_="cno")
                        for m in [_RES_NO_RE.search(_sp.get_text())] if m]
                if _nos:
                    info["max_no"] = max(_nos)

        # JS が空フィールドを埋める処理を Python で代替
        ts_ms = str(int(time.time() * 1000))

        # posttime クッキー:
        #   サーバーが GET レスポンスの Set-Cookie で送ってくる。
        #   pthb / pthc はこの値と一致させる必要がある。
        #   セッションにすでに存在する場合は上書きしない。
        # CookieConflictError 対策:
        # session.cookies.get() は同名クッキーが複数ドメインにある場合に例外を出すため
        # list() で走査して最初に見つかった値を使う
        posttime = next(
            (c.value for c in self.session.cookies if c.name == "posttime"),
            "",
        )
        if not posttime:
            # サーバーが Set-Cookie しなかった場合のみ生成
            posttime = ts_ms
            try:
                domain = urllib.parse.urlparse(page_url).hostname or ""
                self.session.cookies.set("posttime", posttime, domain=domain)
            except Exception:
                pass

        fields["pthb"] = posttime
        fields["pthc"] = posttime
        fields.setdefault("pthd", "")
        fields["scsz"] = "1920x1080x24"
        fields["js"]   = "on"

        return fields

    def _build_post_headers(self, board: BoardInfo, thread_no: int = 0) -> dict:
        """投稿用 HTTP ヘッダーを構築する"""
        referer = (board.base_url + f"res/{thread_no}.htm"
                   if thread_no else board.url)
        return {
            "Referer":         referer,
            "Origin":          "https://" + urllib.parse.urlparse(board.url).hostname,
            "Accept":          "*/*",
            "sec-fetch-site":  "same-origin",
            "sec-fetch-mode":  "cors",
            "sec-fetch-dest":  "empty",
            "Accept-Language": "ja,en;q=0.9",
        }

    # ── ふたばのうｐろだ（あぷ / あぷ小） ────────────────────────────────
    # フォーム仕様（2026-08 時点で実ページから確認）
    #   POST {base}up.php  multipart/form-data
    #     MAX_FILE_SIZE / mode=reg / up=ファイル / com=コメント / pass=削除キー
    #   削除は POST {base}up.php  delno=<番号> / mode=del / pass=削除キー
    #   保存名は「接頭辞+番号.拡張子」で、番号がそのまま削除番号になる
    #   （例: fu7063448.jpg ↔ up.php?del=7063448）
    UPLOADERS = {
        "up2": {"name": "あぷ小", "base": "http://dec.2chan.net/up2/",
                "max_bytes": 3_000_000,  "prefix": "fu"},
        "up":  {"name": "あぷ",   "base": "http://dec.2chan.net/up/",
                "max_bytes": 10_000_000, "prefix": "f"},
    }

    def _uploader_max_bytes(self, key: str) -> int:
        """うｐろだの上限を実ページの MAX_FILE_SIZE から取得する（失敗時は既定値）。
        サイト側で上限が変わっても追随できるよう、送信前に一度だけ見る。"""
        info = self.UPLOADERS.get(key) or {}
        default = int(info.get("max_bytes", 0) or 0)
        try:
            r = self.session.get(info["base"], headers={"User-Agent": UA},
                                 timeout=self.timeout)
            if not r.ok:
                return default
            m = re.search(r'name=["\']?MAX_FILE_SIZE["\']?\s+value=["\']?(\d+)',
                          r.content.decode("cp932", errors="replace"), re.I)
            if m:
                return int(m.group(1))
        except Exception as e:
            print(f"[UP] 上限取得に失敗（既定値を使う）: {e}")
        return default

    def _uploader_index_ids(self, key: str) -> set:
        """うｐろだ一覧に載っている記事番号の集合。アップ後の新規分を割り出すのに使う。"""
        info = self.UPLOADERS.get(key) or {}
        try:
            r = self.session.get(info["base"], headers={"User-Agent": UA},
                                 timeout=self.timeout)
            if not r.ok:
                return set()
            html = r.content.decode("cp932", errors="replace")
            return {int(x) for x in re.findall(r"up\.php\?del=(\d+)", html)}
        except Exception as e:
            print(f"[UP] 一覧取得に失敗: {e}")
            return set()

    def pick_uploader(self, path: str) -> tuple:
        """ファイルサイズから使ううｐろだを選ぶ。
        あぷ小に収まればあぷ小、収まらなければあぷ。どちらにも入らなければ None。
        戻り値: (キー, 上限バイト数, ファイルサイズ)"""
        try:
            size = Path(path).stat().st_size
        except OSError:
            return (None, 0, 0)
        for key in ("up2", "up"):
            limit = self._uploader_max_bytes(key)
            if limit and size <= limit:
                return (key, limit, size)
        return (None, self._uploader_max_bytes("up"), size)

    def upload_to_uploader(self, path: str, comment: str = "",
                           delete_key: str = "", uploader: str = "auto") -> dict:
        """ふたばのうｐろだへファイルを上げる。

        uploader: "auto"（あぷ小→入らなければあぷ）/ "up2" / "up"
        戻り値 dict:
          ok(bool) / message(str) / name(str: fu1234.jpg) / url(str) /
          delno(str) / uploader(str: up2|up) / base(str)

        POSTは失敗しても自動再送しない（二重アップロードを避けるため）。"""
        p = Path(path)
        if not p.exists():
            return {"ok": False, "message": f"ファイルが見つかりません:\n{path}"}
        size = p.stat().st_size
        if uploader in ("auto", "", None):
            key, limit, size = self.pick_uploader(str(p))
            if not key:
                return {"ok": False,
                        "message": ("ファイルが大きすぎます。\n"
                                    f"サイズ: {size:,} バイト / あぷの上限: {limit:,} バイト")}
        else:
            key = uploader
            limit = self._uploader_max_bytes(key)
            if limit and size > limit:
                return {"ok": False,
                        "message": (f"{self.UPLOADERS[key]['name']}の上限を超えています。\n"
                                    f"サイズ: {size:,} バイト / 上限: {limit:,} バイト")}
        info = self.UPLOADERS[key]
        base = info["base"]
        before = self._uploader_index_ids(key)

        data = {"MAX_FILE_SIZE": str(limit or info["max_bytes"]),
                "mode": "reg", "com": comment or ""}
        if delete_key:
            data["pass"] = delete_key[:10]
        try:
            with p.open("rb") as fp:
                files = {"up": (p.name, fp, "application/octet-stream")}
                # 自動再送しない（requests のリトライは GET のみ。POSTはここで確定）
                r = self.session.post(base + "up.php", data=data, files=files,
                                      headers={"User-Agent": UA, "Referer": base},
                                      timeout=max(30, self.timeout))
        except requests.exceptions.RequestException as e:
            print(f"[UP] 送信エラー（再送しない）: {e}")
            return {"ok": False,
                    "message": ("アップロードに失敗しました（再送していません）。\n"
                                f"{e}\n\n"
                                "うｐろだ側に届いている可能性があるため、\n"
                                "一覧を確認してから上げ直してください。")}
        except OSError as e:
            return {"ok": False, "message": f"ファイルを読めません:\n{e}"}

        html = r.content.decode("cp932", errors="replace")
        if not r.ok:
            return {"ok": False, "message": f"アップロード失敗: {r.status_code} {r.reason}"}
        # 応答に保存名が含まれていればそれを使う
        _pat = re.compile(r"\b(" + info["prefix"] + r"(\d+)\.\w+)\b")
        m = _pat.search(html)
        name = delno = ""
        if m:
            name, delno = m.group(1), m.group(2)
        else:
            # 応答から取れない場合は一覧の差分で特定する
            after = self._uploader_index_ids(key)
            new = sorted(after - before, reverse=True)
            if new:
                delno = str(new[0])
                name = f"{info['prefix']}{delno}{p.suffix.lower()}"
        if not name:
            # ページの見出し（<title> と <h1> の「あぷ小＠ふたば」）や
            # 「リロード」等のリンクは除いて、うｐろだが返した文だけを出す
            _body = re.sub(r"(?is)<head\b.*?</head>|<title\b.*?</title>"
                           r"|<h1\b.*?</h1>|<a\b.*?</a>|<script\b.*?</script>",
                           " ", html)
            _txt = re.sub(r"<[^>]+>", " ", _body)
            _txt = re.sub(r"\s+", " ", _txt).strip()
            _all = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
            print(f"[UP] 結果を確認できず {info['name']} {p.name} ({size:,}B) "
                  f"応答: {_all[:500]}")
            if "あぷできない" in _txt:
                return {"ok": False,
                        "message": (f"{info['name']}に断られました（「あぷできない」）。\n"
                                    "ファイルの中身と拡張子が合っていない・"
                                    "受け付けない種類などが考えられます。\n\n"
                                    f"応答: {_txt[:200]}")}
            return {"ok": False,
                    "message": ("アップロード結果を確認できませんでした。\n"
                                "うｐろだの一覧を直接ご確認ください。\n\n"
                                f"応答: {(_txt or _all)[:200]}")}
        print(f"[UP] 完了 {info['name']} {name} ({size:,}B)")
        return {"ok": True, "message": f"{info['name']}にアップロードしました",
                "name": name, "url": base + "src/" + name, "delno": delno,
                "uploader": key, "base": base}

    def delete_from_uploader(self, delno: str, delete_key: str,
                             uploader: str = "up2") -> tuple[bool, str]:
        """うｐろだに上げたファイルを削除する（POST mode=del）。
        自動再送はしない。"""
        info = self.UPLOADERS.get(uploader)
        if not info:
            return (False, f"不明なうｐろだです: {uploader}")
        if not str(delno).isdigit():
            return (False, f"削除番号が不正です: {delno}")
        if not delete_key:
            return (False, "削除キーが設定されていません。\n"
                           "アップロード時に削除キーを入れていないと削除できません。")
        try:
            r = self.session.post(
                info["base"] + "up.php",
                data={"delno": str(delno), "mode": "del", "pass": delete_key},
                headers={"User-Agent": UA, "Referer": info["base"]},
                timeout=self.timeout)
        except requests.exceptions.RequestException as e:
            print(f"[UP] 削除の送信エラー（再送しない）: {e}")
            return (False, f"削除に失敗しました（再送していません）:\n{e}")
        if not r.ok:
            return (False, f"削除失敗: {r.status_code} {r.reason}")
        html = r.content.decode("cp932", errors="replace")
        # 応答文言はサイト側の変更で当てにならないので、一覧から消えたかで確認する
        if int(delno) in self._uploader_index_ids(uploader):
            _txt = re.sub(r"<[^>]+>", " ", html)
            _txt = re.sub(r"\s+", " ", _txt).strip()[:160]
            return (False, f"削除できませんでした（キー違い等）。\n応答: {_txt}")
        print(f"[UP] 削除完了 {info['name']} No.{delno}")
        return (True, f"{info['name']}の記事{delno}番を削除しました")

    @classmethod
    def parse_uploader_url(cls, url: str) -> tuple:
        """うｐろだのURL/ファイル名から (uploaderキー, 削除番号) を割り出す。
        分からなければ (None, "")。"""
        u = str(url or "")
        for key, info in cls.UPLOADERS.items():
            m = re.search(r"\b" + info["prefix"] + r"(\d+)\.\w+", u)
            if not m:
                continue
            # 接頭辞が f と fu で被るので、URL にディレクトリがあればそちらを優先
            if info["base"].rstrip("/").rsplit("/", 1)[-1] in u:
                return (key, m.group(1))
        for key in ("up2", "up"):      # ディレクトリが無い場合は接頭辞の長い方から
            info = cls.UPLOADERS[key]
            m = re.fullmatch(info["prefix"] + r"(\d+)\.\w+", u.rsplit("/", 1)[-1])
            if m:
                return (key, m.group(1))
        return (None, "")

    def post_res(
        self,
        board: BoardInfo,
        resto: int,
        name: str,
        email: str,
        subject: str,
        comment: str,
        image_path: str = "",
        delete_key: str = "",
        oekaki_b64: str = "",
        info: dict | None = None,
    ) -> tuple[bool, str, int]:
        """
        レス / スレ立て投稿。

        info を渡すと、通信が切れた時に載ったかを確かめるための材料を入れる
        （max_no: 投稿の直前に見えていたいちばん新しいレス番号 / has_image /
          image_bytes: 送ったファイルのバイト数 / oekaki / disconnected: 切れた）。

        fetch_post_form() でサーバー発行の hash/ptua 等を取得してから
        multipart/form-data で送信する。

        oekaki_b64: ふたばの手書き(お絵かき)として送る画像のbase64（PNG、
        "data:image/png;base64," は含めない）。img板のようにレスへファイルを
        添付できない板でも、この経路なら画像を貼れる。
        ふたば側のJS(base4esc.js)は canvas を
          dataUri = oejs.toDataURL('image/png').replace(/^.*,/, '')
          document.getElementById("baseform").value = dataUri
        として baseform に入れて送っている（js=on / scsz / pthb / pthc は
        fetch_post_form が既に埋めている）。"""
        if _aimg.is_aimg_board(board):
            return _aimg_post.post(self, board, resto, comment, email=email,
                                   image_path=image_path, delete_key=delete_key,
                                   oekaki_b64=oekaki_b64, info=info)
        # ── 添付ファイルの実在チェック ──
        # 添付を指定しているのに実体が無い状態でそのまま送ると、本文だけが
        # 投稿されて「画像が貼れていない」レスになる（従来は黙って本文のみ送信
        # していた）。投稿自体を行わず失敗として返し、ユーザーに気づかせる。
        if image_path and not Path(image_path).exists():
            print(f"[POST] 添付ファイルが存在しない → 送信中止: {image_path}")
            return (False,
                    "添付ファイルが見つかりません。投稿は行いませんでした。\n"
                    f"{image_path}\n"
                    "画像を貼り付け直してから投稿してください。", 0)

        # ── hidden フィールドを取得 (ptmt クッキーも同時にセット) ──
        hidden = self.fetch_post_form(board, thread_no=resto, info=info)
        if info is not None:
            info["has_image"] = bool(image_path or oekaki_b64)
            info["oekaki"] = bool(oekaki_b64)

        # ── POST データを組み立て ──
        # サーバー由来の hidden フィールド全体を展開し、
        # ユーザー入力値で上書き (順番は CURL に合わせる)
        data: dict = {
            **hidden,
            # responsemode=ajax を送ることでサーバーが JSON を返す
            # これがないと HTML が返り、正常応答かエラーかを判断できない
            "responsemode": "ajax",
            "name":  name,
            "email": email,
            "sub":   subject,
            "com":   comment,
        }
        if resto:
            data["resto"] = str(resto)
        if delete_key:
            data["pwd"] = delete_key
        if oekaki_b64:
            # 手書きは upfile ではなく baseform で送る（ふたばのJSと同じ）
            data["baseform"] = oekaki_b64
            data["js"] = "on"
            print(f"[POST] 手書き（baseform）で送信 base64={len(oekaki_b64)}文字")

        headers = self._build_post_headers(board, thread_no=resto)

        # 送り始めた時刻。返事・切断までの秒数をログに出す（切れ方の切り分け用）
        _t_send = [0.0]

        # multipart/form-data で送信する。再送時にファイルポインタが消費済みに
        # ならないよう、送信のたびにファイルを開き直す。
        def _send():
            # ふたばは text-only 投稿でも multipart/form-data が必要
            # (CURL 解析で確認。application/x-www-form-urlencoded では受理されない)
            # 添付指定時は open() を必ず通す。存在チェックで握り潰すと、直前に
            # 一時ファイルが消えていた場合に本文だけ投稿されてしまうため、
            # 開けなければ OSError を投げて失敗として扱う。
            if image_path:
                mime = self._guess_mime(image_path)
                with open(image_path, "rb") as fp:
                    files = {"upfile": (Path(image_path).name, fp, mime)}
                    _size = Path(image_path).stat().st_size
                    print(f"[POST] 添付あり name={Path(image_path).name} "
                          f"mime={mime} size={_size}B")
                    if info is not None:
                        info["image_bytes"] = _size
                    _t_send[0] = time.perf_counter()
                    return self.session.post(
                        board.post_url, data=data, files=files,
                        headers=headers, timeout=60,
                    )
            # ファイルなしでも multipart を強制 (空の upfile フィールドを付加)
            print("[POST] 添付なし（本文のみ）")
            files = {"upfile": ("", b"", "application/octet-stream")}
            _t_send[0] = time.perf_counter()
            return self.session.post(
                board.post_url, data=data, files=files,
                headers=headers, timeout=60,
            )

        try:
            # POSTは非冪等。接続切断(RemoteDisconnected)時、サーバーが投稿を受理済み
            # でも応答が返らないことがあるため、自動再送はしない（二重投稿防止）。
            resp = _send()
            # 切れた時と比べられるよう、返事が来た時も何秒かかったかを残す
            print("  ".join(p for p in (
                "[POST] 返事あり",
                f"送り始めて{time.perf_counter() - _t_send[0]:.1f}秒",
                f"status={resp.status_code}",
                _post_req_size(resp.request)) if p))

            # ── レスポンス解析 ──
            # responsemode=ajax を送った場合はサーバーが JSON を返す:
            #   成功: {"status":"ok","jumpto":NNN,"thisno":NNN,...}
            #   失敗: {"status":"error","message":"..."} 等
            body = resp.content.decode("cp932", errors="replace").strip()

            if body.startswith("{"):
                # JSON レスポンス
                try:
                    result = json.loads(body)
                    status = result.get("status", "")
                    if status == "ok":
                        self.save_cookies()
                        self.save_cookies()
                        new_no = int(result.get("thisno") or result.get("jumpto") or 0)
                        return True, "", new_no
                    else:
                        # エラーメッセージを取得 (複数キーを試みる)
                        msg = (result.get("message")
                               or result.get("error")
                               or result.get("reason")
                               or str(result))
                        return False, msg, 0
                except json.JSONDecodeError:
                    pass  # JSON 解析失敗 → 以下の HTML 判定へ

            # 想定外レスポンス（JSON以外）の診断ログ。JSON が返らない環境で
            # 投稿が弾かれる真因（サーバーの実応答）を追えるようにする。
            print(f"[NET] post_res non-JSON resp  len={len(body)}  "
                  f"head={body[:200].replace(chr(10), ' ')!r}")

            # ── METAリダイレクト ──
            # ふたばは投稿成功時にも <meta refresh> で書き込んだスレへ誘導する
            # （responsemode=ajax が効かず HTML が返る場合）。無条件でスレ落ちと
            # せず、リダイレクト先が対象スレ (res/<resto>) か、本文に成功メッセージが
            # あれば成功、板トップ等へ飛ばすなら失敗（スレ落ち）と判別する。
            _body_low = body.lower()
            if "<meta" in _body_low and "refresh" in _body_low:
                m = re.search(r'url\s*=\s*["\']?([^"\'>\s]+)', body, re.I)
                dest = (m.group(1) if m else "").lower()
                posted_ok = bool(resto) and (
                    f"res/{resto}" in dest or f"/{resto}." in dest)
                if not posted_ok:
                    posted_ok = any(k in body for k in (
                        "書きこみました", "書き込みました", "投稿しました"))
                if posted_ok:
                    self.save_cookies()
                    return True, "", 0
                return False, "スレッドがありません\n（スレ落ち）", 0

            # ── プレーンテキストエラー（HTMLなし・短文）──
            # 「スレッドがありません」等、サーバーが直接テキストを返すケース
            if body and "<html" not in body.lower() and len(body) < 300:
                return False, body.strip(), 0

            # ── HTML フォールバック ──
            # responsemode=ajax が効かなかった or 旧サーバーの場合
            if any(pat in body for pat in FUTABA_ERROR_PATTERNS):
                soup = BeautifulSoup(body, "html.parser")
                err = (soup.find(id="errmsg")
                       or soup.find("h2")
                       or soup.find("font", color=re.compile(r"red|ff0000", re.I)))
                if err:
                    msg = err.get_text(strip=True)
                else:
                    for pat in FUTABA_ERROR_PATTERNS:
                        if pat in body:
                            idx = body.index(pat)
                            msg = body[max(0,idx-10):idx+80].strip()
                            break
                    else:
                        msg = "投稿に失敗しました"
                return False, msg, 0

            # それ以外（HTMLページ丸ごと等）→ 成功とみなす
            self.save_cookies()
            return True, "", 0

        except requests.exceptions.ConnectionError as e:
            # 送受信中に接続が切れた（RemoteDisconnected 等）。投稿がサーバーに
            # 反映されている可能性があり、自動再送すると二重投稿になり得るため
            # 再送しない。スレを確認してから再投稿するよう促す。
            _log_post_failure(e, _t_send[0])
            _s = str(e)
            if ("RemoteDisconnected" in _s or "Connection aborted" in _s
                    or "without response" in _s):
                if info is not None:
                    info["disconnected"] = True
                return (False, "通信が切断されました。投稿が反映されている場合があります。"
                        "スレを再読み込みして確認してから、必要なら再投稿してください。", 0)
            return False, _s, 0
        except requests.exceptions.RequestException as e:
            # requests系の例外は OSError を継承するため、下の OSError より先に捕まえる
            _log_post_failure(e, _t_send[0])
            return False, str(e), 0
        except OSError as e:
            # 添付ファイルを開けなかった（送信直前に消えた等）。本文だけ投稿
            # されるのを防ぐため、ここへ来た時点で投稿は行われていない。
            print(f"[POST] 添付ファイルを開けない → 送信中止: {image_path} ({e})")
            return (False,
                    "添付ファイルを読み込めませんでした。投稿は行いませんでした。\n"
                    f"{image_path}\n{e}", 0)
        except Exception as e:
            return False, str(e), 0

    def check_post_reflected(self, board: BoardInfo, resto: int, after_no: int,
                             comment: str, email: str, has_image: bool,
                             image_bytes: int, timeout: float = 10) -> tuple[str, int, str]:
        """通信が切れた返信が、スレに載ったかを確かめる。
        新着分だけを返す差分（mode=json）で after_no より後ろを1回だけ読む
        （スレ全体を読み直すより通信がずっと少ない）。
        戻り値: (結果, No., エラー)  結果は judge_posted_res の found / similar /
        absent、読めなかった時は error。"""
        try:
            diff = self.fetch_thread_diff(board, resto, int(after_no) + 1, timeout=timeout)
        except Exception as e:
            diff = {"error": str(e)}
        if diff.get("error") or diff.get("is_dead"):
            err = diff.get("error") or "スレが落ちています"
            print(f"[POST] 載ったかの確認  読めなかった: {err}")
            return "error", 0, err
        new_res = diff.get("new_res") or []
        status, no = judge_posted_res(new_res, int(after_no), comment, email,
                                      has_image, image_bytes)
        print(f"[POST] 載ったかの確認  No.{after_no}より後ろ {len(new_res)}件"
              f" → {status}" + (f" No.{no}" if no else ""))
        return status, no, ""

    @staticmethod
    def _guess_mime(path: str) -> str:
        """ファイル拡張子から MIME タイプを推定"""
        ext = Path(path).suffix.lower()
        return {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png",  ".gif":  "image/gif",
            ".webm": "video/webm", ".mp4": "video/mp4",
        }.get(ext, "application/octet-stream")

    # ── 内部 HTTP ─────────────────────────────────────────────────────────────

    def _get_html(self, url: str, referer: str = "") -> Optional[str]:
        import time as _time
        _t0 = _time.perf_counter()
        try:
            headers: dict = {}
            if referer:
                headers["Referer"] = referer
            # ブラウザと同様の Sec-Fetch ヘッダー
            headers.update({
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "same-origin" if referer else "none",
                "Sec-Fetch-User": "?1",
            })
            r = self.session.get(url, headers=headers, timeout=self.timeout)
            r.raise_for_status()
            _t1 = _time.perf_counter()
            text = r.content.decode("cp932", errors="replace")
            self.last_fetch_error = ""
            return text
        except requests.RequestException as e:
            print(f"[Fetch] エラー [{url}]: {e}")
            try:
                _resp = getattr(e, "response", None)
                self.last_fetch_error = (f"{_resp.status_code} {_resp.reason}"
                                         if _resp is not None else f"接続エラー: {e}")
            except Exception:
                self.last_fetch_error = "通信エラー"
            return None

    # ── カタログ ──

    def fetch_catalog(self, board: BoardInfo, sort: int = 0,
                      cxyl_base: str = "") -> list[CatalogEntry] | None:
        """sort: 0=通常 1=新順 2=古順 3=多順 4=少順 6=勢順 7=見歴 8=そ順 9=履歴
        取得失敗（404等）の場合は None を返す（空リストとの区別用）

        大取得方式: 隔離(json∖cat)の誤判定を防ぐため、取得時のみ cxyl の
        cols×rows を 100x100 に上書きして板の全生存スレを取得する。
        表示側(CatalogView)が cols×rows 件に絞って「14×6+隔離」相当に振る舞う。
        取得後はユーザ設定の cxyl に必ず復元する（描画やフォールバックの汚染防止）。"""
        if _aimg.is_aimg_board(board):
            return _aimg.fetch_catalog(self, board, sort)
        import time as _time
        url = (board.base_url + f"futaba.php?mode=cat&sort={sort}"
               if sort > 0 else board.catalog_url)
        # ── cxyl を 100x100 に一時上書き（chars/pos/img はユーザ値を維持） ──
        # 注意: 起動時に .2chan.net 全体へ、板別に板ドメインへ、と複数ドメインに
        # cxyl cookie が併存し得る。板ドメインだけ上書きすると .2chan.net 側の
        # 旧値もサブドメイン一致で同時送信され、サーバがそちらを採用して 100x100 が
        # 効かない。よって「全 cxyl cookie 除去 → 100x100 を単一設定 → GET →
        # 元の cookie 群を完全復元」とする。
        # chars/pos/img は板別設定(catalog_cxyl_str)を正本とする。
        # get_cxyl() は複数ドメインに併存する cxyl cookie の先頭1個を返すため、
        # .2chan.net グローバル既定(chars=4 等)を拾って板別 chars を無視する不具合があった。
        _orig_cxyl = cxyl_base or self.get_cxyl()
        _saved_cxyl = [(c.domain, c.path, c.value)
                       for c in self.session.cookies if c.name == "cxyl"]
        try:
            _p = (_orig_cxyl or "14x6x6x0x0").split("x")
            while len(_p) < 5:
                _p.append("0")
            _p[0] = "100"; _p[1] = "100"
            self._clear_cxyl_cookies()
            self.set_cxyl_cookie("x".join(_p[:5]))   # 板ドメイン無し=.2chan.net 全体に単一設定
        except Exception:
            pass
        try:
            html = self._get_html(url, referer=board.url)
        finally:
            # 元の cxyl cookie 群を完全復元（描画フォールバック/per-board設定の汚染防止）
            try:
                self._clear_cxyl_cookies()
                for _dom, _path, _val in _saved_cxyl:
                    self.session.cookies.set("cxyl", _val, domain=_dom, path=_path)
            except Exception:
                pass
        if html is None:
            return None
        _t0 = _time.perf_counter()
        result = self._parse_catalog(html, board)
        return result

    def _parse_catalog(self, html: str, board: BoardInfo) -> list[CatalogEntry]:
        soup = BeautifulSoup(html, "html.parser")
        entries: list[CatalogEntry] = []
        cat_table = soup.find("table", id="cattable")
        if not cat_table: return []
        for td in cat_table.find_all("td"):
            a=td.find("a"); img=td.find("img"); fnt=td.find("font")
            if not a: continue                       # リンクなしはスキップ
            href=a.get("href",""); m=re.search(r"res/(\d+)\.htm",href)
            if not m: continue
            # 他サーバー・他板のスレリンク混入を除外（board_top と同様のガード）
            _full = urllib.parse.urljoin(board.base_url, href)
            if not _full.startswith(board.base_url):
                continue
            sml = td.find("small")
            title = sml.get_text(strip=True) if sml else ""
            # [id表示][ip表示][ID表示] などをスペースあり・なし両対応で除去
            import re as _re
            title = _re.sub(r'\[\s*(?:id|ip)\s*表示\s*\]', '', title, flags=_re.IGNORECASE).strip()
            is_red = False
            if sml:
                rf = sml.find("font", color=re.compile(r"^#?[Ff][Ff]0{4}$|^red$", re.I))
                is_red = bool(rf)
            # img なし = 文字のみスレ → thumb_url を空文字で登録
            thumb = urllib.parse.urljoin(board.base_url, img.get("src", "")) if img else ""
            # メール欄（td内にcnmがある場合）
            _email = ""
            _cnm = td.find("span", class_="cnm")
            if _cnm:
                _a = _cnm.find("a")
                if _a:
                    _href2 = _a.get("href", "")
                    if _href2.startswith("mailto:"):
                        _email = _href2[len("mailto:"):]
            entries.append(CatalogEntry(
                no         = int(m.group(1)),
                thumb_url  = thumb,
                res_count  = int("".join(c for c in fnt.get_text(strip=True) if c.isdigit()) or "0") if fnt else 0,
                thread_url = urllib.parse.urljoin(board.base_url, href),
                title      = title,
                email      = _email,
                is_red     = is_red,
                board      = board,
            ))
        board.current_saved = len(entries)
        # 板別 global_max_no を更新
        if entries:
            _update_board_max_no(self._settings, board.base_url,
                                 max(e.no for e in entries), f'catalog/{board.name}')
        return entries

    def fetch_board_top(self, board: BoardInfo) -> list[CatalogEntry]:
        if _aimg.is_aimg_board(board):
            # あいもげはカタログに全部入っている。板の情報（見ている人数・注意事項・
            # 添付の上限）だけ、ふたばの futaba.htm の代わりに API から入れる
            try:
                _aimg.apply_board_info(self, board)
            except Exception as e:
                print(f"[AIMG] 板の情報: {e}")
            return []
        html = self._get_html(board.url)
        return self._parse_board_top(html, board) if html else []

    def _parse_board_top(self, html: str, board: BoardInfo) -> list[CatalogEntry]:
        soup = BeautifulSoup(html, "html.parser")
        entries: list[CatalogEntry] = []; seen: set[int] = set()

        # ── 板情報テキストをパース（ページ下部の <hr> 間テキスト） ───────────
        desc_lines = []
        for tag in soup.find_all(string=True):
            txt = tag.strip()
            if not txt:
                continue
            m_viewers = re.search(r'(\d[\d,]+)人くらいが見てます', txt)
            if m_viewers:
                board.viewers = int(m_viewers.group(1).replace(',', ''))
            m_saved = re.search(r'保存数は([\d,]+)件', txt)
            if m_saved:
                board.max_saved = int(m_saved.group(1).replace(',', ''))
            # 説明文（1行以上ある意味のあるテキスト）を収集
            if len(txt) > 5 and tag.parent and tag.parent.name not in ('script', 'style', 'head'):
                desc_lines.append(txt)
        if not board.board_desc and desc_lines:
            board.board_desc = '\n'.join(desc_lines[:10])  # 先頭10行まで保持

        for a in soup.find_all("a", href=re.compile(r"res/\d+\.htm")):
            href=a.get("href",""); m=re.search(r"res/(\d+)\.htm",href)
            if not m: continue
            # 他サーバー・他板のスレリンク（コメント本文中の引用リンク等）を除外。
            # 解決後URLが自板の base_url 配下でなければ別板のNoなのでスキップ
            # （global_max_no への他板カウンタ混入 = 「異常増加スキップ」の根本原因）
            _full = urllib.parse.urljoin(board.base_url, href)
            if not _full.startswith(board.base_url):
                continue
            no=int(m.group(1))
            if no in seen: continue
            seen.add(no)
            # <div class="thre"> まで遡る（なければ直親）
            thre_div = a.find_parent("div", class_="thre") or a.parent
            thumb = ""
            if thre_div:
                img = thre_div.find("img", src=re.compile(r"/thumb/"))
                if img: thumb = urllib.parse.urljoin(board.base_url, img.get("src", ""))
            # メール欄（cnm の mailto: href）を取得
            email = ""
            if thre_div:
                cnm = thre_div.find("span", class_="cnm")
                if cnm:
                    _a = cnm.find("a")
                    if _a:
                        _href = _a.get("href", "")
                        if _href.startswith("mailto:"):
                            email = _href[len("mailto:"):]
            entries.append(CatalogEntry(no=no, thumb_url=thumb, res_count=0,
                thread_url=urllib.parse.urljoin(board.base_url, href),
                email=email, board=board))
        # 板別 global_max_no を更新
        if entries:
            _update_board_max_no(self._settings, board.base_url,
                                 max(e.no for e in entries), f'board_top/{board.name}')
        return entries

    def fetch_catalog_json(self, board: BoardInfo) -> Optional[dict]:
        """板単位 mode=json を取得し、各OPスレの email / id と存在Noを返す。

        GET /futaba.php?mode=json （res= を付けない板単位呼び出し）。
        ふたばのJSON API は UTF-8（HTMLページの Shift_JIS とは異なる）。

        戻り値 dict:
          "map" : {no(int): {"email","id","com","sub","thumb"}}  各OPスレの情報
          "nos" : set[int]                                       json に存在するスレNo集合
        失敗時は None（呼び出し側で隔離判定・バッジ補完をスキップさせる）。
        ※ json 内の "rsc" は板単位では連番インデックスでありレス数ではない点に注意。
        ※ 隔離スレ（カタログから消えて json に残る）合成用に com/sub/thumb も返す。
        """
        if _aimg.is_aimg_board(board):
            return None     # あいもげに隔離スレは無い（カタログが全部）
        import random as _rand, json as _json
        url = board.base_url + f"futaba.php?mode=json&{_rand.random()}"
        try:
            hdr = {
                "Referer": board.url,
                "Accept": "application/json, */*",
                "Cache-Control": "no-cache", "Pragma": "no-cache",
            }
            r = self.session.get(url, headers=hdr, timeout=self.timeout)
            if not r.ok:
                print(f"[CatalogJSON] fetch失敗: {r.status_code} {r.reason}")
                return None
            data = _json.loads(r.content.decode("utf-8", errors="replace"))
        except Exception as e:
            print(f"[CatalogJSON] error: {e}")
            return None
        res = data.get("res")
        if not isinstance(res, dict):
            return None
        info_map: dict = {}
        nos: set = set()
        for k, v in res.items():
            try:
                no = int(k)
            except (TypeError, ValueError):
                continue
            if not isinstance(v, dict):
                continue
            nos.add(no)
            _thumb = (v.get("thumb", "") or "").strip()
            _src = (v.get("src", "") or "").strip()
            if not _src and v.get("tim") and v.get("ext"):
                _src = f"src/{v.get('tim')}{v.get('ext')}"     # src が無い時はふたばの名前の決まりで作る
            info_map[no] = {
                "email": (v.get("email", "") or "").strip(),
                "id":    (v.get("id", "") or "").strip(),
                "com":   v.get("com", "") or "",
                "sub":   v.get("sub", "") or "",
                # 隔離スレ合成用に絶対URL化（json は "/b/thumb/..." 形式）
                "thumb": urllib.parse.urljoin(board.base_url, _thumb) if _thumb else "",
                # スレ画の元の画像と拡張子（カタログの GIF を動かす設定で使う）
                "src":   urllib.parse.urljoin(board.base_url, _src) if _src else "",
                "ext":   (v.get("ext", "") or "").strip().lower(),
            }
        return {"map": info_map, "nos": nos}

    # ── スレッド ──

    def fetch_raw_thread_html(self, board: BoardInfo, no: int) -> Optional[str]:
        """ログ保存(方式A)用: スレッドの原本HTML(広告込みの生htm)を取得して返す。
        ・成功時はディスクキャッシュを更新し、差分サイドカーをクリアする
          （フルGETで完全化されるため diff 不要）
        ・取得失敗時はディスクキャッシュの原本htmにフォールバックする
        ThreadData は作らず、生のHTML文字列のみ返す。"""
        if _aimg.is_aimg_board(board):
            return _aimg.fetch_raw_thread_html(self, board, no)
        url = board.base_url + f"res/{no}.htm"
        try:
            hdr: dict = {"Referer": board.url}
            hdr.update({
                "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "same-origin", "Sec-Fetch-User": "?1",
                "Cache-Control": "no-cache", "Pragma": "no-cache",
            })
            r = self.session.get(url, headers=hdr, timeout=self.timeout)
            if r.ok:
                html = r.content.decode("cp932", errors="replace")
                self._save_thread_cache(url, html)
                self._clear_diff_sidecar(url)
                print(f'[NET] fetch_raw_thread_html  ok  len={len(html)}  url={url}')
                return html
            print(f'[NET] fetch_raw_thread_html  status={r.status_code} → cache fallback')
        except Exception as e:
            print(f'[NET] fetch_raw_thread_html error: {e} → cache fallback')
        return self._load_thread_cache(url)

    def _get_retrying_transient(self, url: str, headers: dict):
        """GET して、502/503/504 なら少し待って取り直す（2回まで）。

        初めて開くスレ（逆NGが開いた直後など）は手元に控えが無いので、
        1回の 502 でエラー画面だけになり、そのまま放っておかれていた。
        すぐ取り直せば取れる事が多い。GET 専用（投稿には使わない）。
        呼ぶのは裏のスレッドから（待つ間も画面は止まらない）。"""
        r = self.session.get(url, headers=headers, timeout=self.timeout)
        for wait in _TRANSIENT_WAITS:
            if r.status_code not in _TRANSIENT_STATUS:
                break
            print(f'[NET] {r.status_code} {r.reason} → {wait:g}秒待って取り直す  url={url}')
            time.sleep(wait)
            r = self.session.get(url, headers=headers, timeout=self.timeout)
        return r

    def fetch_thread(self, board: BoardInfo, no: int) -> ThreadData:
        """
        スレッドを取得する。失敗時はキャッシュから復元する。
        取得成功時は data/log/{path}.htm にキャッシュを保存する。
        """
        if _aimg.is_aimg_board(board):
            return _aimg.fetch_thread(self, board, no)
        url = board.base_url + f"res/{no}.htm"
        now_str = datetime.datetime.now().strftime("%Y/%m/%d (%a) %H:%M:%S")
        print(f'[NET] fetch_thread  url={url}')
        try:
            hdr: dict = {"Referer": board.url}
            hdr.update({
                "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "same-origin", "Sec-Fetch-User": "?1",
                "Cache-Control": "no-cache", "Pragma": "no-cache",
            })
            r = self._get_retrying_transient(url, hdr)
            print(f'[NET] fetch_thread  status={r.status_code}  size={len(r.content)}B'
                  f'  encoding={r.encoding}')
            if not r.ok:
                # 4xx/5xx → キャッシュで代替
                cached = self._load_thread_cache(url)
                if cached:
                    thread = self._parse_thread(cached, board, no, url)
                    self._merge_diff_sidecar(url, thread)   # diff由来の末尾レス補完
                    self._apply_sodane_sidecar(url, thread)  # その後に届いたそうだね数
                    thread.is_cached    = True
                    thread.last_updated = now_str
                    thread.error        = f"{r.status_code} {r.reason}  (キャッシュ表示)"
                    print(f'[NET] fetch_thread  → cache fallback  res={len(thread.res_list)}')
                    return thread
                print(f'[NET] fetch_thread  → error, no cache')
                return ThreadData(
                    no=no, board=board,
                    title=f"No.{no} - {board.name}",
                    url=url, error=f"{r.status_code} {r.reason}",
                )
            # ふたばは charset=Shift_JIS を返すが、requestsの自動判定だと
            # Python厳密shift_jis扱いになり ①②(NEC拡張)が �@�A に化ける。
            # CP932で明示デコードする。
            html = r.content.decode("cp932", errors="replace")
            print(f'[NET] fetch_thread  html_len={len(html)}  decoded_ok=True')
            if len(html) >= 300_000:
                print(f'[NET] fetch_thread  WARNING: large html ({len(html)//1024}KB)  url={url}')
            # 削除で本文が消えたレスに、上書き前のキャッシュから本文を戻す。
            # 戻した状態で保存・解析するので、開き直しても本文が残る。
            html = self._restore_deleted_bodies(url, html)
            self._save_thread_cache(url, html)     # キャッシュ保存
            self._clear_diff_sidecar(url)          # フルGETで完全化 → diff不要
            thread = self._parse_thread(html, board, no, url)
            thread.last_updated    = now_str
            thread.received_count  = len(thread.res_list)
            res_count = len(thread.res_list)
            print(f'[NET] fetch_thread  parse done  res={res_count}'
                  f'  is_expiring={thread.is_expiring}')
            # 大きなスレッド（res200超 or html 200KB超）はメモリ情報も出力
            if res_count >= 200 or len(html) >= 200_000:
                if _psutil:
                    import os as _os
                    mb = _psutil.Process(_os.getpid()).memory_info().rss / 1024 / 1024
                    print(f'[MEM] rss={mb:.0f}MB  html_len={len(html)}  res={res_count}  url={url}')
                else:
                    print(f'[MEM] html_len={len(html)}  res={res_count}  url={url}')
                # 大容量スレのsoupオブジェクトはメモリを大量消費するため即時GC
                # （かかった時間を測る。掃除は gc.collect() と同じ）。
                # ただし画面のスレッドの時だけ。読み込みはふつう裏のスレッドで、
                # そこで掃除すると循環に入った Qt の部品を裏で壊してしまう
                # （掃除を画面のスレッドに固めている理由。main_window の _gc_timer）。
                # 裏の時は、画面のスレッドの定期の掃除（10 秒ごと）に任せる
                if threading.current_thread() is threading.main_thread():
                    try:
                        from futaba2b_freeze import gc_collect_timed
                        gc_collect_timed("大きなスレの読み込み後")
                    except ImportError:
                        gc.collect()
            return thread
        except requests.RequestException as e:
            print(f'[NET] fetch_thread  RequestException: {e}')
            cached = self._load_thread_cache(url)
            if cached:
                thread = self._parse_thread(cached, board, no, url)
                self._merge_diff_sidecar(url, thread)   # diff由来の末尾レス補完
                self._apply_sodane_sidecar(url, thread)  # その後に届いたそうだね数
                thread.is_cached    = True
                thread.last_updated = now_str
                thread.error        = f"接続エラー (キャッシュ表示): {e}"
                return thread
            return ThreadData(
                no=no, board=board,
                title=f"No.{no} - {board.name}",
                url=url, error=str(e),
            )
        except Exception as e:
            tb = traceback.format_exc()
            print(f'[NET] fetch_thread  UNHANDLED EXCEPTION: {e}\n{tb}')
            return ThreadData(
                no=no, board=board,
                title=f"No.{no} - {board.name}",
                url=url, error=f"内部エラー: {e}",
            )

    def _parse_thread(self, html: str, board: BoardInfo, no: int, url: str) -> ThreadData:
        print(f'[NET] _parse_thread  start  html_len={len(html)}  parser={_BS4_PARSER}  url={url}')
        # <script>/<style>を除去してからパース（大容量HTML対策）
        _html_to_parse = re.sub(r'<script[^>]*>.*?</script>', '', html,
                                flags=re.DOTALL | re.IGNORECASE)
        _html_to_parse = re.sub(r'<style[^>]*>.*?</style>', '', _html_to_parse,
                                flags=re.DOTALL | re.IGNORECASE)
        # ── charset宣言metaを除去 ──────────────────────────────────────────
        # htmlは既に cp932 で正しくデコード済みのUnicode。だが
        # <META http-equiv="Content-type" content="text/html; charset=Shift_JIS">
        # が残っていると、BS4経由でlxml(libxml2)がこの宣言を信じて入力を
        # Shift_JISとして再デコードしようとし、UTF-8側のバイト列で
        # "input conversion failed" を起こした地点以降を切り捨てる
        # （= 末尾レス欠落。1000レスが957等に化ける。画像/特定文字が多いスレほど
        #   変換失敗バイトに早く当たり欠落数が増える）。charset宣言を取り除いて
        # libxml2がShift_JISを選べないようにする。
        _html_to_parse, _meta_n = re.subn(
            r'<meta[^>]*charset[^>]*>', '', _html_to_parse, flags=re.IGNORECASE)
        if _meta_n:
            print(f'[NET] _parse_thread  charset-meta removed x{_meta_n}  no={no}')
        _stripped = len(html) - len(_html_to_parse)
        if _stripped > 0:
            print(f'[NET] _parse_thread  stripped  {len(html)}B->{len(_html_to_parse)}B (-{_stripped}B)')
        # 設定値KBを超えるHTMLは同時1スレッドに制限（並行パースによるメモリ不足防止）
        _sem_thresh = getattr(self._settings, 'parse_sem_kb', 50) * 1024
        _use_sem = (len(_html_to_parse) >= _sem_thresh)
        if _use_sem:
            print(f'[NET] _parse_thread  waiting sem  {len(_html_to_parse)//1024}KB  no={no}')
            _large_parse_sem.acquire()
            print(f'[NET] _parse_thread  sem acquired  no={no}')
        try:
            try:
                soup = BeautifulSoup(_html_to_parse, _BS4_PARSER)
            except RecursionError:
                print(f'[NET] _parse_thread  RecursionError with {_BS4_PARSER}, fallback lxml')
                try:
                    soup = BeautifulSoup(_html_to_parse, 'lxml')
                except Exception as _e2:
                    print(f'[NET] _parse_thread  fallback also failed: {_e2}')
                    raise
        finally:
            if _use_sem:
                _large_parse_sem.release()
                print(f'[NET] _parse_thread  sem released  no={no}')
        print(f'[NET] _parse_thread  soup_ok  no={no}')
        import re as _re
        title=soup.title.get_text(strip=True) if soup.title else f"No.{no}"
        # ふたばの <title> は「スレ名 - 板名」形式。スレ名が空のスレ（subjectなし・
        # bodyのみ。例: ｷﾀ━━(ﾟ∀ﾟ)━━ !!!!!）では <title> が板名だけになる。
        # board.name は短縮名（例「二次元裏」）で <title> 末尾の正式名（例「二次元裏＠ふたば」）
        # と完全一致しないことがあるため、以下のいずれかなら blockquote 本文をタイトルにする：
        #   ① title が board.name と一致 / 空
        #   ② title に " - " が無い（=スレ名部分が存在しない＝板名のみ）
        #   ③ " - " 手前のスレ名部分が空
        _title_subject = title.split(" - ", 1)[0].strip() if " - " in title else ""
        _is_board_only = (
            title == board.name
            or not title
            or " - " not in title
            or not _title_subject
        )
        if _is_board_only:
            bq = soup.find("blockquote")
            if bq:
                # <br> のみを改行として扱う（<font>等インライン要素では改行を入れない。
                # IP表示の [ ] が <font> で分断されるのを防ぐ）。元soupを壊さないため
                # blockquoteを文字列から再パースしたコピーに対して処理する
                from bs4 import BeautifulSoup as _BS
                bq_copy = _BS(str(bq), "html.parser")
                for _br in bq_copy.find_all("br"):
                    _br.replace_with("\n")
                bq_text = bq_copy.get_text()
                if bq_text:
                    lines = [l.strip() for l in bq_text.splitlines() if l.strip()]
                    # 先頭がIP表示行（行全体が [xxx]）ならスキップして次行をタイトルに
                    while lines and _re.match(r'^\[[^\]]*\]$', lines[0]):
                        lines.pop(0)
                    bq_text = lines[0] if lines else ""
                    title = bq_text[:50] if bq_text else title
        else:
            # 通常スレ: <title>=「スレ名 - 板名」→ スレ名のみを採用（末尾の板名を除去）
            title = _title_subject or title
        # ── メール欄に ・3・ 指定のスレはタイトル先頭に [IPアドレス] が付くため除去 ──
        # どの経路（<title>由来・body由来）で作られたタイトルでも最後に共通で掃除する
        title = _re.sub(r'^\s*\[[^\]]*\]\s*', '', title).strip() or title
        thread=ThreadData(no=no, board=board, title=title, url=url)
        span=soup.find("span",class_="cntd")
        if span: thread.expiry=span.get_text(strip=True)
        # 落ちかけ判定: contdisp を赤字にする JS が存在するか
        # 例: m();if(document.getElementById("contdisp")!=null){...style.color="#ff0000"};
        thread.is_expiring = 'contdisp' in html and 'style.color' in html and 'ff0000' in html
        # 1000レス上限判定: <span class="maxres">上限1000レスに達しました</span>
        # 空のmaxresスパンが存在する場合があるのでテキストも確認する
        _maxres = soup.find('span', class_='maxres')
        thread.is_full = bool(_maxres and _maxres.get_text(strip=True))
        # 削除された記事数
        ddnum=soup.find("span",id="ddnum")
        if ddnum:
            try: thread.deleted_count=int(ddnum.get_text(strip=True))
            except ValueError: pass

        # ── 板情報をスレHTMLの <table class="ftb2"> から取得してboard に反映 ──
        ftb2 = soup.find("table", class_="ftb2")
        if ftb2:
            chui = ftb2.find("td", class_="chui")
            if chui:
                ul = chui.find("ul")
                if ul:
                    rules_lines = []
                    for li in ul.find_all("li", recursive=False):
                        # カタログリンク行は除外
                        if "catlink" in (li.get("class") or []):
                            continue
                        txt = li.get_text(separator=" ", strip=True)
                        if not txt:
                            continue
                        # 視聴者数: "現在1944人くらいが見てます"
                        m_v = re.search(r'(\d[\d,]*)人くらいが見てます', txt)
                        if m_v:
                            board.viewers = int(m_v.group(1).replace(',', ''))
                        # 保存数: "保存数はn件"
                        m_s = re.search(r'保存数は([\d,]+)件', txt)
                        if m_s:
                            board.max_saved = int(m_s.group(1).replace(',', ''))
                        rules_lines.append(txt)
                    board.board_rules_text = '\n'.join(rules_lines)
                    board.board_rules_html = str(ul)

        # ── 添付ファイルサイズ上限を投稿フォームの MAX_FILE_SIZE から取得 ──
        # （script/style/charset-meta 除去後も投稿フォームは soup に残る）
        _mfs = soup.find("input", attrs={"name": "MAX_FILE_SIZE"})
        if _mfs is not None:
            try:
                _mfs_v = int(str(_mfs.get("value", "")).strip())
                if _mfs_v > 0:
                    board.max_file_bytes = _mfs_v
            except (ValueError, TypeError):
                pass

        op=self._parse_op(soup, board, no)
        if op: thread.res_list.append(op)
        for tbl in soup.find_all("table", attrs={"border":"0"}):
            rtd=tbl.find("td",class_="rtd")
            if rtd:
                res=self._parse_res_node(rtd, board)
                if res: thread.res_list.append(res)

        # cnmスパンが1件もない板（img板等）はhas_name_field=False
        if not soup.find("span", class_="cnm"):
            board.has_name_field = False

        # ── レスに画像を添付できる板かどうか ──────────────────────────────
        # 返信フォーム(id="fm")に upfile 欄があるかで判断する。img板には
        # 無く、送っても捨てられる（手描きだけで投稿すると本文が空扱いになり
        # 「何か書いてください」で弾かれる）。
        _fm = soup.find("form", attrs={"id": "fm"})
        if _fm is not None:
            board.can_upload_res = _fm.find(
                "input", attrs={"type": "file"}) is not None

        # global_max_no = スレOPのNo.最大値（レスNoは使わない）
        # OP No.＝そのスレが作成された時点のカウンタ値 → 板の現在位置の正確な指標
        # 板別 global_max_no を更新（OP No. および最新レスNo の大きい方を使用）
        _max_res_no = max((r.no for r in thread.res_list), default=thread.no)
        _gmax_no = max(thread.no, _max_res_no)
        _update_board_max_no(self._settings, board.base_url, _gmax_no,
                             f'thread/{thread.no}')

        # soupオブジェクトへの参照を明示的に解放（大容量HTMLのメモリ節約）
        del soup
        return thread

    def _parse_op(self, soup, board, no) -> Optional[ResData]:
        tu=iu=iname=""; isz=tw=th=0; fsz=0

        # img板判定: OPが div.thre で構成されている
        thre = soup.find("div", class_="thre")
        is_img_board = (thre is not None)

        # サムネ取得（img板: thre内、may板: soup全体）
        ctx = thre if is_img_board else soup
        ti = None
        op_a = None
        if is_img_board:
            # OP自身のメディアは返信(td.rtd)の外にある。「サムネ保存しない」ログでは
            # OPサムネが /thumb/ → /src/ に差し替わり、旧来の find(img, /thumb/) が
            # OP画像を素通りして返信(動画)の /thumb/ サムネを誤取得し、OPに動画ファイル名が
            # 混入していた。/thumb/・/src/ を問わず、form・td.rtd の外にある最初の
            # 画像リンク(<a href=src><img></a>)をOP自身のメディアとして採用する。
            for a in ctx.find_all("a", href=_SRC_HREF_RE):
                if a.find_parent("form") or a.find_parent("td", class_="rtd"):
                    continue
                if a.find("img"):
                    op_a = a
                    break
            if op_a is not None:
                ti = op_a.find("img")
        if op_a is not None and ti is not None:
            tu=urllib.parse.urljoin(board.base_url,ti.get("src",""))
            tw=int(ti.get("width",0) or 0); th=int(ti.get("height",0) or 0)
            m=re.match(r"(\d+)",ti.get("alt",""))
            if m: isz=int(m.group(1))
            full=op_a.get("href",""); iu=urllib.parse.urljoin(board.base_url,full)
            iname=full.split("/")[-1]
        else:
            # OP画像が削除されると（30超スレでOP画像を消すと本文が「ｷﾀ━━━」化）
            # ctx(thre)内の最初のサムネが最初の返信(td.rtd内)画像になり、OPに
            # 別レスの画像/動画が誤表示される。返信(td.rtd)・フォームの外にある
            # サムネのみをOP画像として採用する。
            ti = None
            for _ti in ctx.find_all("img", src=_THUMB_SRC_RE):
                if _ti.find_parent("form") or _ti.find_parent("td", class_="rtd"):
                    continue
                ti = _ti
                break
            if ti:
                tu=urllib.parse.urljoin(board.base_url,ti.get("src",""))
                tw=int(ti.get("width",0) or 0); th=int(ti.get("height",0) or 0)
                m=re.match(r"(\d+)",ti.get("alt",""))
                if m: isz=int(m.group(1))
                pa=ti.find_parent("a")
                if pa:
                    full=pa.get("href",""); iu=urllib.parse.urljoin(board.base_url,full)
                    iname=full.split("/")[-1]

        # OP ファイルサイズ: "画像ファイル名：<a>name</a>-(N B)" 形式
        if iu:
            src_ctx = thre if is_img_board else soup
            for a in src_ctx.find_all("a", href=_SRC_HREF_RE):
                if a.find_parent("form"): continue
                if not a.find("img"):
                    nxt = a.next_sibling
                    if nxt:
                        m2 = _FSIZE_RE.search(str(nxt))
                        if m2: fsz = int(m2.group(1))
                    break

        # No.取得
        cno_ctx = thre if is_img_board else soup
        cno=cno_ctx.find("span",class_="cno"); rno=no
        if cno:
            m2=_RES_NO_RE.search(cno.get_text())
            if m2: rno=int(m2.group(1))

        # name / email（cnmがあれば取得。img板でも may板 等 cnm がある板に対応）
        name=email=""
        cnm_ctx = thre if is_img_board else soup
        cnm=cnm_ctx.find("span",class_="cnm")
        if cnm:
            a=cnm.find("a")
            if a:
                href = a.get("href", "")
                if href.startswith("mailto:"):
                    email = href[len("mailto:"):]
                    name  = a.get_text(strip=True)
                else:
                    name = a.get_text(strip=True)
            else:
                name=cnm.get_text(strip=True)

        # 日時（cnw）
        cnw_ctx = thre if is_img_board else soup
        cnw=cnw_ctx.find("span",class_="cnw")
        if cnw:
            cnw_a = cnw.find("a")
            if cnw_a and cnw_a.get("href","").startswith("mailto:"):
                email = cnw_a.get("href","")[len("mailto:"):]
            # ID表示スレのOPは日時が <a href="mailto:id表示"> で囲まれ、
            # ID は <a> の外に出る（例: <a>26/07/19(日)08:25:24</a> ID:xxxx）。
            # separator なしの get_text(strip=True) は各テキストを詰めて連結する
            # ため "…08:25:24ID:xxxx" となり、\bID: が境界なしでマッチせず
            # スレを立てた人のIDだけ取れなくなっていた。空白で連結する。
            dts = _clean_datetime_str(cnw.get_text(separator=" ", strip=True))
            # アニメGIFの印は注釈なので get_text では取れない。span のHTMLで見る
            is_anime_gif = _ANIME_GIF_MARK in str(cnw)
        else:
            dts = ""
            is_anime_gif = False

        # csb（img板はcsbなし → 空文字、may板等はcsb取得）
        csb_ctx = thre if is_img_board else soup
        csb_el = csb_ctx.find("span",class_="csb")
        csb_text = csb_el.get_text(strip=True) if csb_el else ""

        # trip（cnmまたはcnteから取得）
        trip = ""
        trip_ctx = thre if is_img_board else soup
        trip_el = trip_ctx.find("span",class_="cnm") or trip_ctx.find("span",class_="cnte")
        if trip_el:
            raw = trip_el.get_text(strip=True)
            m_trip = _TRIP_RE.search(raw)
            trip = m_trip.group(0) if m_trip else ""

        # コメント（blockquote）
        bq_ctx = thre if is_img_board else soup
        bq=bq_ctx.find("blockquote"); ch=str(bq) if bq else ""; ct=_blockquote_text(bq)

        # そうだね
        sod=0
        sod_ctx = thre if is_img_board else soup
        s=sod_ctx.find("a",class_="sod",id=f"sd{no}")
        if s:
            m3=_SODANE_RE.search(s.get_text())
            if m3: sod=int(m3.group(1))

        # ID/IP (cnwテキスト内)
        dts, id_str, ip_str = _split_idip(dts)

        return ResData(no=rno,name=name,trip=trip,email=email,datetime_str=dts,subject="",
            comment_html=ch,comment_text=ct,image_url=iu,thumb_url=tu,
                    csb=csb_text,
            image_name=iname,image_size=isz,thumb_w=tw,thumb_h=th,sodane=sod,is_op=True,
            res_idx=0,file_size_bytes=fsz,id_str=id_str,ip_str=ip_str,
            is_anime_gif=is_anime_gif)

    def _parse_res_node(self, node, board) -> Optional[ResData]:
        cno=node.find("span",class_="cno")
        if not cno: return None
        m=_RES_NO_RE.search(cno.get_text())
        if not m: return None
        rno=int(m.group(1))
        cnm=node.find("span",class_="cnm"); name=email=""
        if cnm:
            a=cnm.find("a")
            if a:
                href = a.get("href", "")
                if href.startswith("mailto:"):
                    email = href[len("mailto:"):]
                    name  = a.get_text(strip=True)
                else:
                    name = a.get_text(strip=True)
            else: name=cnm.get_text(strip=True)
        cnw=node.find("span",class_="cnw")
        if cnw:
            # img板: cnwの日付が <a href="mailto:..."> で囲まれている場合がある
            cnw_a = cnw.find("a")
            if cnw_a and cnw_a.get("href","").startswith("mailto:"):
                email = cnw_a.get("href","")[len("mailto:"):]
            # 日時とIDが別テキストに分かれるため空白で連結する（OPと同じ理由）
            dts = _clean_datetime_str(cnw.get_text(separator=" ", strip=True))
            # アニメGIFの印は注釈なので get_text では取れない。span のHTMLで見る
            is_anime_gif = _ANIME_GIF_MARK in str(cnw)
        else:
            dts = ""
            is_anime_gif = False
        # csb（感情）を正しく取得。csbがない板（img板等）は空文字
        csb_el = node.find("span", class_="csb")
        csb_text = csb_el.get_text(strip=True) if csb_el else ""
        # trip は名前に付く !◆ から始まるものだけ
        cnm_el = cnm   # 冒頭で取得済みのものを再利用（二重ツリー走査防止）
        trip = ""
        if cnm_el:
            raw = cnm_el.get_text(strip=True)
            m_trip = _TRIP_RE.search(raw)
            trip = m_trip.group(0) if m_trip else ""
        bq=node.find("blockquote"); ch=str(bq) if bq else ""; ct=_blockquote_text(bq)
        # 削除判定: ① テーブルに class="deleted" がある、または
        # ② blockquote内の <font color="#ff0000"> の前に "[" がない
        _tbl_cls = node.parent.parent.get("class", []) if (
            node.parent and node.parent.parent) else []
        isdel = "deleted" in _tbl_cls
        if not isdel:
            _font_el = bq.find("font", color="#ff0000") if bq else None
            if _font_el:
                _prev = _font_el.previous_sibling
                _prev_str = str(_prev) if _prev is not None else ""
                # dice の出目(dice1d4=<font color="#ff0000">4 (4)</font>)や引用行中の
                # 赤文字は削除通知ではない。削除通知は blockquote 直下の裸の赤font。
                # dice等の赤fontは引用色(#789922)fontの内側に入る（両パーサで確認）。
                # 直前が dice 式のケースも保険で除外する。
                _is_content_red = (
                    _font_el.find_parent("font", color="#789922") is not None
                    or "dice" in _prev_str.lower())
                if not _is_content_red:
                    isdel = "[" not in _prev_str   # "[" があればIP表示、なければ削除
        sod=0; s=node.find("a",class_="sod")
        if s:
            m2=_SODANE_RE.search(s.get_text())
            if m2: sod=int(m2.group(1))
        # rsc: スレ内連番
        rsc=node.find("span",class_="rsc")
        res_idx=0
        if rsc:
            try: res_idx=int(rsc.get_text(strip=True))
            except ValueError: pass
        tu=iu=iname=""; isz=tw=th=0; fsz=0
        ti=node.find("img",src=_THUMB_SRC_RE)
        if ti:
            tu=urllib.parse.urljoin(board.base_url,ti.get("src",""))
            tw=int(ti.get("width",0) or 0); th=int(ti.get("height",0) or 0)
            pa=ti.find_parent("a")
            if pa:
                full=pa.get("href",""); iu=urllib.parse.urljoin(board.base_url,full)
                iname=full.split("/")[-1]
        # ファイルサイズ: テキストリンクの後 "-(N B)"
        if iu:
            for a in node.find_all("a", href=_SRC_HREF_RE):
                if not a.find("img"):
                    nxt = a.next_sibling
                    if nxt:
                        m3 = _FSIZE_RE.search(str(nxt))
                        if m3: fsz = int(m3.group(1))
                    fn = a.get_text(strip=True)
                    if fn: iname = fn
                    break
        dts, id_str, ip_str = _split_idip(dts)
        return ResData(no=rno,name=name,trip=trip,email=email,datetime_str=dts,subject="",
            comment_html=ch,comment_text=ct,image_url=iu,thumb_url=tu,
            image_name=iname,image_size=isz,thumb_w=tw,thumb_h=th,
            sodane=sod,is_op=False,is_deleted=isdel,
            res_idx=res_idx,file_size_bytes=fsz,id_str=id_str,ip_str=ip_str,csb=csb_text,
            is_anime_gif=is_anime_gif)



    def fetch_thread_diff(self, board: "BoardInfo", no: int, start_no: int,
                          timeout: float | None = None) -> dict:
        """
        JSON差分APIでスレの新着レスのみ取得する。
        GET /futaba.php?mode=json&res={no}&start={start_no}&{乱数}
        timeout: 待つ秒数（省略時は self.timeout）

        戻り値 dict:
          "new_res"   : list[ResData]  新着レスのリスト（なければ空リスト）
          "rsc"       : int            現在の総レス数（新着の最後のrscフィールド）
          "is_full"   : bool           maxres が空でない = 1000レス到達
          "die"       : str            スレ落ち予定時刻文字列 ("03:47" 形式)
          "dielong"   : str            スレ落ち予定日時 (RFC形式)
          "nowtime"   : int            サーバー現在時刻 (Unixタイム)
          "sd"        : dict           そうだね数 {レスNo文字列: 件数文字列}
          "error"     : str            エラー文字列（正常時は空）
        """
        if _aimg.is_aimg_board(board):
            return _aimg.fetch_thread_diff(self, board, no, start_no, timeout=timeout)
        import random as _rand, json as _json
        result = {
            "new_res": [], "rsc": 0, "is_full": False, "is_dead": False,
            "die": "", "dielong": "", "nowtime": 0, "sd": {}, "error": ""
        }
        url = board.base_url + f"futaba.php?mode=json&res={no}&start={start_no}&{_rand.random()}"
        try:
            hdr = {
                "Referer": board.base_url + f"res/{no}.htm",
                "Accept": "application/json, */*",
                "Cache-Control": "no-cache", "Pragma": "no-cache",
            }
            r = self.session.get(url, headers=hdr, timeout=timeout or self.timeout)
            if not r.ok:
                result["error"] = f"{r.status_code} {r.reason}"
                return result
            # ふたばのJSON差分API(futaba.php?mode=json)は application/json; charset=utf-8。
            # HTMLページ(Shift_JIS)とは異なり UTF-8 なので UTF-8 でデコードする。
            # （cp932でデコードすると自動更新で取得する新着レスが文字化けする）
            data = _json.loads(r.content.decode("utf-8", errors="replace"))
        except Exception as e:
            result["error"] = str(e)
            return result

        result["die"]      = data.get("die", "")
        result["dielong"]  = data.get("dielong", "")
        result["nowtime"]  = data.get("nowtime", 0)
        _sd_raw = data.get("sd", {})
        # sd がlistで返ってくる場合（そうだね0件時は空配列 [] が正常仕様）
        if isinstance(_sd_raw, dict):
            result["sd"] = _sd_raw
        else:
            if _sd_raw:   # 空でないlist等、想定外の形だけ警告
                print(f"[SD] warn: sd is {type(_sd_raw).__name__} (expected dict), raw={repr(_sd_raw)[:120]}")
            result["sd"] = {}
        result["is_full"]  = bool(data.get("maxres", ""))
        # dielong が 1972年以前 = Unixエポック付近 → スレ落ち
        _dielong = result["dielong"]
        if _dielong:
            try:
                from email.utils import parsedate_to_datetime as _pdt
                _dt = _pdt(_dielong)
                result["is_dead"] = (_dt.year < 1972)
            except Exception:
                pass

        res_dict = data.get("res", {})
        if not res_dict:
            return result  # 新着なし

        new_res = []
        for res_no_str, rd in res_dict.items():
            try:
                rno = int(res_no_str)
            except ValueError:
                continue
            com_html = rd.get("com", "")
            # 改行コードを <br> に変換（HTMLではなくテキストで来る場合の正規化）
            com_text = com_html.replace("<br>", "\n").replace("<br/>", "\n")
            # HTMLタグ除去でプレーンテキスト。実体参照(&gt; 等)も復号する。
            # 通常のHTML解析経路は get_text() で復号済みのため差分経路でも揃える。
            # 復号しないと comment_text に &gt; が残り、引用時に「>」が「&gt;」になる。
            # 順序: 先にタグ除去 → その後 unescape（エスケープされた < > を誤って
            # タグ除去しないようにするため）。
            import re as _re, html as _html
            com_text_plain = _html.unescape(_re.sub(r"<[^>]+>", "", com_text)).strip()

            ext  = rd.get("ext", "")
            tim  = rd.get("tim", "")
            src  = rd.get("src", "")
            thumb = rd.get("thumb", "")
            # src/thumb が相対パスなら絶対URLに
            # /b/src/... のような絶対パスも urljoin で正しく結合する
            _host_base = board.base_url.split("/", 3)[:3]  # ['https:', '', 'may.2chan.net']
            _host = "/".join(_host_base) + "/"             # 'https://may.2chan.net/'
            if src and not src.startswith("http"):
                src = _host + src.lstrip("/") if src.startswith("/") else board.base_url + src
            if thumb and not thumb.startswith("http"):
                thumb = _host + thumb.lstrip("/") if thumb.startswith("/") else board.base_url + thumb
            # ext がある場合はsrcを構築（src が空のケース対応）
            if ext and tim and not src:
                src   = f"{board.base_url}src/{tim}{ext}"
                thumb = f"{board.base_url}thumb/{tim}s.jpg"
            iname = f"{tim}{ext}" if tim and ext else ""

            rsc = rd.get("rsc", 0)
            # now にはHTMLと同じ <!--AnimationGIF--> が入っている事がある。
            # そのまま渡すと日時の後ろに注釈の文字がそのまま出るので取り除く。
            _now_raw = str(rd.get("now", "") or "")
            # id の欄（「ID:…」「IP:…」）は htm の日時欄と同じ形にして読む
            _dts, _id_str, _ip_str = _json_idip(
                _clean_datetime_str(_now_raw), rd.get("id", ""), rd.get("ip", ""))
            res = ResData(
                no=rno,
                name=rd.get("name", ""),
                trip="",
                email=rd.get("email", ""),
                datetime_str=_dts,
                is_anime_gif=(_ANIME_GIF_MARK in _now_raw),
                subject=rd.get("sub", ""),
                comment_html=com_html,
                comment_text=com_text_plain,
                image_url=src,
                thumb_url=thumb,
                image_name=iname,
                image_size=rd.get("w", 0) * rd.get("h", 0),  # ピクセル数
                # JSONの w/h はサムネの表示寸法（HTMLの<img width/height>と同値）。
                # 0のままだと差分由来レスだけ width/height 属性なしで描画され、
                # flexレイアウト内でサムネが実寸より小さく表示されることがある。
                thumb_w=rd.get("w", 0), thumb_h=rd.get("h", 0),
                sodane=0,
                is_op=False,
                res_idx=rsc,
                file_size_bytes=rd.get("fsize", 0),
                id_str=_id_str,
                ip_str=_ip_str,
                # 感情欄（無念など）。差分APIには入っていないので空にする。
                # ResData の既定値は "無念" で、そのままだと感情欄が無い板
                # （img板等）でも自動更新で足したレスにだけ「無念」が出る。
                # 空にしておけば描画側が板に合わせて出し分ける。
                csb=str(rd.get("csb", "") or ""),
            )
            new_res.append(res)
            if rsc:
                result["rsc"] = rsc

        # レスNoでソート（辞書の順序が保証されない場合のため）
        new_res.sort(key=lambda r: r.no)
        result["new_res"] = new_res
        return result

    def delete_res(self, board: "BoardInfo", no: int, pwd: str,
                   onlyimg: bool = False,
                   thread_url: str = "") -> tuple[bool, str]:
        """記事削除 (usrdel mode) – Referer はスレッドURL"""
        if _aimg.is_aimg_board(board):
            return _aimg_post.delete_post(self, board, no, pwd, onlyimg)
        import urllib.parse as _up
        onlyimgdel = "on" if onlyimg else ""
        safe_pwd   = _up.quote(pwd, safe="")
        data    = f"{no}=delete&responsemode=ajax&pwd={safe_pwd}&onlyimgdel={onlyimgdel}&mode=usrdel"
        parsed  = _up.urlparse(board.url)
        host    = parsed.hostname or ""
        referer = thread_url or board.url  # スレURLを優先
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": referer,
            "Origin": f"https://{host}",
        }
        try:
            resp = self.session.post(
                board.post_url, data=data, headers=headers, timeout=self.timeout)
            # ふたばは Shift_JIS でエラーメッセージを返すため明示的にデコード
            body = resp.content.decode("cp932", errors="replace").strip()
            if body == "ok":
                return True, "登録しました"
            # サーバーによって "OK" や空レスポンスで成功することがある
            if resp.status_code == 200 and not body:
                return True, "登録しました"
            return False, body[:200] or "削除に失敗しました"
        except Exception as e:
            return False, str(e)

    def report_del(self, board: "BoardInfo", no: int,
                   thread_url: str = "") -> tuple[bool, str]:
        """削除依頼を board と同じサーバーの /del.php に送信"""
        if _aimg.is_aimg_board(board):
            if _aimg.is_mix(board) and _aimg.slug_of(thread_url or ""):
                # あいもげの総合（全板）から: そのスレの本当の板へ送る
                board = BoardInfo(name="", url=_aimg.board_url(_aimg.slug_of(thread_url)))
            ok, msg, _c = _aimg_post.react(self, board, no, "del")
            return ok, msg
        import urllib.parse as _up
        parsed  = _up.urlparse(board.url)
        host    = parsed.hostname or ""
        # bcode: board.url の path 1段目 (例: /b/futaba.htm → "b", /junbi/futaba.htm → "junbi")
        bcode   = parsed.path.strip("/").split("/")[0]
        # del.php は www.2chan.net ではなく board と同じサーバーに送る
        del_url = f"https://{host}/del.php"
        referer = thread_url or board.url
        data    = f"mode=post&b={bcode}&d={no}&reason=110&responsemode=ajax"
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": referer,
            "Origin":  f"https://{host}",
        }
        try:
            resp = self.session.post(
                del_url, data=data, headers=headers, timeout=self.timeout)
            body = resp.content.decode("cp932", errors="replace").strip()
            print(f"[REPORT_DEL] status={resp.status_code}  body={body[:80]!r}")
            return (True, "登録しました") if body == "ok" else (False, body[:200] or "削除依頼に失敗しました")
        except Exception as e:
            return False, str(e)

    def post_sodane(self, board: "BoardInfo", res_no: int) -> int:
        """
        そうだね (いいね) を送信して更新後のカウントを返す。
        GET /sd.php?{board_code}.{res_no}
        """
        if _aimg.is_aimg_board(board):
            ok, msg, cnt = _aimg_post.react(self, board, res_no, "up")
            # 送れなかった訳（あいもげは条件がある）を画面で知らせるために残す
            self.last_sodane_error = "" if ok else msg
            if not ok:
                print(f"[AIMG] そうだね: {msg}")
            return cnt if ok else -1
        parsed = urllib.parse.urlparse(board.url)
        hostname = parsed.hostname or ""
        board_code = parsed.path.split("/")[1] if parsed.path else ""
        # Charles ログで確認: そうだねは http で送信される
        url = f"https://{hostname}/sd.php?{board_code}.{res_no}"
        try:
            r = self.session.get(url, headers={"Referer": board.url}, timeout=self.timeout)
            if r.ok:
                try:
                    return int(r.text.strip())
                except ValueError:
                    pass
        except Exception as e:
            print(f"[Sodane] エラー: {e}")
        return -1

    @staticmethod
    def content_length_ok(headers, got: int) -> bool:
        """届いたバイト数が Content-Length と合っているか。

        通信が切れた時はたいてい例外になるが、サーバーが静かに早く閉じると
        そのまま終わってしまう。それを掴まないと、途中までしか無い画像を
        キャッシュへ残し、以後そのファイルがあるだけで正しいものとして
        使われてしまう（開き直しても欠けたまま）。

        ヘッダが無い・圧縮されている時は確かめようがないので True を返す
        （圧縮されているとヘッダの数は圧縮後、手元の数は展開後で合わない）。"""
        try:
            if (headers.get("content-encoding") or "").strip():
                return True
            total = int(headers.get("content-length", 0) or 0)
        except (TypeError, ValueError, AttributeError):
            return True
        return total <= 0 or got >= total

    def drop_image_cache(self, url: str) -> None:
        """その画像の控え（メモリ・ディスク）を捨てる。取り直しの前段。"""
        if not url:
            return
        old = self._img_cache.pop(url, None)
        if old is not None:
            self._img_cache_bytes -= len(old)
        self._prefetch_seen.discard(url)
        try:
            self._img_disk_path(url).unlink(missing_ok=True)
        except OSError as e:
            print(f"[ImgCache] 削除できません [{url}]: {e}")

    def refetch_image(self, url: str) -> Optional[bytes]:
        """控えを捨てて、その画像をもう一度取ってくる。

        途中までしか届かなかった画像を手で取り直すための入口。
        取れた時だけ控え直すので、失敗しても欠けたものが残ることはない。"""
        self.drop_image_cache(url)
        return self.fetch_image_bytes(url, retry_404=True)

    def fetch_image_bytes(self, url: str, retry_404: bool = False,
                          accept: Optional[str] = None) -> Optional[bytes]:
        """
        画像データを返す。
        1) メモリキャッシュ → 2) ディスクキャッシュ → 3) HTTP の順で探す。
        retry_404=True の場合、404/接続エラー時に間隔を空けて数回リトライする。
        スレ落ち直後の自動保存で、ふたば側のスレ削除処理中に src/ が一時的に
        404 を返すケース（少し待つと取得できる）を救済するため。
        accept を渡すと、送る Accept をそれにする（URL から添付する時に使う）。
        """
        # メモリキャッシュ
        if url in self._img_cache:
            return self._img_cache[url]
        # ディスクキャッシュ
        cache_path = self._img_disk_path(url)
        if cache_path.exists():
            data = cache_path.read_bytes()
            self._store_img_cache(url, data)
            return data
        # HTTP 取得（ブラウザの <img> 読込と同等のヘッダを付与）
        # ふたばの src/ はリクエストヘッダで弾く対策があり、Referer 無し／
        # Sec-Fetch 無しの素のリクエストに 404 を返すことがある。
        # ブラウザが <img> を読む時と同じヘッダ構成にする。
        net_url, hdr = self._image_request(url)
        if accept:
            hdr["Accept"] = accept
        attempts = 3 if retry_404 else 1
        last_err = None
        for i in range(attempts):
            try:
                r = self.session.get(net_url, headers=hdr, timeout=self.timeout)
                # スレ落ち直後の一時的 404 → 間隔を空けて再試行
                if r.status_code == 404 and retry_404 and i < attempts - 1:
                    time.sleep(1.5 * (i + 1))
                    continue
                r.raise_for_status()
                data = r.content
                if not self.content_length_ok(r.headers, len(data)):
                    # 途中までしか届いていない。控えずに失敗扱いにする
                    # （控えるとその欠けた絵がずっと使われてしまう）
                    raise IOError(
                        f"途中までしか届きませんでした "
                        f"({len(data)}/{r.headers.get('content-length')} バイト)")
                self._save_img_cache(url, data)
                return data
            except Exception as e:
                last_err = e
                if retry_404 and i < attempts - 1:
                    time.sleep(1.5 * (i + 1))
                    continue
                break
        print(f"[Fetch] 画像エラー [{url}]: {last_err}")
        return None

    # ── 本画像の先読みキャッシュ ──────────────────────────────────────────────
    # スレ表示中に本画像(/src/)をディスクキャッシュへ先読みしておく。これにより、
    # スレ落ち時の自動保存で「未閲覧の画像が既にサーバから消えて404」になる欠落を防ぐ。
    # （スレ落ち時点でふたばは画像ファイルも削除するため、保存時のDLでは間に合わない）
    def prefetch_images(self, urls, group: str = "") -> None:
        """本画像URLのリストを低優先・低並列で先読みしてディスクへ保存する。
        ・既にメモリ/ディスクにある画像、投入済みURLはスキップ
        ・取得失敗は黙殺（先読みのためログを汚さない）
        ・group（スレURL等）を渡すと cancel_prefetch(group) で未着手分を一括中断できる"""
        if not urls:
            return
        # 投入済みセットが肥大化しすぎたらクリア（長時間運用の保険）
        if len(self._prefetch_seen) > 20000:
            self._prefetch_seen.clear()
        ev = self._prefetch_token(group)
        pool = self._get_prefetch_pool()
        for url in urls:
            if not url or url in self._prefetch_seen or url in self._img_cache:
                continue
            self._prefetch_seen.add(url)
            try:
                pool.submit(self._prefetch_one, url, ev)
            except Exception:
                pass

    def _prefetch_token(self, group: str):
        """グループのキャンセルトークン（イベント）。既存が無い/既にセット済み
        （前回キャンセル済み）なら作り直して新規バッチを有効化する。"""
        if not group:
            return None
        ev = self._prefetch_cancel.get(group)
        if ev is None or ev.is_set():
            ev = threading.Event()
            self._prefetch_cancel[group] = ev
        return ev

    def fetch_images_soon(self, urls, done, group: str = "") -> None:
        """元の画像を先読みの列を待たずに控えへ置き、1枚ごとに done(url) を呼ぶ。

        新着の画像がNG画像かを調べるのに使う。先読みは1枚ずつ間隔を空けるので、
        開いたばかりのスレでは新着の番が何分も後になる。done は取れなかった時も
        呼ぶ（裏のスレッドから）。中断は先読みと同じ cancel_prefetch(group)。"""
        if not urls:
            return
        ev = self._prefetch_token(group)
        if self._soon_pool is None:
            from concurrent.futures import ThreadPoolExecutor
            self._soon_pool = ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="imgsoon")

        def _one(url):
            if ev is not None and ev.is_set():
                return
            self.ensure_image_on_disk(url, ev)
            if ev is None or not ev.is_set():
                done(url)
        for url in urls:
            try:
                self._soon_pool.submit(_one, url)
            except RuntimeError:
                return          # 終了中

    def cancel_prefetch(self, group: str) -> None:
        """指定グループ（スレURL等）の先読みを中断する。
        キュー待ちの未着手タスクは _prefetch_one 冒頭でスキップされ、実行中の1件も
        チャンク間で中断される。タブを閉じた時などに呼ぶ。"""
        if not group:
            return
        ev = self._prefetch_cancel.pop(group, None)
        if ev is not None:
            ev.set()

    def shutdown_prefetch(self) -> None:
        """全ての先読みを中断してプールを畳む（アプリ終了時に呼ぶ）。
        未着手タスクをキャンセルし実行中DLも中断させることで、終了処理中に
        バックグラウンドのネットワーク/ディスクI/Oが走り続けるのを止め、
        プロセス終了を速める。"""
        for ev in list(self._prefetch_cancel.values()):
            try:
                ev.set()
            except Exception:
                pass
        self._prefetch_cancel.clear()
        pools = (self._prefetch_pool, self._soon_pool)
        self._prefetch_pool = self._soon_pool = None
        for pool in pools:
            if pool is None:
                continue
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:   # Python 3.8 以前は cancel_futures 未対応
                pool.shutdown(wait=False)
            except Exception:
                pass

    def _get_prefetch_pool(self):
        if self._prefetch_pool is None:
            from concurrent.futures import ThreadPoolExecutor
            self._prefetch_pool = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="imgprefetch")
        return self._prefetch_pool

    def _prefetch_one(self, url: str, cancel=None) -> None:
        """1枚を先読みしてディスクへ保存（メモリキャッシュは汚さない）。失敗は黙殺。"""
        # キャンセル済み（タブを閉じた等）なら取得せずにスキップ。
        # 投入済みセットから外し、再表示時に再投入できるようにする。
        if cancel is not None and cancel.is_set():
            self._prefetch_seen.discard(url)
            return
        try:
            if self._img_disk_path(url).exists():
                return
        except Exception:
            return
        r = self._download_to_disk(url, cancel)
        if r is None:
            self._prefetch_seen.discard(url)   # 再表示で再投入可能に
            return
        if r == "got":
            # サーバ絞り対策: 連続DLの間隔を空け、表示系（スレHTML取得・サムネ
            # 読み込み）と同一サーバの接続/帯域を占有し続けないようにする。
            # ディスクキャッシュ済みで exists スキップした場合は待たない。
            import time as _time
            if cancel is None or not cancel.is_set():
                _time.sleep(0.3)

    def ensure_image_on_disk(self, url: str, cancel=None) -> Optional[Path]:
        """元の画像をディスクの控え（data/img）に置いて、その場所を返す（裏のスレッドから呼ぶ）。

        もうあればそのまま返す。メモリの控えにだけあれば書き出す。無ければ取りに行く。
        先読みが同じ画像を取り込み中なら、それが終わるのを待って使う（2回取りに行かない）。
        取れなければ None。画面の動く GIF（ページの _anPre）が使う。"""
        try:
            p = self._img_disk_path(url)
            if p.exists():
                return p
            data = self._img_cache.get(url)
            if data:
                try:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    tmp = p.with_name(p.name + f".{threading.get_ident()}.part")
                    tmp.write_bytes(data)
                    tmp.replace(p)
                    return p
                except Exception:
                    pass
            r = self._download_to_disk(url, cancel)
            return p if (r is not None and p.exists()) else None
        except Exception as e:
            print(f"[動く画像] 取り込めません: {e}  {url}")
            return None

    def _download_to_disk(self, url: str, cancel=None):
        """元の画像を data/img へ取り込む。先読みと画面の表示で共通。

        返り値: "got"＝いま取った／"had"＝もうあった（ほかの係が取り終えた）／None＝取れない。
        同じ URL を別のスレッドが取り込み中なら、終わるのを待ってから見直す
        （待った相手が途中でやめた時は、自分で取りに行く）。"""
        p = self._img_disk_path(url)
        while True:
            if p.exists():
                return "had"
            with self._dl_lock:
                ev = self._dl_busy.get(url)
                mine = ev is None
                if mine:
                    ev = threading.Event()
                    self._dl_busy[url] = ev
            if mine:
                break
            # ほかの係が取り込み中。終わるのを待つ（キャンセルされたら抜ける）
            while not ev.wait(0.5):
                if cancel is not None and cancel.is_set():
                    return None
        tmp = None
        try:
            if cancel is not None and cancel.is_set():
                return None
            net_url, hdr = self._image_request(url)
            # ストリーミング取得し、チャンク間でキャンセルを確認して即中断する
            # （閉じた瞬間に実行中の大きな画像DLも止める）。
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + f".{threading.get_ident()}.part")
            cancelled = False
            got = 0
            _hdrs = None
            with self.session.get(net_url, headers=hdr, stream=True,
                                  timeout=self.timeout) as r:
                if not r.ok:
                    return None
                _hdrs = r.headers
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(65536):
                        if cancel is not None and cancel.is_set():
                            cancelled = True
                            break
                        if chunk:
                            f.write(chunk)
                            got += len(chunk)
            # 途中までしか届かなかったものは残さない。ここで本パスへ置くと、
            # 以後そのファイルがあるだけで正しい絵として使われてしまう。
            if not cancelled and (got <= 0 or not self.content_length_ok(_hdrs, got)):
                cancelled = True
            if cancelled:
                try: tmp.unlink(missing_ok=True)
                except OSError: pass
                return None
            tmp.replace(p)   # 完了後にアトミックに本パスへ
            cb = self.image_saved
            if cb is not None:
                try:
                    cb(url)
                except Exception as e:
                    print(f"[NG画像] 届いた画像を調べられませんでした: {e}")
            return "got"
        except Exception:
            if tmp is not None:
                try: tmp.unlink(missing_ok=True)
                except OSError: pass
            return None
        finally:
            with self._dl_lock:
                if self._dl_busy.get(url) is ev:
                    del self._dl_busy[url]
            ev.set()

    @staticmethod
    def _image_request(url: str) -> tuple:
        """画像を取りに行く (URL, ヘッダ)。

        ふたばの src/ はリクエストヘッダで弾く対策があり、Referer 無し／
        Sec-Fetch 無しの素のリクエストに 404 を返すことがある。
        ブラウザが <img> を読む時と同じヘッダ構成にする。
        あいもげの画像（2BP の中の形）は本当の置き場へ取りに行く。置き場は
        許していないサイトからの Referer を拒むので、Referer を送らない。"""
        aimg = _aimg.is_aimg_image(url)
        referer = None
        if not aimg:
            parsed  = urllib.parse.urlparse(url)
            segs    = [s for s in parsed.path.split("/") if s]
            referer = f"{parsed.scheme}://{parsed.hostname}/"
            if segs:
                referer += segs[0] + "/"
        hdr = {
            "Referer":        referer,          # あいもげは None（送らない）
            "Accept":         "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            "Sec-Fetch-Dest": "image",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "cross-site" if aimg else "same-origin",
            # 画像取得ではナビゲーション用ヘッダを送らない（None で除去）
            "Upgrade-Insecure-Requests": None,
        }
        return (_aimg.real_image_url(url) if aimg else url), hdr

    def _img_disk_path(self, url: str) -> Path:
        parsed = urllib.parse.urlparse(url)
        return IMAGE_CACHE_DIR / (parsed.hostname or "unknown") / parsed.path.lstrip("/")

    def _store_img_cache(self, url: str, data: bytes) -> None:
        # バイト数主体のLRU（件数上限は副次）。フルサイズ画像を大量に抱えて
        # RSSが膨らむのを防ぐため、合計バイト数で上限を設ける。
        old = self._img_cache.pop(url, None)
        if old is not None:
            self._img_cache_bytes -= len(old)
        self._img_cache[url] = data
        self._img_cache_bytes += len(data)
        while self._img_cache and (
                len(self._img_cache) > IMAGE_CACHE_MAX
                or self._img_cache_bytes > IMAGE_CACHE_MAX_BYTES):
            _k, _v = next(iter(self._img_cache.items()))
            del self._img_cache[_k]
            self._img_cache_bytes -= len(_v)

    def _save_img_cache(self, url: str, data: bytes) -> None:
        self._store_img_cache(url, data)
        try:
            p = self._img_disk_path(url)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        except Exception as e:
            print(f"[ImgCache] 保存エラー: {e}")


