#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""futaba2b_aimg_post.py  ─  あいもげ（nijiurachan.net）への書き込み・そうだね・del・削除

あいもげの「外部アプリ開発者向けガイド」の手順どおりに作る。

  許可   POST /app-authorizations（戻り先は PC の中で待ち受ける http://127.0.0.1:{port}/callback・
         PKCE S256）→ 返った authorizationUrl を利用者のふだんのブラウザで開く →
         利用者が「許可」を押すと戻り先へ code が来る → POST /app-credentials で資格に替える。
         資格は最長21日。更新用のトークンは無いので、切れたら許可からやり直す。
         資格は Windows の保護（DPAPI・今のユーザーだけが戻せる）で暗号化して
         data/aimg_auth.json に置く。ログ・URL には出さない。
  書き込み GET /altcha の問題を解いて（SHA-256 の総当たり）、添付があれば
         POST /attachments/presign → 返った uploadUrl へ PUT。それから
         POST /threads/{スレのUUID}/posts（スレ立ては POST /threads/{板}）。
         requestId（UUID）を付ける。あいもげは「同じ requestId・同じ内容」を同じ書き込みと
         見なすので、通信が切れた時に利用者が同じ内容でもう一度押しても二重にならないよう、
         同じ内容の間は同じ requestId を使い回す。自動で送り直すことはしない。
  そうだね・del  PUT /posts/{投稿のUUID}/reactions/up|del（削除キーが要る）
  削除   DELETE /posts/{投稿のUUID}（削除キー）
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional

import futaba2b_aimg as G

AUTH_FILE = Path("data/aimg_auth.json")
_lock = threading.Lock()

NEED_AUTH = ("あいもげに書き込むには、2BP をブラウザで許可する必要があります"
             "（初めての時と、21日ごと）。")


# ══════════════════════════════════════════════════════════════════════════════
# 資格の保管（Windows の DPAPI）
# ══════════════════════════════════════════════════════════════════════════════

def _dpapi(data: bytes, protect: bool) -> Optional[bytes]:
    """今のユーザーだけが戻せる形に暗号化する／戻す。Windows 以外・失敗は None"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        buf = ctypes.create_string_buffer(data, len(data))
        src = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dst = BLOB()
        crypt32 = ctypes.windll.crypt32
        fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        ok = fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(dst))  # UI_FORBIDDEN
        if not ok:
            return None
        try:
            return ctypes.string_at(dst.pbData, dst.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(dst.pbData)
    except Exception as e:
        print(f"[AIMG] 資格の暗号化ができません: {type(e).__name__}")
        return None


def _load() -> dict:
    try:
        d = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d: dict) -> None:
    try:
        AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = AUTH_FILE.with_name(AUTH_FILE.name + ".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(AUTH_FILE)
    except Exception as e:
        print(f"[AIMG] 許可の控えを書けません: {e}")


_mem_cred: dict = {}     # DPAPI が使えない時は、起動している間だけ持つ


def installation_id() -> str:
    """この PC の 2BP の印（初めての時に乱数の UUID を作って保存。他と共有しない）"""
    with _lock:
        d = _load()
        iid = d.get("installationId")
        if not iid:
            iid = str(uuid.uuid4())
            d["installationId"] = iid
            _save(d)
        return iid


def _iso_ts(s: str) -> float:
    dt = G._parse_iso(s or "")
    return dt.timestamp() if dt else 0.0


# 許可（資格）は、許可を始めた時に指定した板ごとに持つ。
# API は許可の手順にも板の指定（X-Board-Key）を求めるが、資格がその板だけで
# 使える物か、どの板でも使える物かは書かれていない。どちらでも動くよう、
#   ・書き込む板の資格があればそれ
#   ・無ければ、持っている中でいちばん新しい資格を試す
#   ・その板では使えないと断られたら、試した資格を消して、その板で許可し直してもらう
# とする。

def _creds(d: dict) -> dict:
    """{slug: {credentialId, expiresAt, dpapi, t}}（v0.9.566 の1つだけの形も読む）"""
    c = d.get("credentials")
    if not isinstance(c, dict):
        c = {}
        old = d.get("credential")
        if isinstance(old, dict) and old:
            c["aimg"] = old
    return c


def _valid(ent: dict) -> bool:
    return bool(ent) and _iso_ts(ent.get("expiresAt", "")) - 300 > time.time()


def _pick(d: dict, slug: str) -> tuple:
    """(資格を持っている板, その控え)。無ければ ("", {})"""
    c = _creds(d)
    if slug and _valid(c.get(slug) or {}):
        return slug, c[slug]
    others = sorted(((s, e) for s, e in c.items() if _valid(e)),
                    key=lambda se: se[1].get("t", 0), reverse=True)
    return others[0] if others else ("", {})


def _decode(ent: dict) -> str:
    blob = ent.get("dpapi")
    if blob:
        raw = _dpapi(base64.b64decode(blob), protect=False)
        return raw.decode("utf-8") if raw else ""
    return _mem_cred.get(ent.get("credentialId", ""), "")


def credential_for(slug: str = "") -> tuple:
    """(資格を持っている板, 資格)。期限の5分前からは切れた物として扱う。無ければ ("", "")"""
    with _lock:
        s, ent = _pick(_load(), slug)
        tok = _decode(ent) if ent else ""
        return (s, tok) if tok else ("", "")


def credential(slug: str = "") -> str:
    """使える資格（書き込む板の物、無ければ持っている中で新しい物）。無ければ ""。"""
    return credential_for(slug)[1]


def credential_info(slug: str = "") -> dict:
    """{'expiresAt': ISO, 'credentialId': …, 'board': slug}（資格そのものは入れない）。無ければ {}"""
    with _lock:
        s, ent = _pick(_load(), slug)
        if not ent:
            return {}
        return {"expiresAt": ent.get("expiresAt"), "credentialId": ent.get("credentialId"), "board": s}


def is_authorized(slug: str = "") -> bool:
    return bool(credential(slug))


def _store_credential(cred: str, cred_id: str, expires: str, slug: str = "aimg") -> None:
    with _lock:
        d = _load()
        ent = {"credentialId": cred_id, "expiresAt": expires, "t": time.time()}
        blob = _dpapi(cred.encode("utf-8"), protect=True)
        if blob:
            ent["dpapi"] = base64.b64encode(blob).decode("ascii")
        else:
            _mem_cred[cred_id] = cred      # 暗号化できない所では保存しない
        c = _creds(d)
        c[slug or "aimg"] = ent
        d["credentials"] = c
        d.pop("credential", None)
        _save(d)


def clear_credential(slug: Optional[str] = None) -> None:
    """slug の資格を消す。None なら全部"""
    with _lock:
        d = _load()
        c = _creds(d)
        if slug is None:
            c = {}
        else:
            c.pop(slug, None)
        d["credentials"] = c
        d.pop("credential", None)
        _save(d)


def stored_boards() -> list:
    """資格を持っている板（切れた物も含む）"""
    with _lock:
        return list(_creds(_load()).keys())


# ══════════════════════════════════════════════════════════════════════════════
# 通信
# ══════════════════════════════════════════════════════════════════════════════

def _headers(slug: str = "", token: str = "", delete_key: str = "", json_body=False) -> dict:
    h = G.api_headers(slug)
    if token:
        h["x-aimg-token"] = token
    if delete_key:
        h["x-aimg-delete-key"] = urllib.parse.quote(delete_key, safe="")
    if json_body:
        h["Content-Type"] = "application/json"
    h["Origin"] = None
    return h


def _err(r) -> tuple:
    """(code, 人向けの文)"""
    code = msg = ""
    try:
        e = (r.json() or {}).get("error") or {}
        code = e.get("code") or ""
        msg = e.get("message") or ""
    except Exception:
        pass
    return code, msg


_AUTH_ERR_TEXT = {
    "AUTHORIZATION_INVALID": "許可の結果が合いませんでした。もう一度やり直してください。",
    "AUTHORIZATION_EXPIRED": "許可の画面の期限が切れました。もう一度やり直してください。",
    "AUTHORIZATION_CONSUMED": "この許可はもう使われています。もう一度やり直してください。",
    "AUTHORIZATION_RATE_LIMITED": "許可の回数の制限に当たりました。少し待ってからやり直してください。",
    "APP_AUTH_DISABLED": "あいもげの運営が、外部アプリの許可を一時的に止めています。",
    "TOKEN_EXPIRED": "許可したブラウザ側の期限が切れました。もう一度許可してください。",
}


def _post_json(session, path: str, body: dict, slug: str = "", token: str = "",
               delete_key: str = "", timeout: float = 30, method: str = "POST"):
    """POST/PUT/DELETE を1回だけ送る（自動で送り直さない）"""
    url = G.API + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    return session.request(method, url, data=data, timeout=timeout,
                           headers=_headers(slug, token, delete_key, json_body=data is not None))


# ══════════════════════════════════════════════════════════════════════════════
# 許可
# ══════════════════════════════════════════════════════════════════════════════

_DONE_HTML = ("<!doctype html><meta charset='utf-8'><title>2BP</title>"
              "<body style='font-family:sans-serif;padding:2em'>"
              "<h2>{0}</h2><p>このページは閉じて、2BP に戻ってください。</p></body>")


def authorize(session, open_browser: Callable[[str], None],
              cancel: Optional[threading.Event] = None, timeout: float = 600,
              slug: str = "aimg") -> tuple:
    """許可の手順を最後まで行う（裏のスレッドから呼ぶ）。(成功したか, 文)

    open_browser(url) は、利用者のふだんのブラウザで開く関数（アプリの中の画面では開かない）。
    cancel が立ったら待つのをやめる。slug は許可を頼む板（API は許可の手順にも板の指定
    X-Board-Key を求める。v0.9.566 は付けておらず「400 板の指定が必要です」になっていた）。"""
    slug = slug or "aimg"
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    got: dict = {}
    done = threading.Event()

    class _H(BaseHTTPRequestHandler):
        def do_GET(self):
            p = urllib.parse.urlparse(self.path)
            if p.path != "/callback":
                self.send_response(404); self.end_headers(); return
            q = urllib.parse.parse_qs(p.query)
            if (q.get("state") or [""])[0] != state:
                # 別の（古い）許可の結果。使わない
                self.send_response(400); self.end_headers(); return
            got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got
            page = _DONE_HTML.format("2BP を許可しました" if ok else "許可しませんでした")
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done.set()

        def log_message(self, *a):
            pass       # code をログに残さない

    try:
        srv = HTTPServer(("127.0.0.1", 0), _H)
    except OSError as e:
        return False, f"受け取り口を開けませんでした: {e}"
    port = srv.server_address[1]
    redirect = f"http://127.0.0.1:{port}/callback"
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.3}, daemon=True)
    th.start()
    try:
        try:
            r = _post_json(session, "/app-authorizations", {
                "redirectUri": redirect, "installationId": installation_id(),
                "state": state, "codeChallenge": challenge, "codeChallengeMethod": "S256"},
                slug=slug)
        except Exception as e:
            return False, f"あいもげに繋がりませんでした: {e}"
        if r.status_code != 201:
            code, msg = _err(r)
            return False, _AUTH_ERR_TEXT.get(code) or f"許可を始められませんでした（{r.status_code} {msg or code}）"
        auth_url = (r.json() or {}).get("authorizationUrl") or ""
        if not auth_url.startswith("https://"):
            return False, "許可の画面の URL が受け取れませんでした"
        print("[AIMG] 許可の画面をブラウザで開きます")
        open_browser(auth_url)
        end = time.monotonic() + timeout
        while not done.wait(0.3):
            if cancel is not None and cancel.is_set():
                return False, "やめました"
            if time.monotonic() > end:
                return False, "待っている間に許可の画面の期限（10分）が切れました"
        if "code" not in got:
            err = got.get("error", "")
            return False, ("許可しませんでした" if err in ("access_denied", "cancelled")
                           else f"許可できませんでした（{err}）")
        try:
            r2 = _post_json(session, "/app-credentials", {
                "redirectUri": redirect, "code": got["code"], "codeVerifier": verifier},
                slug=slug)
        except Exception as e:
            return False, f"資格に替えられませんでした: {e}"
        if r2.status_code != 201:
            code, msg = _err(r2)
            return False, _AUTH_ERR_TEXT.get(code) or f"資格に替えられませんでした（{r2.status_code} {msg or code}）"
        d = r2.json() or {}
        if not d.get("credential"):
            return False, "資格が受け取れませんでした"
        _store_credential(d["credential"], d.get("credentialId", ""), d.get("expiresAt", ""), slug)
        print(f"[AIMG] 許可されました（板 {slug}・期限 {d.get('expiresAt', '')}）")
        return True, "許可されました"
    finally:
        try:
            srv.shutdown(); srv.server_close()
        except Exception:
            pass


def revoke(session) -> tuple:
    """連携を解除する（持っている資格それぞれに DELETE /app-credentials/current）。
    手元の資格は必ず全部消す。"""
    msg = "連携を解除しました"
    for s in stored_boards():
        with _lock:
            ent = _creds(_load()).get(s) or {}
            tok = _decode(ent) if _valid(ent) else ""
        if not tok:
            continue
        try:
            r = _post_json(session, "/app-credentials/current", None, slug=s, token=tok, method="DELETE")
            if r.status_code not in (204, 200, 401, 422):
                code, m = _err(r)
                msg = f"手元の許可は消しました（あいもげ側の解除は失敗: {r.status_code} {m or code}）"
        except Exception as e:
            msg = f"手元の許可は消しました（あいもげに繋がりませんでした: {e}）"
    clear_credential()
    return True, msg


# ══════════════════════════════════════════════════════════════════════════════
# Altcha
# ══════════════════════════════════════════════════════════════════════════════

def solve_altcha(ch: dict) -> Optional[str]:
    """問題 {algorithm, challenge, maxnumber, salt, signature} → 投稿に付ける答え（base64）"""
    if (ch.get("algorithm") or "").upper() != "SHA-256":
        return None
    salt = ch.get("salt") or ""
    target = (ch.get("challenge") or "").lower()
    mx = int(ch.get("maxnumber") or 1000000)
    t0 = time.perf_counter()
    for n in range(mx + 1):
        if hashlib.sha256(f"{salt}{n}".encode()).hexdigest() == target:
            payload = {"algorithm": "SHA-256", "challenge": ch["challenge"], "number": n,
                       "salt": salt, "signature": ch.get("signature", ""),
                       "took": int((time.perf_counter() - t0) * 1000)}
            return base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    return None


# ══════════════════════════════════════════════════════════════════════════════
# 書き込み
# ══════════════════════════════════════════════════════════════════════════════

# 同じ内容の書き込みには同じ requestId を使う（利用者が押し直した時に二重にしないため）
_req_lock = threading.Lock()
_req_last: dict = {}          # {"key": …, "id": …, "t": …}
_REQ_KEEP_SEC = 30 * 60
ACT_MAX = 256                 # act（ACT欄の文）の長さの上限（あいもげの API の仕様）


def _request_id_for(key: str) -> str:
    with _req_lock:
        if _req_last.get("key") == key and time.time() - _req_last.get("t", 0) < _REQ_KEEP_SEC:
            return _req_last["id"]
        rid = str(uuid.uuid4())
        _req_last.update(key=key, id=rid, t=time.time())
        return rid


def _forget_request(key: str) -> None:
    with _req_lock:
        if _req_last.get("key") == key:
            _req_last.clear()


_POST_ERR_TEXT = {
    "TOKEN_EXPIRED": "あいもげの許可の期限が切れました。もう一度許可してください。",
    "TOKEN_NOT_FOUND": "あいもげの許可が切れたか、解除されています。もう一度許可してください。",
    "APP_AUTH_DISABLED": "あいもげの運営が、外部アプリからの書き込みを一時的に止めています。",
}


_TOKEN_CODES = ("TOKEN_EXPIRED", "TOKEN_NOT_FOUND", "TOKEN_INVALID")


def _token_rejected(r, code: str, slug: str, cred_slug: str) -> str:
    """資格を断られた時: 使った資格を消して、許可し直しを頼む文を返す（断られていなければ ""）"""
    if code not in _TOKEN_CODES and r.status_code != 401:
        return ""
    clear_credential(cred_slug)
    if cred_slug and cred_slug != slug:
        return (f"他の板（{cred_slug}）で許可した資格は、この板（{slug}）では使えませんでした。\n"
                "もう一度「書き込む」を押すと、この板で許可します。")
    return _POST_ERR_TEXT.get(code) or "あいもげの許可が使えなくなりました。もう一度許可してください。"


def _post_error_text(r, slug: str = "", cred_slug: str = "") -> str:
    code, msg = _err(r)
    t = _token_rejected(r, code, slug, cred_slug) or _POST_ERR_TEXT.get(code) or msg or code or (r.reason or "")
    extra = ""
    if r.status_code == 429:
        ra = r.headers.get("Retry-After")
        if ra:
            extra = f"（{ra}秒待ってください）"
    return f"{t}{extra}\n（あいもげ: {r.status_code} {code}）"


def _upload(session, slug: str, tok: str, data: bytes, name: str, mime: str,
            source: str = "file", cred_slug: str = "") -> tuple:
    """添付を上げる。(attachmentId, エラー文)"""
    sha = hashlib.sha256(data).hexdigest()
    r = _post_json(session, "/attachments/presign", {
        "sha256": sha, "mime": mime, "sizeBytes": len(data),
        "fileName": name[:255], "source": source}, slug=slug, token=tok)
    if r.status_code != 200:
        return "", "添付を受け付けてもらえませんでした: " + _post_error_text(r, slug, cred_slug)
    d = r.json() or {}
    aid = d.get("attachmentId") or ""
    up = d.get("uploadUrl")
    if up:
        # 置き場へ直接上げる（掲示板の資格は付けない）
        r2 = session.put(up, data=data, timeout=120,
                         headers={"Content-Type": mime, "Referer": None, "Origin": None,
                                  "Upgrade-Insecure-Requests": None})
        if not (200 <= r2.status_code < 300):
            return "", f"添付を上げられませんでした（{r2.status_code}）"
    return aid, ""


def _seq_of(p: dict) -> int:
    """スレの中の順番。スレ本文は 0（`or` で既定値にすると 0 が消えるので使わない）"""
    v = p.get("seq")
    try:
        return int(v) if v is not None else -1
    except (TypeError, ValueError):
        return -1


def _find_no(fetcher, slug: str, tid: str, seq: int) -> int:
    """スレの中の順番（seq）→ 通し番号（No）。書き込みの応答には No が無いので読んで調べる"""
    for _ in range(3):
        try:
            ch, _r, _e = G._get_json(fetcher.session, f"/threads/{tid}/chunks/{seq // 100}", slug, 20)
            for p in ch or []:
                if _seq_of(p) == seq and G._post_no(p):
                    return G._post_no(p)
        except Exception:
            pass
        time.sleep(1.0)
    return 0


def post(fetcher, board, resto: int, comment: str, email: str = "",
         image_path: str = "", delete_key: str = "", oekaki_b64: str = "",
         info: Optional[dict] = None) -> tuple:
    """FutabaFetcher.post_res と同じ約束で (成功したか, 文, No) を返す。"""
    slug = G.slug_of(board.base_url)
    if G.is_mix(slug):
        return False, f"{G.MIX_NAME}では書き込めません（スレのタブか、その板から書き込んでください）", 0
    cred_slug, tok = credential_for(slug)
    if not tok:
        if info is not None:
            info["need_auth"] = True
        return False, NEED_AUTH + "\nもう一度「書き込む」を押すと、許可の画面を開きます。", 0
    body = (comment or "").replace("\r\n", "\n")
    # 板ごとの書き込みの条件（GET /client-policy）。取れなければ今までの値
    pol = G.policy_for(fetcher, slug)
    try:
        max_body = int(pol.get("maxBodyLength") or 4000)
        max_file = int(pol.get("maxFileSizeBytes") or 20 * 1024 * 1024)
    except (TypeError, ValueError):
        max_body, max_file = 4000, 20 * 1024 * 1024
    mimes = [m for m in (pol.get("allowedMimeTypes") or []) if isinstance(m, str)]
    if len(body) > max_body:
        return False, f"本文が長すぎます（{len(body)}字。この板は{max_body}字まで）", 0
    dkey = (delete_key or getattr(getattr(fetcher, "_settings", None), "delete_key", "") or "")[:64]
    if not dkey:
        return False, "削除キーが空です（あいもげは削除キーが要ります）", 0
    files = []
    if image_path:
        p = Path(image_path)
        if not p.exists():
            return False, f"添付ファイルが見つかりません。投稿は行いませんでした。\n{image_path}", 0
        files.append((p.read_bytes(), p.name, fetcher._guess_mime(str(p)), "file"))
    if oekaki_b64:
        files.append((base64.b64decode(oekaki_b64), "oekaki.png", "image/png", "oekaki"))
    # あいもげのスレ立ては添付が要る（API の CreateThreadBody は attachmentId か attachmentIds が必須。
    # 無いと 400 VALIDATION_ERROR「リクエストの形式が正しくありません」としか返らない）
    if not resto and not files:
        return False, "あいもげのスレ立てには画像か動画（または手書き）が要ります。", 0
    for data, name, _m, _s in files:
        if len(data) > max_file:
            return False, (f"添付が大きすぎます（{len(data) // 1024:,}KB。"
                           "この板は" + (f"{max_file // 1024 // 1024}MB" if max_file >= 1024 * 1024
                                        else f"{max_file // 1024:,}KB") + "まで）"), 0
        if mimes and _s == "file" and _m not in mimes:
            return False, (f"この形式（{_m}）は、この板に添付できません。\n"
                           f"添付できる形式: {', '.join(x.split('/')[-1] for x in mimes)}"), 0
    # スレ立ての選択（レスへの画像・次スレの自動作成・スレNG）。返信では使わない
    topts = {}
    if not resto:
        _o = (info or {}).get("aimg_thread_opts") or {}
        if "allowImageReplies" in _o:
            topts["allowImageReplies"] = bool(_o["allowImageReplies"])
        if _o.get("enableThreadRelay"):
            topts["enableThreadRelay"] = True
        ngs = [str(x).strip() for x in (_o.get("threadNgWords") or []) if str(x).strip()]
        if ngs:
            if len(ngs) > 20:
                return False, f"スレNGは20個までです（今は{len(ngs)}個）", 0
            long_ = next((x for x in ngs if len(x.encode("utf-16-le")) // 2 > 500), "")
            if long_:
                return False, f"スレNGの1つが長すぎます（500字まで）: {long_[:30]}…", 0
            topts["threadNgWords"] = ngs
    else:
        # 返信の選択（スレ主として書く・age）
        _o = (info or {}).get("aimg_reply_opts") or {}
        if _o.get("showThreadOwner"):
            topts["showThreadOwner"] = True
    if not resto:
        # 保持期間（"時間:分"）・検閲の設定。
        # 空はサイトと同じ既定（今の上限の半分）。上限を聞けなければ送らない（＝あいもげの上限）
        _o = (info or {}).get("aimg_thread_opts") or {}
        dur = str(_o.get("duration") or "").strip()
        if not dur:
            _dm = G.default_duration_minutes(G.thread_limits(fetcher, slug))
            if _dm:
                dur = f"{_dm // 60}:{_dm % 60:02d}"
            else:
                print("[AIMG] 保持期間の上限を聞けないので、保持期間を付けずに立てます（あいもげの上限）")
        if dur:
            m = re.fullmatch(r"(\d{1,4})[:：](\d{1,2})", dur)
            if not m or int(m.group(2)) >= 60:
                return False, f"保持期間の書き方が違います（時間:分）: {dur}", 0
            lim = G.thread_limits(fetcher, slug) or {}
            mins = int(m.group(1)) * 60 + int(m.group(2))
            try:
                lo = int(lim.get("minimumMinutes") or 0)
                hi = round(float(lim.get("durationHours") or 0) * 60)
            except (TypeError, ValueError):
                lo = hi = 0
            if lo and mins < lo:
                return False, f"保持期間は{lo}分以上にしてください", 0
            if hi and mins > hi:
                return False, f"保持期間は今は{hi // 60}:{hi % 60:02d}までです", 0
            topts["duration"] = f"{int(m.group(1))}:{int(m.group(2)):02d}"
        mod = _o.get("moderation")
        if isinstance(mod, dict):
            ok_, why, mod = _check_moderation(fetcher, slug, mod)
            if not ok_:
                return False, why, 0
            topts["moderation"] = mod
    # アンケート（スレ立てでも返信でも付けられる）
    _pl = (info or {}).get("aimg_poll")
    if _pl:
        ok_, why, pl = check_poll(_pl)
        if not ok_:
            return False, why, 0
        topts["poll"] = pl
    # ACT欄（メール欄）は、書いた文をそのまま act で送り、あいもげに読み取ってもらう
    # （2026-12-02 からの仕様。sage・id表示・#chess・score・noscore・age などの語を
    #   半角スペースかカンマで区切る。前の sage / showId / score / age の真偽値は12月中旬に廃止）。
    # 返信の選択の「age」は語として足す（sage と一緒なら sage を優先するので足さない）
    act_txt = " ".join(x for x in re.split(r"\s+", (email or "").strip()) if x)
    _words = [w.lower() for w in re.split(r"[\s,]+", act_txt) if w]
    _age = bool(((info or {}).get("aimg_reply_opts") or {}).get("age"))
    if resto and _age and "sage" not in _words and "age" not in _words:
        act_txt = (act_txt + " age").strip()
    if len(act_txt) > ACT_MAX:
        return False, f"メール欄（ACT欄）が長すぎます（{ACT_MAX}字まで。今は{len(act_txt)}字）", 0
    key = json.dumps([slug, int(resto or 0), body, act_txt, dkey, topts,
                      [hashlib.sha256(f[0]).hexdigest() for f in files]], ensure_ascii=False)
    rid = _request_id_for(key)
    tid = ""
    if resto:
        tid = G._resolve_uuid(fetcher, slug, int(resto))
        if not tid:
            return False, "このスレはもう板にありません（落ちたか、見つかりません）", 0
    s = fetcher.session
    try:
        # 問題を解く（投稿ごとに新しい物）
        ch, _r, err = G._get_json(s, "/altcha", slug, 20)
        if not ch:
            return False, f"確認の問題を受け取れませんでした（{err}）", 0
        alt = solve_altcha(ch)
        if not alt:
            return False, "確認の問題が解けませんでした", 0
        ids = []
        for data, name, mime, src in files:
            aid, e = _upload(s, slug, tok, data, name, mime, src, cred_slug)
            if not aid:
                return False, e, 0
            ids.append(aid)
        req = {"requestId": rid, "body": body, "altcha": alt, "deleteKey": dkey}
        if ids:
            req["attachmentIds"] = ids
            req["attachmentSources"] = [f[3] for f in files]
        if act_txt:
            req["act"] = act_txt
        req.update(topts)
        path = f"/threads/{tid}/posts" if resto else f"/threads/{slug}"
        print(f"[AIMG] 書き込み {path}  本文{len(body)}字  添付{len(ids)}  act={act_txt!r}"
              + (f"  選択={ {k: (len(v) if isinstance(v, list) else v) for k, v in topts.items()} }"
                 if topts else ""))
        r = _post_json(s, path, req, slug=slug, token=tok)
    except Exception as e:
        # 載ったか分からない。自動では送り直さない（同じ内容なら同じ requestId で送るので、
        # 利用者がもう一度押しても二重にならない）
        print(f"[AIMG] 書き込み 通信エラー: {type(e).__name__}: {e}")
        return False, ("通信が切れました。書き込めたかは分かりません。\n"
                       "内容を変えずにもう一度「書き込む」を押せば、二重にはなりません"
                       "（あいもげが同じ書き込みと見分けます）。\n" f"（{type(e).__name__}）"), 0
    if r.status_code != 201:
        if r.status_code in (400, 401, 403, 404, 422):
            _forget_request(key)      # 受け付けられなかった。直して送る時は新しい書き込み
        print(f"[AIMG] 書き込み 失敗 {r.status_code}")
        return False, "書き込めませんでした: " + _post_error_text(r, slug, cred_slug), 0
    d = r.json() or {}
    _forget_request(key)
    tid = d.get("threadId") or tid
    seq = int(d.get("seq") or 0)
    no = _find_no(fetcher, slug, tid, seq)
    if not resto and no:
        G.remember_ids(slug, [(no, tid)])
    print(f"[AIMG] 書き込み 成功  seq={seq}  No.{no}  status={d.get('status')}")
    return True, "", no


# ══════════════════════════════════════════════════════════════════════════════
# そうだね・del・削除
# ══════════════════════════════════════════════════════════════════════════════

_REACT_ERR_TEXT = {
    "ACCOUNT_REQUIRED": "あいもげのそうだね・del は、この削除キーで一度書き込んだ後に使えます。",
    "ACCOUNT_TOO_NEW": "あいもげのそうだね・del は、この削除キーで初めて書き込んでから30分たつと使えます。",
    "ROLE_FORBIDDEN": "あいもげに、そうだね・del を止められています。",
}


def _react_error(r, slug: str = "", cred_slug: str = "") -> str:
    code, msg = _err(r)
    if r.status_code == 409:
        return msg or "もう押してあるか、自分の書き込みです"
    t = _token_rejected(r, code, slug, cred_slug)
    if t:
        return t
    return _REACT_ERR_TEXT.get(code) or msg or f"{r.status_code} {code}"


def _delete_key_of(fetcher) -> str:
    return (getattr(getattr(fetcher, "_settings", None), "delete_key", "") or "")[:64]


def react(fetcher, board, no: int, kind: str) -> tuple:
    """そうだね（kind="up"）・del（"del"）。(成功したか, 文, そうだね数 or -1)"""
    slug = G.slug_of(board.base_url)
    cred_slug, tok = credential_for(slug)
    if not tok:
        return False, NEED_AUTH + "\n（設定メニュー →「あいもげの書き込みを許可する」）", -1
    ref = G.post_ref(fetcher, slug, int(no))
    if not ref:
        return False, "このレスがあいもげのどの書き込みか分かりません（スレを読み直してください）", -1
    pid, tid, seq = ref
    try:
        r = _post_json(fetcher.session, f"/posts/{pid}/reactions/{kind}", None,
                       slug=slug, token=tok, delete_key=_delete_key_of(fetcher), method="PUT")
    except Exception as e:
        return False, f"送れませんでした: {e}", -1
    if r.status_code != 200:
        return False, _react_error(r, slug, cred_slug), -1
    cnt = -1
    if kind == "up":
        try:
            st, _r, _e = G._get_json(fetcher.session, f"/threads/{tid}/state", slug, 20)
            for x in (st or {}).get("postStates") or []:
                if _seq_of(x) == seq:
                    cnt = int((x.get("reactions") or {}).get("up") or 0)
        except Exception:
            pass
    return True, "登録しました", cnt


# ══════════════════════════════════════════════════════════════════════════════
# アンケートへの回答・通報
# ══════════════════════════════════════════════════════════════════════════════

_ACCOUNT_ERR_TEXT = {
    "ACCOUNT_REQUIRED": "あいもげの{0}は、設定の削除キーで一度書き込んだ後に使えます。",
    "ROLE_FORBIDDEN": "あいもげに、{0}を止められています。",
}


def _account_error(r, what: str, slug: str, cred_slug: str) -> str:
    code, msg = _err(r)
    t = _token_rejected(r, code, slug, cred_slug)
    if t:
        return t
    if code in _ACCOUNT_ERR_TEXT:
        return _ACCOUNT_ERR_TEXT[code].format(what)
    return msg or f"{r.status_code} {code}"


def vote(fetcher, board, no: int, option_id: str) -> tuple:
    """アンケートに答える。(成功したか, 文, 今の状態 or None)

    同じ選択肢を送り直しても票は増えない（あいもげが今の状態を返す）。
    1回だけ送り、自動では送り直さない。"""
    slug = G.slug_of(board.base_url)
    cred_slug, tok = credential_for(slug)
    if not tok:
        return False, NEED_AUTH + "\n（設定メニュー →「あいもげの書き込みを許可する」）", None
    pinfo = G.poll_of(slug, int(no))
    if not pinfo or not pinfo.get("pid"):
        return False, "このレスのアンケートが分かりません（スレを読み直してください）", None
    if option_id not in [o.get("id") for o in (pinfo.get("poll") or {}).get("options") or []]:
        return False, "選んだ答えが、このアンケートにありません", None
    dkey = _delete_key_of(fetcher)
    if not dkey:
        return False, "削除キーが空です（あいもげのアンケートは削除キーが要ります）", None
    try:
        r = _post_json(fetcher.session, f"/posts/{pinfo['pid']}/poll/vote",
                       {"optionId": option_id}, slug=slug, token=tok,
                       delete_key=dkey, method="PUT")
    except Exception as e:
        return False, f"送れませんでした（答えられたかは分かりません）: {e}", None
    if r.status_code == 200:
        st = r.json() or {}
        G.set_poll_state(slug, int(no), st)
        print(f"[AIMG] アンケート 回答  No.{no}")
        return True, "回答しました", st
    code, msg = _err(r)
    print(f"[AIMG] アンケート 失敗 {r.status_code} {code} {msg[:80]}")
    if r.status_code == 409:
        st = None
        try:
            st = (r.json() or {}).get("poll")
        except Exception:
            pass
        if isinstance(st, dict):
            G.set_poll_state(slug, int(no), st)
        if isinstance(st, dict) and st.get("isClosed"):
            return False, msg or "このアンケートは締め切られました", st
        return False, msg or "このアンケートには、もう別の答えで回答しています", st
    if r.status_code == 404:
        return False, msg or "このアンケートは見つからないか、見られません", None
    return False, _account_error(r, "アンケート", slug, cred_slug), None


def check_poll(p: dict) -> tuple:
    """アンケートを確かめて (よいか, 訳, 送る形)。選択肢2〜5個（80字まで・同じ物は不可）、期間10〜1440分。
    選択肢の最後に「!正解」を付けるとクイズになる（あいもげの決まり。そのまま送る）"""
    import unicodedata
    try:
        mins = int((p or {}).get("durationMinutes"))
    except (TypeError, ValueError):
        return False, "アンケートの期間は10〜1440分の数で入れてください", None
    if not 10 <= mins <= 1440:
        return False, "アンケートの期間は10〜1440分にしてください", None
    opts = [unicodedata.normalize("NFC", str(x)).strip() for x in (p or {}).get("options") or []]
    opts = [x for x in opts if x]
    if not 2 <= len(opts) <= 5:
        return False, f"アンケートの選択肢は2〜5個にしてください（今は{len(opts)}個）", None
    for x in opts:
        if len(x) > 80:
            return False, f"アンケートの選択肢は80字までです: {x[:20]}…", None
    if len(set(opts)) != len(opts):
        return False, "アンケートに同じ選択肢があります", None
    return True, "", {"durationMinutes": mins, "options": opts}


def _check_moderation(fetcher, slug: str, mod: dict) -> tuple:
    """検閲の設定を確かめて (よいか, 訳, 送る形)。R-18 は板が許している時だけ
    （サイトと同じく、R-18 画像を許す時は送る直前に引き直して確かめる）"""
    lv = [k for k, _ in G.MODERATION_LEVELS]
    t = (mod or {}).get("text") or {}
    out = {"text": {"sexual": "off" if t.get("sexual") == "off" else "on",
                    "exclusion": t.get("exclusion") if t.get("exclusion") in lv else "standard",
                    "abuse": t.get("abuse") if t.get("abuse") in lv else "lenient"},
           "image": {"nsfw": "off" if ((mod or {}).get("image") or {}).get("nsfw") == "off" else "on"}}
    if out["image"]["nsfw"] == "off" or out["text"]["sexual"] == "off":
        lim = G.thread_limits(fetcher, slug, fresh=out["image"]["nsfw"] == "off") or {}
        if not lim.get("allowR18ThreadCreation"):
            if out["image"]["nsfw"] == "off":
                return False, "この板では、今は R-18 画像を許すスレを立てられません", None
            out["text"]["sexual"] = "on"        # 性的な文も、許されていない板では禁止のまま
    return True, "", out


def _owner_action(fetcher, board, no: int, path_tail: str, what: str) -> tuple:
    """スレ主の操作（スレを閉じる・次スレの自動作成を止める）。(成功したか, 文, 応答の JSON)
    スレを立てた時の削除キー（設定の削除キー）で本人と見分けてもらう。1回だけ送る。"""
    slug = G.slug_of(board.base_url)
    cred_slug, tok = credential_for(slug)
    if not tok:
        return False, NEED_AUTH + "\n（設定メニュー →「あいもげの書き込みを許可する」）", None
    tid = G._resolve_uuid(fetcher, slug, int(no))
    if not tid:
        return False, "このスレはもう板にありません（落ちたか、見つかりません）", None
    dkey = _delete_key_of(fetcher)
    if not dkey:
        return False, "削除キーが空です（スレを立てた時の削除キーが要ります）", None
    try:
        r = _post_json(fetcher.session, f"/threads/{tid}/{path_tail}", {"deleteKey": dkey},
                       slug=slug, token=tok)
    except Exception as e:
        return False, f"送れませんでした（{what}かは分かりません）: {e}", None
    if r.status_code == 200:
        print(f"[AIMG] {what} 成功  No.{no}")
        try:
            return True, f"{what}ました", r.json() or {}
        except Exception:
            return True, f"{what}ました", {}
    code, msg = _err(r)
    print(f"[AIMG] {what} 失敗 {r.status_code} {code} {msg[:80]}")
    t = _token_rejected(r, code, slug, cred_slug)
    if t:
        return False, t, None
    if r.status_code == 403:
        return False, ((msg or "削除キーが違います")
                       + "\n（スレを立てた時の削除キーでしかできません。"
                         "2BP からのスレ立ては設定の削除キーを使っています）"), None
    if r.status_code == 404:
        return False, msg or "スレ（または次スレの自動作成）が見つかりません", None
    if r.status_code == 429:
        return False, msg or "操作の回数の制限に当たりました。少し待ってください", None
    return False, msg or f"{r.status_code} {code}", None


def close_thread(fetcher, board, no: int) -> tuple:
    """自分が立てたスレを閉じる（以後レスできなくなる）。(成功したか, 文)"""
    ok, msg, d = _owner_action(fetcher, board, no, "close", "スレを閉じ")
    if ok:
        G._remember_meta(G.slug_of(board.base_url), int(no), {"closedAt": (d or {}).get("closedAt") or "1"})
    return ok, msg


def stop_relay(fetcher, board, no: int) -> tuple:
    """自分が立てたスレの、次スレの自動作成を止める。(成功したか, 文)"""
    ok, msg, d = _owner_action(fetcher, board, no, "relay/stop", "次スレの自動作成を止め")
    if ok and isinstance((d or {}).get("threadRelay"), dict):
        G._remember_meta(G.slug_of(board.base_url), int(no), {"threadRelay": d["threadRelay"]})
    return ok, msg


# 通報の訳（あいもげの reason）
REPORT_REASONS = (
    ("spam", "スパム・荒らし"),
    ("illegal", "違法な内容"),
    ("nsfw_violation", "R-18の決まりに反する"),
    ("other", "その他"),
)


def report(fetcher, board, no: int, reason: str, detail: str = "") -> tuple:
    """そのレスをあいもげへ通報する（範囲はそのレス1件）。(成功したか, 文)

    1回だけ送る。同じレスの通報は、あいもげが受付済み（409）として断る。"""
    if reason not in [k for k, _ in REPORT_REASONS]:
        return False, "通報の訳が正しくありません"
    detail = (detail or "").strip()
    if len(detail) > 200:
        return False, f"補足が長すぎます（{len(detail)}字。200字まで）"
    slug = G.slug_of(board.base_url)
    cred_slug, tok = credential_for(slug)
    if not tok:
        return False, NEED_AUTH + "\n（設定メニュー →「あいもげの書き込みを許可する」）"
    ref = G.post_ref(fetcher, slug, int(no))
    if not ref:
        return False, "このレスがあいもげのどの書き込みか分かりません（スレを読み直してください）"
    pid, tid, seq = ref
    dkey = _delete_key_of(fetcher)
    if not dkey:
        return False, "削除キーが空です（あいもげの通報は削除キーが要ります）"
    body = {"fromSeq": int(seq), "toSeq": int(seq), "reason": reason}
    if detail:
        body["detail"] = detail
    try:
        r = _post_json(fetcher.session, f"/threads/{tid}/report", body,
                       slug=slug, token=tok, delete_key=dkey)
    except Exception as e:
        return False, f"送れませんでした（届いたかは分かりません）: {e}"
    if r.status_code in (200, 201):
        print(f"[AIMG] 通報 受付  No.{no}  seq={seq}  {reason}")
        return True, "通報しました"
    code, msg = _err(r)
    print(f"[AIMG] 通報 失敗 {r.status_code} {code} {msg[:80]}")
    if r.status_code == 409:
        return False, "このレスは、もう通報してあります"
    if r.status_code == 429:
        ra = r.headers.get("Retry-After") if getattr(r, "headers", None) else None
        return False, ("通報の回数の制限に当たりました（板ごとに1時間5件まで）"
                       + (f"\n（{ra}秒待ってください）" if ra else ""))
    if r.status_code == 404:
        return False, msg or "このレスは、もう消されているか見つかりません"
    return False, _account_error(r, "通報", slug, cred_slug)


def delete_post(fetcher, board, no: int, pwd: str, onlyimg: bool = False) -> tuple:
    """自分の書き込みを消す。(成功したか, 文)"""
    if onlyimg:
        return False, "あいもげでは、画像だけを消すことはできません"
    slug = G.slug_of(board.base_url)
    cred_slug, tok = credential_for(slug)
    if not tok:
        return False, NEED_AUTH + "\n（設定メニュー →「あいもげの書き込みを許可する」）"
    ref = G.post_ref(fetcher, slug, int(no))
    if not ref:
        return False, "このレスがあいもげのどの書き込みか分かりません（スレを読み直してください）"
    # 削除の窓の削除キー欄は、空なら JS がでたらめな8文字を入れる（ふたばは Cookie で
    # 見分けるので通る）。あいもげは書き込んだ時のキーでしか消せないので、欄のキーで
    # 断られたら、書き込みに使った設定の削除キーでもう一度だけ試す
    keys = [(pwd or "")[:64]]
    _sk = _delete_key_of(fetcher)
    if _sk and _sk not in keys:
        keys.append(_sk)
    r = None
    tried = 0
    for k in keys:
        tried += 1
        try:
            r = _post_json(fetcher.session, f"/posts/{ref[0]}", {"deleteKey": k},
                           slug=slug, token=tok, method="DELETE")
        except Exception as e:
            return False, f"送れませんでした: {e}"
        if r.status_code != 403:
            break
    if r.status_code != 200:
        code, msg = _err(r)
        print(f"[AIMG] 削除 失敗 {r.status_code} {code} {msg[:80]}  試したキー{tried}個")
        if r.status_code == 403:
            # 403 は削除キー違いのほかに BAN でも返る。あいもげの説明があればそれを出す
            return False, ((msg or "削除キーが違います")
                           + "\n（あいもげは、書き込んだ時の削除キーでしか消せません。"
                             "2BP からの書き込みは設定の削除キーを使っています）")
        if r.status_code == 404:
            return False, msg or "このレスは、もう消されているか見つかりません"
        t = _token_rejected(r, code, slug, cred_slug)
        if t:
            return False, t
        return False, msg or f"{r.status_code} {code}"
    return True, "登録しました"
