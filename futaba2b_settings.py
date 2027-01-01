#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""futaba2b_settings.py  ─  設定管理・NGフィルタ"""

from __future__ import annotations
import json, os as _os2, re, time, random, string
from pathlib import Path
from typing import Optional, TYPE_CHECKING

from futaba2b_const import SETTINGS_FILE_NAME
# BoardInfo は実行時にも使うため TYPE_CHECKING ブロックの外でインポート
from futaba2b_models import BoardInfo

if TYPE_CHECKING:
    from futaba2b_models import ResData

SETTINGS_FILE = Path(SETTINGS_FILE_NAME)

# 設定の保存は50箇所以上から呼ばれ、自動更新・先読み・ハッシュ計算など
# 裏のスレッドからも走る。同じ一時ファイル名を使っていたため、2つの保存が
# 重なると片方が書いている最中にもう片方が同じ名前で開き直し（切り詰め）、
# 置き換えの時点で相手の一時ファイルが消えていて WinError 2 で失敗していた
# （実ログで22セッション中18セッション・計38回）。失敗した回の変更は
# 書かれないため、直後に終了すると設定が戻ったように見える。
# 保存そのものを1本にし、一時ファイル名も呼び出しごとに分ける。
import threading as _threading_s
_SAVE_LOCK = _threading_s.RLock()
_SAVE_SEQ = 0


# 「まとめて削除」で選んだ対象と範囲（設定に覚えて次回もそのまま出す）
#   range: 0=全期間 / 1=◯日以上前 / 2=指定した日より前
CACHE_PURGE_DEFAULTS: dict = {
    "img": True, "video": True, "thread": False, "hthumb": False,
    "history": False, "range": 0, "days": 30,
}


def _unique_tmp(path: Path) -> Path:
    """保存用の一時ファイル名（呼び出しごとに別名にする）"""
    global _SAVE_SEQ
    _SAVE_SEQ += 1
    return path.with_name(f"{path.name}.{_os2.getpid()}-{_SAVE_SEQ}.tmp")


# ── 設定ファイルの書き込みを画面の処理の外へ ─────────────────────────────────
# 設定ファイル（1MB を超える）を書いて fsync するのは、ディスクが忙しいと数秒
# かかる（サブPCの実ログで 3〜5.7 秒、そのあいだ画面が止まっていた）。
# 中身を JSON の文字に固めるのは今まで通り呼んだスレッドで行い（別のスレッドが
# 触る辞書の扱いも今と同じ）、ディスクへ書くのはロックの外で行う。画面の処理から
# 頼まれた分は、裏の書き手（1本のスレッド）が書く。固めた順に番号を付け、先に
# 新しい番号が書けていれば古い分は書かない（最後に残るのは一番新しい中身）。
_WRITE_LOCK = _threading_s.Lock()   # 設定ファイルへ書くのは1度に1つ
_SNAP_SEQ = 0          # 中身を固めた順の番号
_WRITTEN_SEQ = 0       # ディスクへ書き終えた一番新しい番号
_SAVE_SYNC = False     # True の間は、画面の処理からの保存もその場で書く（終了時）
_SAVE_TLS = _threading_s.local()   # save() から _save_locked へ書き方を伝える


def _write_settings_text(seq: int, text: str) -> None:
    """固めた設定の文字を設定ファイルへ書く。一時ファイルへ書いて fsync してから
    置き換える（書いている途中で落ちても本体は無事）。先に新しい番号が書けて
    いれば書かない。"""
    global _WRITTEN_SEQ
    with _WRITE_LOCK:
        if seq <= _WRITTEN_SEQ:
            return
        _t0 = time.perf_counter()
        _tmp = None
        try:
            # 一時ファイルへ書いてから置き換える（板設定・diffサイドカーと同じ方式）。
            # 直接 open(..., "w") すると開いた瞬間に0バイトになり、800KBを書き終える
            # 前にプロセスが落ちると全設定を失う。save() は投稿・カタログ描画・
            # 自動更新のフラッシュなど50箇所以上から高頻度で呼ばれるため、
            # クラッシュと重なる可能性は無視できない。
            _tmp = _unique_tmp(SETTINGS_FILE)
            with open(_tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                _os2.fsync(f.fileno())   # 置き換え前に確実にディスクへ
            # ── .bak の更新 ───────────────────────────────────────────────
            # 「移動」ではなく「コピー」で作る。移動にすると、この後の置き換えが
            # 失敗した時に本体が消えてしまう（実際に WinError 32 で頻発した）。
            # 毎回コピーすると保存のたびに 800KB の余計な書き込みが出るので、
            # 無い時と古くなった時だけ更新する。復旧用の控えなので1世代で足りる。
            _bak = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".bak")
            if SETTINGS_FILE.exists():
                try:
                    _need_bak = True
                    if _bak.exists():
                        _need_bak = (time.time() - _bak.stat().st_mtime) > 600
                    if _need_bak:
                        import shutil as _sh
                        _sh.copy2(SETTINGS_FILE, _bak)
                except OSError as e:
                    print(f"[Settings] バックアップ作成に失敗: {e}")
            # ── 本体の置き換え ───────────────────────────────────────────
            # 書いたばかりの .tmp をウイルス対策ソフト等が一時的に掴んでいると
            # WinError 32 で失敗する。少し待って数回やり直す。
            # 最後まで失敗した場合も本体には触っていないので、内容は無事。
            _err = None
            for _i in range(6):
                try:
                    _os2.replace(_tmp, SETTINGS_FILE)
                    _err = None
                    break
                except OSError as e:
                    _err = e
                    time.sleep(0.05 * (_i + 1))
            if _err is not None:
                print(f"[Settings] 保存できませんでした（6回試行・本体は変更なし）: {_err}")
                try:
                    _tmp.unlink()
                except OSError:
                    pass
            else:
                _WRITTEN_SEQ = seq
        except Exception as e:
            print(f"[Settings] 保存エラー: {e}")
            try:
                if _tmp is not None and _tmp.exists():
                    _tmp.unlink()
            except (OSError, NameError, UnboundLocalError):
                pass
        _dt = time.perf_counter() - _t0
        if _dt >= 1.0:
            _where = ("画面の処理" if _threading_s.current_thread()
                      is _threading_s.main_thread() else "裏")
            print(f"[Settings] 設定ファイルの書き込みに {_dt:.1f} 秒かかりました（{_where}で書いた）")


class _SettingsWriter:
    """画面の処理から頼まれた設定の書き込みを、裏の1本のスレッドで行う。
    書いている間に次が来たら一番新しい分だけを覚えておき、終わったらそれを
    書く（途中の分を飛ばしても、最後に書くのは一番新しい中身なので同じ）。"""

    def __init__(self):
        self._cv = _threading_s.Condition()
        self._pending = None      # (番号, 文字)
        self._busy = False
        self._thread = None

    def submit(self, seq: int, text: str) -> None:
        with self._cv:
            if self._pending is None or seq > self._pending[0]:
                self._pending = (seq, text)
            if self._thread is None or not self._thread.is_alive():
                self._thread = _threading_s.Thread(
                    target=self._run, name="settings_writer", daemon=True)
                self._thread.start()
            self._cv.notify_all()

    def _run(self) -> None:
        while True:
            with self._cv:
                while self._pending is None:
                    self._cv.wait()
                seq, text = self._pending
                self._pending = None
                self._busy = True
            try:
                _write_settings_text(seq, text)
            except Exception as e:
                print(f"[Settings] 保存エラー: {e}")
            finally:
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()

    def wait_idle(self, timeout: float) -> bool:
        """頼まれた分を書き終えるまで待つ。書き終えていれば True"""
        end = time.monotonic() + timeout
        with self._cv:
            while self._pending is not None or self._busy:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True


_SETTINGS_WRITER = _SettingsWriter()


def _dispatch_settings_text(text: str) -> None:
    """固めた設定の文字に番号を付けて、書き方に合わせて渡す。
    save() の中から: 画面の処理の分は裏の書き手へ、裏のスレッドの分はロックを
    放してから書くよう save() へ戻す。_save_locked を直接呼んだ時は、今まで通り
    その場で書く。"""
    global _SNAP_SEQ
    _SNAP_SEQ += 1
    job = (_SNAP_SEQ, text)
    how = getattr(_SAVE_TLS, "dispatch", None)
    if how == "writer":
        _SETTINGS_WRITER.submit(*job)
    elif how == "after":
        _SAVE_TLS.stash = job
    else:
        _write_settings_text(*job)


def finish_background_saves(timeout: float = 10.0) -> bool:
    """終了する時に呼ぶ。裏で書いている設定を書き終えるまで待ち、以後の保存は
    画面の処理からでもその場で書く（閉じる時の最後の保存を、確実に書き終えて
    から終わるように）。書き終えていれば True"""
    global _SAVE_SYNC
    _SAVE_SYNC = True
    ok = _SETTINGS_WRITER.wait_idle(timeout)
    if not ok:
        print(f"[Settings] 裏で書いている設定の書き込みが {timeout:.0f} 秒で終わりませんでした")
    return ok


# 閉じる時の流れを通らずに終わった時も、頼まれた分は書き終えてから終わる
import atexit as _atexit_s
_atexit_s.register(lambda: _SETTINGS_WRITER.wait_idle(5.0))


# ──────────────────────────────────────────────────────────────────────────────
# 類似画像NG（見た目のハッシュ）
# ──────────────────────────────────────────────────────────────────────────────
# 画像の見た目を 64bit に潰した「dHash」を使う。9×8 に縮めて、横に並んだ画素の
# 明暗の大小関係を 1bit ずつ並べたもの。縮小・再圧縮では大小関係が崩れにくいので、
# 「同じ画像を縮めた/貼り直した」ものを拾える。
# 実測（キャッシュ済み画像60枚）:
#   50%縮小・JPEG再圧縮・25%縮小+JPEG … 距離は最大4
#   別画像どうし                       … 最小8（1770組）
#   5%トリミング                       … 中央値10
# よってしきい値4なら誤爆ゼロで縮小・再圧縮を拾える。既定は「厳しい」。
SIMILAR_LEVELS     = ("厳しい", "普通", "緩い")
SIMILAR_THRESHOLDS = (4, 8, 12)
# ハッシュ計算結果の保存先（URL→ハッシュ）。画像は不変なので使い回せる
DHASH_MEMO_FILE = Path("data/img_dhash.json")


def _dhash_from_pil(im) -> str:
    """PIL画像 → dHash（16進16文字）"""
    from PIL import Image as _PILImage
    im = im.convert("L").resize((9, 8), _PILImage.Resampling.BILINEAR)
    px = im.load()
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (1 if px[x, y] > px[x + 1, y] else 0)
    return f"{bits:016x}"


def compute_dhash_file(path: str) -> str:
    """画像ファイル → dHash。読めなければ空文字。
    JPEGは draft() で 1/8 に間引いてデコードするので速い（4ms前後）。
    PNG/WebP は間引けないので30〜40msかかる。UIスレッドでは回さないこと。"""
    try:
        from PIL import Image
        with Image.open(path) as im:
            try:
                im.draft("L", (32, 32))
            except Exception:
                pass
            return _dhash_from_pil(im)
    except Exception:
        return ""


def compute_dhash_bytes(data: bytes) -> str:
    """画像バイト列 → dHash。読めなければ空文字。"""
    if not data:
        return ""
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            try:
                im.draft("L", (32, 32))
            except Exception:
                pass
            return _dhash_from_pil(im)
    except Exception:
        return ""


def hamming_hex(a: str, b: str) -> int:
    """16進ハッシュ同士の違うビット数。片方でも壊れていたら 64（最大）を返す。"""
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except (ValueError, TypeError):
        return 64


def similar_threshold(entry: dict) -> int:
    """NG画像エントリの「似ている度合い」→ 許容ビット数"""
    lv = entry.get("similar_level", 0)
    try:
        lv = int(lv)
    except (TypeError, ValueError):
        lv = 0
    return SIMILAR_THRESHOLDS[lv] if 0 <= lv < len(SIMILAR_THRESHOLDS) \
        else SIMILAR_THRESHOLDS[0]


# ──────────────────────────────────────────────────────────────────────────────
# 板ごとの設定
# ──────────────────────────────────────────────────────────────────────────────

# 全板設定を1ファイルで管理
_BOARDS_FILE = Path("futaba2b_boards.json")




class BoardSettings:
    """板ごとの設定（カタログ・自動更新・スタイル）。
    全板設定を futaba2b_boards.json の { board_key: {...} } 形式で一元管理する。"""

    def __init__(self, board_key: str) -> None:
        self._board_key = board_key
        # ── カタログ ──
        self.cat_cols: int          = 14
        self.cat_rows: int          = 6
        self.cat_chars: int         = 4
        self.cat_text_pos: str      = "0:下"
        self.cat_img_size_str: str  = "0:小"
        self.catalog_sort_type: int = 0
        self.catalog_sort_desc: bool = False
        # ── 自動更新 ──
        self.ar_use_default_thread: bool  = True
        self.ar_use_default_catalog: bool = True
        self.ar_default_thread_intervals: list  = [3600, 1800, 600, 120, 60, 30]
        self.ar_default_thread_checks:    list  = [True, True, True, True, True]
        self.ar_default_catalog_intervals: list = [600]
        self.ar_default_catalog_checks:   list  = []
        # ── スタイル ──
        # この板のスレ・カタログ・板内検索・画像表示で読むユーザーCSS（板の設定［スタイル］）
        self.user_css_file: str = "theme/user.css"
        self.auto_add_to_ar:         bool = True
        self.auto_add_catalog_to_ar: bool = True
        # 過疎スレ非表示（use_own_few_res=TrueのときAppSettings値を無視して板設定を使う）
        self.use_own_few_res:        bool = False
        self.catalog_few_res_hide:   bool = False
        # サムネイルをぼかす（グロ画像対策）。板ごと・表示モードごと・出所ごと。
        # 引用モードのうｐろだ画像はツリー行には出ず、▼のポップアップだけが対象。
        self.blur_reply_res:         bool = False   # 返信モード: スレ内の画像
        self.blur_reply_ul:          bool = False   # 返信モード: うｐろだの画像
        self.blur_quote_res:         bool = False   # 引用モード: スレ内の画像
        self.blur_quote_ul:          bool = False   # 引用モード: うｐろだの画像
        self.blur_image_res:         bool = False   # 画像モード: スレ内の画像
        self.blur_image_ul:          bool = False   # 画像モード: うｐろだの画像
        # ぼかしの強さ: weak / mid / strong（既定は mid＝従来の強さ）
        self.blur_reply_level:       str  = "mid"
        self.blur_quote_level:       str  = "mid"
        self.blur_image_level:       str  = "mid"
        self.catalog_few_res_count:  int  = 5

        self._load_from_file()
        self._remove_old_file()  # 旧形式ファイルが残っていれば削除

    # ── ファイル操作 ───────────────────────────────────────────────────────────
    def _load_from_file(self) -> None:
        """futaba2b_boards.json から自分のキー分を読み込む。
        旧形式 futaba2b_board_*.json も参照してマイグレーションする。"""
        raw = self._read_my_section()
        if raw is None:
            return
        def _g(k, d):
            return raw.get(k, d)
        self.cat_cols           = _g("cat_cols",  14)
        self.cat_rows           = _g("cat_rows",  6)
        self.cat_chars          = _g("cat_chars", 4)
        self.cat_text_pos       = _g("cat_text_pos",      "0:下")
        self.cat_img_size_str   = _g("cat_img_size_str",  "0:小")
        self.catalog_sort_type  = _g("catalog_sort_type", 0)
        self.catalog_sort_desc  = _g("catalog_sort_desc", False)
        self.ar_use_default_thread   = _g("ar_use_default_thread",   True)
        self.ar_use_default_catalog  = _g("ar_use_default_catalog",  True)
        self.ar_default_thread_intervals  = _g("ar_default_thread_intervals",  [3600, 1800, 600, 120, 60, 30])
        # 旧形式の移行（v0.8.078で分→秒に変更。旧=5要素分単位、新=6要素秒単位）
        if isinstance(self.ar_default_thread_intervals, list) and len(self.ar_default_thread_intervals) == 5:
            self.ar_default_thread_intervals = [int(v) * 60 for v in self.ar_default_thread_intervals] + [30]
        self.ar_default_thread_checks     = _g("ar_default_thread_checks",     [False]*5)
        # checks 旧4要素 → 5要素（1%行追加分）
        if isinstance(self.ar_default_thread_checks, list) and len(self.ar_default_thread_checks) == 4:
            self.ar_default_thread_checks = self.ar_default_thread_checks + [False]
        self.ar_default_catalog_intervals = _g("ar_default_catalog_intervals", [600])
        # カタログ間隔の旧分単位移行: 120以下なら旧形式（分）とみなして秒に変換
        if (isinstance(self.ar_default_catalog_intervals, list)
                and self.ar_default_catalog_intervals
                and int(self.ar_default_catalog_intervals[0]) <= 120):
            self.ar_default_catalog_intervals = [int(self.ar_default_catalog_intervals[0]) * 60]
        self.ar_default_catalog_checks    = _g("ar_default_catalog_checks",    [])
        self.user_css_file           = _g("user_css_file", "theme/user.css")
        self.auto_add_to_ar          = _g("auto_add_to_ar", False)
        self.auto_add_catalog_to_ar  = _g("auto_add_catalog_to_ar", False)
        self.use_own_few_res         = bool(_g("use_own_few_res",       False))
        self.catalog_few_res_hide    = bool(_g("catalog_few_res_hide",  False))
        # 設定の移行:
        #   v0.9.328〜330 blur_thumbnails（出所もモードもまとめて1つ）
        #   v0.9.331      blur_thumbs_res / blur_thumbs_ul（出所だけ分離）
        #   v0.9.333〜336 返信/引用 と 画像 に分離（返信と引用は同じ設定）
        #   v0.9.337〜    引用モードも独立。返信の値をそのまま引き継ぐ。
        _blur_old = bool(_g("blur_thumbnails", False))
        _old_res = bool(_g("blur_thumbs_res", _blur_old))
        _old_ul  = bool(_g("blur_thumbs_ul",  _blur_old))
        self.blur_reply_res          = bool(_g("blur_reply_res", _old_res))
        self.blur_reply_ul           = bool(_g("blur_reply_ul",  _old_ul))
        self.blur_quote_res          = bool(_g("blur_quote_res", self.blur_reply_res))
        self.blur_quote_ul           = bool(_g("blur_quote_ul",  self.blur_reply_ul))
        self.blur_image_res          = bool(_g("blur_image_res", _old_res))
        self.blur_image_ul           = bool(_g("blur_image_ul",  _old_ul))
        _LV = ("weak", "mid", "strong")
        def _lv(key):
            _v = str(_g(key, "mid") or "mid").lower()
            return _v if _v in _LV else "mid"
        self.blur_reply_level        = _lv("blur_reply_level")
        self.blur_quote_level        = _lv("blur_quote_level")
        self.blur_image_level        = _lv("blur_image_level")
        self.catalog_few_res_count   = int( _g("catalog_few_res_count", 5))

    def _read_my_section(self) -> dict | None:
        """futaba2b_boards.json 内の自分のキーを返す。
        なければ旧形式ファイルを試みる。どちらもなければ None。"""
        # 新形式を優先
        if _BOARDS_FILE.exists():
            try:
                with open(_BOARDS_FILE, encoding="utf-8") as f:
                    all_boards = json.load(f)
                if self._board_key in all_boards:
                    return all_boards[self._board_key]
            except Exception:
                pass
        # 旧形式にフォールバック
        old_path = self._old_file_path()
        if old_path and old_path.exists():
            try:
                with open(old_path, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return None

    def _old_file_path(self) -> Path | None:
        """旧形式ファイルパスを返す（存在確認なし）"""
        safe = re.sub(r'[^\w\-]', '_', self._board_key).strip('_')
        return Path(f"futaba2b_board_{safe}.json")

    def _remove_old_file(self) -> None:
        """旧形式ファイルが残っていれば削除する（load 後に呼ぶ）"""
        old = self._old_file_path()
        if old and old.exists():
            try:
                old.unlink()
                print(f"[BoardSettings] migrated & removed: {old}")
            except Exception:
                pass

    def load(self) -> None:
        """外部から再読み込みする際のエントリポイント"""
        self._load_from_file()

    def save(self) -> None:
        """自分の設定を futaba2b_boards.json に書き込む（他板のキーは保持）"""
        with _SAVE_LOCK:
            self._save_locked()

    def _save_locked(self) -> None:
        try:
            all_boards: dict = {}
            if _BOARDS_FILE.exists():
                try:
                    with open(_BOARDS_FILE, encoding="utf-8") as f:
                        all_boards = json.load(f)
                except Exception:
                    pass
            all_boards[self._board_key] = {
                "cat_cols":          self.cat_cols,
                "cat_rows":          self.cat_rows,
                "cat_chars":         self.cat_chars,
                "cat_text_pos":      self.cat_text_pos,
                "cat_img_size_str":  self.cat_img_size_str,
                "catalog_sort_type": self.catalog_sort_type,
                "catalog_sort_desc": self.catalog_sort_desc,
                "ar_use_default_thread":   self.ar_use_default_thread,
                "ar_use_default_catalog":  self.ar_use_default_catalog,
                "ar_default_thread_intervals":  self.ar_default_thread_intervals,
                "ar_default_thread_checks":     self.ar_default_thread_checks,
                "ar_default_catalog_intervals": self.ar_default_catalog_intervals,
                "ar_default_catalog_checks":    self.ar_default_catalog_checks,
                "user_css_file":            self.user_css_file,
                "auto_add_to_ar":           self.auto_add_to_ar,
                "auto_add_catalog_to_ar":   self.auto_add_catalog_to_ar,
            "use_own_few_res":        self.use_own_few_res,
            "catalog_few_res_hide":   self.catalog_few_res_hide,
            "blur_reply_res":         self.blur_reply_res,
            "blur_reply_ul":          self.blur_reply_ul,
            "blur_quote_res":         self.blur_quote_res,
            "blur_quote_ul":          self.blur_quote_ul,
            "blur_image_res":         self.blur_image_res,
            "blur_image_ul":          self.blur_image_ul,
            "blur_reply_level":       self.blur_reply_level,
            "blur_quote_level":       self.blur_quote_level,
            "blur_image_level":       self.blur_image_level,
            "catalog_few_res_count":  self.catalog_few_res_count,
            }
            _tmp_b = _unique_tmp(_BOARDS_FILE)
            try:
                with open(_tmp_b, "w", encoding="utf-8") as f:
                    json.dump(all_boards, f, ensure_ascii=False, indent=2)
                _os2.replace(_tmp_b, _BOARDS_FILE)
            except Exception:
                try: _tmp_b.unlink()
                except OSError: pass
                raise
        except Exception as e:
            print(f"[BoardSettings] save error: {e}")

    # ── AppSettings との互換ヘルパー（カタログ cxyl 用） ─────────────────────
    @property
    def catalog_cxyl_str(self) -> str:
        """cxyl クッキー文字列生成（AppSettings.catalog_cxyl_str と同ロジック）"""
        _pos_map = {"0:下": 0, "1:右": 1, "2:左": 2, "3:上": 3, "下": 0, "右": 1}
        _img_map = {"0:小": 0, "1:中": 2, "2:大": 6,
                    "小": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "大": 6}
        cols  = self.cat_cols
        rows  = self.cat_rows
        chars = self.cat_chars
        pos   = _pos_map.get(self.cat_text_pos, 0)
        imgsz = _img_map.get(self.cat_img_size_str, 0)
        return f"{cols}x{rows}x{chars}x{pos}x{imgsz}"


# ── グローバルキャッシュ（板URL → BoardSettings インスタンス） ────────────────
_board_settings_cache: dict[str, "BoardSettings"] = {}


def get_board_settings(board_key: str) -> "BoardSettings":
    """board_key に対応する BoardSettings を返す（キャッシュ付き）"""
    if board_key not in _board_settings_cache:
        _board_settings_cache[board_key] = BoardSettings(board_key)
    return _board_settings_cache[board_key]


# ── デフォルトアップローダーリスト ──────────────────────────────────────────
_DEFAULT_UPLOADERS = [
    {"name":"塩辛大瓶",  "pattern":r"sz\d+\.\w+",  "url":"http://www.siokarabin.com/futabafiles/big/src/auth.redirect.php?$MATCH", "popup":True,  "new_tab":False},
    {"name":"塩辛中瓶",  "pattern":r"sq\d+\.\w+",  "url":"http://www.nijibox6.com/futabafiles/mid/src/$MATCH.html",                "popup":True,  "new_tab":False},
    {"name":"塩辛塩粒",  "pattern":r"su\d+\.\w+",  "url":"http://www.nijibox5.com/futabafiles/tubu/src/$MATCH",                    "popup":True,  "new_tab":False},
    {"name":"塩辛小瓶",  "pattern":r"ss\d+\.\w+",  "url":"http://www.nijibox5.com/futabafiles/kobin/src/$MATCH",                   "popup":True,  "new_tab":False},
    {"name":"塩辛３ｍｌ","pattern":r"sp\d+\.\w+",  "url":"http://www.nijibox2.com/futabafiles/003/src/$MATCH",                     "popup":True,  "new_tab":False},
    {"name":"塩辛空瓶",  "pattern":r"sa\d+\.\w+",  "url":"http://www.nijibox6.com/futabafiles/001/src/$MATCH",                     "popup":True,  "new_tab":False},
    {"name":"ふたログmay","pattern":r"may\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/may/src/$MATCH.html",               "popup":False, "new_tab":False},
    {"name":"ふたログimg","pattern":r"img\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/img/src/$MATCH.html",               "popup":False, "new_tab":False},
    {"name":"ふたログdat","pattern":r"dat\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/dat/src/$MATCH.html",               "popup":False, "new_tab":False},
    {"name":"ふたログjun","pattern":r"jun\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/jun/src/$MATCH.html",               "popup":False, "new_tab":False},
    {"name":"ふたログdec","pattern":r"dec\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/dec/src/$MATCH.html",               "popup":False, "new_tab":False},
    {"name":"ふたログjik","pattern":r"jik\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/jik/src/$MATCH.html",               "popup":False, "new_tab":False},
    {"name":"ふたログid", "pattern":r"id\d+\.mht",  "url":"http://www.nijibox.ohflip.com/futalog/id/src/$MATCH.html",                "popup":False, "new_tab":False},
    {"name":"ふたログnar","pattern":r"nar\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/nar/src/$MATCH.html",               "popup":False, "new_tab":False},
    {"name":"ふたログoth","pattern":r"oth\d+\.mht", "url":"http://www.nijibox.ohflip.com/futalog/other/src/$MATCH.html",              "popup":False, "new_tab":False},
    {"name":"あぷ＠ふたば",  "pattern":r"f\d+\.\w+",  "url":"http://dec.2chan.net/up/src/$MATCH",   "popup":True, "new_tab":False},
    {"name":"あぷ小＠ふたば","pattern":r"fu\d+\.\w+", "url":"http://dec.2chan.net/up2/src/$MATCH",  "popup":True, "new_tab":False},
]

# デフォルトのブックマーク（メニューバー「ブックマーク」に表示）。
# {"sep": True} は区切り線、それ以外は {"title":..., "url":...} のリンク。
_DEFAULT_BOOKMARKS = [
    {"title": "2Bサポート他",       "url": "http://www2.ezbbs.net/13/futabe/"},
    {"title": "ふたば鯖☆偽監視所",  "url": "https://appsweets.net/serverstat/"},
    {"sep": True},
    {"title": "あぷ小＠ふたば",         "url": "https://dec.2chan.net/up2/"},
    {"title": "あぷ＠ふたば",           "url": "https://dec.2chan.net/up/up.htm"},
    {"sep": True},
    {"title": "ふたポ",             "url": "https://futapo.futakuro.com/"},
    {"title": "出ちゃいましたねぇ",  "url": "https://futaba-id.site/"},
    {"title": "FTBucket",          "url": "https://www.ftbucket.info/scrapshot/ftb/"},
    {"title": "つまんね。",          "url": "https://tsumanne.net/"},
    {"title": "リブレjp",           "url": "https://sportschan.org/librejp/catalog.html"},
    {"title": "めぶき☆ちゃんねる",   "url": "https://mebuki.moe/"},
]

# ── 手書きキャンバスの初期値 ─────────────────────────────────────────────────
# 「初期化」ボタン(⑤)とロード時のフォールバックで共有する唯一の真実。
# 消しゴムは「消す」のではなく背景色を上塗りするペンとして扱うため、
# eraser_color は既定でキャンバス背景色と同じにする。
# bg_color は紙の色。以前は定数で固定していたため、暗い紙に明るいペンで
# 描きたい時に開くたび・クリアするたびに手で塗り直す必要があった。
TEGAKI_BG = "#EFDFD6"
TEGAKI_DEFAULTS: dict = {
    "pen_color":    "#7B0004",
    "pen_size":     2,
    "eraser_color": TEGAKI_BG,
    "eraser_size":  15,
    "bg_color":     TEGAKI_BG,
    "smooth":       0,
    "cursor":       "cross_thick",
    "w":            344,
    "h":            135,
}


class AppSettings:
    def __init__(self) -> None:
        self._app: dict                   = {}
        self.favorites: list[dict]        = []
        self.ng_words: list[dict]         = []
        self.thread_history: list[dict]   = []
        # ブックマーク（メニューバー「ブックマーク」）
        self.bookmarks: list[dict]        = [dict(b) for b in _DEFAULT_BOOKMARKS]
        # ログウインドウを表示する（起動時に開く）。以前の「黒いコンソールを表示する」の代わり
        self.log_window: bool             = False
        # ログをテキストファイル（logs/console）に書き出す
        self.log_to_file: bool            = False
        # ログウインドウの位置と大きさ (hex文字列)
        self.log_window_geometry: str     = ""
        # ★ 追加: 板リスト (BoardInfo オブジェクトのフラットなリスト)
        self.boards: list[BoardInfo]      = []
        # カスタム板グループ: [{"name":"二次元裏","boards":[{"name":"img","url":"..."}]}]
        self.custom_board_groups: list[dict] = []
        # 前回のタブ状態
        self.tab_state: dict = {}
        # ウィンドウ・スプリッター状態 (hex文字列)
        self.window_geometry: str = ""
        self.window_splitter: str = ""
        # スレ既読カウント {url: last_seen_res_count}
        self.thread_read_counts: dict = {}
        # カタログ既読レス数 {thread_url: last_seen_res_count}
        self.catalog_read_counts: dict = {}
        # カタログビューの UI 状態 {board_url: {local_sort, few_res, search, server_sort}}
        self.catalog_view_states: dict = {}
        # アップローダーリンク [{name, pattern, url, popup, new_tab}]
        self.uploader_links: list[dict] = list(_DEFAULT_UPLOADERS)
        # ユーザースタイルシートファイルパス。板が分からない画面でだけ使う
        # （板ごとのファイルは板の設定［スタイル］＝BoardSettings.user_css_file）
        self.user_css_file: str = "theme/user.css"
        # 板別の最大スレOP No.（落ちるまで残り件数の計算用）
        # キー: board.base_url  値: その板で見た最大OP No.
        self.global_max_no_by_board: dict = {}
        # 板別の最大保存件数（保存数はN件）。スレHTMLから抽出できない場合の
        # フォールバック用。カタログ取得時に学習し永続化する。
        # キー: board.base_url  値: max_saved
        self.max_saved_by_board: dict = {}
        # 旧フィールド互換のため残す（移行用）
        self.global_max_no: int = 0
        # 自動更新ダイアログ: 各行で最後に設定した分数 [100%, 50%, 30%, 15%, 5%]
        # 4行分（100%は非表示）[50%, 25%, 10%, 5%]
        self.ar_last_intervals: list[int]  = [3600, 1800, 600, 120, 60, 30]
        # 自動更新ダイアログ: 各行のチェック状態 [50%, 25%, 10%, 5%, 1%]
        self.ar_last_checks:   list[bool]  = [False, False, False, False, False]
        # 自動更新ダイアログ: カタログで最後に設定した間隔（秒）。
        # スレ用(ar_last_intervals)と分けている。一緒にしていた頃は、
        # カタログを1分にするとスレまで1分になり、その逆も起きていた。
        self.ar_last_catalog_interval: int = 600
        # 自動追加時のデフォルト間隔（スレ・カタログ別）
        self.ar_default_thread_intervals:  list = [3600, 1800, 600, 120, 60, 30]
        self.ar_default_thread_checks:     list = [False, False, False, False, False]
        self.ar_default_catalog_intervals: list = [3600]
        self.ar_default_catalog_checks:    list = []
        self.ar_use_default_thread:  bool = False
        self.ar_use_default_catalog: bool = False
        # スレを開いたとき自動的に自動更新に追加する
        self.auto_add_to_ar:        bool = False
        self.auto_add_catalog_to_ar: bool = False  # カタログを開いたとき自動更新に追加

        # ─────────────────────────────────────────────────────
        # 投稿設定 ★ 追加
        # ─────────────────────────────────────────────────────
        self.post_name: str = ""
        self.post_mail: str = ""
        self.post_save_name: bool = False  # おなまえを記憶するか
        self.post_save_mail: bool = False  # E-mailを記憶するか
        self.post_dialog_pin: bool = False # レスウィンドウを投稿後も閉じない
        self.post_typo_check: bool = False # 投稿する前に AI で誤字チェックする（書き込みの窓のチェック）
        # 返信ウインドウの不透明度（%）。100=透けない。後ろのスレを見ながら書けるように。
        # 下限20（返信ウインドウ側の _OPACITY_MIN と同じ）
        self.post_dialog_opacity: int = 100
        # 使っている間（返信ウインドウがアクティブな間）は透けさせない
        self.post_dialog_opaque_active: bool = False
        # 手書きキャンバスの状態（返信ウインドウを閉じても復元する）。
        # ペン/消しゴムは色・太さを別々に保持する。キーは TEGAKI_DEFAULTS を参照。
        self.tegaki_state: dict = dict(TEGAKI_DEFAULTS)
        self.del_hide_checked: bool = True # 「delしたレスを非表示にする」の記憶状態（既定ON）
        # 「投稿後に最下部へ」の記憶状態（既定ON）。以前は宣言も保存もされておらず、
        # 投稿成功時に動的属性へ入れていただけだったため、起動し直すと戻っていた。
        self.scroll_after_post: bool = True
        # ── ログ保存 ──────────────────────────────────────────────────────────
        self.log_save_dir: str = ""        # 保存先ディレクトリ（空=プログラム隣の logs/）
        self.log_save_images: bool = True  # アーカイブに画像を含める
        self.log_save_videos: bool = True  # アーカイブに動画を含める
        self.log_save_uploader: bool = True  # アーカイブにうｐろだを含める
        self.log_save_no_thumb: bool = False # サムネイルを保存せず本画像URLに差し替える
        # ── スレ落ち自動保存 ──────────────────────────────────────────────────
        self.log_auto_save:      bool = False  # スレ落ち時に自動保存
        self.log_auto_save_html: bool = True   # HTML を保存
        self.log_auto_save_mht:  bool = True   # MHT を保存
        self.log_auto_save_zip:  bool = True   # ZIP を保存
        # 開いているスレの本画像を表示中に先読みキャッシュ（スレ落ち保存の画像欠落防止）
        self.prefetch_open_thread_images: bool = True
        # クリップボード貼付け画像の形式 ("jpg" / "png")
        self.post_img_format:  str = "jpg"
        # JPEG 圧縮率 (1-100, 初期値 80)
        self.post_img_quality: int = 80
        # 添付JPEGにEXIF埋め込みサムネイルがある時、投稿前に削除するか (初期値 OFF)
        self.post_strip_jpeg_thumbnail: bool = False
        # レスウインドウのサイズ記憶 [w, h]
        self.post_dialog_size: list = []
        # レスウインドウの位置記憶 [x, y]
        self.post_dialog_pos:  list = []
        # レスウインドウの分割位置記憶 (QSplitter.saveState hex文字列)
        self.post_dialog_splitter: str = ""
        # サンプル画像ビューア（返信ウインドウのプレビュークリック）のサイズ・位置記憶
        self.post_sample_view_size: list = []
        self.post_sample_view_pos:  list = []
        # レスウインドウのプレビュー/フォルダ分割位置 (QSplitter.saveState hex文字列)
        self.post_dialog_splitter2: str = ""
        # テーブル列幅 (JSON list文字列、空=""=デフォルト)
        self.table_col_widths_ng_word: str = ""
        self.table_col_widths_ar:      str = ""
        self.table_col_widths_history: str = ""
        # 板ごとの注意事項 開閉状態 { board_url: bool }  True=開く
        self.post_rules_open: dict = {}
        # 投稿後に自動でタブをピン留めする
        self.pin_after_post: bool = False
        # タブにスレ画サムネのアイコンを表示する
        self.show_tab_icon: bool = True
        # カタログタブにアイコンを表示する（theme/catalog.png）
        self.show_catalog_icon: bool = True
        # 保存残1/10以下のスレを赤字として扱う
        self.treat_near_limit_as_expiring: bool = False
        self.scroll_bottom_count: int = 30   # 末尾スクロール何回で更新するか
        self.scroll_top_count: int = 0   # 先頭スクロール何回で更新するか（0=無効）
        self.catalog_hover_zoom:    bool = False  # カタログオンマウスで画像拡大
        self.catalog_hover_comment: bool = False  # カタログオンマウスでスレ本文表示
        # オンマウス表示までの待ち時間(ms)。0=即時（従来の挙動）
        self.catalog_hover_delay_ms: int = 300
        self.catalog_show_mail_badge:  bool = True  # サムネ右上にメール欄/IDバッジ表示
        self.catalog_gif_anim:      bool = False  # ふたばのカタログで、動く GIF のスレは元の画像を出して動かす（通信が増える）
        self.thread_gif_anim:       bool = False  # ふたばのスレで、動く GIF・APNG は元の画像を出して動かす（通信が増える）
        self.aimg_thread_gif_anim:  bool = True   # あいもげのスレで、動く画像は元の画像を出して動かす
        self.aimg_catalog_gif_anim: bool = True   # あいもげのカタログで、動く GIF は元の画像を出して動かす（サイトと同じ）
        self.aimg_catalog_tags:     bool = True   # あいもげのカタログで、スレのタグをレス数の下に出す（サイトと同じ）
        self.aimg_catalog_board_icon: bool = True  # あいもげ総合（全板）のカタログで、レス数の右に板のアイコンを出す
        # 既定OFF＝カタログに出さない（ONで最下部にまとめて表示）
        self.catalog_quarantine_bottom: bool = False  # 隔離スレ(json非存在)を最下部表示
        # 既定OFF＝カタログに出さない（ONで最下部にまとめて表示）
        self.catalog_common_id_bottom:  bool = False  # IDが出た(共通ID)スレを最下部に表示(OFFで非表示)
        # 逆NG（ピックアップ）に当たったスレをカタログ最上部にまとめる
        self.catalog_reverse_ng_top: bool = True
        # NGで隠したスレをカタログ最下部にまとめる（誤爆の確認用）
        self.catalog_ng_section: bool = False
        # そのまとめの中での並べ替え。"" = カタログの並び順のまま /
        # "word" = NGワードを上 / "image" = NG画像を上
        self.catalog_ng_section_order: str = ""
        # ページ(スレ/カタログ)の地の色。読み込み直す間に出る色に使う。
        # 既定は白なので、user.css で暗くしていると切替のたびに白く
        # ちらつく。実際に描かれた色を覚えて、次の起動でも1回目から使う。
        self.page_bg_last: str = ""
        # カタログを更新した時に先頭へ戻すか。
        # False（既定）＝更新前に見ていた位置のまま。True＝従来どおり先頭へ。
        self.catalog_scroll_top_on_reload: bool = False
        # 履歴表示で「自書」スレをどう扱うか 0=そのまま / 1=上部にまとめる / 2=自書のみ
        self.history_self_mode: int = 0
        # 履歴表示（並び替え=履歴）の並び基準
        #   0=最後に開いた順（従来） / 1=履歴に登録した順 / 2=スレ立て順（スレ番号）
        # 0 は古いスレを開き直すたびに最上部へ来るため、1/2 を選べるようにした。
        self.history_sort_mode: int = 0
        self.catalog_show_email:    bool = False  # カタログのメール欄バッジ表示
        # 板の中を左右に分ける表示（カタログとスレを並べる）。
        # "" = 分けない / "cat_left" = 左にカタログ / "cat_right" = 右にカタログ
        self.board_split_mode: str = ""
        # 分割線の位置 [カタログ側の幅, タブ側の幅]（空なら半々）
        self.board_split_sizes: list = []
        # 最近閉じたタブの保持件数（まとめて並べる時は合わせて・分ける時は
        # 自分で閉じた分と自動で閉じた分それぞれ）
        self.recent_closed_max: int = 30
        # 「最近閉じたタブ」で、自動で閉じたスレを別のサブメニューに分けるか。
        # False（既定）＝自分で閉じたタブと同じ段に閉じた順で並べ、（自動閉）と付ける。
        #   Ctrl+Shift+T も（自動閉）を開く
        # True ＝先頭のサブメニュー「自動で閉じたスレ」に分ける。Ctrl+Shift+T は
        #   自分で閉じたタブだけ
        self.recent_closed_split_auto: bool = False
        self.recent_images_max: int = 30     # 最近開いた画像の保持件数
        # スレッド履歴パネルの保持件数（全板の合計）。並び替え「履歴」の
        # カタログ表示もこの履歴を使う。
        self.thread_history_max: int = 500
        self.history_pane_height: int = 120  # スレッド履歴パネルの高さ(px・ヘッダードラッグで調整)
        self.cache_max_days: int = 7         # 画像キャッシュ保持日数（0=無制限）
        # 「まとめて削除」で前回選んだ対象と範囲（毎回選び直さなくて済むように）
        self.cache_purge: dict = dict(CACHE_PURGE_DEFAULTS)
        # ── キャッシュクリーンアップ設定（種別ごとに 日数 / サイズ上限） ──
        self.cache_img_days_enabled:    bool = True   # 画像: 日数で削除
        self.cache_img_size_enabled:    bool = False  # 画像: サイズ上限で削除
        self.cache_img_size_mb:         int  = 500    # 画像: 上限MB
        self.cache_video_days_enabled:  bool = True   # 動画: 日数で削除
        self.cache_video_days:          int  = 3      # 動画: 保持日数
        self.cache_video_size_enabled:  bool = False  # 動画: サイズ上限で削除
        self.cache_video_size_mb:       int  = 1024   # 動画: 上限MB
        self.cache_thread_days_enabled: bool = False  # スレHTML: 日数で削除
        self.cache_thread_days:         int  = 30     # スレHTML: 保持日数
        self.cache_thread_size_enabled: bool = False  # スレHTML: サイズ上限で削除
        self.cache_thread_size_mb:      int  = 200    # スレHTML: 上限MB
        # 永続化リスト（再起動後も保持）
        # [{board_url,board_name,thread_no,thread_url,label,auto_closed,kind,extra}, ...]
        # kind は "thread"（スレタブ）/"search"（板内検索タブ）。extra は種類ごとの
        # 付随情報（検索タブなら検索語と検索先）。古い設定にはどちらも無い。
        self.recent_closed_list: list = []
        self.recent_images_list: list = []   # [{url,name,board_name,board_url}, ...]
        self.download_workers: int = 4       # 並列ダウンロード数
        # 並行パースのセマフォ閾値 (KB)
        # この値以上のHTMLは同時に1スレッドしかパースしない（メモリ節約）
        # 小さいほどメモリ安定・大きいほど更新速度向上
        # 目安: 低スペックPC=50、普通=100〜150、ハイスペック=200以上
        self.parse_sem_kb: int = 50
        # タブ最大幅 (px, 0=無制限)
        self.tab_max_width: int = 0
        # 多段タブで、選んだタブのある行を最下段へ移動するか（OFF=並びを固定）
        self.tab_active_row_bottom: bool = True
        # タブ切り替えのちらつき対策を使うか。
        # 切り替えた瞬間の白/黒を、前の絵を一時的に被せて隠す＋裏へ回った直後は
        # ページを起こしたままにしておく、という2つの仕掛け。環境によっては
        # 表示が乱れる（真っ黒・モザイク状）ことがあるので切れるようにする。
        # OFF にすると Qt に任せる＝この対策が入る前と同じ動きになる。
        self.tab_switch_flicker_fix: bool = True
        # IDが出ちゃったスレ(メール欄にID表示要求が無いのにIDが出ている)のタブをピンクにする
        self.tab_pink_op_no_id: bool = False
        # 隔離されたスレ(json∖cat)のタブをオレンジ、ID+隔離同時は #FF0099 にする
        self.tab_orange_quarantine: bool = True
        # カタログで新着が分かったのに、まだ読み込んでいないスレのタブ（水色）を
        # 選んだ時に、そのスレを更新する。通信が増えるので既定OFF
        self.tab_reload_catalog_new: bool = False
        # 画像モードにうｐろだの直リン画像も並べる。あぷはサムネが無く原寸を
        # 読むため通信量が増える → 既定OFF。
        self.image_mode_include_uploader: bool = False
        # うｐろだ（あぷ/あぷ小）へのアップロード用
        # うｐろだの削除キー。空のまま上げたファイルは消せなくなるので、
        # 板の削除キーと同じくランダム英数字8文字を初期値にしておく。
        self.uploader_delete_key: str = "".join(
            random.choices(string.ascii_lowercase + string.digits, k=8))
        self.uploader_insert_to_comment: bool = True  # 成功時に本文へファイル名を入れる
        self.uploader_uploads: list = []        # 自分のアップロード履歴（削除用）
        self.image_mode_cols: int = 6   # 画像モードの折り返し列数
        self.id_warn_count: int = 5   # ID出現回数がこの値以上ならIDを赤くする
        # スレオープンモード 0=通常 1=返信 2=画像 3=引用
        self.thread_open_mode:    int = 0  # アクティブで開く (0=返信, 1=画像, 2=引用)
        self.thread_open_bg_mode: int = 0  # バックグラウンドで開く
        self.image_display_mode:  int = 0  # 画像表示モード (0=タブ, 1=ウインドウ, 2=外部ブラウザ, 3=隣タブ)
        self.image_mode_hover_popup: bool = True  # 画像モードでサムネ画像ホバーもレス内容ポップアップ(連番は常時ON)
        # スレの画像のオンマウス拡大（カタログの拡大のスレ版）。元の画像を窓に収まる大きさで出す
        self.thread_hover_zoom: bool = False
        self.thread_hover_zoom_delay_ms: int = 300   # 出るまでの待ち時間(ms)。0=即時
        # 削除されたレスを最初から表示する（スレを開いた時の「削除:見る/隠す」を見る側にする）
        self.show_deleted_default: bool = False
        self.image_window_geometry: list | None = None  # 画像ウインドウの位置・サイズ [x,y,w,h]
        self.auto_close_dead_tab:    bool = False  # スレ落ち時にタブを自動で閉じる
        self.auto_close_full_tab:    bool = False  # 1000レス到達時にタブを自動で閉じる
        # 逆NG自動オープン由来のスレが落ちた時、グローバル設定に関わらず
        # タブを自動で閉じてメモリを解放する（自動オープン＋自動保存のため安全）。
        self.auto_close_dead_reverse_ng: bool = True
        self.auto_close_skip_pinned: bool = False  # ピン留めタブは閉じない
        self.log_auto_save_full:     bool = False  # 1000レス到達時にも自動保存する
        # ── 画像保存フォルダ ─────────────────────────────────────────────────
        self.image_save_folders: list = []   # 保存先フォルダリスト（先頭がデフォルト）
        self.last_image_save_dir: str = ""   # 右クリック「画像を保存…」で最後に選んだ保存先
        self.image_save_btn_wrap: int = 3    # フォルダボタンの折り返し列数
        self.image_save_label_len: int = 0   # ボタンラベルの最大文字数（0=全表示）
        self.img_bulk_close_on_save: bool = True  # 画像モード一括保存: 保存したら選択モードを閉じる
        self.aimg_banner_hidden: bool = False     # あいもげのカタログの支援バナーを隠す（既定は出す。スレの中のバナーとは別）
        self.aimg_banner_bottom: bool = False     # あいもげの支援バナーをカタログの下に出す（既定は上）
        self.aimg_thread_banner_hidden: bool = False  # あいもげのスレの中の支援バナーを隠す（既定は出す。カタログとは別）
        # あいもげのスレ立ての保持期間（"時間:分"）。利用者が変えた時だけ入る。
        # 空はサイトと同じ既定（今の上限の半分）
        self.aimg_thread_duration: str = ""
        # あいもげ: スレ本文の下に出す物（タグ・AIのタイトル・AIの要約）。あいもげの全部の板で共通。
        # 既定はタグだけ出す（v0.9.593 から。v0.9.592 は全部出していた）
        self.aimg_show_tags: bool = True
        self.aimg_show_ai_title: bool = False
        self.aimg_show_ai_summary: bool = False
        self.extract_popup: bool = True  # 抽出: ON=右上パネルにポップアップ表示 / OFF=スレ内を絞り込み
        self.show_post_heatmap: bool = False  # レス内右下に書き込み時間分布ヒートマップを表示
        self.sort_by_sodane: bool = False  # 返信/画像モードをそうだね数の多い順に並べる
        # 保存ボタン左クリックの保存形式（前回選んだ種類を記憶。初期値=zip）
        self.last_save_format: str = "zip"   # "html" | "mht" | "zip"
        # ログファイル命名テンプレート
        # 変数: {no}=スレ番号, {title}=OP1行目, {board}=板名,
        #        {date}=YYYYMMDD, {time}=HHMMSS, {datetime}=YYYYMMDD_HHMMSS,
        #        {逆NG}=マッチした逆NGワード（未マッチは空。{逆NG:文字}で未マッチ時の文字を指定）
        self.log_filename_template: str = "{date}/{date}_No.{no}_{title}"
        # ── 棒読みちゃん連携 ──────────────────────────────────────────────────
        self.bouyomi_enabled: bool = False
        self.bouyomi_host:    str  = "localhost"
        self.bouyomi_port:    int  = 50080
        self.bouyomi_speed:   int  = -1   # -1=棒読みちゃん側の設定に従う
        self.bouyomi_tone:    int  = -1
        self.bouyomi_volume:  int  = -1
        self.bouyomi_voice:   int  = 0    # 0=デフォルト
        self.bouyomi_format:  str  = "{comment}"  # 読み上げテキストテンプレート

        # ─────────────────────────────────────────────────────
        # NijiAppConfig 相当: アプリ全板共通設定 (デフォルト値)
        # ─────────────────────────────────────────────────────
        # [基本設定]
        self.http_link: bool             = True
        self.http_link_warn: bool        = True
        self.smooth_scroll: bool         = False
        self.smooth_scroll_interval: int = 20
        self.show_image_popup: bool      = False
        self.task_tray_type: int         = 0
        # [スレッドタブ]
        self.thread_tab_multi_row: bool      = True
        self.thread_tab_style: int           = 0
        self.thread_next_focus_loop: int     = 0
        self.tab_mouse_wheel_select: bool    = True
        self.thread_caption_len: int         = 20
        self.thread_header_auto: bool        = False
        self.thread_header_auto_interval: int = 500
        self.board_start_action: int         = 3
        self.url_count: int                  = 1
        # [レスポップアップ]
        self.res_popup_interval: int           = 500
        self.res_popup_selection_interval: int = 800
        self.res_popup_auto_remove: bool       = True
        self.res_popup_alt_key: bool           = False
        # [ログ]
        self.log_image_cache: bool  = True
        self.log_deleter: bool      = False
        self.log_deleter_day: int   = 7
        self.log_delete_exit: bool  = False
        self.sql_log_days: int      = 30
        # [カタログ]
        self.catalog_read_mark: bool       = True
        self.catalog_image_size: int       = 100
        self.catalog_image_turn: int       = 14
        self.catalog_turn_enabled: bool    = True
        self.catalog_turn_count: int       = 14
        self.catalog_few_res_hide: bool  = False
        self.catalog_few_res_count: int    = 5
        self.catalog_sort_type: int        = 0
        self.catalog_sort_desc: bool       = False
        self.theme: str                    = "dark"  # "dark" or "light"
        self.toolbar_show_labels: bool     = True    # ツールバーボタンの文字(キャプション)表示
        self.tab_dblclick_action: int      = 0       # タブのダブルクリック 0=閉じる 1=更新 2=何もしない
        self.wheel_scroll_mul: int         = 100     # ホイールのスクロール量(%)。100=ブラウザ既定
        self.new_res_mark_style: int       = 0       # 新着の目印 0=通常 1=控えめ 2=表示しない
        self.img_overlay_res: bool         = False   # 画像タブ「レス」オーバーレイ
        self.img_overlay_info: bool        = False   # 画像タブ「情報」オーバーレイ
        self.image_window_on_top: bool     = False   # 画像ウインドウを他のウインドウより前面に
        self.video_window_on_top: bool     = False   # 動画ウインドウを他のウインドウより前面に
        self.video_volume: int             = 80      # 動画音量 (0-100)
        self.video_save_panel_open: bool   = False   # 動画プレーヤーの保存先パネルを開いておく
        self.video_loop: bool              = True    # 動画を最後まで再生したら頭から繰り返す（動画の窓・画像タブ）
        # 動画の窓の大きさ: 0=決まったサイズ（video_window_w×h）/ 1=元の動画のサイズ / 2=前回閉じた時のサイズ
        self.video_window_size_mode: int   = 0
        self.video_window_w: int           = 720     # 決まったサイズ（窓の中の幅・高さ。操作バー込み）
        self.video_window_h: int           = 460
        self.video_window_max_w: int       = 0       # 最大の幅・高さ（0=画面に収まるまで）
        self.video_window_max_h: int       = 0
        self.video_window_last_w: int      = 720     # 前回閉じた時の大きさ（size_mode=2 の時だけ覚える）
        self.video_window_last_h: int      = 460
        self.video_close_middle: bool      = True    # 映像をホイールクリックで動画の窓を閉じる
        self.video_close_esc: bool         = True    # Esc キーで動画の窓を閉じる
        # 動画の窓を開く位置: 0=Windows に任せる / 1=画面の中央 / 2=前回閉じた時の位置（中心で覚える）
        self.video_window_pos_mode: int    = 0
        self.video_window_last_cx: int     = -1      # 前回閉じた時の窓の中心（pos_mode=2 の時だけ覚える）
        self.video_window_last_cy: int     = -1
        self.video_drag_move: bool         = True    # 映像を左ドラッグして動画の窓を動かす
        self.ul_video_thumb: bool          = False   # あぷの動画（mp4）のサムネを1コマ目から作る（見えた物だけ・20MBまで。既定は切）
        # AI要約（Gemini。futaba2b_ai）。既定は使わない。API キーは設定ファイルではなく
        # data/ai_key.json に暗号化して置く
        self.ai_summary_enabled: bool      = False
        self.ai_gemini_model: str          = "gemini-flash-lite-latest"   # v0.9.598 から既定は Flash-Lite
        self.ai_model_v: int               = 2       # 2 = 既定を Flash-Lite にした後の設定（読み込みの移し替え用）
        self.ai_summary_length: int        = 1       # 0=短め 1=普通 2=詳しめ
        self.update_skip_css: bool         = True    # アップデート時にCSSを上書きしない
        self.update_skip_theme: bool       = True    # アップデート時に書き換えたtheme.jsonを上書きしない
        # [表示]
        self.image_resize_use: bool     = True
        self.image_resize_size: int     = 200
        self.show_image_external: bool  = False
        self.disp_ikioi: bool           = False
        self.show_self_res_mark: bool   = True
        # 削除キー: 未設定の場合はランダム英数字8文字を自動生成
        _saved_key = ""  # load() で上書きされる
        self.delete_key: str = "".join(
            random.choices(string.ascii_lowercase + string.digits, k=8))
        # cxyl クッキー相当 (カタログ表示設定)
        self.cat_cols: int        = 14
        self.cat_rows: int        = 6
        self.cat_chars: int       = 4
        self.cat_text_pos: str     = "0:下"
        self.cat_img_size_str: str = "0:小"
        self.auto_fetch_on_open: bool      = True
        self.timeout_ms: int               = 30000
        self.thread_active: bool           = False
        self.link_memorized: bool          = True
        self.image_next_tab: bool          = False
        # 画像を開いた時の初期倍率: True=原寸大(100%) / False=画面に合わせる
        self.image_open_actual_size: bool  = False
        self.res_change_check: bool        = True
        self.thread_split_page_count: int  = 500
        self.show_res_number: bool         = True
        self.show_res_extraction: bool     = True
        self.show_res_controller: bool     = True
        self.res_ctrl_res: bool            = True
        self.res_ctrl_bookmark: bool       = False
        self.res_ctrl_ng: bool             = True
        self.res_ctrl_progress: bool       = True
        self.quotation_res_omission: bool  = True
        self.res_setting_share: bool       = False
        self.catalog_use_resize: bool      = False
        self.catalog_resize_size: int      = 50
        self.catalog_pool_show: bool       = False
        self.catalog_pool_capacity: int    = 150
        self.view_image_for_catalog: bool  = True
        self.board_thread_turn_count: int  = 1
        self.board_pool_show: bool         = False

        # ── キーボードショートカット ──────────────────────────────────────────
        # キー: アクションID  値: キーシーケンス文字列（空=デフォルト使用）
        self.shortcuts: dict = {}
        # マウスジェスチャー（右ドラッグの軌跡でアクション実行）。既定OFF。
        self.mouse_gesture_enabled: bool = False
        # {方向列: action_id}。未設定(configured=False)の間は MOUSE_GESTURE_DEFAULTS を使う
        self.mouse_gestures: dict = {}
        # 一度でも設定画面で保存したか。Trueなら全削除(空)もそのまま尊重する
        self.mouse_gestures_configured: bool = False

        # ─────────────────────────────────────────────────────
        # NG画像リスト
        # 各エントリ: {
        #   "enabled": bool, "method": "type_size"|"file"|"md5"|"similar",
        #   "image_type": str, "width": int, "height": int,
        #   "size_min": int, "size_max": int,
        #   "file_path": str, "md5": str,
        #   "dhash": str, "similar_level": int,   # similar のとき（0=厳しい）
        #   "last_hit": str, "expires": str,
        #   "is_reverse_ng": bool, "description": str
        # }
        # ─────────────────────────────────────────────────────
        self.ng_images: list[dict] = []

        # ─────────────────────────────────────────────────────
        # NG設定 – 設定[掲示板]タブ
        # ─────────────────────────────────────────────────────
        self.ng_board_hide_ng_thread: bool = True  # スレあきがNGの場合はスレッドを表示させない

        # ─────────────────────────────────────────────────────
        # NG設定 – 設定[スレッド・書き込み]タブ
        # ─────────────────────────────────────────────────────
        self.ng_thread_hide_name:  bool = True   # 名前・トリップ・書き込みがNGならレスを透明
        self.ng_thread_hide_image: bool = True   # 画像がNGならレスを透明
        # NGで隠したレスを、何も出さずに消すか（False）、NGと分かる1行を出して
        # 押せば中身を見られるようにするか（True）
        self.ng_thread_mark: bool = False
        self.ng_thread_close_ng:   bool = False  # NGスレッドを開いたら即閉じる

        # ─────────────────────────────────────────────────────
        # NG設定 – 設定[カタログ]タブ
        # ─────────────────────────────────────────────────────
        # ng_catalog_empty: 0=本文空のみNG, 1=NGにする, 2=何もしない
        self.ng_catalog_empty: int   = 2
        self.ng_catalog_pack:  bool  = True  # 無視スレを詰める

        # ─────────────────────────────────────────────────────
        # NG設定 – 設定[逆NG]タブ
        # ─────────────────────────────────────────────────────
        # ng_reverse_action: 0=何もしない, 1=非アクティブで開く, 2=開く,
        #                    3=ポップアップ通知, 4=カスタムアクション実行
        self.ng_reverse_action:         int  = 0
        self.ng_reverse_custom_action:  str  = ""
        self.ng_reverse_max_open:       int  = 99   # 逆NG同時ピップアップ件数上限
        self.ng_reverse_bouyomi_format: str  = "{keyword1}"  # 棒読み書式
        self.ng_word_notify_bouyomi_format: str = "{board} {word}: {comment}"  # NGワード通知棒読み書式
        # 優先順位コンボの選択インデックス (0〜)
        self.ng_priority_word_idx:  int = 0   # NGワード > 逆NGワード
        self.ng_priority_image_idx: int = 0   # NG画像 < 逆NG画像
        # 逆NG通知色（読む前）
        self.ng_reverse_unread_border: str = ""
        self.ng_reverse_unread_bg:     str = "#9B59B6"
        # 逆NG通知色（読んだ後）
        self.ng_reverse_read_border:   str = ""
        self.ng_reverse_read_bg:       str = "#E8E8E8"
        self.ng_reverse_use_default_color: bool = True

        # 逆NGで一度開いたスレURLのセット（再起動後も重複開きを防ぐ）
        self.ng_reverse_opened_urls: set[str] = set()
        self._ng_reverse_opened_list: list[str] = []  # FIFO順序管理用（上限2000件）

        # NGスレッドURL直接登録リスト
        self.ng_thread_urls: list[str] = []

        # カタログで削除依頼(del)を出して隠したスレのURL。
        # 以前はビューごとのセッション用集合だったため、履歴表示では消えず、
        # 再起動でも復活していた。設定に持たせて両方に効かせる。
        self.del_hidden_thread_urls: list[str] = []

        # 削除依頼(del)が受理されたら、そのスレをカタログ・履歴から隠すか。
        # タブの右クリックから出す削除依頼で使う（既定ON=カタログから
        # 出した時と同じ扱い）。
        self.del_hide_after_report: bool = True

        # レス内NGボタンで非表示にしたレスNo（キー=スレッドURL、値=レスNoリスト）
        self.ng_hidden_res_nos: dict[str, list[int]] = {}

        # del（削除依頼/記事削除）したレスNo（キー=スレッドURL、値=レスNoリスト）
        # 非表示とは別管理。No.の右に「del済」赤表示する目印に使う。
        self.del_res_nos: dict[str, list[int]] = {}

        # 板内検索の結果に「削除依頼を出したスレ」「NGにしたスレ」を出すか。
        # 検索タブのツールバーのチェックで切り替える（出す時も印は付ける）。
        # del は既定で出す（出したかどうかが分かるように印だけ付ける）、
        # NG は既定で出さない（NGにしたのにまた出てくるのを止めるため）。
        self.search_show_del: bool = True
        self.search_show_ng:  bool = False

        # ── 自分のレス追跡 ──────────────────────────────────────────────────
        self.my_post_nos: dict[str, list[int]] = {}   # スレURL → レス番号リスト
        # ハイライト
        self.self_res_highlight:   bool = True   # 自分のレスに青帯
        # そうだね増加通知
        self.self_res_sodane_notify: bool = True
        self.self_res_sodane_duration: int = 5000   # ms
        # 返信通知
        self.self_res_reply_notify: bool = True
        self.self_res_reply_duration: int = 5000    # ms

        self.load()

    # ── ロード ──────────────────────────────────────────────────────────────

    @staticmethod
    def _read_settings_json():
        """設定JSONを読む。本体が壊れていたら .bak から復帰する。
        読めるものが無ければ None（＝初期値のまま）を返す。

        save() は毎回ファイル全体を書き直すため、書き込み中にプロセスが落ちると
        本体が途中までのJSONになって全設定を失う。1世代前を .bak に残しておき、
        ここで拾えるようにしている。"""
        _bak = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".bak")
        for _p, _is_bak in ((SETTINGS_FILE, False), (_bak, True)):
            if not _p.exists():
                continue
            try:
                with open(_p, encoding="utf-8") as f:
                    _raw = json.load(f)
            except Exception as e:
                print(f"[Settings] {_p.name} を読めません: {e}")
                continue
            if not isinstance(_raw, dict):
                print(f"[Settings] {_p.name} の形式が不正です")
                continue
            if _is_bak:
                print(f"[Settings] 本体が読めないため {_p.name} から復帰しました")
                # 壊れた本体は消さずに残す（原因調査用）
                try:
                    _brk = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".broken")
                    if SETTINGS_FILE.exists():
                        _os2.replace(SETTINGS_FILE, _brk)
                        print(f"[Settings] 壊れた設定を {_brk.name} に退避しました")
                except OSError:
                    pass
            return _raw
        return None

    def load(self) -> None:
        # 裏で書きかけの設定があれば、書き終えてから読む（同じプロセスの中で
        # 保存した直後に読み直しても、前の中身を読まないように）
        _SETTINGS_WRITER.wait_idle(10.0)
        # 落ちた時などに残った書きかけの一時ファイルを片付ける
        try:
            _cut = time.time() - 3600
            for _t in SETTINGS_FILE.parent.glob(SETTINGS_FILE.name + ".*.tmp"):
                if _t.stat().st_mtime < _cut:
                    _t.unlink()
        except OSError:
            pass
        raw = self._read_settings_json()
        if raw is None:
            return
        try:

            self._app                = raw.get("app", {})
            self.favorites           = raw.get("favorites", [])
            self.ng_words            = raw.get("ng_words", [])
            self.uploader_links      = raw.get("uploader_links", list(_DEFAULT_UPLOADERS))
            self.user_css_file       = raw.get("user_css_file", "theme/user.css")
            self.thread_history      = raw.get("thread_history", [])
            self.bookmarks           = raw.get("bookmarks", [dict(b) for b in _DEFAULT_BOOKMARKS])
            # 以前は「ログを出力する（黒いコンソール）」1つで、窓とテキストの両方だった。
            # 分けてから初めて読む時は、どちらも以前の値を引き継ぐ
            _legacy_log              = bool(raw.get("show_console", False))
            self.log_window          = bool(raw.get("log_window", _legacy_log))
            self.log_to_file         = bool(raw.get("log_to_file", _legacy_log))
            self.log_window_geometry = raw.get("log_window_geometry", "") or ""
            self.custom_board_groups = raw.get("custom_board_groups", [])
            self.tab_state           = raw.get("tab_state", {})
            self.thread_read_counts  = raw.get("thread_read_counts", {})
            self.catalog_read_counts = raw.get("catalog_read_counts", {})
            self.catalog_view_states = raw.get("catalog_view_states", {})
            self.window_geometry     = raw.get("window_geometry", "")
            self.window_splitter     = raw.get("window_splitter", "")
            self.global_max_no       = raw.get("global_max_no", 0)
            _raw_gm = raw.get("global_max_no_by_board", {})
            # 異常値（隣接するNoと1,000,000以上差がある値）を除去してロード
            if isinstance(_raw_gm, dict):
                _all_nos = [v for v in _raw_gm.values() if isinstance(v, int) and v > 0]
                _median = sorted(_all_nos)[len(_all_nos)//2] if _all_nos else 0
                _sanitized = {}
                for k, v in _raw_gm.items():
                    if isinstance(v, int) and v > 0:
                        if _median == 0 or abs(v - _median) <= 5_000_000:
                            _sanitized[k] = v
                self.global_max_no_by_board = _sanitized
            else:
                self.global_max_no_by_board = {}
            _raw_ms = raw.get("max_saved_by_board", {})
            self.max_saved_by_board = {
                k: v for k, v in _raw_ms.items()
                if isinstance(v, int) and v > 0
            } if isinstance(_raw_ms, dict) else {}
            self.ar_last_intervals   = raw.get("ar_last_intervals", [3600, 1800, 600, 120, 60, 30])
            self.ar_last_checks      = raw.get("ar_last_checks",    [False]*5)
            try:
                self.ar_last_catalog_interval = max(
                    1, int(raw.get("ar_last_catalog_interval", 600)))
            except (TypeError, ValueError):
                self.ar_last_catalog_interval = 600
            self.ar_default_thread_intervals  = raw.get("ar_default_thread_intervals",  [3600, 1800, 600, 120, 60, 30])
            self.ar_default_thread_checks     = raw.get("ar_default_thread_checks",     [False]*5)
            self.ar_default_catalog_intervals = raw.get("ar_default_catalog_intervals", [600])
            self.ar_default_catalog_checks    = raw.get("ar_default_catalog_checks",    [])
            self.ar_use_default_thread        = raw.get("ar_use_default_thread",        False)
            self.ar_use_default_catalog       = raw.get("ar_use_default_catalog",       False)
            self.auto_add_to_ar        = raw.get("auto_add_to_ar",        False)
            self.auto_add_catalog_to_ar = raw.get("auto_add_catalog_to_ar", False)
            self.post_img_format     = raw.get("post_img_format",   "jpg")
            self.post_img_quality    = raw.get("post_img_quality",  80)
            self.post_strip_jpeg_thumbnail = bool(raw.get("post_strip_jpeg_thumbnail", False))
            self.post_dialog_size    = raw.get("post_dialog_size",  [])
            self.post_dialog_pos     = raw.get("post_dialog_pos",   [])
            self.post_sample_view_size = raw.get("post_sample_view_size", [])
            self.post_sample_view_pos  = raw.get("post_sample_view_pos",  [])
            self.post_dialog_splitter = raw.get("post_dialog_splitter", "")
            self.post_dialog_splitter2 = raw.get("post_dialog_splitter2", "")
            self.table_col_widths_ng_word = raw.get("table_col_widths_ng_word", "")
            self.table_col_widths_ar      = raw.get("table_col_widths_ar", "")
            self.table_col_widths_history = raw.get("table_col_widths_history", "")
            self.shortcuts = raw.get("shortcuts", {})
            self.mouse_gesture_enabled = bool(raw.get("mouse_gesture_enabled", False))
            self.mouse_gestures = dict(raw.get("mouse_gestures", {}) or {})
            self.mouse_gestures_configured = bool(raw.get("mouse_gestures_configured", False))
            # ── 自動更新間隔の旧形式移行（v0.8.078で分→秒・1%行追加）──
            # 旧: 5要素・分単位 / 新: 6要素・秒単位
            if isinstance(self.ar_last_intervals, list) and len(self.ar_last_intervals) == 5:
                self.ar_last_intervals = [int(v) * 60 for v in self.ar_last_intervals] + [30]
            if isinstance(self.ar_last_checks, list) and len(self.ar_last_checks) == 4:
                self.ar_last_checks = self.ar_last_checks + [False]
            if isinstance(self.ar_default_thread_intervals, list) and len(self.ar_default_thread_intervals) == 5:
                self.ar_default_thread_intervals = [int(v) * 60 for v in self.ar_default_thread_intervals] + [30]
            if isinstance(self.ar_default_thread_checks, list) and len(self.ar_default_thread_checks) == 4:
                self.ar_default_thread_checks = self.ar_default_thread_checks + [False]
            if (isinstance(self.ar_default_catalog_intervals, list)
                    and self.ar_default_catalog_intervals
                    and int(self.ar_default_catalog_intervals[0]) <= 120):
                self.ar_default_catalog_intervals = [int(self.ar_default_catalog_intervals[0]) * 60]

            # ★ 板リストのデシリアライズ
            self.boards = [
                BoardInfo(
                    name  = b["name"],
                    url   = b["url"],
                    group = b.get("group", "未分類"),
                )
                for b in raw.get("boards", [])
                if b.get("name") and b.get("url")
            ]

            # ★ NG画像・NG追加設定
            self.ng_images               = raw.get("ng_images", [])
            self.ng_board_hide_ng_thread = raw.get("ng_board_hide_ng_thread", True)
            self.ng_thread_hide_name     = raw.get("ng_thread_hide_name",  True)
            self.ng_thread_hide_image    = raw.get("ng_thread_hide_image", True)
            self.ng_thread_mark          = bool(raw.get("ng_thread_mark", False))
            self.ng_thread_close_ng      = raw.get("ng_thread_close_ng",  False)
            self.ng_catalog_empty        = raw.get("ng_catalog_empty", 2)
            self.ng_catalog_pack         = raw.get("ng_catalog_pack",  True)
            self.ng_reverse_action        = raw.get("ng_reverse_action", 0)
            self.ng_reverse_custom_action  = raw.get("ng_reverse_custom_action", "")
            self.ng_reverse_max_open       = raw.get("ng_reverse_max_open", 99)
            self.ng_reverse_bouyomi_format = raw.get("ng_reverse_bouyomi_format", "{keyword1}")
            self.ng_word_notify_bouyomi_format = raw.get("ng_word_notify_bouyomi_format", "{board} {word}: {comment}")
            self.ng_priority_word_idx    = raw.get("ng_priority_word_idx",  0)
            self.ng_priority_image_idx   = raw.get("ng_priority_image_idx", 0)
            self.ng_reverse_unread_border = raw.get("ng_reverse_unread_border", "")
            self.ng_reverse_unread_bg    = raw.get("ng_reverse_unread_bg", "#9B59B6")
            self.ng_reverse_read_border  = raw.get("ng_reverse_read_border", "")
            self.ng_reverse_read_bg      = raw.get("ng_reverse_read_bg",  "#E8E8E8")
            self.ng_reverse_use_default_color = raw.get("ng_reverse_use_default_color", True)
            _rev_list = raw.get("ng_reverse_opened_urls", [])
            self.ng_reverse_opened_urls = set(_rev_list)
            self._ng_reverse_opened_list = list(_rev_list)  # FIFO順序管理用
            self.ng_thread_urls = raw.get("ng_thread_urls", [])
            self.del_hidden_thread_urls = raw.get("del_hidden_thread_urls", [])
            self.del_hide_after_report = raw.get("del_hide_after_report", True)
            self.ng_hidden_res_nos = {
                k: list(map(int, v))
                for k, v in raw.get("ng_hidden_res_nos", {}).items()
            }
            self.del_res_nos = {
                k: list(map(int, v))
                for k, v in raw.get("del_res_nos", {}).items()
            }
            self.search_show_del = bool(raw.get("search_show_del", True))
            self.search_show_ng  = bool(raw.get("search_show_ng", False))
            # 自分のレス追跡
            self.my_post_nos = {
                k: list(map(int, v))
                for k, v in raw.get("my_post_nos", {}).items()
            }
            self.self_res_highlight        = bool(raw.get("self_res_highlight",        True))
            self.self_res_sodane_notify    = bool(raw.get("self_res_sodane_notify",    True))
            self.self_res_sodane_duration  = int( raw.get("self_res_sodane_duration",  5000))
            self.self_res_reply_notify     = bool(raw.get("self_res_reply_notify",     True))
            self.self_res_reply_duration   = int( raw.get("self_res_reply_duration",   5000))

            # ★ 投稿設定
            self.post_name = raw.get("post_name", "")
            self.post_mail = raw.get("post_mail", "")
            self.post_save_name = raw.get("post_save_name", False)
            self.post_save_mail = raw.get("post_save_mail", False)
            self.post_dialog_pin = raw.get("post_dialog_pin", False)
            self.post_typo_check = bool(raw.get("post_typo_check", False))
            try:
                self.post_dialog_opacity = min(100, max(20, int(raw.get("post_dialog_opacity", 100))))
            except (TypeError, ValueError):
                self.post_dialog_opacity = 100
            self.post_dialog_opaque_active = bool(raw.get("post_dialog_opaque_active", False))
            # 手書き状態: 既定値の上に保存値を重ねる。欠損キー・型不正は既定で補う
            # （旧バージョンの設定ファイル互換・手編集による破損対策）。
            _tg = dict(TEGAKI_DEFAULTS)
            _tg_raw = raw.get("tegaki_state", {})
            if isinstance(_tg_raw, dict):
                for _k, _dv in TEGAKI_DEFAULTS.items():
                    _v = _tg_raw.get(_k, _dv)
                    if isinstance(_dv, int) and not isinstance(_v, bool):
                        try:
                            _v = int(_v)
                        except (TypeError, ValueError):
                            _v = _dv
                    elif isinstance(_dv, str) and not isinstance(_v, str):
                        _v = _dv
                    _tg[_k] = _v
            self.tegaki_state = _tg
            self.del_hide_checked = raw.get("del_hide_checked", True)
            self.scroll_after_post = raw.get("scroll_after_post", True)
            self.post_rules_open = raw.get("post_rules_open", {})
            self.pin_after_post  = raw.get("pin_after_post",  False)
            self.show_tab_icon      = raw.get("show_tab_icon",      True)
            self.show_catalog_icon  = raw.get("show_catalog_icon",  True)
            self.treat_near_limit_as_expiring = raw.get("treat_near_limit_as_expiring", False)
            self.scroll_bottom_count = int(raw.get("scroll_bottom_count", 30))
            self.scroll_top_count = int(raw.get("scroll_top_count", 0))
            self.catalog_hover_zoom    = bool(raw.get("catalog_hover_zoom",    False))
            self.catalog_hover_comment = bool(raw.get("catalog_hover_comment", False))
            try:
                self.catalog_hover_delay_ms = int(raw.get("catalog_hover_delay_ms", 300))
            except (TypeError, ValueError):
                self.catalog_hover_delay_ms = 300
            self.catalog_hover_delay_ms = min(3000, max(0, self.catalog_hover_delay_ms))
            self.catalog_show_mail_badge  = bool(raw.get("catalog_show_mail_badge",  True))
            self.catalog_gif_anim         = bool(raw.get("catalog_gif_anim", False))
            self.aimg_catalog_gif_anim    = bool(raw.get("aimg_catalog_gif_anim", True))
            self.thread_gif_anim          = bool(raw.get("thread_gif_anim", False))
            self.aimg_thread_gif_anim     = bool(raw.get("aimg_thread_gif_anim", True))
            self.aimg_catalog_tags        = bool(raw.get("aimg_catalog_tags", True))
            self.aimg_catalog_board_icon  = bool(raw.get("aimg_catalog_board_icon", True))
            self.catalog_quarantine_bottom = bool(raw.get("catalog_quarantine_bottom", False))
            self.catalog_common_id_bottom = bool(raw.get("catalog_common_id_bottom", False))
            self.catalog_reverse_ng_top = bool(raw.get("catalog_reverse_ng_top", True))
            self.catalog_ng_section = bool(raw.get("catalog_ng_section", False))
            _ngo = str(raw.get("catalog_ng_section_order", "") or "")
            self.catalog_ng_section_order = _ngo if _ngo in ("word", "image") else ""
            self.page_bg_last = str(raw.get("page_bg_last", "") or "")
            self.catalog_scroll_top_on_reload = bool(
                raw.get("catalog_scroll_top_on_reload", False))
            self.history_self_mode = int(raw.get("history_self_mode", 0))
            self.history_sort_mode = max(0, min(2, int(raw.get("history_sort_mode", 0))))
            self.catalog_show_email    = bool(raw.get("catalog_show_email",    False))
            _bsm = str(raw.get("board_split_mode", "") or "")
            self.board_split_mode = _bsm if _bsm in ("cat_left", "cat_right") else ""
            _bss = raw.get("board_split_sizes", [])
            self.board_split_sizes = (
                [int(_bss[0]), int(_bss[1])]
                if isinstance(_bss, list) and len(_bss) == 2
                and all(str(x).lstrip("-").isdigit() for x in _bss) else [])
            self.recent_closed_max = min(100, max(1, int(raw.get("recent_closed_max", 30))))
            self.recent_closed_split_auto = bool(raw.get("recent_closed_split_auto", False))
            self.recent_images_max = min(100, max(1, int(raw.get("recent_images_max", 30))))
            self.thread_history_max = min(5000, max(100, int(raw.get("thread_history_max", 500))))
            self.history_pane_height = min(800, max(60, int(raw.get("history_pane_height", 120))))
            self.cache_max_days = max(0, int(raw.get("cache_max_days", 7)))
            _cp = dict(CACHE_PURGE_DEFAULTS)
            _cp.update({k: v for k, v in (raw.get("cache_purge", {}) or {}).items()
                        if k in CACHE_PURGE_DEFAULTS})
            self.cache_purge = _cp
            self.cache_img_days_enabled    = bool(raw.get("cache_img_days_enabled", True))
            self.cache_img_size_enabled    = bool(raw.get("cache_img_size_enabled", False))
            self.cache_img_size_mb         = max(1, int(raw.get("cache_img_size_mb", 500)))
            self.cache_video_days_enabled  = bool(raw.get("cache_video_days_enabled", True))
            self.cache_video_days          = max(1, int(raw.get("cache_video_days", 3)))
            self.cache_video_size_enabled  = bool(raw.get("cache_video_size_enabled", False))
            self.cache_video_size_mb       = max(1, int(raw.get("cache_video_size_mb", 1024)))
            self.cache_thread_days_enabled = bool(raw.get("cache_thread_days_enabled", False))
            self.cache_thread_days         = max(1, int(raw.get("cache_thread_days", 30)))
            self.cache_thread_size_enabled = bool(raw.get("cache_thread_size_enabled", False))
            self.cache_thread_size_mb      = max(1, int(raw.get("cache_thread_size_mb", 200)))
            self.recent_closed_list = raw.get("recent_closed_list", [])
            self.recent_images_list = raw.get("recent_images_list", [])
            self.download_workers = int(raw.get("download_workers", 4))
            self.parse_sem_kb = int(raw.get("parse_sem_kb", 50))
            self.tab_max_width = int(raw.get("tab_max_width", 0))
            self.tab_active_row_bottom = bool(raw.get("tab_active_row_bottom", True))
            self.tab_switch_flicker_fix = bool(
                raw.get("tab_switch_flicker_fix", True))
            self.tab_pink_op_no_id = bool(raw.get("tab_pink_op_no_id", False))
            self.tab_orange_quarantine = bool(raw.get("tab_orange_quarantine", True))
            self.tab_reload_catalog_new = bool(raw.get("tab_reload_catalog_new", False))
            self.image_mode_cols = int(raw.get("image_mode_cols", 6))
            self.image_mode_include_uploader = bool(
                raw.get("image_mode_include_uploader", False))
            # 保存されていない（旧バージョンからの移行）か空なら、
            # __init__ で作った初期値をそのまま使う
            _uk = str(raw.get("uploader_delete_key", "") or "").strip()[:10]
            if _uk:
                self.uploader_delete_key = _uk
            self.uploader_insert_to_comment = bool(
                raw.get("uploader_insert_to_comment", True))
            _up = raw.get("uploader_uploads", [])
            self.uploader_uploads = _up if isinstance(_up, list) else []
            self.id_warn_count = int(raw.get("id_warn_count", 5))
            self.theme = str(raw.get("theme", "dark"))
            self.toolbar_show_labels = bool(raw.get("toolbar_show_labels", True))
            self.tab_dblclick_action = int(raw.get("tab_dblclick_action", 0) or 0)
            self.wheel_scroll_mul    = int(raw.get("wheel_scroll_mul", 100) or 100)
            self.new_res_mark_style  = int(raw.get("new_res_mark_style", 0) or 0)
            self.thread_open_mode    = int(raw.get("thread_open_mode", 0))
            self.thread_open_bg_mode = int(raw.get("thread_open_bg_mode", 0))
            self.image_display_mode  = int(raw.get("image_display_mode", 0))
            # 旧設定の移行: 「外部ブラウザ/隣タブ」を画像表示モードに統合 (v0.9.42)
            if self.image_display_mode == 0:
                if raw.get("show_image_external", False):
                    self.image_display_mode = 2
                elif raw.get("image_next_tab", False):
                    self.image_display_mode = 3
            self.image_mode_hover_popup = bool(raw.get("image_mode_hover_popup", True))
            self.thread_hover_zoom = bool(raw.get("thread_hover_zoom", False))
            self.show_deleted_default = bool(raw.get("show_deleted_default", False))
            try:
                self.thread_hover_zoom_delay_ms = int(raw.get("thread_hover_zoom_delay_ms", 300))
            except (TypeError, ValueError):
                self.thread_hover_zoom_delay_ms = 300
            self.thread_hover_zoom_delay_ms = min(3000, max(0, self.thread_hover_zoom_delay_ms))
            self.image_open_actual_size = bool(raw.get("image_open_actual_size", False))
            self.image_window_geometry = raw.get("image_window_geometry", None)
            self.auto_close_dead_tab    = raw.get("auto_close_dead_tab",    False)
            self.auto_close_full_tab    = raw.get("auto_close_full_tab",    False)
            self.auto_close_dead_reverse_ng = raw.get("auto_close_dead_reverse_ng", True)
            self.auto_close_skip_pinned = raw.get("auto_close_skip_pinned", False)
            self.log_auto_save_full     = raw.get("log_auto_save_full",     False)
            self.image_save_folders  = raw.get("image_save_folders",  [])
            self.image_save_btn_wrap = int(raw.get("image_save_btn_wrap", 3))
            self.image_save_label_len = int(raw.get("image_save_label_len", 0))
            self.img_bulk_close_on_save = raw.get("img_bulk_close_on_save", True)
            self.aimg_banner_hidden = bool(raw.get("aimg_banner_hidden", False))
            self.aimg_banner_bottom = bool(raw.get("aimg_banner_bottom", False))
            self.aimg_thread_banner_hidden = bool(raw.get("aimg_thread_banner_hidden", False))
            self.aimg_thread_duration = str(raw.get("aimg_thread_duration", "") or "")
            self.aimg_show_tags = bool(raw.get("aimg_show_tags", True))
            if int(raw.get("aimg_show_v", 0) or 0) >= 2:
                self.aimg_show_ai_title = bool(raw.get("aimg_show_ai_title", False))
                self.aimg_show_ai_summary = bool(raw.get("aimg_show_ai_summary", False))
            else:
                # v0.9.592 で保存した「全部出す」は、新しい既定（AI は出さない）に入れ直す（1回だけ）
                self.aimg_show_ai_title = False
                self.aimg_show_ai_summary = False
            # 旧キー extract_in_thread(v0.9.212のみ) からの引き継ぎ: in_thread=True → popup=False
            self.extract_popup = raw.get(
                "extract_popup", not raw.get("extract_in_thread", False))
            self.show_post_heatmap = raw.get("show_post_heatmap", False)
            self.sort_by_sodane = raw.get("sort_by_sodane", False)
            _lsf = str(raw.get("last_save_format", "zip")).lower()
            self.last_save_format = _lsf if _lsf in ("html", "mht", "zip") else "zip"
            self.log_filename_template = raw.get("log_filename_template", "{date}/{date}_No.{no}_{title}")
            self.bouyomi_enabled = raw.get("bouyomi_enabled", False)
            self.bouyomi_host    = raw.get("bouyomi_host",    "localhost")
            self.bouyomi_port    = int(raw.get("bouyomi_port", 50080))
            self.bouyomi_speed   = int(raw.get("bouyomi_speed",  -1))
            self.bouyomi_tone    = int(raw.get("bouyomi_tone",   -1))
            self.bouyomi_volume  = int(raw.get("bouyomi_volume", -1))
            self.bouyomi_voice   = int(raw.get("bouyomi_voice",   0))
            self.bouyomi_format  = raw.get("bouyomi_format", "{comment}")
            self.log_save_dir    = raw.get("log_save_dir",    "")
            self.last_image_save_dir = raw.get("last_image_save_dir", "")
            self.log_save_images = raw.get("log_save_images", True)
            self.log_save_no_thumb = raw.get("log_save_no_thumb", False)
            self.log_save_videos = raw.get("log_save_videos", True)
            self.log_save_uploader = raw.get("log_save_uploader", True)
            self.log_auto_save      = raw.get("log_auto_save",      False)
            self.log_auto_save_html = raw.get("log_auto_save_html", True)
            self.log_auto_save_mht  = raw.get("log_auto_save_mht",  True)
            self.log_auto_save_zip  = raw.get("log_auto_save_zip",  True)
            self.prefetch_open_thread_images = raw.get("prefetch_open_thread_images", True)

            # NijiAppConfig 相当設定の読み込み
            cfg = raw.get("app_config", {})
            for key, default in [
                ("http_link", True), ("http_link_warn", True),
                ("smooth_scroll", False), ("smooth_scroll_interval", 20),
                ("show_image_popup", False), ("task_tray_type", 0),
                ("thread_tab_multi_row", True), ("thread_tab_style", 0),
                ("thread_next_focus_loop", 0), ("tab_mouse_wheel_select", True),
                ("thread_caption_len", 20), ("thread_header_auto", False),
                ("thread_header_auto_interval", 500),
                ("res_popup_interval", 500), ("res_popup_selection_interval", 800),
                ("res_popup_auto_remove", True), ("res_popup_alt_key", False),
                ("log_image_cache", True), ("log_deleter", False),
                ("log_deleter_day", 7), ("log_delete_exit", False), ("sql_log_days", 30),
                ("catalog_read_mark", True), ("catalog_image_size", 100),
                ("catalog_image_turn", 14), ("catalog_turn_enabled", True),
                ("catalog_turn_count", 14),
                ("catalog_few_res_hide", False), ("catalog_few_res_count", 5), ("catalog_sort_type", 0),
                ("catalog_sort_desc", False),
                ("img_overlay_res", False), ("img_overlay_info", False),
                ("image_window_on_top", False), ("video_window_on_top", False),
                ("video_volume", 80), ("video_save_panel_open", False), ("video_loop", True), ("ul_video_thumb", False),
                ("video_window_size_mode", 0), ("video_window_w", 720), ("video_window_h", 460),
                ("video_window_max_w", 0), ("video_window_max_h", 0),
                ("video_window_last_w", 720), ("video_window_last_h", 460),
                ("video_close_middle", True), ("video_close_esc", True),
                ("video_window_pos_mode", 0), ("video_window_last_cx", -1),
                ("video_window_last_cy", -1), ("video_drag_move", True),
                ("ai_summary_enabled", False), ("ai_gemini_model", "gemini-flash-lite-latest"),
                ("ai_summary_length", 1),
                ("update_skip_css", True), ("update_skip_theme", True),
                ("image_resize_use", True), ("image_resize_size", 200),
                ("show_image_external", False), ("disp_ikioi", False),
                ("show_self_res_mark", True), ("delete_key", None),
                ("board_start_action", 3), ("url_count", 1),
                ("cat_cols", 14), ("cat_rows", 6), ("cat_chars", 4),
                ("cat_text_pos", "0:下"), ("cat_img_size_str", "0:小"),
            ]:
                if hasattr(self, key):
                    setattr(self, key, cfg.get(key, default))

            # AI要約の種類: v0.9.595〜597 は既定の gemini-flash-latest を、選んでいなくても保存していた。
            # 既定を Flash-Lite にした（v0.9.598）ので、その頃の既定のままの人は1回だけ移す
            try:
                _amv = int(cfg.get("ai_model_v", 0) or 0)
            except (TypeError, ValueError):
                _amv = 0
            if _amv < 2 and (self.ai_gemini_model or "").strip() in ("", "gemini-flash-latest"):
                self.ai_gemini_model = "gemini-flash-lite-latest"
            self.ai_model_v = 2

            # delete_key: JSON に保存されていない (None) か空ならランダム生成済み値を保持
            if not self.delete_key:
                self.delete_key = "".join(
                    random.choices(string.ascii_lowercase + string.digits, k=8))

        except Exception as e:
            print(f"[Settings] 読み込みエラー: {e}")

    # ── セーブ ──────────────────────────────────────────────────────────────

    def save(self) -> None:
        # 保存は同時に走らせない（同じファイルを奪い合って失敗するため）。
        # ロックの中では中身を JSON の文字に固めるだけにして、ディスクへ書くのは
        # ロックの外で行う（書いている数秒の間、ほかの保存を待たせないため）。
        # 画面の処理からの保存は、書くのを裏の書き手に任せてすぐ戻る。
        # 裏のスレッドからの保存は、今まで通り書き終えてから戻る。
        with _SAVE_LOCK:
            _SAVE_TLS.dispatch = ("writer" if (_threading_s.current_thread()
                                              is _threading_s.main_thread()
                                              and not _SAVE_SYNC)
                                  else "after")
            _SAVE_TLS.stash = None
            try:
                self._save_locked()
            finally:
                _job = _SAVE_TLS.stash
                _SAVE_TLS.dispatch = None
                _SAVE_TLS.stash = None
        if _job is not None:
            _write_settings_text(*_job)

    def _save_locked(self) -> None:
        try:
            # イテレーション中に別スレッドから変更される可能性のある辞書はコピーを取る
            _thread_read  = dict(self.thread_read_counts)
            _catalog_read = dict(self.catalog_read_counts)
            _ng_hidden    = {k: list(v) for k, v in self.ng_hidden_res_nos.items() if v}
            _del_res      = {k: list(v) for k, v in self.del_res_nos.items() if v}
            _global_max   = dict(self.global_max_no_by_board)
            _max_saved_bb = dict(self.max_saved_by_board)
            # 中身を JSON の文字に固める（今まで json.dump で書きながら作っていた
            # 文字と同じ）。書くのは _dispatch_settings_text に任せる。
            _text = json.dumps(
                    {
                        "app":                  self._app,
                        "favorites":            self.favorites,
                        "ng_words":             self.ng_words,
                        "ng_images":            self.ng_images,
                        "ng_board_hide_ng_thread": self.ng_board_hide_ng_thread,
                        "ng_thread_hide_name":  self.ng_thread_hide_name,
                        "ng_thread_hide_image": self.ng_thread_hide_image,
                        "ng_thread_mark":       self.ng_thread_mark,
                        "ng_thread_close_ng":   self.ng_thread_close_ng,
                        "ng_catalog_empty":     self.ng_catalog_empty,
                        "ng_catalog_pack":      self.ng_catalog_pack,
                        "ng_reverse_action":         self.ng_reverse_action,
                        "ng_reverse_custom_action":  self.ng_reverse_custom_action,
                        "ng_reverse_max_open":        self.ng_reverse_max_open,
                        "ng_reverse_bouyomi_format":  self.ng_reverse_bouyomi_format,
                        "ng_word_notify_bouyomi_format": self.ng_word_notify_bouyomi_format,
                        "ng_priority_word_idx": self.ng_priority_word_idx,
                        "ng_priority_image_idx":self.ng_priority_image_idx,
                        "ng_reverse_unread_border": self.ng_reverse_unread_border,
                        "ng_reverse_unread_bg": self.ng_reverse_unread_bg,
                        "ng_reverse_read_border": self.ng_reverse_read_border,
                        "ng_reverse_read_bg":   self.ng_reverse_read_bg,
                        "ng_reverse_use_default_color": self.ng_reverse_use_default_color,
                        "ng_reverse_opened_urls": self._ng_reverse_opened_list[-2000:],
                        "ng_thread_urls": self.ng_thread_urls,
                        "del_hidden_thread_urls": self.del_hidden_thread_urls[-3000:],
                        "del_hide_after_report": self.del_hide_after_report,
                        "ng_hidden_res_nos": _ng_hidden,
                        "del_res_nos": _del_res,
                        "search_show_del": self.search_show_del,
                        "search_show_ng":  self.search_show_ng,
                        "my_post_nos": {k: list(v) for k, v in self.my_post_nos.items() if v},
                        "self_res_highlight":       self.self_res_highlight,
                        "self_res_sodane_notify":   self.self_res_sodane_notify,
                        "self_res_sodane_duration": self.self_res_sodane_duration,
                        "self_res_reply_notify":    self.self_res_reply_notify,
                        "self_res_reply_duration":  self.self_res_reply_duration,
                        "uploader_links":       self.uploader_links,
                        "user_css_file":        self.user_css_file,
                        "thread_history":       self.thread_history,
                        "bookmarks":            self.bookmarks,
                        "log_window":           self.log_window,
                        "log_to_file":          self.log_to_file,
                        "log_window_geometry":  self.log_window_geometry,
                        "custom_board_groups":  self.custom_board_groups,
                        "tab_state":            self.tab_state,
                        "thread_read_counts":   _thread_read,
                        "catalog_read_counts":  _catalog_read,
                        # ★ 板リストのシリアライズ
                        "boards": [
                            {"name": b.name, "url": b.url, "group": b.group}
                            for b in self.boards
                        ],
                        # ★ 投稿設定
                        "post_name": self.post_name,
                        "post_mail": self.post_mail,
                        "post_save_name": self.post_save_name,
                        "post_save_mail": self.post_save_mail,
                        "post_dialog_pin": self.post_dialog_pin,
                        "post_typo_check": self.post_typo_check,
                        "post_dialog_opacity": self.post_dialog_opacity,
                        "post_dialog_opaque_active": self.post_dialog_opaque_active,
                        "tegaki_state":    self.tegaki_state,
                        "del_hide_checked": self.del_hide_checked,
                        "scroll_after_post": self.scroll_after_post,
                        "post_rules_open": self.post_rules_open,
                        "pin_after_post":  self.pin_after_post,
                        "show_tab_icon":        self.show_tab_icon,
                        "show_catalog_icon":    self.show_catalog_icon,
                        "treat_near_limit_as_expiring": self.treat_near_limit_as_expiring,
                        "scroll_bottom_count": self.scroll_bottom_count,
                        "scroll_top_count": self.scroll_top_count,
                        "catalog_hover_zoom":    self.catalog_hover_zoom,
                        "catalog_hover_comment": self.catalog_hover_comment,
                        "catalog_hover_delay_ms": self.catalog_hover_delay_ms,
                        "catalog_show_mail_badge":  self.catalog_show_mail_badge,
                        "catalog_gif_anim":         self.catalog_gif_anim,
                        "aimg_catalog_gif_anim":    self.aimg_catalog_gif_anim,
                        "thread_gif_anim":          self.thread_gif_anim,
                        "aimg_thread_gif_anim":     self.aimg_thread_gif_anim,
                        "aimg_catalog_tags":        self.aimg_catalog_tags,
                        "aimg_catalog_board_icon":  self.aimg_catalog_board_icon,
                        "catalog_quarantine_bottom": self.catalog_quarantine_bottom,
                        "catalog_common_id_bottom":  self.catalog_common_id_bottom,
                        "catalog_reverse_ng_top":    self.catalog_reverse_ng_top,
                        "catalog_ng_section":        self.catalog_ng_section,
                        "catalog_ng_section_order":  self.catalog_ng_section_order,
                        "catalog_scroll_top_on_reload": self.catalog_scroll_top_on_reload,
                        "page_bg_last":              self.page_bg_last,
                        "history_self_mode":         self.history_self_mode,
                        "history_sort_mode":         self.history_sort_mode,
                        "catalog_show_email":    self.catalog_show_email,
                        "board_split_mode":  self.board_split_mode,
                        "board_split_sizes": self.board_split_sizes,
                        "recent_closed_max": self.recent_closed_max,
                        "recent_closed_split_auto": self.recent_closed_split_auto,
                        "recent_images_max": self.recent_images_max,
                        "thread_history_max": self.thread_history_max,
                        "history_pane_height": self.history_pane_height,
                        "cache_max_days": self.cache_max_days,
                        "cache_purge":    self.cache_purge,
                        "cache_img_days_enabled":    self.cache_img_days_enabled,
                        "cache_img_size_enabled":    self.cache_img_size_enabled,
                        "cache_img_size_mb":         self.cache_img_size_mb,
                        "cache_video_days_enabled":  self.cache_video_days_enabled,
                        "cache_video_days":          self.cache_video_days,
                        "cache_video_size_enabled":  self.cache_video_size_enabled,
                        "cache_video_size_mb":       self.cache_video_size_mb,
                        "cache_thread_days_enabled": self.cache_thread_days_enabled,
                        "cache_thread_days":         self.cache_thread_days,
                        "cache_thread_size_enabled": self.cache_thread_size_enabled,
                        "cache_thread_size_mb":      self.cache_thread_size_mb,
                        "recent_closed_list": self.recent_closed_list,
                        "recent_images_list": self.recent_images_list,
                        "download_workers": self.download_workers,
                        "parse_sem_kb": self.parse_sem_kb,
                        "tab_max_width": self.tab_max_width,
                        "tab_active_row_bottom": self.tab_active_row_bottom,
                        "tab_switch_flicker_fix": self.tab_switch_flicker_fix,
                        "tab_pink_op_no_id": self.tab_pink_op_no_id,
                        "tab_orange_quarantine": self.tab_orange_quarantine,
                        "tab_reload_catalog_new": self.tab_reload_catalog_new,
                        "image_mode_cols": self.image_mode_cols,
                        "image_mode_include_uploader": self.image_mode_include_uploader,
                        "uploader_delete_key": self.uploader_delete_key,
                        "uploader_insert_to_comment": self.uploader_insert_to_comment,
                        "uploader_uploads": self.uploader_uploads[:200],
                        "id_warn_count": self.id_warn_count,
                        "theme": self.theme,
                        "toolbar_show_labels": self.toolbar_show_labels,
                        "tab_dblclick_action": self.tab_dblclick_action,
                        "wheel_scroll_mul":    self.wheel_scroll_mul,
                        "new_res_mark_style":  self.new_res_mark_style,
                        "thread_open_mode":    self.thread_open_mode,
                        "thread_open_bg_mode": self.thread_open_bg_mode,
                        "image_display_mode":  self.image_display_mode,
                        "image_mode_hover_popup": self.image_mode_hover_popup,
                        "thread_hover_zoom":      self.thread_hover_zoom,
                        "show_deleted_default":   self.show_deleted_default,
                        "thread_hover_zoom_delay_ms": self.thread_hover_zoom_delay_ms,
                        "image_open_actual_size": self.image_open_actual_size,
                        "image_window_geometry": self.image_window_geometry,
                        "auto_close_dead_tab":    self.auto_close_dead_tab,
                        "auto_close_full_tab":    self.auto_close_full_tab,
                        "auto_close_dead_reverse_ng": self.auto_close_dead_reverse_ng,
                        "auto_close_skip_pinned": self.auto_close_skip_pinned,
                        "log_auto_save_full":     self.log_auto_save_full,
                        "image_save_folders":   self.image_save_folders,
                        "image_save_btn_wrap":  self.image_save_btn_wrap,
                        "image_save_label_len": self.image_save_label_len,
                        "img_bulk_close_on_save": self.img_bulk_close_on_save,
                        "aimg_banner_hidden": self.aimg_banner_hidden,
                        "aimg_banner_bottom": self.aimg_banner_bottom,
                        "aimg_thread_banner_hidden": self.aimg_thread_banner_hidden,
                        "aimg_thread_duration": self.aimg_thread_duration,
                        "aimg_show_tags": self.aimg_show_tags,
                        "aimg_show_ai_title": self.aimg_show_ai_title,
                        "aimg_show_ai_summary": self.aimg_show_ai_summary,
                        "aimg_show_v": 2,
                        "extract_popup":        self.extract_popup,
                        "show_post_heatmap":    self.show_post_heatmap,
                        "sort_by_sodane":       self.sort_by_sodane,
                        "last_save_format":     self.last_save_format,
                        "log_filename_template": self.log_filename_template,
                        "bouyomi_enabled": self.bouyomi_enabled,
                        "bouyomi_host":    self.bouyomi_host,
                        "bouyomi_port":    self.bouyomi_port,
                        "bouyomi_speed":   self.bouyomi_speed,
                        "bouyomi_tone":    self.bouyomi_tone,
                        "bouyomi_volume":  self.bouyomi_volume,
                        "bouyomi_voice":   self.bouyomi_voice,
                        "bouyomi_format":  self.bouyomi_format,
                        "log_save_dir":    self.log_save_dir,
                        "last_image_save_dir": self.last_image_save_dir,
                        "log_save_images": self.log_save_images,
                        "log_save_no_thumb": self.log_save_no_thumb,
                        "log_save_videos": self.log_save_videos,
                        "log_save_uploader": self.log_save_uploader,
                        "log_auto_save":      self.log_auto_save,
                        "log_auto_save_html": self.log_auto_save_html,
                        "log_auto_save_mht":  self.log_auto_save_mht,
                        "log_auto_save_zip":  self.log_auto_save_zip,
                        "prefetch_open_thread_images": self.prefetch_open_thread_images,
                        "app_config": self._dump_app_config(),
                        "img_overlay_res":  self.img_overlay_res,
                        "img_overlay_info": self.img_overlay_info,
                        "image_window_on_top": self.image_window_on_top,
                        "video_window_on_top": self.video_window_on_top,
                        "window_geometry": self.window_geometry,
                        "window_splitter": self.window_splitter,
                        "catalog_view_states": self.catalog_view_states,
                        "global_max_no": self.global_max_no,
                        "global_max_no_by_board": _global_max,
                        "max_saved_by_board": _max_saved_bb,
                        "ar_last_intervals": self.ar_last_intervals,
                        "ar_last_checks":    self.ar_last_checks,
                        "ar_last_catalog_interval": self.ar_last_catalog_interval,
                        "ar_default_thread_intervals":  self.ar_default_thread_intervals,
                        "ar_default_thread_checks":     self.ar_default_thread_checks,
                        "ar_default_catalog_intervals": self.ar_default_catalog_intervals,
                        "ar_default_catalog_checks":    self.ar_default_catalog_checks,
                        "ar_use_default_thread":        self.ar_use_default_thread,
                        "ar_use_default_catalog":       self.ar_use_default_catalog,
                        "auto_add_to_ar":         self.auto_add_to_ar,
                        "auto_add_catalog_to_ar": self.auto_add_catalog_to_ar,
                        "post_img_format":   self.post_img_format,
                        "post_img_quality":  self.post_img_quality,
                        "post_strip_jpeg_thumbnail": self.post_strip_jpeg_thumbnail,
                        "post_dialog_size":  self.post_dialog_size,
                        "post_dialog_pos":   self.post_dialog_pos,
                        "post_sample_view_size": self.post_sample_view_size,
                        "post_sample_view_pos":  self.post_sample_view_pos,
                        "post_dialog_splitter": self.post_dialog_splitter,
                        "post_dialog_splitter2": self.post_dialog_splitter2,
                        "table_col_widths_ng_word": self.table_col_widths_ng_word,
                        "table_col_widths_ar":      self.table_col_widths_ar,
                        "table_col_widths_history": self.table_col_widths_history,
                        "shortcuts": self.shortcuts,
                        "mouse_gesture_enabled": self.mouse_gesture_enabled,
                        "mouse_gestures": self.mouse_gestures,
                        "mouse_gestures_configured": self.mouse_gestures_configured,
                    },
                    ensure_ascii=False, indent=2,
                )
        except Exception as e:
            print(f"[Settings] 保存エラー: {e}")
            return
        _dispatch_settings_text(_text)

    def _dump_app_config(self) -> dict:
        """NijiAppConfig 相当の全設定を dict に変換"""
        keys = [
            "http_link", "http_link_warn", "smooth_scroll", "smooth_scroll_interval",
            "show_image_popup", "task_tray_type", "thread_tab_multi_row", "thread_tab_style",
            "thread_next_focus_loop", "tab_mouse_wheel_select", "thread_caption_len",
            "thread_header_auto", "thread_header_auto_interval",
            "res_popup_interval", "res_popup_selection_interval",
            "res_popup_auto_remove", "res_popup_alt_key",
            "log_image_cache", "log_deleter", "log_deleter_day", "log_delete_exit", "sql_log_days",
            "catalog_read_mark", "catalog_image_size", "catalog_image_turn",
            "catalog_turn_enabled", "catalog_turn_count",
            "catalog_few_res_hide", "catalog_few_res_count", "catalog_sort_type", "catalog_sort_desc",
            # 画像まわり。読み込みは app_config から行うので、ここに入れないと
            # 保存しても起動のたびに既定へ戻る（レス・情報チェックが戻らなかった）
            "img_overlay_res", "img_overlay_info",
            "image_window_on_top", "video_window_on_top",
            "video_volume", "video_save_panel_open", "video_loop", "ul_video_thumb",
            "video_window_size_mode", "video_window_w", "video_window_h",
            "video_window_max_w", "video_window_max_h", "video_window_last_w", "video_window_last_h",
            "video_close_middle", "video_close_esc",
            "video_window_pos_mode", "video_window_last_cx", "video_window_last_cy", "video_drag_move",
            "ai_summary_enabled", "ai_gemini_model", "ai_summary_length", "ai_model_v", "update_skip_css",
            "update_skip_theme",
            "image_resize_use", "image_resize_size", "show_image_external",
            "disp_ikioi", "show_self_res_mark", "delete_key", "board_start_action", "url_count",
            "cat_cols", "cat_rows", "cat_chars", "cat_text_pos", "cat_img_size_str",
            "auto_fetch_on_open", "timeout_ms", "thread_active", "link_memorized",
            "image_next_tab", "res_change_check", "thread_split_page_count",
            "show_res_number", "show_res_extraction", "show_res_controller",
            "res_ctrl_res", "res_ctrl_bookmark", "res_ctrl_ng", "res_ctrl_progress",
            "quotation_res_omission", "res_setting_share",
            "catalog_use_resize", "catalog_resize_size", "catalog_pool_show",
            "catalog_pool_capacity", "view_image_for_catalog",
            "board_thread_turn_count", "board_pool_show",
        ]
        return {k: getattr(self, k) for k in keys if hasattr(self, k)}

    # ── 汎用 getter/setter ──────────────────────────────────────────────────

    def get(self, key, default=None):
        return self._app.get(key, default)

    def set(self, key, value) -> None:
        self._app[key] = value

    # ── カタログ設定 ─────────────────────────────────────────────────────────

    @property
    def catalog_cxyl_str(self) -> str:
        """AppSettings のカタログ設定から cxyl クッキー文字列を生成する。"""
        # 新形式(下/右/左/上) と旧形式(0:下 等) 両対応
        _pos_map = {"下": 0, "右": 1, "左": 2, "上": 3,
                    "0:下": 0, "1:右": 1, "2:左": 2, "3:上": 3}
        # 新形式(小/1/2/3/4/5/大) と旧形式(0:小 等) 両対応
        _img_map = {"小": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "大": 6,
                    "0:小": 0, "1:中": 2, "2:大": 6}
        cols  = self.cat_cols
        rows  = self.cat_rows
        chars = self.cat_chars
        pos   = _pos_map.get(self.cat_text_pos, 0)
        imgsz = _img_map.get(self.cat_img_size_str, 0)
        return f"{cols}x{rows}x{chars}x{pos}x{imgsz}"

    # ── 履歴・お気に入り ──────────────────────────────────────────────────────

    def add_history(self, board_name: str, no: int, title: str, board_url: str = "") -> None:
        # 既存エントリの「最後に書き込んだ日時」を引き継ぐ（再オープンで消さない）
        _prev_posted = ""
        _prev_added  = ""
        _prev_closed = ""
        for h in self.thread_history:
            if h.get("board") == board_name and h.get("no") == no:
                _prev_posted = h.get("posted", "")
                # 「最初に履歴へ入れた日時」は開き直しても更新しない
                _prev_added  = h.get("added", "") or h.get("time", "")
                # 「最後に閉じた日時」も開き直しで消さない（次に閉じた時に更新）
                _prev_closed = h.get("closed", "")
                break
        _now = time.strftime("%Y/%m/%d %H:%M:%S")
        entry = {
            "board": board_name, "no": no, "title": title,
            "time": _now,
            "added": _prev_added or _now,
            "url":  board_url,
            "posted": _prev_posted,
            "closed": _prev_closed,
        }
        self.thread_history = [
            h for h in self.thread_history
            if not (h["board"] == board_name and h["no"] == no)
        ]
        self.thread_history.insert(0, entry)
        self.trim_thread_history()

    def trim_thread_history(self) -> None:
        """スレッド履歴を保持件数まで詰める（末尾＝古い方から捨てる）。
        設定変更で件数を減らした時にも呼ぶ。"""
        try:
            _max = int(getattr(self, "thread_history_max", 500) or 500)
        except (TypeError, ValueError):
            _max = 500
        _max = min(5000, max(100, _max))
        if len(self.thread_history) > _max:
            self.thread_history = self.thread_history[:_max]

    def mark_history_posted(self, board_name: str, no: int) -> bool:
        """スレッド履歴の該当エントリに「最後に書き込んだ日時」を記録する。
        投稿成功時に呼ぶ。該当エントリが無ければ False。"""
        ts = time.strftime("%Y/%m/%d %H:%M:%S")
        for h in self.thread_history:
            if h.get("board") == board_name and h.get("no") == no:
                h["posted"] = ts
                return True
        return False

    def mark_history_closed(self, board_name: str, no: int) -> bool:
        """スレッド履歴の該当エントリに「最後に閉じた日時」を記録する。
        スレのタブを閉じた時に呼ぶ（自分で閉じた・自動で閉じた、どちらも）。
        該当エントリが無ければ False。"""
        ts = time.strftime("%Y/%m/%d %H:%M:%S")
        for h in self.thread_history:
            if h.get("board") == board_name and h.get("no") == no:
                h["closed"] = ts
                return True
        return False

    def add_favorite(self, name: str, url: str) -> None:
        if any(f["url"] == url for f in self.favorites):
            return
        self.favorites.append({"name": name, "url": url})
        self.save()


    # ── カスタム板グループ ────────────────────────────────────────────────────

    def get_custom_group(self, name: str) -> Optional[dict]:
        return next((g for g in self.custom_board_groups if g["name"] == name), None)

    def add_board_to_group(self, group_name: str, board_name: str, url: str) -> bool:
        group = self.get_custom_group(group_name)
        if group is None:
            group = {"name": group_name, "boards": []}
            self.custom_board_groups.append(group)
        if any(b["url"] == url for b in group["boards"]):
            return False
        group["boards"].append({"name": board_name, "url": url})
        self.save()
        return True

    def remove_board_from_group(self, group_name: str, url: str) -> bool:
        group = self.get_custom_group(group_name)
        if group is None:
            return False
        before = len(group["boards"])
        group["boards"] = [b for b in group["boards"] if b["url"] != url]
        if len(group["boards"]) < before:
            self.save()
            return True
        return False

    def all_custom_urls(self) -> set:
        result = set()
        for g in self.custom_board_groups:
            for b in g.get("boards", []):
                result.add(b["url"])
        return result

    # ── NgFilter シングルトン ─────────────────────────────────────────────────
    @property
    def ng_filter(self) -> "NgFilter":
        """NgFilterインスタンスを返す（初回のみ生成、以降使い回し）"""
        if not hasattr(self, "_ng_filter_instance") or self._ng_filter_instance is None:
            self._ng_filter_instance = NgFilter(self)
        return self._ng_filter_instance

    def invalidate_ng_cache(self) -> None:
        """ng_words/ng_images変更後にNgFilterのキャッシュを無効化する"""
        if hasattr(self, "_ng_filter_instance") and self._ng_filter_instance is not None:
            self._ng_filter_instance.invalidate_cache()


# ══════════════════════════════════════════════════════════════════════════════
_SENTINEL = object()   # NgFilter._compiled の「未登録」マーカー

class NgFilter:
    """NGワード・NG画像・逆NGの判定クラス"""

    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings
        self._compiled: dict[str, re.Pattern | None] = {}  # コンパイル済みパターンキャッシュ
        self._flat_words:   list | None = None
        self._flat_replaces: list | None = None
        # カタログ判定に使うワード: (元にした _flat_words, NGワード, 逆NGワード)。
        # NG・逆NGはどちらも [(rxp, pat)]。_flat_words が作り直されたら作り直す
        self._cat_words: tuple | None = None
        # カタログ分類メモ。NG と逆NG を別々に覚えて、要る方だけ調べる
        # （板の全スレに使う「NGか」の判定で、逆NGワードまで当てずに済む）
        self._cat_ng_memo:  dict[str, bool] = {}   # タイトル → NGワードに当たるか
        self._cat_rev_memo: dict[str, bool] = {}   # 判定する文字列 → 逆NGワードに当たるか
        # NG画像判定用: ディスクキャッシュ画像の URL→MD5 メモ。画像は不変のため
        # invalidate_cache() では消さない（NG設定変更に依存しない事実キャッシュ）。
        self._file_md5_memo: dict[str, str] = {}
        # 類似画像NG用: URL→dHash。PNG/WebPは1枚30〜40msかかるので、判定の場
        # （＝UIスレッド）では絶対に計算せず、裏のスレッドで作ってここに溜める。
        # 溜まっていない画像はその回は「一致しない」で通し、出来上がったら
        # dhash_batch_done で呼び出し側に再描画してもらう。
        self._dhash_memo: dict[str, str] = {}
        self._dhash_loaded  = False
        self._dhash_pending: set[str] = set()
        # カタログのスレ画は本文と違ってディスクに落ちていないため、判定に
        # 必要なものだけ裏で取りに行く。取得口はアプリ側から差し込む。
        self._dhash_fetch_ok: set[str] = set()
        # 開いているスレの画像（queue_dhash）。手元に無ければ「読めない」とは覚えず、次に回す
        self._dhash_if_cached: set[str] = set()
        self.fetch_bytes = None         # 画像取得関数（FutabaFetcher.fetch_image_bytes）
        import threading as _threading
        self._dhash_lock    = _threading.Lock()
        self._dhash_worker  = None
        self._dhash_unsaved = 0
        # 裏の計算が一段落した時に呼ばれる。引数は、新しく調べた画像のうち
        # 「似ている画像」のNG・逆NGに当たった物の URL の集合（無ければ空）
        self.dhash_batch_done = None

    def invalidate_cache(self) -> None:
        """ng_words/ng_images変更後にキャッシュをすべてクリアする"""
        self._compiled.clear()
        self._flat_words    = None
        self._flat_replaces = None
        self._cat_words     = None
        self._cat_ng_memo.clear()
        self._cat_rev_memo.clear()

    # ── ヘルパー: 有効期限チェック ───────────────────────────────────────────
    @staticmethod
    def _is_expired(ng: dict) -> bool:
        """エントリが期限切れかどうか（expires_atフィールドで判定）"""
        expires_at = ng.get("expires_at", "")
        if not expires_at:
            return False
        import datetime
        try:
            exp_date = datetime.date.fromisoformat(expires_at)
            return datetime.date.today() > exp_date
        except ValueError:
            return False

    # ── ヘルパー: パターンコンパイル ─────────────────────────────────────────
    def _compile_one(self, pattern: str) -> "re.Pattern | None":
        rxp = self._compiled.get(pattern, _SENTINEL)
        if rxp is _SENTINEL:
            try:
                rxp = re.compile(pattern, re.IGNORECASE)
            except re.error:
                rxp = None
            self._compiled[pattern] = rxp
        return rxp  # type: ignore[return-value]


    # ── フラット化キャッシュ構築 ──────────────────────────────────────────────
    def _ensure_flat(self) -> None:
        if self._flat_words is not None:
            return
        # フラット再構築時は分類メモも無効
        self._cat_ng_memo.clear()
        self._cat_rev_memo.clear()
        import datetime
        today = datetime.date.today()
        flat_words:   list = []
        flat_replaces: list = []
        for ng in self._settings.ng_words:
            if not ng.get("enabled", True):
                continue
            ea = ng.get("expires_at", "")
            if ea:
                try:
                    if today > datetime.date.fromisoformat(ea):
                        continue
                except ValueError:
                    pass
            pat = ng.get("pattern", "").strip()
            ng_type = ng.get("ng_type", "ng")
            # 芝刈り置換はパターン不要なのでpattern空チェックを先に分岐
            if ng_type == "mow_replace":
                flat_replaces.append((None, "", "mow_replace", ng.get("replace_str", "")))
                continue
            if not pat:
                continue
            rxp = self._compile_one(pat)
            if ng_type in ("replace", "mow_replace"):
                flat_replaces.append((rxp, pat, ng_type, ng.get("replace_str", "")))
            elif ng_type == "reverse_ng":
                # 逆NGはカタログのタイトルのみで判定する（適用範囲は持たない）。
                # 過去データで scope_body 等が付いていても無視し、カタログ専用
                # (scope[6]=True, 他 False) に固定する。これにより classify_res
                # （レス判定）ではヒットせず、_classify_ng_catalog_1pass
                # （カタログ判定）でのみ評価される＝「逆NGはカタログでしか使わない」。
                flat_words.append((rxp, pat, "reverse_ng",
                                   (False, False, False, False, False, False, True)))
            else:
                has_any = any(ng.get(k) for k in
                    ("scope_body","scope_name","scope_subject",
                     "scope_mail","scope_id","scope_ip"))
                scope = (
                    bool(ng.get("scope_body",    not has_any)),
                    bool(ng.get("scope_name",    False)),
                    bool(ng.get("scope_subject", False)),
                    bool(ng.get("scope_mail",    False)),
                    bool(ng.get("scope_id",      False)),
                    bool(ng.get("scope_ip",      False)),
                    bool(ng.get("scope_catalog", False)),
                )
                flat_words.append((rxp, pat, ng_type, scope))
        self._flat_words    = flat_words
        self._flat_replaces = flat_replaces

    # ── NG/逆NG共通ワード判定（フラット化キャッシュ使用） ────────────────────
    def classify_res(self, res: "ResData") -> str:
        """レスのNG分類を返す: 'ng' / 'reverse_ng' / 'none'"""
        self._ensure_flat()
        is_ng = is_rev = False
        body    = res.comment_text or ""
        name    = res.name or ""
        trip    = res.trip or ""
        subject = res.subject if hasattr(res, "subject") else ""
        mail    = res.email or ""
        id_str  = res.id_str or ""
        # 適用範囲「IP/Host」: ip表示のスレで日時の後ろに出る「IP:」の中身
        # （例: 192.0.*(example.ne.jp)。IP の頭とホスト名の両方が入っている）。
        # 以前は範囲(scope[5])を作るだけでここで見ておらず、チェックしても効かなかった
        ip_str  = getattr(res, "ip_str", "") or ""
        for rxp, pat, ng_type, scope in self._flat_words:
            targets = []
            if scope[0] and body:    targets.append(body)
            if scope[1]:
                if name: targets.append(name)
                if trip: targets.append(trip)
            if scope[2] and subject: targets.append(subject)
            if scope[3] and mail:    targets.append(mail)
            if scope[4] and id_str:  targets.append(id_str)
            if scope[5] and ip_str:  targets.append(ip_str)
            if not targets:
                continue
            matched = any(bool(rxp.search(t)) if rxp else pat.lower() in t.lower()
                          for t in targets)
            if not matched:
                continue
            if ng_type == "ng":           is_ng  = True
            elif ng_type == "reverse_ng": is_rev = True
            if is_ng and is_rev:
                break
        # レス単位の逆NGは「NG非表示の打ち消し（ホワイトリスト）」には使わない。
        # NGワードにヒットしていれば、逆NGの有無・優先設定に関わらず "ng" を返す。
        # （ng_priority_word_idx はカタログ判定 classify_catalog 側でのみ有効）
        if is_ng:  return "ng"
        if is_rev: return "reverse_ng"
        return "none"

    def is_ng(self, res: "ResData") -> bool:
        return self.classify_res(res) == "ng"

    def is_reverse_ng(self, res: "ResData") -> bool:
        return self.classify_res(res) == "reverse_ng"

    def get_matched_ng_words(self, res: "ResData") -> list[str]:
        """レスがNG(ng_type='ng')にマッチしたパターン文字列のリストを返す。
        classify_res と同じ適用範囲・判定でマッチした全パターンを列挙する。
        No.クリックポップアップの「NG理由」表示用（NGレスに対してのみ呼ぶ想定）。"""
        self._ensure_flat()
        body    = res.comment_text or ""
        name    = res.name or ""
        trip    = res.trip or ""
        subject = res.subject if hasattr(res, "subject") else ""
        mail    = res.email or ""
        id_str  = res.id_str or ""
        ip_str  = getattr(res, "ip_str", "") or ""   # 適用範囲「IP/Host」（classify_res と同じ）
        out: list[str] = []
        for rxp, pat, ng_type, scope in self._flat_words:
            if ng_type != "ng":
                continue
            targets = []
            if scope[0] and body:    targets.append(body)
            if scope[1]:
                if name: targets.append(name)
                if trip: targets.append(trip)
            if scope[2] and subject: targets.append(subject)
            if scope[3] and mail:    targets.append(mail)
            if scope[4] and id_str:  targets.append(id_str)
            if scope[5] and ip_str:  targets.append(ip_str)
            if not targets:
                continue
            if any(bool(rxp.search(t)) if rxp else pat.lower() in t.lower()
                   for t in targets):
                out.append(pat)
        return out


    # ── NGワード: カタログエントリ判定（フラット化キャッシュ使用） ────────────
    # 板の全スレ（大取得で数千件）に毎回使うので、NG と逆NG を分けて、当たった
    # 所で止め、要る方だけ調べる。以前は1件ごとに全ワード（利用者の環境で
    # 1400 個近く。大半が逆NG）を当てていて、カタログを描くたびに画面が止まっていた。
    # 結果（'ng' / 'reverse_ng' / 'none'）は以前と同じ。
    _CAT_MEMO_MAX = 50000   # 分類メモの上限（板をいくつ開いていても足りる数）

    def _cat_word_lists(self) -> tuple:
        """カタログ判定に使う (NGワード, 逆NGワード)。どちらも [(rxp, pat)]。
        _flat_words のうち本文かカタログに効くもの（以前の1件ずつの判定と同じ範囲）"""
        self._ensure_flat()
        flat = self._flat_words or []
        cw = self._cat_words
        if cw is None or cw[0] is not flat:
            ng_w, rev_w = [], []
            for rxp, pat, ng_type, scope in flat:
                if not scope[0] and not scope[6]:
                    continue
                if ng_type == "ng":
                    ng_w.append((rxp, pat))
                elif ng_type == "reverse_ng":
                    rev_w.append((rxp, pat))
            cw = (flat, ng_w, rev_w)
            self._cat_words = cw
        return cw[1], cw[2]

    @staticmethod
    def _cat_any_hit(words, text: str) -> bool:
        for rxp, pat in words:
            if (rxp.search(text) if rxp else pat.lower() in text.lower()):
                return True
        return False

    def _cat_is_ng(self, title: str) -> bool:
        """タイトル（全文）が NG ワードに当たるか。NG(非表示)は title_chars に依らない"""
        hit = self._cat_ng_memo.get(title)
        if hit is None:
            hit = self._cat_any_hit(self._cat_word_lists()[0], title)
            if len(self._cat_ng_memo) > self._CAT_MEMO_MAX:
                self._cat_ng_memo.clear()
            self._cat_ng_memo[title] = hit
        return hit

    def _cat_is_rev(self, title: str, title_chars: int = -1) -> bool:
        """逆NGワードに当たるか。逆NGは板のカタログ表示文字数(cat_chars)までに
        切り詰めたタイトルで判定する（カタログに表示されない文字での逆NG＝
        自動オープンを防ぐ）。
          title_chars <  0 … 制限なし（全文）。判定不能時のフォールバック等。
          title_chars == 0 … 空（カタログがタイトル非表示の板＝逆NG判定対象なし）。
          title_chars >  0 … 先頭 title_chars 文字。"""
        rev_title = title if title_chars < 0 else title[:title_chars]
        hit = self._cat_rev_memo.get(rev_title)
        if hit is None:
            hit = self._cat_any_hit(self._cat_word_lists()[1], rev_title)
            if len(self._cat_rev_memo) > self._CAT_MEMO_MAX:
                self._cat_rev_memo.clear()
            self._cat_rev_memo[rev_title] = hit
        return hit

    def _classify_ng_catalog_1pass(self, entry, title_chars: int = -1) -> tuple[bool, bool]:
        """(NGワードに当たるか, 逆NGワードに当たるか)"""
        title = entry.title or ""
        if not title:
            return False, False
        return self._cat_is_ng(title), self._cat_is_rev(title, title_chars)

    def _ng_word_first(self) -> bool:
        """NGと逆NGの両方に当たった時に NG を優先するか（設定「優先するワード」）"""
        return getattr(self._settings, "ng_priority_word_idx", 0) == 0

    def classify_catalog(self, entry, title_chars: int = -1) -> str:
        """カタログエントリのNG分類を返す: 'ng' / 'reverse_ng' / 'none'
        逆NGの判定タイトル長: <0=全文 / 0=空（判定なし）/ >0=先頭N文字。"""
        url = getattr(entry, "thread_url", "")
        if url and url in self._settings.ng_thread_urls:
            return "ng"
        title = entry.title or ""
        if not title:
            return "none"
        if self._cat_is_ng(title):
            if self._ng_word_first():
                return "ng"
            return "reverse_ng" if self._cat_is_rev(title, title_chars) else "ng"
        return "reverse_ng" if self._cat_is_rev(title, title_chars) else "none"

    def is_ng_catalog(self, entry, title_chars: int = -1) -> bool:
        """classify_catalog(...) == 'ng' と同じ。逆NGは要る時（逆NG優先で NG に
        当たった時）だけ調べる"""
        url = getattr(entry, "thread_url", "")
        if url and url in self._settings.ng_thread_urls:
            return True
        title = entry.title or ""
        if not title or not self._cat_is_ng(title):
            return False
        if self._ng_word_first():
            return True
        return not self._cat_is_rev(title, title_chars)

    def is_reverse_ng_catalog(self, entry, title_chars: int = -1) -> bool:
        """classify_catalog(...) == 'reverse_ng' と同じ"""
        url = getattr(entry, "thread_url", "")
        if url and url in self._settings.ng_thread_urls:
            return False
        title = entry.title or ""
        if not title or not self._cat_is_rev(title, title_chars):
            return False
        if not self._cat_is_ng(title):
            return True
        return not self._ng_word_first()


    def get_ng_reason_catalog(self, entry, title_chars: int = -1,
                              ng_settings=None) -> str:
        """カタログのスレがNGになった理由を短い文で返す。当たっていなければ空文字。

        誤爆したNGを見つけて直せるようにするための表示用。判定の順序は
        futaba2b_html の _is_ng_entry と同じにしてある。"""
        _url = getattr(entry, "thread_url", "") or ""
        if _url and ng_settings is not None:
            if _url in getattr(ng_settings, "ng_thread_urls", []):
                return "このスレをNGにする（手動）"
        try:
            if self.classify_catalog_image(entry) == "ng":
                _e = self._find_matched_ng_image_catalog(entry, is_reverse=False)
                _d = (_e or {}).get("description", "") if _e else ""
                return f"NG画像: {_d}" if _d else "NG画像"
        except Exception:
            pass
        # NGワード（カタログの文字で判定）
        self._ensure_flat()
        _title = entry.title or ""
        if _title:
            for rxp, pat, ng_type, scope in self._flat_words:
                if ng_type != "ng":
                    continue
                if not scope[0] and not scope[6]:
                    continue
                hit = bool(rxp.search(_title)) if rxp else pat.lower() in _title.lower()
                if hit:
                    return f"NGワード: {pat}"
        if not _title.strip():
            return "本文が空"
        return ""

    def get_matched_reverse_ng_words_catalog(self, entry, title_chars: int = -1) -> list[dict]:
        """逆NGにマッチしたワード辞書（notify/notify_type含む）のリストを返す（カタログエントリ用）。
        判定タイトル長: <0=全文 / 0=空（マッチなし）/ >0=先頭N文字。"""
        self._ensure_flat()
        title = entry.title or ""
        if not title:
            return []
        if title_chars >= 0:
            title = title[:title_chars]
        # _flat_words にはnotify情報がないので ng_words から直接引く
        result = []
        seen_pats: set = set()
        for ng in self._settings.ng_words:
            if not ng.get("enabled", True):
                continue
            if ng.get("ng_type", "ng") != "reverse_ng":
                continue
            pat = ng.get("pattern", "").strip()
            if not pat or pat in seen_pats:
                continue
            # 逆NGはカタログのタイトルのみで判定する（適用範囲は持たない）ため
            # scope による絞り込みは行わず、全逆NGワードをタイトル照合する。
            rxp = self._compile_one(pat)
            hit = bool(rxp.search(title)) if rxp else pat.lower() in title.lower()
            if hit:
                seen_pats.add(pat)
                result.append(ng)
        return result

    def get_matched_reverse_ng_words(self, res: "ResData") -> list[dict]:
        """逆NGにマッチしたワード辞書のリストを返す（レス用）。
        逆NGはカタログのタイトルでのみ判定する仕様のため、レスの題名(subject)を
        カタログタイトル相当とみなして照合する（適用範囲スコープは持たない）。
        題名が無いレスは対象外（空リスト）。呼び出し側は実カタログエントリ用の
        get_matched_reverse_ng_words_catalog と併用して取りこぼしを補う。"""
        title = (getattr(res, "subject", "") or "").strip()
        if not title:
            return []
        result = []
        seen_pats: set = set()
        for ng in self._settings.ng_words:
            if not ng.get("enabled", True):
                continue
            if ng.get("ng_type", "ng") != "reverse_ng":
                continue
            pat = ng.get("pattern", "").strip()
            if not pat or pat in seen_pats:
                continue
            rxp = self._compile_one(pat)
            hit = bool(rxp.search(title)) if rxp else pat.lower() in title.lower()
            if hit:
                seen_pats.add(pat)
                result.append(ng)
        return result

    # ── NG画像判定（優先順位対応・LastHit更新） ──────────────────────────────
    def classify_image(self, res: "ResData") -> str:
        """画像のNG分類: 'ng' / 'reverse_ng' / 'none'"""
        if not res.image_url:
            return "none"
        is_ng     = self._check_image(res, is_reverse=False)
        is_rev_ng = self._check_image(res, is_reverse=True)
        if is_ng and is_rev_ng:
            priority = getattr(self._settings, "ng_priority_image_idx", 0)
            # 0 = "NG画像 > 逆NG画像" (NGが優先)
            # 1 = "NG画像 < 逆NG画像" (逆NGが優先)
            return "ng" if priority == 0 else "reverse_ng"
        if is_ng:      return "ng"
        if is_rev_ng:  return "reverse_ng"
        return "none"

    def is_ng_image(self, res: "ResData") -> bool:
        return self.classify_image(res) == "ng"


    def get_ng_image_hide_mode(self, res: "ResData") -> str:
        """NG画像にマッチしたエントリの hide_mode を返す ('image' or 'res')"""
        e = self._find_matched_ng_image(res)
        return e.get("hide_mode", "image") if e else "image"

    def get_matched_ng_image_desc(self, res: "ResData") -> str:
        """NG画像にマッチしたエントリの内容要約を返す（NG理由表示用）。未マッチは空文字。
        MD5/ファイル指定は登録ファイル名とMD5先頭、タイプ/サイズ指定は条件を要約する。"""
        e = self._find_matched_ng_image(res)
        if not e:
            return ""
        import os
        if e.get("method", "md5") == "type_size":
            p = []
            t = (e.get("image_type") or "").upper()
            if t and t != "ANY":
                p.append(t)
            w, h = e.get("width", 0), e.get("height", 0)
            if w or h:
                p.append(f"{w or '?'}×{h or '?'}")
            smin, smax = e.get("size_min", 0), e.get("size_max", 0)
            if smin or smax:
                p.append(f"{smin or 0}〜{smax or ''}B")
            return "種類/サイズ指定" + (f"({' '.join(p)})" if p else "")
        if e.get("method") == "similar":
            _lv = e.get("similar_level", 0)
            _lv = SIMILAR_LEVELS[_lv] if 0 <= _lv < len(SIMILAR_LEVELS) \
                else SIMILAR_LEVELS[0]
            _d = (e.get("description", "") or "").strip()
            return (f"{_d} (似ている画像/{_lv})" if _d
                    else f"似ている画像 {e.get('dhash', '')[:8]}… ({_lv})")
        md5 = e.get("md5", "")
        name = os.path.basename(e.get("file_path", "") or "")
        if name:
            return name + (f" (MD5 {md5[:10]}…)" if md5 else "")
        return f"MD5 {md5[:16]}…" if md5 else "MD5指定"

    def get_matched_reverse_ng_image(self, res: "ResData") -> "dict | None":
        """逆NG画像にマッチした最初のエントリを返す（ピックアップの通知判定用）"""
        return self._find_matched_ng_image(res, is_reverse=True)

    @staticmethod
    def _mark_hit(img_ng: dict) -> None:
        """NG画像エントリの「最終HIT」を今日にする（同じ日なら触らない）。
        レスの画像だけでなくカタログのスレ画で当たった時も記録する。
        カタログでしか当たらない登録は、これが無いと空欄のままになる。"""
        import datetime
        today = datetime.date.today().strftime("%Y/%m/%d")
        if img_ng.get("last_hit") != today:
            img_ng["last_hit"] = today

    # ── カタログのNG画像 ──────────────────────────────────────────────────
    @staticmethod
    def _futaba_img_no(url: str) -> str:
        """ふたばの画像URLからファイル名の数字を取り出す。
        カタログのサムネ /thumb/1754000000123s.jpg と
        本画像 /src/1754000000123.jpg は同じ数字を共有するので、
        これを突き合わせれば同じ画像かどうかが分かる。"""
        import re as _re
        m = _re.search(r"/(\d{8,})s?\.[A-Za-z0-9]+(?:\?|$)", url or "")
        return m.group(1) if m else ""

    def _find_matched_ng_image_catalog(self, entry, is_reverse: bool) -> "dict | None":
        """カタログエントリ（サムネしか無い）に対するNG画像の照合。

        カタログには本画像URL・ファイルサイズ・寸法が無いため、MD5や
        「種類/サイズ指定」では判定できない。登録時に控えている本画像URL
        (known_urls) とサムネのファイル名の数字を突き合わせる。
        ディスクI/Oを伴わないので、カタログ150件×エントリ数でも軽い。

        類似画像（似ている画像）はファイル名が違っても消したいので、
        サムネのdHashでも照合する。サムネと本画像のdHashはほぼ一致する
        （実測で中央値1・最大6）ため、同じしきい値がそのまま使える。
        ハッシュは裏で作るので、この回に間に合わなければ次の描画で効く。"""
        _thumb = getattr(entry, "ng_thumb_url", "") or getattr(entry, "thumb_url", "") or ""
        _no = self._futaba_img_no(_thumb)
        for img_ng in self._settings.ng_images:
            if not img_ng.get("enabled", True):
                continue
            if bool(img_ng.get("is_reverse_ng", False)) != is_reverse:
                continue
            _method = img_ng.get("method", "md5")
            if _method == "type_size":
                continue          # 寸法・サイズはカタログでは分からない
            if self._is_expired(img_ng):
                continue
            if _no:
                for u in img_ng.get("known_urls", []) or []:
                    if self._futaba_img_no(u) == _no:
                        self._mark_hit(img_ng)
                        return img_ng
            if (_method == "similar" and _thumb
                    and self._similar_hit(img_ng, _thumb, allow_fetch=True)):
                self._mark_hit(img_ng)
                return img_ng
        return None

    def _known_url_hit(self, img_ng: dict, url: str) -> bool:
        """登録時に控えた本画像URL(known_urls)と照合する。

        v0.9.356以前は画像モードから登録するとサムネURLが控えられていたため、
        本画像URLと突き合わせても一致せず「登録した時だけ効く」状態になっていた。
        ふたばは本画像とサムネでファイル名の数字が同じなので、数字でも拾い直す。"""
        known = img_ng.get("known_urls", []) or []
        if url in known:
            return True
        _no = self._futaba_img_no(url)
        return bool(_no) and any(self._futaba_img_no(u) == _no for u in known)

    def classify_catalog_image(self, entry) -> str:
        """カタログエントリのスレ画のNG分類: 'ng' / 'reverse_ng' / 'none'"""
        _ng  = self._find_matched_ng_image_catalog(entry, is_reverse=False)
        _rev = self._find_matched_ng_image_catalog(entry, is_reverse=True)
        if _ng and _rev:
            # レスの画像と同じ優先度設定に従う
            return "ng" if getattr(self._settings,
                                   "ng_priority_image_idx", 0) == 0 else "reverse_ng"
        if _ng:  return "ng"
        if _rev: return "reverse_ng"
        return "none"

    def _find_matched_ng_image(self, res: "ResData",
                               is_reverse: bool = False) -> "dict | None":
        """マッチした最初のNG画像エントリを返す（hide_mode/NG理由表示用）。
        is_reverse=False なら通常のNG画像、True なら逆NG画像だけを見る。"""
        if not res.image_url:
            return None
        url = res.image_url
        size = res.file_size_bytes
        for img_ng in self._settings.ng_images:
            if not img_ng.get("enabled", True):
                continue
            if bool(img_ng.get("is_reverse_ng", False)) != is_reverse:
                continue
            if self._is_expired(img_ng):
                continue
            method = img_ng.get("method", "md5")
            matched = False
            if method == "type_size":
                ext = (url.rsplit(".", 1)[-1].upper() if "." in url else "")
                width, height = res.thumb_w, res.thumb_h
                ng_type = img_ng.get("image_type", "ANY").upper()
                ng_w = img_ng.get("width", 0); ng_h = img_ng.get("height", 0)
                ng_smin = img_ng.get("size_min", 0); ng_smax = img_ng.get("size_max", 0)
                if ng_type not in ("ANY", ""):
                    if not (ng_type == "JPG" and ext in ("JPG", "JPEG")):
                        if ext != ng_type:
                            continue
                if ng_w > 0 and width != ng_w: continue
                if ng_h > 0 and height != ng_h: continue
                if ng_smin > 0 and size < ng_smin: continue
                if ng_smax > 0 and size > ng_smax: continue
                matched = True
            elif method == "similar":
                matched = (self._known_url_hit(img_ng, url)
                           or self._similar_hit(img_ng, url))
            elif method in ("md5", "file"):
                stored_md5 = img_ng.get("md5", "").lower()
                if self._known_url_hit(img_ng, url):
                    matched = True
                elif not stored_md5:
                    continue
                else:
                    # _check_image と同じ最適化: サイズ事前フィルタ＋URL→MD5メモ
                    _esz = img_ng.get("size", 0)
                    if _esz > 0 and size > 0 and _esz != size:
                        continue
                    file_md5 = self._file_md5_for(url)
                    if file_md5 is not None and file_md5 == stored_md5:
                        matched = True
            if matched:
                return img_ng
        return None

    # ── 内部: レスフィールドマッチ ────────────────────────────────────────────

    # ── 内部: 画像マッチ（LastHit更新） ──────────────────────────────────────
    def _check_image(self, res: "ResData", is_reverse: bool) -> bool:
        url = res.image_url
        ext = (url.rsplit(".", 1)[-1].upper() if "." in url else "")
        size, width, height = res.file_size_bytes, res.thumb_w, res.thumb_h

        for img_ng in self._settings.ng_images:
            if not img_ng.get("enabled", True):
                continue
            if img_ng.get("is_reverse_ng", False) != is_reverse:
                continue
            if self._is_expired(img_ng):
                continue
            method = img_ng.get("method", "md5")

            matched = False
            if method == "type_size":
                ng_type = img_ng.get("image_type", "ANY").upper()
                ng_w    = img_ng.get("width",    0)
                ng_h    = img_ng.get("height",   0)
                ng_smin = img_ng.get("size_min", 0)
                ng_smax = img_ng.get("size_max", 0)
                if ng_type not in ("ANY", ""):
                    if not (ng_type == "JPG" and ext in ("JPG", "JPEG")):
                        if ext != ng_type:
                            continue
                if ng_w > 0 and width  != ng_w:  continue
                if ng_h > 0 and height != ng_h:  continue
                if ng_smin > 0 and size < ng_smin: continue
                if ng_smax > 0 and size > ng_smax: continue
                matched = True

            elif method == "similar":
                # 見た目のハッシュ（dHash）で照合する。ハッシュ計算は裏の
                # スレッドに任せてあるので、ここではメモを見るだけで終わる。
                # MD5と違い known_urls への学習はしない。照合が既にメモ引き
                # 1回で済むうえ、リストが伸びると _known_url_hit の総当たりが
                # かえって重くなるため（登録時のURLだけ残す）。
                matched = (self._known_url_hit(img_ng, url)
                           or self._similar_hit(img_ng, url))

            elif method in ("md5", "file"):
                # 1) known_urls による URL直接照合（キャッシュ不要）。
                #    カタログから登録した場合など、MD5が無くURLだけのエントリも
                #    あるため、MD5の有無を見る前に照合する。
                known_urls = img_ng.get("known_urls", [])
                stored_md5 = img_ng.get("md5", "").lower()
                if self._known_url_hit(img_ng, url):
                    matched = True
                elif not stored_md5:
                    continue
                else:
                    # 2) サイズ事前フィルタ: エントリに登録済みサイズがあり、レスの
                    #    ファイルサイズ(-(N B)由来)と不一致ならMD5計算自体を省略
                    _esz = img_ng.get("size", 0)
                    if _esz > 0 and size > 0 and _esz != size:
                        continue
                    # 3) ディスクキャッシュが存在すればMD5で照合（URL→MD5はメモ化）
                    file_md5 = self._file_md5_for(url)
                    if file_md5 is not None and file_md5 == stored_md5:
                        matched = True
                        # URL を known_urls に追記して次回は高速照合
                        if url not in known_urls:
                            img_ng.setdefault("known_urls", []).append(url)
                        # サイズを学習して次回以降の事前フィルタに使う
                        if not img_ng.get("size") and size > 0:
                            img_ng["size"] = size

            if matched:
                self._mark_hit(img_ng)      # 最終HITを更新
                return True

        return False

    def _get_cached_path(self, url: str) -> str | None:
        from futaba2b_network import IMAGE_CACHE_DIR
        from urllib.parse import urlparse
        import os
        try:
            parsed = urlparse(url)
            p = IMAGE_CACHE_DIR / (parsed.hostname or "unknown") / parsed.path.lstrip("/")
        except Exception:
            return None
        return str(p) if os.path.exists(p) else None

    def _file_md5_for(self, url: str) -> str | None:
        """URLのディスクキャッシュ画像のMD5を返す（未キャッシュならNone）。
        画像は不変なので URL→MD5 をセッション内でメモ化する。
        従来はレンダリングのたび・NG画像エントリのたびにファイル全体を読んで
        MD5計算しており、先読みで数百枚がディスクに揃うとスレ表示/モード切替が
        十数秒固まる主因になっていた（1001レス×2判定×エントリ数のファイルIO）。
        未キャッシュ(None)はメモ化しない（先読み完了後に判定できるようにする）。"""
        memo = self._file_md5_memo
        hit = memo.get(url)
        if hit is not None:
            return hit
        cached_path = self._get_cached_path(url)
        if not cached_path:
            return None
        try:
            import hashlib
            with open(cached_path, "rb") as f:
                val = hashlib.md5(f.read()).hexdigest().lower()
        except OSError:
            return None
        if len(memo) > 20000:   # 長時間運用の肥大防止
            memo.clear()
        memo[url] = val
        return val

    # ── 類似画像NG: URL→dHash（計算は裏のスレッド） ──────────────────────────
    def _load_dhash_memo(self) -> None:
        """保存してあるハッシュを読み込む（初回だけ）。
        画像は不変なので、前回計算した分をそのまま使い回せる。"""
        if self._dhash_loaded:
            return
        self._dhash_loaded = True
        try:
            if DHASH_MEMO_FILE.exists():
                raw = json.loads(DHASH_MEMO_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._dhash_memo.update(
                        {k: v for k, v in raw.items() if isinstance(v, str)})
        except Exception as e:
            print(f"[類似画像] ハッシュ保存の読み込みに失敗: {e}")

    def save_dhash_memo(self) -> None:
        """計算済みハッシュをディスクへ書き出す（終了時・一段落した時）。
        計算スレッドと終了処理が同時に書きに来ても壊れないよう鍵を取る。"""
        if not self._dhash_loaded or not self._dhash_unsaved:
            return
        with self._dhash_lock:
            if not self._dhash_unsaved:
                return
            self._dhash_unsaved = 0
            try:
                memo = dict(self._dhash_memo)
                if len(memo) > 30000:      # 肥大防止（新しい方から残す）
                    memo = dict(list(memo.items())[-20000:])
                    self._dhash_memo = dict(memo)
                DHASH_MEMO_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = DHASH_MEMO_FILE.with_name(DHASH_MEMO_FILE.name + ".tmp")
                tmp.write_text(json.dumps(memo, ensure_ascii=False), encoding="utf-8")
                _os2.replace(tmp, DHASH_MEMO_FILE)
            except Exception as e:
                print(f"[類似画像] ハッシュ保存に失敗: {e}")

    def _file_dhash_for(self, url: str, allow_fetch: bool = False) -> str | None:
        """URLのディスクキャッシュ画像のdHashを返す。

        まだ計算していなければ裏のスレッドへ積んで None を返す（この回は
        「一致しない」扱い）。UIスレッドを止めないための作りで、計算が
        一段落したら dhash_batch_done 経由で再描画してもらう。

        allow_fetch=True なら、ディスクに無い画像は裏のスレッドで取りに行く。
        カタログのスレ画（サムネ）は数KBと小さく、判定に必要な分だけ・
        一度きり（結果は保存される）なので通信量はほとんど増えない。"""
        self._load_dhash_memo()
        hit = self._dhash_memo.get(url)
        if hit is not None:
            return hit or None          # "" = 読めなかった画像（再計算しない）
        _cached = bool(self._get_cached_path(url))
        if not _cached and not (allow_fetch and self.fetch_bytes is not None
                                and url[:5].lower() in ("http:", "https")):
            return None                 # 未ダウンロード。落ちてきたら計算する
        with self._dhash_lock:
            if not _cached:
                self._dhash_fetch_ok.add(url)
            if url in self._dhash_pending:
                return None
            self._dhash_pending.add(url)
            self._start_dhash_worker()
        return None

    def has_similar_ng(self) -> bool:
        """有効な「似ている画像」のNG・逆NGが1件でもあるか"""
        return any(e.get("method") == "similar" and e.get("enabled", True)
                   and (e.get("dhash") or "").strip() and not self._is_expired(e)
                   for e in list(self._settings.ng_images))

    def queue_dhash(self, urls) -> None:
        """まだ調べていない画像を裏で調べる（手元にある物だけ。取りには行かない）。

        スレの画像は描いた後に届くので、描いた時には調べられない。手元に
        あるかも裏で見る（画面の側でファイルを触ると止まる事があるため）。"""
        if not self.has_similar_ng():
            return
        self._load_dhash_memo()
        todo = {u for u in urls if u and u not in self._dhash_memo}
        if not todo:
            return
        with self._dhash_lock:
            todo -= self._dhash_pending
            if todo:
                self._dhash_if_cached |= todo
                self._dhash_pending |= todo
                self._start_dhash_worker()

    _NG_IMG_SKIP_EXT = (".mp4", ".webm", ".mov", ".avi", ".mkv")   # 先読みと同じ

    def _hash_ng_images(self) -> tuple:
        """画像の中身で照合する有効なNG・逆NG: (MD5の物, 似ている画像の物)"""
        md5s, sims = [], []
        for e in list(self._settings.ng_images):
            if not e.get("enabled", True) or self._is_expired(e):
                continue
            m = e.get("method", "md5")
            if m in ("md5", "file") and (e.get("md5") or "").strip():
                md5s.append(e)
            elif m == "similar" and (e.get("dhash") or "").strip():
                sims.append(e)
        return md5s, sims

    def images_to_check(self, res_list, sure_only: bool = False) -> list:
        """まだ中身を調べていない画像のうち、NG画像に当たりうる物の URL。

        MD5のNGはファイルサイズを控えているので、サイズの違う画像は外せる。
        sure_only=True なら、サイズがぴったり同じ物だけ（ほぼ当たりの物）。"""
        md5s, sims = self._hash_ng_images()
        if not md5s and not sims:
            return []
        if sims:
            self._load_dhash_memo()
        sizes = {e.get("size", 0) or 0 for e in md5s}
        out = []
        for r in res_list:
            u = r.image_url
            if (not u or r.is_deleted
                    or u.lower().rsplit("?", 1)[0].endswith(self._NG_IMG_SKIP_EXT)):
                continue
            sz = r.file_size_bytes or 0
            sure = sz > 0 and sz in sizes
            maybe = sure or (not sure_only and (0 in sizes or (bool(sizes) and sz <= 0)))
            if ((maybe and u not in self._file_md5_memo)
                    or (sims and not sure_only and u not in self._dhash_memo)):
                out.append(u)
        return out

    def check_saved_image(self, url: str) -> bool:
        """控えに届いた画像の中身を調べて、NG・逆NGに当たれば True（裏のスレッドから呼ぶ）。

        調べた結果は覚えるので、この後の描画では画面の側でファイルを読まない。"""
        md5s, sims = self._hash_ng_images()
        if ((not md5s and not sims)
                or url.lower().rsplit("?", 1)[0].endswith(self._NG_IMG_SKIP_EXT)):
            return False
        hit = False
        if md5s:
            v = self._file_md5_for(url)
            hit = bool(v) and any((e.get("md5") or "").strip().lower() == v for e in md5s)
        if sims:
            self._load_dhash_memo()
            if url not in self._dhash_memo:
                path = self._get_cached_path(url)
                if path:
                    self._dhash_memo[url] = compute_dhash_file(path)
                    self._dhash_unsaved += 1
            hit = bool(self._similar_hits({url: self._dhash_memo.get(url, "")})) or hit
        return hit

    def _similar_hits(self, vals: dict) -> set:
        """{URL: ハッシュ} のうち「似ている画像」のNG・逆NGに当たる URL"""
        ents = [((e.get("dhash") or "").strip().lower(), similar_threshold(e))
                for e in list(self._settings.ng_images)
                if e.get("method") == "similar" and e.get("enabled", True)
                and (e.get("dhash") or "").strip() and not self._is_expired(e)]
        return {u for u, v in vals.items()
                if v and any(hamming_hex(v, d) <= t for d, t in ents)}

    def stop_dhash_worker(self) -> None:
        """積んである計算をやめる（終了時用）。

        終了処理の最中に何百枚もハッシュを作り続けると、Qtの破棄と
        重なって落ちる余地が残る。今の1枚を終えたら畳ませる。"""
        with self._dhash_lock:
            self._dhash_pending.clear()
            self._dhash_fetch_ok.clear()
            self._dhash_if_cached.clear()

    def _start_dhash_worker(self) -> None:
        """ハッシュ計算スレッドを起こす（呼び出し元は _dhash_lock 保持中）"""
        w = self._dhash_worker
        if w is not None and w.is_alive():
            return
        import threading
        self._dhash_worker = threading.Thread(
            target=self._dhash_worker_run, name="dhash", daemon=True)
        self._dhash_worker.start()

    def _dhash_worker_run(self) -> None:
        """裏で dHash を計算し続け、積まれた分が尽きたら通知して終わる"""
        lock = self._dhash_lock
        done = {}           # 今回調べた {URL: ハッシュ}
        while True:
            with lock:
                if not self._dhash_pending:
                    self._dhash_worker = None
                    break
                url = self._dhash_pending.pop()
                _may_fetch = url in self._dhash_fetch_ok
                self._dhash_fetch_ok.discard(url)
                _if_cached = url in self._dhash_if_cached
                self._dhash_if_cached.discard(url)
            path = self._get_cached_path(url)
            if path is None and _if_cached and not _may_fetch:
                continue            # まだ届いていない。届いた後にまた積まれる
            if path is None and _may_fetch and self.fetch_bytes is not None:
                # カタログのスレ画など、ディスクに無いものだけ取りに行く。
                # 取れたものはディスクキャッシュに入るので次回以降は通信しない。
                # カタログ1枚で百件単位になりうるので、間隔を空けて畳みかけない。
                try:
                    if self.fetch_bytes(url):
                        path = self._get_cached_path(url)
                    time.sleep(0.12)
                except Exception as e:
                    print(f"[類似画像] サムネ取得に失敗: {e}")
            val = compute_dhash_file(path) if path else ""
            # 上限は save_dhash_memo 側で「新しい方を残す」形に間引く。
            # ここで丸ごと捨てると保存済みの分まで作り直しになる。
            self._dhash_memo[url] = val
            self._dhash_unsaved += 1
            done[url] = val
        if done:
            self.save_dhash_memo()
            cb = self.dhash_batch_done
            if cb is not None:
                try:
                    cb(self._similar_hits(done))
                except Exception as e:
                    print(f"[類似画像] 再描画通知に失敗: {e}")

    def _similar_hit(self, img_ng: dict, url: str,
                     allow_fetch: bool = False) -> bool:
        """類似画像NGの照合。ハッシュが未計算なら False（次の描画で効く）"""
        stored = (img_ng.get("dhash") or "").strip().lower()
        if not stored:
            return False
        mine = self._file_dhash_for(url, allow_fetch=allow_fetch)
        if not mine:
            return False
        return hamming_hex(mine, stored) <= similar_threshold(img_ng)

    # ── 置換・芝刈り置換（フラット化キャッシュ使用） ────────────────────────
    _MOW_PAT = re.compile(
        r"(?<![a-vx-zA-VX-Z\uff41-\uff56\uff58-\uff5a\uff21-\uff36\uff38-\uff3a])"
        r"([wW\uff57\uff37]+)"
        r"(?![a-vx-zA-VX-Z\uff41-\uff56\uff58-\uff5a\uff21-\uff36\uff38-\uff3a])"
    )
    _URL_PAT = re.compile(r'https?://\S+')

    def apply_replace(self, text: str) -> str:
        """置換/芝刈り置換NGワードをテキストに適用して返す"""
        self._ensure_flat()
        if not self._flat_replaces:
            return text
        result = text
        for rxp, pat, ng_type, replace_str in self._flat_replaces:
            if ng_type == "replace":
                repl_fn = lambda m, _r=replace_str: _r
                if rxp is not None:
                    try:
                        result = rxp.sub(repl_fn, result)
                    except re.error:
                        pass
                else:
                    try:
                        result = re.sub(pat, repl_fn, result, flags=re.IGNORECASE)
                    except re.error:
                        pass
            elif ng_type == "mow_replace":
                # URLをプレースホルダに退避してからw置換し復元する
                urls: list = []
                def _stash(m, _u=urls):
                    _u.append(m.group(0))
                    return f"\x00URL{len(_u)-1}\x00"
                tmp = self._URL_PAT.sub(_stash, result)
                tmp = self._MOW_PAT.sub(lambda m, _r=replace_str or ".": _r, tmp)
                for i, u in enumerate(urls):
                    tmp = tmp.replace(f"\x00URL{i}\x00", u)
                result = tmp
        return result
