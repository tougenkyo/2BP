#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""futaba2b_ai.py  ─  スレの流れを AI（Google の Gemini）で要約する

  ・既定は使わない（設定［AI要約］で「使う」にした人だけ）。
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
DEFAULT_MODEL = "gemini-flash-latest"       # Google が最新の Flash に向けている名前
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


def res_lines(res_list, skip=None, after_no: int = 0) -> tuple[list[str], int, int, int]:
    """レスを「[番号] (そうだねN) 本文」の形にする。
    skip(res) が True のレス（NG など）・削除されたレス・本文が無いレスは入れない。
    after_no より後の記事番号だけ（差分の更新用）。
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
        return AiError("API キーが正しくありません。設定［AI要約］でキーを確かめてください。")
    if status == 403:
        return AiError("この API キーでは Gemini を使えません（権限がありません）。"
                       "Google AI Studio でキーを確かめてください。")
    if status == 404:
        return AiError("指定した AI の種類が見つかりません。設定［AI要約］の［一覧を取る］で選び直してください。")
    if status in (500, 502, 503, 504):
        return AiError("Gemini が混み合っているか、一時的に使えません。少し待ってからもう一度試してください。")
    if status == 400 and ("location" in low or "region" in low):
        return AiError("この地域からは Gemini の API を使えないようです。")
    short = msg.splitlines()[0][:200] if msg else ""
    return AiError(f"Gemini から断られました（{status}）。{short}")


def _post(url: str, key: str, payload: dict, timeout=(10, 180)):
    import requests
    return requests.post(url, headers={"x-goog-api-key": key,
                                       "Content-Type": "application/json"},
                         data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                         timeout=timeout)


def thinking_config(model: str) -> Optional[dict]:
    """要約に深い「考え」は要らないので、考える量をいちばん少なくする。
    Gemini 3 以降（-latest の名前も）は thinkingLevel（Flash は minimal・それ以外は low）、
    2.5 は thinkingBudget（Flash は 0 で切・Pro は切れないので最小の 128）、それより前は付けない。
    既定の考える量（Gemini 3 Flash は high）のままだと、67件で100秒かかり、256件で時間切れになった"""
    m = (model or "").lower()
    if m.startswith(("gemini-1", "gemini-2.0")):
        return None
    if m.startswith("gemini-2.5"):
        return {"thinkingBudget": 128 if "pro" in m else 0}
    return {"thinkingLevel": "minimal" if "flash" in m else "low"}


def _is_thinking_reject(status: int, body: str) -> bool:
    """考える量の指定をこの種類が受け付けなかった（400。中身は処理されていない）"""
    if status != 400:
        return False
    low = (body or "").lower()
    return "thinking" in low


def summarize(text: str, key: str, model: str = DEFAULT_MODEL, length: int = 1) -> dict:
    """Gemini に要約を頼む。通信が切れた・時間切れ・混雑などでは送り直さない。
    ただし「考える量の指定」をその種類が受け付けなかった時（400・処理されていない）だけは、
    指定を外してもう1回だけ送る（-latest の名前の行き先が変わっても使えるように）。
    戻り値: {"summary", "model", "tokens_in", "tokens_out", "tokens_think", "sec"}。できなかった時は AiError"""
    import requests
    if not key:
        raise AiError("API キーがありません。設定［AI要約］でキーを入れてください。")
    m = _model_path(model)
    url = f"{API_HOST}/v1beta/models/{m}:generateContent"
    gen = {"temperature": 0.3, "maxOutputTokens": 8192}
    tc = thinking_config(m)
    if tc:
        gen["thinkingConfig"] = tc
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt(length)}]},
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": gen,
    }
    t0 = time.monotonic()
    for attempt in (1, 2):
        try:
            r = _post(url, key, payload)
        except requests.Timeout:
            raise AiError(f"Gemini から返事がありません（{int(time.monotonic() - t0)}秒で時間切れ）。"
                          "もう一度試すか、設定［AI要約］で長さを「短め」にしてみてください。")
        except requests.RequestException as e:
            raise AiError(f"Gemini につながりません（{type(e).__name__}）。もう一度試してください。")
        if (r.status_code != 200 and attempt == 1 and "thinkingConfig" in gen
                and _is_thinking_reject(r.status_code, r.text or "")):
            print(f"[AI] {m} は考える量の指定 {gen['thinkingConfig']} を受け付けなかったので、外して送り直します")
            gen.pop("thinkingConfig", None)
            continue
        break
    if r.status_code != 200:
        raise _api_error(r.status_code, r.text or "")
    try:
        d = r.json()
    except Exception:
        raise AiError("Gemini の返事を読めませんでした。")
    pf = d.get("promptFeedback") or {}
    if pf.get("blockReason"):
        raise AiError("スレの内容のため、Gemini が要約を断りました。")
    cands = d.get("candidates") or []
    if not cands:
        raise AiError("Gemini から要約が返ってきませんでした。")
    c0 = cands[0] or {}
    parts = ((c0.get("content") or {}).get("parts")) or []
    out = "".join(p.get("text", "") for p in parts
                  if isinstance(p, dict) and not p.get("thought")).strip()
    fin = str(c0.get("finishReason") or "")
    if not out:
        if fin in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"):
            raise AiError("スレの内容のため、Gemini が要約を断りました。")
        if fin == "MAX_TOKENS":
            raise AiError("要約が長くなりすぎて途中で切れました。設定［AI要約］で長さを「短め」にしてみてください。")
        raise AiError(f"Gemini から要約が返ってきませんでした（{fin or '理由不明'}）。")
    if fin == "MAX_TOKENS":
        out += "\n（ここで切れました）"
    um = d.get("usageMetadata") or {}
    return {"summary": out, "model": d.get("modelVersion") or m,
            "tokens_in": int(um.get("promptTokenCount", 0) or 0),
            "tokens_out": int(um.get("candidatesTokenCount", 0) or 0),
            "tokens_think": int(um.get("thoughtsTokenCount", 0) or 0),
            "sec": round(time.monotonic() - t0, 1)}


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


def block_html(state: dict) -> str:
    """スレに差し込む要約の欄。state: {"phase": "done|busy|error", ...}"""
    ph = state.get("phase")
    base = ('<div id="__aisum" class="ai-sum" style="margin:6px 0 10px;padding:6px 10px;'
            'border-left:3px solid #8a8fb0;color:#8a8fb0;font-size:90%;line-height:1.5">')
    if ph == "busy":
        sec = int(state.get("elapsed", 0) or 0)
        return (base + '<div class="ai-sum-h"><b>AI要約</b>：要約を作っています…（Gemini・'
                f'<span class="ai-sum-t">{sec}</span>秒）</div></div>')
    if ph == "error":
        prev = state.get("cache") or {}
        h = (base + '<div class="ai-sum-h"><b>AI要約</b>：できませんでした'
             + _link("retry", "［もう一度］") + _link("close", "［閉じる］") + '</div>'
             + f'<div class="ai-sum-b" style="color:#c0504d">{_esc(state.get("error", ""))}</div>')
        if prev.get("summary"):
            h += ('<div class="ai-sum-b" style="margin-top:4px">'
                  + _esc(prev["summary"]).replace("\n", "<br>") + '</div>')
        return h + '</div>'
    c = state.get("cache") or {}
    if not c.get("summary"):
        return ""
    when = time.strftime("%m/%d %H:%M", time.localtime(int(c.get("t", 0) or 0)))
    rng = f"レス{int(c.get('first_idx', 0) or 0)}〜{int(c.get('last_idx', 0) or 0)}"
    return (base + f'<div class="ai-sum-h"><b>AI要約</b>（Gemini・{rng}・{when}時点）'
            + _link("update", "［更新］") + _link("hide", "［隠す］") + '</div>'
            + '<div class="ai-sum-b">' + _esc(c["summary"]).replace("\n", "<br>") + '</div></div>')
