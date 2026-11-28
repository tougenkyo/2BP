#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""futaba2b_ai.py  ─  スレの流れを AI（Google の Gemini）で要約する

  ・既定は使わない（設定［AI］で「使う」にした人だけ）。
  ・要約は、右クリックで頼んだ時だけ作る（勝手には送らない）。
  ・送るのはレスの番号・そうだねの数・本文だけ。NG・削除したレス、画像、ID/IP は送らない。
  ・API キーは利用者が Google AI Studio で作った物。Windows の保護（DPAPI・今のユーザーだけが
    戻せる）で暗号化して data/ai_key.json に置く。ログ・URL には出さない（ヘッダーで送る）。
  ・要約はスレごとに data/ai_summary/ に保存する。2回目からは「前の要約＋新しいレス」だけを送る。
  ・通信が切れても自動では送り直さない（利用者が［もう一度］を押す）。
  ・送り先は generativelanguage.googleapis.com だけ。
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from pathlib import Path
from typing import Optional

API_HOST = "https://generativelanguage.googleapis.com"
# 既定は軽い Flash-Lite（v0.9.598 から）。無料枠の Flash は数十秒かかったり混雑で断られたりしたが、
# Flash-Lite は速く、要約の中身も実用になった（利用者が 258 レスのスレで確認）
LITE_MODEL = "gemini-flash-lite-latest"     # 速さ優先（Google が最新の Flash-Lite に向けている名前）
FLASH_MODEL = "gemini-flash-latest"         # 丁寧（最新の Flash。遅く、混みやすい）
DEFAULT_MODEL = LITE_MODEL
KEY_PAGE_URL = "https://aistudio.google.com/apikey"
AI_KEY_FILE = Path("data/ai_key.json")
AI_CACHE_DIR = Path("data/ai_summary")

MAX_RES_CHARS = 400          # 1レスの長さの上限（コピペの貼り付けなどを切る）
_lock = threading.Lock()
_mem_key: dict = {}          # DPAPI が使えない時は、起動している間だけ持つ

# 要約の長さ（設定 ai_summary_length: 0=短め 1=普通 2=詳しめ）
LENGTHS = (("短め", "200〜300字", "3〜5項目"),
           ("普通", "400〜600字", "5〜7項目"),
           ("詳しめ", "800〜1200字", "7〜10項目"))


# ══════════════════════════════════════════════════════════════════════════════
# API キーの保管
# ══════════════════════════════════════════════════════════════════════════════

def _dpapi(data: bytes, protect: bool) -> Optional[bytes]:
    from futaba2b_aimg_post import _dpapi as _d
    return _d(data, protect)


def load_key() -> str:
    """保存してある API キー（無ければ空）"""
    with _lock:
        try:
            d = json.loads(AI_KEY_FILE.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        blob = d.get("dpapi") if isinstance(d, dict) else None
        if blob:
            try:
                raw = _dpapi(base64.b64decode(blob), protect=False)
                if raw:
                    return raw.decode("utf-8")
            except Exception:
                pass
        return _mem_key.get("gemini", "")


def has_key() -> bool:
    return bool(load_key())


def save_key(key: str) -> bool:
    """API キーを暗号化して保存する。暗号化できない時は起動中だけ持つ（False を返す）"""
    key = (key or "").strip()
    with _lock:
        if not key:
            return False
        blob = _dpapi(key.encode("utf-8"), protect=True)
        if not blob:
            _mem_key["gemini"] = key
            return False
        _mem_key.pop("gemini", None)
        try:
            AI_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = AI_KEY_FILE.with_name(AI_KEY_FILE.name + ".tmp")
            tmp.write_text(json.dumps({"dpapi": base64.b64encode(blob).decode("ascii"),
                                       "t": int(time.time())}), encoding="utf-8")
            tmp.replace(AI_KEY_FILE)
            return True
        except Exception as e:
            print(f"[AI] API キーを保存できません: {type(e).__name__}")
            _mem_key["gemini"] = key
            return False


def delete_key() -> None:
    with _lock:
        _mem_key.pop("gemini", None)
        try:
            AI_KEY_FILE.unlink()
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[AI] API キーを消せません: {type(e).__name__}")


# ══════════════════════════════════════════════════════════════════════════════
# 要約の保存（スレごと）
# ══════════════════════════════════════════════════════════════════════════════

def cache_file(base_url: str, no: int) -> Path:
    name = re.sub(r"[^A-Za-z0-9]+", "_", (base_url or "").split("://", 1)[-1]).strip("_")
    return AI_CACHE_DIR / f"{name or 'board'}_{int(no)}.json"


def load_cache(base_url: str, no: int) -> dict:
    try:
        d = json.loads(cache_file(base_url, no).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and d.get("summary") else {}
    except Exception:
        return {}


def save_cache(base_url: str, no: int, d: dict) -> None:
    p = cache_file(base_url, no)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        print(f"[AI] 要約を保存できません: {type(e).__name__}: {e}")


# ══════════════════════════════════════════════════════════════════════════════
# 送る文章
# ══════════════════════════════════════════════════════════════════════════════

def system_prompt(length: int = 1) -> str:
    ln = LENGTHS[max(0, min(len(LENGTHS) - 1, int(length or 0)))]
    return (
        "あなたは日本の画像掲示板「ふたば☆ちゃんねる」のスレッドを要約するアシスタントです。\n"
        "渡されたスレッドを読み、話題の流れを日本語でまとめてください。\n"
        "\n"
        "# 書き方\n"
        f"- 時系列で、話題の移り変わりを箇条書きで書く（{ln[2]}）。各項目は「- 」で始める\n"
        "- 各項目の頭に、だいたいのレス番号の範囲を書く（例：「- 1〜40：」）。"
        "番号は各レスの頭の [番号] を使う\n"
        "- 1つの項目には1つか2つの話題だけを書く。話題が変わったら項目を分ける\n"
        "- 各項目に、出てきた作品名・キャラ名・商品名・店名などの固有名詞を、できるだけ具体的に入れる\n"
        "- 略称・愛称は書かれたまま使い、正式名に言い換えない\n"
        "- 「そうだね」が多いレスや、返信が集まった話題を優先する\n"
        "- 必ず最後のレスまで読んで要約する\n"
        "- 書かれていないことは補わない。下品な表現は穏やかな言い方にする\n"
        "- 個人を特定できる情報は書かない\n"
        f"- 全体で{ln[1]}\n"
        "- 最後に「今の話題：」として、最後の20レスほどの話題を1行で書く\n"
        "- 前置きや締めの挨拶は書かない\n"
    )


def _clean_text(t: str) -> str:
    lines = [ln.rstrip() for ln in (t or "").replace("\r", "").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    s = "\n".join(lines).strip()
    if len(s) > MAX_RES_CHARS:
        s = s[:MAX_RES_CHARS] + "…（以下略）"
    return s


def _idx(r, pos: int) -> int:
    """スレ内の通し番号（スレ本文が0）。読み込みで入っていなければ並びの位置"""
    try:
        i = int(getattr(r, "res_idx", 0) or 0)
    except (TypeError, ValueError):
        i = 0
    return i if (i or pos == 0 or getattr(r, "is_op", False)) else pos


def res_lines(res_list, skip=None, after_no: int = 0, only=None,
              mark: int = 0) -> tuple[list[str], int, int, int]:
    """レスを「[番号] (そうだねN) 本文」の形にする。
    skip(res) が True のレス（NG など）・削除されたレス・本文が無いレスは入れない。
    after_no より後の記事番号だけ（差分の更新用）。only（記事番号の集まり）があればそれだけ。
    mark の記事番号のレスには「★聞かれているレス」と付ける。
    戻り値: (行のリスト, 入れた件数, 入れた最初の通し番号, 入れた最後の通し番号)"""
    out: list[str] = []
    n = 0
    first = last = -1
    for pos, r in enumerate(res_list or []):
        try:
            no = int(getattr(r, "no", 0) or 0)
        except (TypeError, ValueError):
            continue
        if after_no and no <= after_no:
            continue
        if only is not None and no not in only:
            continue
        if getattr(r, "is_deleted", False):
            continue
        if skip is not None:
            try:
                if skip(r):
                    continue
            except Exception:
                pass
        txt = _clean_text(getattr(r, "comment_text", "") or "")
        if not txt:
            continue
        idx = _idx(r, pos)
        head = f"[{idx}]"
        if idx == 0 or getattr(r, "is_op", False):
            head += " (スレ本文)"
        sod = int(getattr(r, "sodane", 0) or 0)
        if sod:
            head += f" (そうだね{sod})"
        if getattr(r, "image_url", ""):
            head += " [画像あり]"
        if mark and no == mark:
            head += " ★聞かれているレス"
        out.append(f"{head}\n{txt}")
        n += 1
        if first < 0:
            first = idx
        last = idx
    return out, n, first, last


def thread_header(thread, board_name: str = "", count: int = 0) -> str:
    rl = list(getattr(thread, "res_list", None) or [])
    t0 = getattr(rl[0], "datetime_str", "") if rl else ""
    t1 = getattr(rl[-1], "datetime_str", "") if rl else ""
    title = (getattr(thread, "title", "") or "").strip()
    url = getattr(thread, "url", "") or ""
    lines = ["# スレッドの情報"]
    if board_name:
        lines.append(f"板：{board_name}")
    if title:
        lines.append(f"スレタイ：{title}")
    if t0 or t1:
        lines.append(f"期間：{t0} 〜 {t1}（送るレス {count}件）")
    if url:
        lines.append(f"URL：{url}（参考。読みに行かなくてよい）")
    lines.append("「>」で始まる行は他のレスの引用です。[番号] はスレ内の通し番号（スレ本文が0）、"
                 "（そうだねN）は「そうだね」の数です。")
    return "\n".join(lines)


def build_prompt(thread, board_name: str = "", skip=None, prev: Optional[dict] = None):
    """送る文章を作る。prev（前の要約）があれば、その後の新しいレスだけを足す形にする。
    戻り値: (文章, 情報dict) / 送るレスが無ければ (None, 情報dict)"""
    rl = list(getattr(thread, "res_list", None) or [])
    last_no_all = 0
    for r in rl:
        try:
            last_no_all = max(last_no_all, int(getattr(r, "no", 0) or 0))
        except (TypeError, ValueError):
            pass
    last_idx_all = _idx(rl[-1], len(rl) - 1) if rl else 0
    info = {"last_no": last_no_all, "last_idx": last_idx_all, "incremental": False}
    if prev and prev.get("summary") and int(prev.get("last_no", 0) or 0) > 0:
        lines, n, first, last = res_lines(rl, skip, after_no=int(prev.get("last_no", 0)))
        info.update(count=n, first=first, last=last, incremental=True)
        if not n:
            return None, info
        text = (thread_header(thread, board_name, n) + "\n\n"
                f"# これまでの要約（レス{int(prev.get('last_idx', 0) or 0)}まで）\n"
                + prev["summary"].strip() + "\n\n"
                f"# 新しいレス（{first}〜{last}）\n" + "\n\n".join(lines) + "\n\n"
                "# お願い\n"
                "これまでの要約に新しいレスの流れを付け足して、スレ全体の要約として書き直してください。"
                "書き方は同じです。「今の話題：」は新しいレスの終わりの方から書いてください。")
        return text, info
    lines, n, first, last = res_lines(rl, skip)
    info.update(count=n, first=first, last=last)
    if not n:
        return None, info
    text = (thread_header(thread, board_name, n) + "\n\n# スレッド本文\n" + "\n\n".join(lines))
    return text, info


# ── 未読分だけの要約 ──────────────────────────────────────────────────────
UNREAD_CONTEXT = 8           # 未読の前に、流れを知るために付ける既読のレスの数

def unread_nos(thread) -> list[int]:
    """未読（前に見た後に増えた）レスの記事番号。スレ本文は入れない"""
    out = []
    for r in getattr(thread, "res_list", None) or []:
        if getattr(r, "is_new", False) and not getattr(r, "is_op", False):
            try:
                out.append(int(r.no))
            except (TypeError, ValueError, AttributeError):
                pass
    return out


def build_unread_prompt(thread, board_name: str = "", skip=None):
    """未読分だけを要約する文章。前に見た所の直前の数レスとスレ本文は、流れを知るための参考に付ける。
    戻り値: (文章, 情報dict) / 未読が無ければ (None, 情報dict)"""
    rl = list(getattr(thread, "res_list", None) or [])
    new = set(unread_nos(thread))
    info = {"count": 0}
    if not new:
        return None, info
    first_pos = next((i for i, r in enumerate(rl) if getattr(r, "no", None) in new), len(rl))
    ctx = set()
    if rl:
        ctx.add(int(rl[0].no))
    for r in rl[max(1, first_pos - UNREAD_CONTEXT):first_pos]:
        ctx.add(int(r.no))
    c_lines, _cn, _cf, _cl = res_lines(rl, skip, only=ctx)
    lines, n, first, last = res_lines(rl, skip, only=new)
    info.update(count=n, first=first, last=last)
    if not n:
        return None, info
    text = (thread_header(thread, board_name, n) + "\n\n"
            "# 前の流れ（参考。ここは要約しない）\n" + "\n\n".join(c_lines) + "\n\n"
            f"# 未読のレス（{first}〜{last}）\n" + "\n\n".join(lines) + "\n\n"
            "# お願い\n"
            "「未読のレス」だけの流れを要約してください（利用者が前に見た後に増えた分です）。"
            "書き方は同じです。レス番号の範囲は未読のレスの番号を使ってください。")
    return text, info


# ── スレへの質問 ──────────────────────────────────────────────────────────
def qa_system(thread, board_name: str = "", skip=None, summary: str = "") -> str:
    """スレへの質問に答える時の指示（スレの全部のレスを付ける）。
    summary（スレの中に出している AI要約）があれば、利用者が「要約の3つ目」などと聞けるよう一緒に付ける"""
    lines, n, _f, _l = res_lines(getattr(thread, "res_list", None) or [], skip)
    sm = ""
    if (summary or "").strip():
        sm = ("\n# 利用者が見ているこのスレの要約（参考。番号はスレの [番号] と同じ。"
              "「要約の○つ目」などと聞かれたらこれを指す）\n" + summary.strip() + "\n")
    return (
        "あなたは日本の画像掲示板「ふたば☆ちゃんねる」のスレッドについて、利用者の質問に答えるアシスタントです。\n"
        "\n"
        "# 答え方\n"
        "- 下のスレッドに書かれていることだけを元に、日本語で短く答える（長くても300字くらい）\n"
        "- 根拠にしたレスは [番号] の形で必ず示す（例：「[12] で〜と書かれています」）。番号は各レスの頭の [番号]\n"
        "- スレッドに書かれていないことは「スレには書かれていません」と答え、想像で補わない\n"
        "- ネットスラングや略称の意味を聞かれたら、一般的な意味も短く説明してよい\n"
        "- 下品な表現は穏やかな言い方にする。個人を特定できる情報は書かない\n"
        "- 前置きや締めの挨拶は書かない\n"
        + sm +
        "\n" + thread_header(thread, board_name, n) + "\n\n# スレッド本文\n" + "\n\n".join(lines)
    )


# ── このレスの意味 ────────────────────────────────────────────────────────
EXPLAIN_BEFORE = 8
EXPLAIN_AFTER = 5


def build_explain_prompt(thread, no: int, board_name: str = "", skip=None, links=None):
    """「このレスの意味は？」の文章。スレ本文・そのレスが引用している元（さかのぼって）・
    前の数レス・そのレスへの返信を付ける。links は _quote_tree_links の (res_map, children, parent_of)。
    戻り値: (文章, 通し番号) / そのレスが無ければ (None, -1)"""
    rl = list(getattr(thread, "res_list", None) or [])
    pos = next((i for i, r in enumerate(rl) if int(getattr(r, "no", 0) or 0) == int(no)), -1)
    if pos < 0:
        return None, -1
    keep = {int(rl[0].no), int(no)}
    for r in rl[max(1, pos - EXPLAIN_BEFORE):pos]:
        keep.add(int(r.no))
    if links:
        _rm, children, parent_of = links
        p = parent_of.get(int(no))
        for _ in range(10):                      # 引用の元をさかのぼる
            if p is None:
                break
            keep.add(int(p))
            p = parent_of.get(int(p))
        for c in (children.get(int(no)) or [])[:EXPLAIN_AFTER]:
            keep.add(int(c))
    else:
        for r in rl[pos + 1:pos + 1 + EXPLAIN_AFTER]:
            keep.add(int(r.no))
    lines, n, _f, _l = res_lines(rl, skip, only=keep, mark=int(no))
    idx = _idx(rl[pos], pos)
    text = (thread_header(thread, board_name, n) + "\n\n# 関係するレス\n" + "\n\n".join(lines) + "\n\n"
            f"# お願い\n★の付いたレス [{idx}] は、どういう意味ですか？\n"
            "- 何に対しての発言か（引用元・前の流れ）、言いたいこと、使われているネットスラング・略称・"
            "ネタ元があればその意味を、日本語で短く説明してください（200〜300字くらい）\n"
            "- 根拠にしたレスは [番号] で示してください\n"
            "- 分からない部分は分からないと書き、想像で補わないでください\n"
            "- 前置きや締めの挨拶は書かないでください")
    return text, idx


# ── 書き込みの誤字脱字チェック ────────────────────────────────────────────
TYPO_SYSTEM = (
    "あなたは日本語の文章の誤字・脱字だけを直すアシスタントです。"
    "文章は画像掲示板「ふたば☆ちゃんねる」への書き込みです。\n"
    "\n"
    "# 直し方\n"
    "- 直すのは、はっきりした誤字・脱字・変換ミス・打ち間違い（同じ字の重複など）だけ\n"
    "- 文体・言い回し・口調・句読点の好みは変えない。文を書き足したり削ったりしない\n"
    "- ネットスラング・顔文字・アスキーアート・草（w）・わざと崩した書き方・半角カナ・伏せ字は直さない\n"
    "- 「>」で始まる行（引用）は1文字も変えない\n"
    "- 改行の位置は変えない\n"
    "- 直す所が無ければ、元の文をそのまま corrected に入れ、points は空にする\n"
    "\n"
    "# 返し方（JSON）\n"
    "- corrected: 直した後の全文\n"
    "- points: 直した所の説明の配列（例：「『以外と』→『意外と』（変換ミス）」）\n"
)

TYPO_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "corrected": {"type": "STRING"},
        "points": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["corrected", "points"],
}


def typo_check(text: str, key: str, model: str = None) -> dict:
    """書き込みの誤字脱字を調べる（本文だけを送る）。
    戻り値: {"corrected", "points", "changed", "sec", "model"}。できなかった時は AiError"""
    src = (text or "").replace("\r\n", "\n")
    if not src.strip():
        raise AiError("調べる文がありません。")
    out = generate(TYPO_SYSTEM, [{"role": "user", "parts": [{"text": src}]}], key,
                   model or DEFAULT_MODEL, json_schema=TYPO_SCHEMA, max_out=4096)
    raw = out["summary"].strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw)
    try:
        d = json.loads(raw)
    except Exception:
        raise AiError("Gemini の返事を読めませんでした（形が違いました）。もう一度試してください。")
    cor = str(d.get("corrected") or "").replace("\r\n", "\n")
    pts = [str(p) for p in (d.get("points") or []) if str(p).strip()]
    if not cor.strip():
        cor = src
    cor = keep_layout(src, cor)
    changed = cor != src
    if not changed:
        pts = []
    return {"corrected": cor, "points": pts, "changed": changed,
            "sec": out["sec"], "model": out["model"]}


_WS_RE = re.compile(r"[\s​‌‍⁠﻿]+")


def keep_layout(src: str, cor: str) -> str:
    """AI の直した文から、空白・改行だけの違いを消して、書いた人の形に戻す。
    v0.9.600 では、末尾の改行が消える・空白が増減するだけで「直す所がある」と出て、
    結果の窓には何も色が付かなかった（改行や空白は取り消し線にならない）。
      ・空白と改行を除くと同じ → 元の文のまま（直す所なし）
      ・行の数が同じ → 中身が同じ行・引用の行（>）は元の行のまま。直した行も、行頭・行末の空白は元のまま
      ・行の数が違う → 文全体の頭と終わりの空白・改行だけは元のまま"""
    if _WS_RE.sub("", cor) == _WS_RE.sub("", src):
        return src
    s_lines, c_lines = src.split("\n"), cor.split("\n")
    if len(s_lines) == len(c_lines):
        out = []
        for s, c in zip(s_lines, c_lines):
            if s.lstrip().startswith(">") or _WS_RE.sub("", s) == _WS_RE.sub("", c):
                out.append(s)
            else:
                lead = s[:len(s) - len(s.lstrip())]
                trail = s[len(s.rstrip()):]
                out.append(lead + c.strip() + trail)
        return "\n".join(out)
    lead = src[:len(src) - len(src.lstrip())]
    trail = src[len(src.rstrip()):]
    return lead + cor.strip() + trail


def _show_ws(s: str, inserted: bool) -> str:
    """空白・改行だけの違いを見える形に（改行は ↵、半角空白は ␣、全角空白は □）"""
    h = _esc(s).replace(" ", "␣").replace("　", "□").replace("\t", "→")
    return h.replace("\n", "↵<br>" if inserted else "↵")


def diff_html(src: str, cor: str) -> str:
    """直した所に色を付けた HTML（消した字は赤の取り消し線、足した字は緑の太字）。
    空白・改行だけの違いは ↵ ␣ □ の印で見せる（そのままだと色が付かず見えない）"""
    import difflib
    sm = difflib.SequenceMatcher(None, src, cor, autojunk=False)
    out = []
    for op, a0, a1, b0, b1 in sm.get_opcodes():
        if op == "equal":
            out.append(_esc(src[a0:a1]).replace("\n", "<br>"))
            continue
        if a1 > a0:
            seg = src[a0:a1]
            out.append('<span style="color:#c0504d;text-decoration:line-through">'
                       + (_show_ws(seg, False) if not seg.strip() else _esc(seg).replace("\n", "↵"))
                       + '</span>')
        if b1 > b0:
            seg = cor[b0:b1]
            out.append('<span style="color:#1a7f37;font-weight:bold;background:#e6ffec">'
                       + (_show_ws(seg, True) if not seg.strip() else _esc(seg).replace("\n", "↵<br>"))
                       + '</span>')
    return "".join(out)


# ══════════════════════════════════════════════════════════════════════════════
# Gemini への送信
# ══════════════════════════════════════════════════════════════════════════════

class AiError(Exception):
    """利用者に見せる文（キーは入れない）"""


def _model_path(model: str) -> str:
    m = (model or DEFAULT_MODEL).strip()
    if m.startswith("models/"):
        m = m[len("models/"):]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", m):
        raise AiError(f"AI の種類の名前が正しくありません: {m}")
    return m


def _api_error(status: int, body: str) -> AiError:
    msg = ""
    reason = ""
    try:
        e = (json.loads(body) or {}).get("error") or {}
        msg = str(e.get("message") or "")
        for d in e.get("details") or []:
            reason = reason or str(d.get("reason") or "")
    except Exception:
        pass
    low = msg.lower()
    if status == 429:
        return AiError("Gemini の無料枠（回数・量の上限）を使い切りました。"
                       "1日の枠は日本時間の夕方17時ごろ（夏は16時ごろ）に戻ります。"
                       "1分あたりの上限なら、少し待つと使えます。")
    if reason == "API_KEY_INVALID" or "api key not valid" in low or "api_key_invalid" in low:
        return AiError("API キーが正しくありません。設定［AI］でキーを確かめてください。")
    if status == 403:
        return AiError("この API キーでは Gemini を使えません（権限がありません）。"
                       "Google AI Studio でキーを確かめてください。")
    if status == 404:
        return AiError("指定した AI の種類が見つかりません。設定［AI］の［一覧を取る］で選び直してください。")
    if status in (500, 502, 503, 504):
        return AiError("Gemini が混み合っているか、一時的に使えません。少し待ってからもう一度試してください。")
    if status == 400 and ("location" in low or "region" in low):
        return AiError("この地域からは Gemini の API を使えないようです。")
    short = msg.splitlines()[0][:200] if msg else ""
    return AiError(f"Gemini から断られました（{status}）。{short}")


def _post(url: str, key: str, payload: dict, timeout=(10, 180), stream: bool = False):
    import requests
    return requests.post(url, headers={"x-goog-api-key": key,
                                       "Content-Type": "application/json"},
                         data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                         timeout=timeout, stream=stream)


def thinking_config(model: str) -> Optional[dict]:
    """要約に深い「考え」は要らないので、考える量をいちばん少なくする（最初に試す指定）。
    Gemini 3 以降（-latest の名前も）は thinkingLevel（Flash は minimal・それ以外は low）、
    2.5 は thinkingBudget（Flash は 0 で切・Pro は切れないので最小の 128）、それより前は付けない。
    既定の考える量（Gemini 3 Flash は high）のままだと、67件で100秒かかり、256件で時間切れになった"""
    c = thinking_candidates(model)
    return c[0] if c else None


def thinking_candidates(model: str) -> list:
    """考える量の指定を、少ない順に試す並び（最後の None は「指定しない」）。
    v0.9.596 では gemini-3.8-flash が minimal を受け付けず、指定なし（考え1334・37秒）になった。
    受け付けた指定はこの種類について覚えておき、次からはそれだけを使う"""
    m = (model or "").lower()
    if m in _good_think:
        g = _good_think[m]
        return [g, None] if g is not None else [None]
    if m.startswith(("gemini-1", "gemini-2.0")):
        return [None]
    if m.startswith("gemini-2.5"):
        return [{"thinkingBudget": 128 if "pro" in m else 0}, None]
    if "flash" in m:
        return [{"thinkingLevel": "minimal"}, {"thinkingLevel": "low"}, None]
    return [{"thinkingLevel": "low"}, None]


_good_think: dict = {}       # 種類 → 受け付けた考える量の指定（起動している間だけ）


def _is_thinking_reject(status: int, body: str) -> bool:
    """考える量の指定をこの種類が受け付けなかった（400。中身は処理されていない）"""
    if status != 400:
        return False
    low = (body or "").lower()
    return "thinking" in low


def _err_message(body: str) -> str:
    try:
        return str(((json.loads(body) or {}).get("error") or {}).get("message") or "")[:200]
    except Exception:
        return (body or "")[:200]


_BLOCK_FIN = ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION")


def summarize(text: str, key: str, model: str = DEFAULT_MODEL, length: int = 1,
              on_text=None) -> dict:
    """スレの要約を頼む（generate に要約の指示を付けて送る）"""
    return generate(system_prompt(length), [{"role": "user", "parts": [{"text": text}]}],
                    key, model, on_text=on_text)


def generate(system: str, contents: list, key: str, model: str = DEFAULT_MODEL,
             on_text=None, json_schema: Optional[dict] = None, max_out: int = 8192) -> dict:
    """Gemini に頼む（書いた所から少しずつ受け取る。on_text(ここまでの文) を呼ぶ）。
    contents は Gemini の形（[{"role": "user"|"model", "parts": [{"text"}]}]）。
    json_schema を渡すと、その形の JSON で返させる。
    送り直すのは、中身が処理されていないと分かる次の2つだけ:
      ・考える量の指定をその種類が受け付けなかった（400）→ 次に少ない指定で送る（最大3回）
      ・混み合って断られた（503）→ 3秒待って1回だけ
    時間切れ・途中で切れた・回数の上限（429）などでは送り直さない。
    戻り値: {"summary"（返ってきた文）, "model", "tokens_in", "tokens_out", "tokens_think", "sec", "think"}。
    できなかった時は AiError"""
    import requests
    if not key:
        raise AiError("API キーがありません。設定［AI］でキーを入れてください。")
    m = _model_path(model)
    url = f"{API_HOST}/v1beta/models/{m}:streamGenerateContent?alt=sse"
    gen = {"temperature": 0.3, "maxOutputTokens": int(max_out)}
    if json_schema:
        gen["responseMimeType"] = "application/json"
        gen["responseSchema"] = json_schema
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": gen,
    }
    t0 = time.monotonic()
    cands = thinking_candidates(m)
    ci = 0
    busy_retried = False
    while True:
        tc = cands[ci]
        if tc:
            gen["thinkingConfig"] = tc
        else:
            gen.pop("thinkingConfig", None)
        try:
            r = _post(url, key, payload, stream=True)
        except requests.Timeout:
            raise AiError(f"Gemini から返事がありません（{int(time.monotonic() - t0)}秒で時間切れ）。"
                          "もう一度試すか、設定［AI］で長さを「短め」にしてみてください。")
        except requests.RequestException as e:
            raise AiError(f"Gemini につながりません（{type(e).__name__}）。もう一度試してください。")
        if r.status_code == 200:
            break
        body = r.text or ""
        if ci + 1 < len(cands) and tc and _is_thinking_reject(r.status_code, body):
            print(f"[AI] {m} は考える量の指定 {tc} を受け付けませんでした"
                  f"（{_err_message(body)}）。{cands[ci + 1] or '指定なし'} で送り直します")
            ci += 1
            continue
        if r.status_code == 503 and not busy_retried:
            busy_retried = True
            print(f"[AI] Gemini が混み合っていて断られました（処理はされていない）。3秒後に1回だけ送り直します")
            time.sleep(3)
            continue
        raise _api_error(r.status_code, body)
    _good_think[m.lower()] = tc

    out: list[str] = []
    fin = ""
    um: dict = {}
    mv = ""
    last_cb = 0.0
    def _lines():
        # iter_lines() は 512 バイト溜まるまで渡さないので、届いた分をそのまま受けて行に分ける
        buf = b""
        for data in r.iter_content(chunk_size=None):
            if not data:
                continue
            buf += data
            while b"\n" in buf:
                ln, buf = buf.split(b"\n", 1)
                yield ln.rstrip(b"\r")
        if buf.strip():
            yield buf.rstrip(b"\r")

    try:
        for raw in _lines():
            if not raw:
                continue
            line = raw.decode("utf-8", "replace")
            if not line.startswith("data:"):
                continue
            try:
                d = json.loads(line[5:].strip())
            except Exception:
                continue
            if d.get("error"):
                e = d["error"] or {}
                raise _api_error(int(e.get("code") or 500), json.dumps(d))
            if (d.get("promptFeedback") or {}).get("blockReason"):
                raise AiError("スレの内容のため、Gemini が要約を断りました。")
            c0 = (d.get("candidates") or [{}])[0] or {}
            got = "".join(p.get("text", "") for p in ((c0.get("content") or {}).get("parts") or [])
                          if isinstance(p, dict) and not p.get("thought"))
            if got:
                out.append(got)
            fin = str(c0.get("finishReason") or fin)
            um = d.get("usageMetadata") or um
            mv = d.get("modelVersion") or mv
            if got and on_text is not None and time.monotonic() - last_cb >= 0.3:
                last_cb = time.monotonic()
                try:
                    on_text("".join(out))
                except Exception:
                    pass
    except requests.RequestException as e:
        if not out:
            raise AiError(f"Gemini の返事が途中で切れました（{type(e).__name__}）。もう一度試してください。")
        fin = fin or "CUT"
    finally:
        r.close()
    s = "".join(out).strip()
    if not s:
        if fin in _BLOCK_FIN:
            raise AiError("スレの内容のため、Gemini が要約を断りました。")
        if fin == "MAX_TOKENS":
            raise AiError("要約が長くなりすぎて途中で切れました。設定［AI］で長さを「短め」にしてみてください。")
        raise AiError(f"Gemini から要約が返ってきませんでした（{fin or '理由不明'}）。")
    if fin in ("MAX_TOKENS", "CUT"):
        s += "\n（ここで切れました）"
    return {"summary": s, "model": mv or m,
            "tokens_in": int(um.get("promptTokenCount", 0) or 0),
            "tokens_out": int(um.get("candidatesTokenCount", 0) or 0),
            "tokens_think": int(um.get("thoughtsTokenCount", 0) or 0),
            "sec": round(time.monotonic() - t0, 1),
            "think": tc}


def list_models(key: str) -> list[str]:
    """このキーで使える Gemini の種類（generateContent が使える物）。できなかった時は AiError"""
    import requests
    if not key:
        raise AiError("API キーを入れてください。")
    names: list[str] = []
    token = ""
    for _ in range(5):
        url = f"{API_HOST}/v1beta/models?pageSize=1000" + (f"&pageToken={token}" if token else "")
        try:
            r = requests.get(url, headers={"x-goog-api-key": key}, timeout=(10, 30))
        except requests.RequestException as e:
            raise AiError(f"Gemini につながりません（{type(e).__name__}）。")
        if r.status_code != 200:
            raise _api_error(r.status_code, r.text or "")
        try:
            d = r.json()
        except Exception:
            raise AiError("Gemini の返事を読めませんでした。")
        for mm in d.get("models") or []:
            nm = str(mm.get("name") or "")
            if nm.startswith("models/"):
                nm = nm[len("models/"):]
            if ("generateContent" in (mm.get("supportedGenerationMethods") or [])
                    and nm.startswith("gemini") and "embedding" not in nm
                    and "image" not in nm and "tts" not in nm and "audio" not in nm):
                names.append(nm)
        token = str(d.get("nextPageToken") or "")
        if not token or not re.fullmatch(r"[A-Za-z0-9_\-=.]+", token):
            break
    return sorted(set(names))


# ══════════════════════════════════════════════════════════════════════════════
# 表示
# ══════════════════════════════════════════════════════════════════════════════

def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_LINK = ('<a href="#" class="ai-sum-a" style="color:#8a8fb0;margin-left:8px" '
         'onclick="if(window._b)_b(\'aiSummary\',[\'{act}\']);return false;">{label}</a>')


def _link(act: str, label: str) -> str:
    return _LINK.replace("{act}", act).replace("{label}", label)


def idx_map(thread) -> dict:
    """スレ内の通し番号 → 記事番号"""
    out = {}
    for pos, r in enumerate(getattr(thread, "res_list", None) or []):
        try:
            out[_idx(r, pos)] = int(r.no)
        except (TypeError, ValueError, AttributeError):
            pass
    return out


# 「- 117〜152：」の頭の範囲と、文中の [12]
_RANGE_RE = re.compile(r"^(\s*(?:[-・*]\s*)?)(\d{1,4})(\s*[〜~～－\-]\s*)(\d{1,4})(?=\s*[：:])")
_REF_RE = re.compile(r"\[(\d{1,4})\]")
_NOW_RE = re.compile(r"^(\s*)(今の話題)(?=\s*[：:])")


def _now_link(imap: dict, page: bool) -> str:
    """「今の話題」を押すとスレの一番下へ（窓では最後のレスへ）"""
    if page:
        return ('<a href="#" class="ai-sum-r ai-sum-now" style="color:inherit;text-decoration:underline" '
                'onclick="window.scrollTo(0,document.documentElement.scrollHeight);return false;">今の話題</a>')
    return f'<a href="res:{imap[max(imap)]}">今の話題</a>'


def _num_link(s: str, imap: dict, page: bool) -> str:
    no = imap.get(int(s))
    if no is None:
        return s
    if page:
        # スレのページの中: 押すとそのレスへ（画像・引用モードなら返信モードにして移る）
        return (f'<a href="#r{no}" class="ai-sum-r" style="color:inherit;text-decoration:underline" '
                f'onclick="if(window._b)_b(\'jumpToRes\',Array.of({no}));return false;">{s}</a>')
    return f'<a href="res:{no}">{s}</a>'      # 「AIに聞く」窓（QTextBrowser）


def linkify(text: str, imap: Optional[dict], page: bool = False) -> str:
    """AI の文をエスケープし、レス番号（「- 117〜152：」の範囲と [12]）をそのレスへのリンクにする。
    「今の話題：」の「今の話題」は、押すとスレの一番下へ移るリンクにする（窓では最後のレスへ）"""
    lines = _esc(text).split("\n")
    if not imap:
        return "<br>".join(lines)
    out = []
    for ln in lines:
        ln = _REF_RE.sub(lambda m: ("[" + _num_link(m.group(1), imap, page) + "]"
                                    if int(m.group(1)) in imap else m.group(0)), ln)
        m = _RANGE_RE.match(ln)
        if m:
            ln = (m.group(1) + _num_link(m.group(2), imap, page) + m.group(3)
                  + _num_link(m.group(4), imap, page) + ln[m.end():])
        m = _NOW_RE.match(ln)
        if m:
            ln = m.group(1) + _now_link(imap, page) + ln[m.end():]
        out.append(ln)
    return "<br>".join(out)


def block_html(state: dict, imap: Optional[dict] = None) -> str:
    """スレに差し込む要約の欄。state: {"phase": "done|busy|error", ...}。
    imap（通し番号 → 記事番号）があれば、要約の中のレス番号を押してそのレスへ移れるようにする"""
    ph = state.get("phase")
    # display:flow-root: 返信モードではスレ画が左に回り込む（float）ので、そのままだと画像より下の行が
    # 左端に戻ってしまう。欄を1つの塊にして、全部の行を画像の右にそろえる
    base = ('<div id="__aisum" class="ai-sum" style="display:flow-root;margin:6px 0 10px;padding:6px 10px;'
            'border-left:3px solid #8a8fb0;color:#8a8fb0;font-size:90%;line-height:1.5">')
    if ph == "busy":
        sec = int(state.get("elapsed", 0) or 0)
        h = (base + '<div class="ai-sum-h"><b>AI要約</b>：要約を作っています…（Gemini・'
             f'<span class="ai-sum-t">{sec}</span>秒）</div>')
        part = state.get("partial") or ""
        if part:
            h += '<div class="ai-sum-b">' + linkify(part, imap, page=True) + '</div>'
        return h + '</div>'
    if ph == "error":
        prev = state.get("cache") or {}
        h = (base + '<div class="ai-sum-h"><b>AI要約</b>：できませんでした'
             + _link("retry", "［もう一度］") + _link("close", "［閉じる］") + '</div>'
             + f'<div class="ai-sum-b" style="color:#c0504d">{_esc(state.get("error", ""))}</div>')
        if prev.get("summary"):
            h += ('<div class="ai-sum-b" style="margin-top:4px">'
                  + linkify(prev["summary"], imap, page=True) + '</div>')
        return h + '</div>'
    c = state.get("cache") or {}
    if not c.get("summary"):
        return ""
    when = time.strftime("%m/%d %H:%M", time.localtime(int(c.get("t", 0) or 0)))
    rng = f"レス{int(c.get('first_idx', 0) or 0)}〜{int(c.get('last_idx', 0) or 0)}"
    return (base + f'<div class="ai-sum-h"><b>AI要約</b>（Gemini・{rng}・{when}時点）'
            + _link("update", "［更新］") + _link("ask", "［AIに聞く］") + _link("hide", "［隠す］") + '</div>'
            + '<div class="ai-sum-b">' + linkify(c["summary"], imap, page=True) + '</div></div>')
