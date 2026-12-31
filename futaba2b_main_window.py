"""
futaba2b_main_window.py ─ メインウィンドウ + エントリポイント
v0.6.011
"""
from __future__ import annotations
import sys, os, re, threading, types, webbrowser
from futaba2b_app_qt import _open_url, aimg_external_url, _cat_reply_count
from pathlib import Path

from PySide6.QtCore    import Qt, QUrl, QTimer, QObject, Signal, Slot, QSize, QRect, QPoint, QEvent
from PySide6.QtGui     import QAction, QKeySequence, QColor, QShortcut, QIcon, QPixmap, QImage, QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QSplitter, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QTabWidget, QTreeWidget, QTreeWidgetItem,
    QMessageBox, QDialog, QFormLayout, QSpinBox, QCheckBox, QComboBox,
    QTextEdit, QSizePolicy, QStatusBar, QGroupBox, QDialogButtonBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QFileDialog, QMenu,
    QListWidget, QListWidgetItem, QTabBar, QScrollArea, QInputDialog,
    QButtonGroup, QRadioButton, QStyle, QToolButton, QFrame, QToolTip,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore    import (
    QWebEngineProfile, QWebEnginePage,
    QWebEngineUrlRequestInterceptor, QWebEngineUrlRequestInfo,
)
from PySide6.QtWebChannel import QWebChannel

from futaba2b_models   import BoardInfo, BoardCategory, AutoRefreshEntry
from futaba2b_network  import FutabaFetcher, is_temporary_server_error
from futaba2b_settings import AppSettings, NgFilter, get_board_settings
from futaba2b_html     import thread_to_html, catalog_to_html, render_res, THREAD_CSS, WEBCHANNEL_JS
from futaba2b_bridge   import ThreadBridge, CatalogBridge
from futaba2b_const    import (UA, ThemeManager, THEME_ORIGINAL,
                                is_theme_json, same_theme_json)

# ── 同パッケージからインポート ──────────────────────────────────────────────
from futaba2b_app_qt import (
    APP_VER, _DebugPage, WrapTabBar, Interceptor, InnerTabWidget,
    BoardTreePane, BoardPane,
    VideoPlayerWindow, ThreadView, CatalogView, ImageTabView, ImageWindow,
    BoardSearchView, DelRequestQueue, apply_page_bg,
    AutoRefreshManager, AutoRefreshDialog,
    _compute_interval_sec, AR_FIRST_LOAD_RETRY_SEC,
    _default_zoom, _load_user_css, _theme_icon, _dispose_tab_view,
    _dispose_tab_view_later, _safe_run_js,
    _schedule_gc,
    save_settings_soon, cancel_settings_save_soon,
    _JapaneseLineEdit,
    suppress_context_menu as _suppress_ctx_menu,
    clear_context_menu_suppress as _clear_ctx_suppress,
    enter_alt_key as _enter_alt_key,
    key_sequences as _key_seqs,
)
from futaba2b_dialogs import (
    ThreadHistoryPane, PostDialog, NgSettingsDialog, AppSettingsDialog,
    BoardSettingsDialog, BookmarkEditDialog,
)

def _pin_safe_set(inner, view, new_text: str):
    """setTabText のラッパー。ピン表示は WrapTabBar の paintEvent で行うため
    テキスト変更のみ行う。"""
    idx = inner.indexOf(view)
    if idx < 0:
        return
    cur = inner.tabText(idx)
    if cur != new_text:
        inner.setTabText(idx, new_text)


# ── アップデート機能 ──────────────────────────────────────────────────────
_UPDATE_REPO          = "tougenkyo/2BP"
_UPDATE_BRANCH        = "main"
_UPDATE_VERSION_URL   = f"https://raw.githubusercontent.com/{_UPDATE_REPO}/{_UPDATE_BRANCH}/futaba2b_app_qt.py"
_UPDATE_ZIP_URL       = f"https://codeload.github.com/{_UPDATE_REPO}/zip/refs/heads/{_UPDATE_BRANCH}"


def _update_rel(info, prefix: str) -> str:
    """zip内のパスから「リポジトリ名-ブランチ名/」を除いた相対パスを返す。
    プレフィックス外・フォルダ自身なら空文字。"""
    name = info.filename
    if not name.startswith(prefix) or info.is_dir():
        return ""
    return name[len(prefix):]


def _update_backup(src, prefix: str, base: Path, bak: Path):
    """更新前の状態を bak(zip) に退避する。
    現行の futaba2b_* に加え、上書き対象のCSSとテーマ（theme.json）も入れる
    （元へ戻せるように）。"""
    import zipfile
    with zipfile.ZipFile(bak, "w", zipfile.ZIP_DEFLATED) as bz:
        for f in sorted(base.glob("futaba2b_*")):
            if f.is_file():
                bz.write(f, f.name)
        for info in src.infolist():
            rel = _update_rel(info, prefix)
            if ((rel.lower().endswith(".css") or is_theme_json(rel))
                    and (base / rel).is_file()):
                bz.write(base / rel, rel)


def _theme_json_edited(target: Path) -> bool:
    """theme.json を自分で書き換えたか（配られたままの写しと違うか）。
    写しが無くて分からない時は、書き換えたものとして残す方に倒す。"""
    orig = target.with_name(THEME_ORIGINAL)
    try:
        return not same_theme_json(target.read_bytes(), orig.read_bytes())
    except OSError:
        return True


def _update_extract(src, prefix: str, base: Path, skip_css: bool,
                    skip_theme: bool = True) -> list:
    """zipの中身を base 直下へ展開する。書き出した相対パスの一覧を返す。
    skip_css=True のときは、既にある .css を残す（無ければ配置する）。
    skip_theme=True のときは、自分で書き換えた theme.json を残す。
    書き換えていない theme.json は新しいものにする。どちらの場合も、
    配られたままの写し（theme_original.json）は新しいものにする。"""
    written = []
    for info in src.infolist():
        rel = _update_rel(info, prefix)
        if not rel:
            continue
        target = base / rel
        # 「CSSは更新しない」: 手を入れた .css を残す
        if skip_css and rel.lower().endswith(".css") and target.exists():
            continue
        if is_theme_json(rel):
            data = src.read(info.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            # 「書き換えたテーマは更新しない」: 写しと比べるので、写しより先に見る
            if not (skip_theme and target.exists() and _theme_json_edited(target)):
                with open(target, "wb") as wf:
                    wf.write(data)
                written.append(rel)
            with open(target.with_name(THEME_ORIGINAL), "wb") as wf:
                wf.write(data)
            written.append(rel[:-len("theme.json")] + THEME_ORIGINAL)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as wf:
            wf.write(src.read(info.filename))
        written.append(rel)
    return written


class _LogFile(str):
    """ログに入れる、手元に置いたファイルの場所。
    うｐろだの zip などは大きいことがあるので、bytes でなく場所で渡す。"""


class _RegionSelectOverlay(QWidget):
    """スクリーンショットの範囲選択オーバーレイ。
    対象ビュー(tview)の上にWebビュー(web)と同じ領域で重ね、ドラッグで矩形選択する。
    page を渡すと、ドラッグ中に上下端へ近づいたときページを自動スクロールして
    ビューポートを超える縦長の範囲も選択できる。
    確定で on_done(QRect)、Esc/右クリックで on_done(None)。rect は
    「オーバーレイ表示時点のスクロール位置(scroll_base)を原点とした」ページ座標
    （スクロールしなければWebビューのローカル座標と同値）。"""

    _EDGE = 36       # 自動スクロールが始まる上下端マージン(px)
    _STEP_MAX = 48   # 1tickの最大スクロール量(px)

    def __init__(self, tview: QWidget, web: QWidget, on_done,
                 page=None, scroll_base: int = 0):
        super().__init__(tview)
        from PySide6.QtCore import QPoint, QRect
        self._on_done = on_done
        self._page = page
        self._scroll_base = int(scroll_base)
        self._delta = 0          # 表示時点からのスクロール増分(px)
        self._origin = None      # ページ座標（表示時scrollY原点）
        self._cur = None         # ビュー座標
        self._drag = False
        pos = web.mapTo(tview, QPoint(0, 0))
        self.setGeometry(QRect(pos, web.size()))
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(50)
        self._scroll_timer.timeout.connect(self._auto_scroll_tick)
        self.show()
        self.raise_()
        self.setFocus()

    def _finish(self, rect):
        self._scroll_timer.stop()
        cb, self._on_done = self._on_done, None
        self.close()
        if cb:
            cb(rect)

    def _to_page(self, view_pt):
        """ビュー座標 → ページ座標（表示時scrollY原点、yのみスクロール補正）"""
        from PySide6.QtCore import QPoint
        return QPoint(view_pt.x(), view_pt.y() + self._delta)

    def _auto_scroll_tick(self):
        """ドラッグ中、カーソルが上下端に近ければページをスクロールする"""
        if not self._drag or self._page is None:
            return
        from PySide6.QtGui import QCursor
        pos = self.mapFromGlobal(QCursor.pos())
        h = self.height()
        step = 0
        if pos.y() > h - self._EDGE:
            step = min(self._STEP_MAX, (pos.y() - (h - self._EDGE)) * 2 + 8)
        elif pos.y() < self._EDGE:
            step = -min(self._STEP_MAX, (self._EDGE - pos.y()) * 2 + 8)
        if not step:
            return
        def _upd(y):
            try:
                self._delta = int(y) - self._scroll_base
            except Exception:
                return
            self._cur = self.mapFromGlobal(QCursor.pos())
            self.update()
        self._page.runJavaScript(f"window.scrollBy(0,{step});window.scrollY", _upd)

    def paintEvent(self, ev):
        from PySide6.QtGui import QPainter, QColor, QPen
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 90))
        if self._origin is not None and self._cur is not None:
            # 選択矩形をビュー座標で描画（スクロール分を補正）
            o_view = QPoint(self._origin.x(), self._origin.y() - self._delta)
            r = QRect(o_view, self._cur).normalized().intersected(self.rect())
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            p.fillRect(r, QColor(0, 0, 0, 0))
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            pen = QPen(QColor("#1a6fd4")); pen.setWidth(2)
            p.setPen(pen)
            p.drawRect(r)
        else:
            p.setPen(QColor(255, 255, 255))
            p.drawText(self.rect().adjusted(0, 8, 0, 0),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                       "ドラッグで範囲を選択（画面の上下端で自動スクロール"
                       "／Esc・右クリックでキャンセル）")

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.RightButton:
            self._finish(None); return
        self._cur = ev.position().toPoint()
        self._origin = self._to_page(self._cur)
        self._drag = True
        if self._page is not None:
            self._scroll_timer.start()
        self.update()

    def mouseMoveEvent(self, ev):
        if self._origin is not None:
            self._cur = ev.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton or self._origin is None:
            return
        self._drag = False
        self._scroll_timer.stop()
        cur_page = self._to_page(ev.position().toPoint())
        r = QRect(self._origin, cur_page).normalized()
        self._finish(r if r.width() >= 3 and r.height() >= 3 else None)

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Escape:
            self._finish(None)
        else:
            super().keyPressEvent(ev)


class MainWindow(QMainWindow):
    _bbsmenu_signal   = Signal(list)   # スレッド→UIの安全な橋渡し
    _tab_icon_signal  = Signal(object, object, bytes)  # (inner, view, data) タブアイコン設定
    _catset_reload_signal = Signal(object, object)     # (CatalogView, BoardInfo) BGスレッド→UIでload()
    _catset_cxyl_signal   = Signal(object, str)        # (CatalogView, cxyl) BGスレッド→UIでset_cxyl()
    _main_thread_call     = Signal(object)             # BGスレッド→UIスレッドでcallableを実行（QTimer.singleShot代替）

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"2BP v{APP_VER}")
        self.resize(1280, 820)
        self.setAcceptDrops(True)   # D&Dでログファイルを開けるようにする
        self._ph_idx        = -1    # "2BP" プレースホルダタブのインデックス
        self._ph_widget     = None
        self._welcome_idx   = -1    # ウェルカムタブのインデックス
        self._settings     = AppSettings()
        self._fetcher      = FutabaFetcher(self._settings)
        self._image_window = None   # 画像表示モード=ウインドウ の単一インスタンス
        # ログウインドウ（開いた時に作る）。設定の「表示する」を切り替えた時だけ
        # 開け閉めするため、今の設定の値を覚えておく
        self._log_window   = None
        self._log_window_pref = bool(getattr(self._settings, "log_window", False))
        # 開いているスレを開き直す時（自分で読み直す）に立て、タブを選んだ時の
        # 更新（設定 tab_reload_catalog_new）と重ならないようにする
        self._select_reload_suppressed = False
        self._ar_mgr       = AutoRefreshManager(self._fetcher, self._settings, self)
        self._ar_dlg: "AutoRefreshDialog | None" = None
        # 削除依頼(del)の送信待ち行列。間隔を空けて1件ずつ送り、断られたぶんは
        # 時間を置いて送り直す。待ち件数はステータスバーの右端に出す。
        self._del_queue    = DelRequestQueue(self._fetcher, self)
        self._del_queue.changed.connect(self._on_del_queue_changed)
        self._del_queue.finished.connect(self._on_del_queue_finished)
        # 右ボタン＋ホイールのタブ移動・横のボタン止め。以前はアプリ全体の
        # フィルタだったが、全部のイベントが Python を通り、WebEngine の部品を
        # まとめて消す時に止まる元になっていた。今はページの表示部品
        # （watch_view_input）・タブの帯・返信ウインドウにだけ付ける。
        self._rb_wheel_armed = 0.0   # タブ移動直後（右クリックメニュー抑止）の時刻
        import futaba2b_app_qt as _aq
        _aq._INPUT_WATCHER = self
        for _v in self.findChildren(QWebEngineView):    # この時点で作ってある物
            _aq.watch_view_input(_v)
        self._ng_filter    = self._settings.ng_filter  # シングルトン参照
        self._bbsmenu_cats = []
        self._hist_visible = self._settings._app.get("hist_visible", True)
        self._current_board: BoardInfo | None = None
        self._auto_save_done:  set[str] = set()  # 自動保存済みURL（二重保存防止）
        self._restoring_tabs:  bool = False      # 起動時のタブ復元中か
        # まだ開けていない復元待ちのタブ [(BoardInfo, tab辞書), ...]。
        # 復元の途中で終了しても次の起動でやり直せるよう、終了時に保存へ足し戻す
        self._restore_pending: list = []
        self._restore_active_url: str = ""       # 復元前のアクティブ板
        self._last_auto_close_at: float = 0.0    # 直近の自動クローズ時刻（間隔制御）
        self._auto_close_done: set[str] = set()  # 自動クローズ済みURL（再表示後はクローズしない）
        # タブアイコン設定シグナル（BGスレッド→メインスレッド）
        self._tab_icon_signal.connect(self._on_tab_icon_ready)
        self._main_thread_call.connect(lambda f: f())
        # あいもげの本人への知らせ（自分の書き込みが検閲で消された）を画面に出す
        try:
            import futaba2b_aimg as _aimg_n
            _aimg_n.notice_hook = (
                lambda text: self._main_thread_call.emit(lambda t=text: self._show_aimg_notice(t)))
            # あいもげの告知（新しい重要・緊急の告知は窓で、ふつうの告知は下の欄で知らせる）
            _aimg_n.announce_hook = (
                lambda loud, n: self._main_thread_call.emit(
                    lambda l=list(loud), k=n: self._on_aimg_announcements(l, k)))
        except Exception:
            pass
        # 類似画像NG: 見た目のハッシュは裏のスレッドで作るので、出来上がったら
        # 当たった画像のあるスレだけを描き直して反映させる（初回だけ少し遅れて効く）
        self._dhash_redraw_at: float = 0.0
        self._dhash_hits: set = set()       # 当たったが、まだ描き直していない画像
        self._dhash_timer = QTimer(self)
        self._dhash_timer.setSingleShot(True)
        self._dhash_timer.timeout.connect(self._flush_dhash_hits)
        try:
            self._settings.ng_filter.dhash_batch_done = (
                lambda hits: self._main_thread_call.emit(
                    lambda h=hits: self._on_dhash_batch_done(h)))
            # カタログのスレ画（サムネ）はディスクに落ちていないので、
            # 類似画像NGの判定に要るぶんだけ裏で取りに行けるようにする
            self._settings.ng_filter.fetch_bytes = self._fetcher.fetch_image_bytes
        except Exception as e:
            print(f"[類似画像] 通知の接続に失敗: {e}")
        # カタログアイコンキャッシュ
        self._catalog_icon_cache: "QIcon | None" = None
        self._catalog_icon_checked: bool = False
        # 閉じたタブのスタック（settings から復元＝永続化）:
        #   [(board_url, board_name, thread_no, thread_url, label,
        #     auto_closed, kind, extra), ...]
        # kind は "thread"（スレタブ）/"search"（板内検索タブ）。extra は種類ごとの
        # 付随情報（検索タブなら検索語と検索先）。古い設定にはどちらも無いので
        # スレタブ扱いにする（_entry_kind / _entry_extra も同じ扱いをする）。
        self._closed_tabs: list[tuple] = [
            (r.get("board_url",""), r.get("board_name",""),
             r.get("thread_no",0),  r.get("thread_url",""), r.get("label",""),
             bool(r.get("auto_closed", False)),
             str(r.get("kind", "") or "thread"),
             r.get("extra", {}) if isinstance(r.get("extra", {}), dict) else {})
            for r in getattr(self._settings, "recent_closed_list", [])
        ]
        # 今の並べ方の件数に合わせる。1つにまとめる時は合わせて保持件数までなので、
        # 種類ごとに数えていた頃（v0.9.502 まで）の分は、古い方が溢れる
        self._trim_closed_tabs()
        # 最近開いた画像: [{url, name, board_name, board_url}, ...]
        # 過去バージョンで data:URI（MHTログの数MB base64）が記録されていると
        # settings.json が肥大化して全保存が遅くなるため、読み込み時に除去する
        self._recent_images: list[dict] = [
            r for r in getattr(self._settings, "recent_images_list", [])
            if not str(r.get("url", "")).startswith("data:")
        ]
        # 浄化結果を settings 側にも即反映（次の save() から肥大が消える）
        self._settings.recent_images_list = list(self._recent_images)

        self._build_ui()
        self._build_menu()
        self._bbsmenu_signal.connect(self._on_bbsmenu_loaded)
        self._catset_reload_signal.connect(lambda v, b: v.load(b))
        self._catset_cxyl_signal.connect(lambda v, c: v.set_cxyl(c))
        self._load_bbsmenu()
        self._restore_window_state()            # ウィンドウサイズ・位置を復元
        # 起動時にカタログ設定を cxyl クッキーへ反映
        self._fetcher.set_cxyl_cookie(self._settings.catalog_cxyl_str)
        # QtWebEngineのレンダラープロセスを事前起動（初回板表示時のウィンドウ消え防止）
        self._webengine_warmup()
        # Ctrl+F: _build_menu内のQShortcutで管理
        QTimer.singleShot(500, self._restore_tab_state)
        QTimer.singleShot(3000, self._startup_cache_cleanup)


    # ── UI 構築 ──────────────────────────────────────────────────────────────

    def _apply_statusbar_theme(self):
        """ステータスバーの配色をテーマから適用する。
        ステータスバーとその子ラベルはウィジェット固有の setStyleSheet を持つため、
        アプリ全体スタイル(QApplication.setStyleSheet)より優先され、テーマ切替時に
        そのままでは色が変わらない。テーマ変更後にこれを呼んで再適用する。"""
        _fg  = ThemeManager.ui('statusbar_fg', '#ccc')
        _bg  = ThemeManager.ui('statusbar_bg', '#2d2d2d')
        _brd = ThemeManager.ui('statusbar_border', '#555')
        _pbg = ThemeManager.ui('progress_bg', '#444')
        _pbd = ThemeManager.ui('btn_border', '#666')
        _pck = ThemeManager.ui('progress_chunk', '#5588cc')
        self._status.setStyleSheet(
            f"QStatusBar{{background:{_bg};border-top:1px solid {_brd}}}"
            "QStatusBar::item{border:none;}"
            f"QStatusBar QLabel{{color:{_fg};padding:0 5px;font-size:8pt;}}"
            f"QProgressBar{{max-height:14px;font-size:7pt;color:{_fg};"
            f"background:{_pbg};border:1px solid {_pbd};border-radius:2px;}}"
            f"QProgressBar::chunk{{background:{_pck}}}")
        # 個別に setStyleSheet 済みの子（ラベル/セパレータ/プログレスバー）も更新する
        _lbl_css = f"color:{_fg}; padding:0 5px; font-size:8pt;"
        for _n in ("_st_viewers", "_st_expiry", "_st_saved", "_st_momentum",
                   "_st_rescount", "_st_log", "_st_scroll"):
            _w = getattr(self, _n, None)
            if _w is not None:
                try:
                    _w.setStyleSheet(_lbl_css)
                except RuntimeError:
                    pass
        _sep_css = f"background:{ThemeManager.ui('text_muted','#888')};"
        for _w in getattr(self, "_st_seps", []):
            try:
                _w.setStyleSheet(_sep_css)
            except RuntimeError:
                pass
        _pb = getattr(self, "_st_progress", None)
        if _pb is not None:
            try:
                _pb.setStyleSheet(
                    f"QProgressBar{{color:{_fg};background:{_pbg};border:1px solid {_pbd};"
                    f"border-radius:2px;font-size:7pt;text-align:center;}}"
                    f"QProgressBar::chunk{{background:{_pck}}}")
            except RuntimeError:
                pass

    def _build_ui(self):
        self._status = QStatusBar()
        self._status.setSizeGripEnabled(False)
        self.setStatusBar(self._status)

        # ── ステータスバー: 左寄せ・白文字・UIセパレータ ────────────────────
        self._apply_statusbar_theme()

        def _lbl(txt=""):
            w = QLabel(txt)
            w.setStyleSheet(f"color:{ThemeManager.ui('statusbar_fg','#ccc')}; padding:0 5px; font-size:8pt;")
            return w

        self._st_seps = []          # テーマ再適用で色を更新するため保持
        def _sep():
            w = QWidget()
            w.setFixedSize(1, 14)
            w.setStyleSheet(f"background:{ThemeManager.ui('text_muted','#888')};")
            self._st_seps.append(w)
            return w

        self._st_viewers  = _lbl()
        self._st_expiry   = _lbl()
        self._st_saved    = _lbl()
        self._st_momentum = _lbl()
        self._st_rescount = _lbl()

        from PySide6.QtWidgets import QProgressBar as _QPB
        self._st_progress = _QPB()
        self._st_progress.setFixedWidth(110); self._st_progress.setFixedHeight(14)
        self._st_progress.setTextVisible(True); self._st_progress.hide()
        self._st_progress.setStyleSheet(
            f"QProgressBar{{color:{ThemeManager.ui('statusbar_fg','#ccc')};background:{ThemeManager.ui('progress_bg','#444')};border:1px solid {ThemeManager.ui('btn_border','#666')};"
            f"border-radius:2px;font-size:7pt;text-align:center;}}"
            f"QProgressBar::chunk{{background:{ThemeManager.ui('progress_chunk','#5588cc')}}}")

        self._st_log = _lbl("起動中…")  # ログ領域（右端まで伸びる）
        self._st_scroll = _lbl()         # 末尾スクロール残回数
        self._st_delq = _lbl()           # 削除依頼の送信待ち件数（右端）

        # 左寄せで順番に追加（ログだけ stretch=1 で残余幅を埋める）
        for w in [self._st_viewers, _sep(),
                  self._st_expiry,  _sep(),
                  self._st_saved,   _sep(),
                  self._st_momentum,_sep(),
                  self._st_rescount,_sep(),
                  self._st_progress,_sep(),
                  self._st_scroll,  _sep()]:
            self._status.addWidget(w)
        self._status.addWidget(self._st_log, 1)  # stretch=1
        # 削除依頼の待ち件数は右端に出す（普段は空）
        self._status.addPermanentWidget(self._st_delq)

        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter = self._splitter
        self.setCentralWidget(splitter)
        # スレ・カタログ・板内検索・画像タブで共有するプロファイル（v0.9.608。タブごとに作って
        # 消すと画面が固まっていた）。タブの入れ物（splitter）より後にこの窓の子として作るので、
        # 終わる時はタブ（＝ページ）が先に消え、ページの残ったプロファイルを消さない
        from futaba2b_app_qt import init_shared_web_profile
        init_shared_web_profile(self)

        # 左: 板ツリー
        self._tree_pane = BoardTreePane(self._settings, self)
        self._tree_pane.setFixedWidth(210)
        self._tree_pane.board_selected.connect(self._on_board_selected)
        self._tree_pane.custom_changed.connect(self._rebuild_tree)
        # タブペインのシグナル接続
        self._tree_pane._tab_pane.tab_update_requested.connect(
            self._on_tab_pane_update)
        self._tree_pane._tab_pane.tab_close_requested.connect(
            self._on_tab_pane_close)
        self._tree_pane._tab_pane.tab_select_requested.connect(
            self._on_tab_pane_select)
        # お気に入りペインのシグナル接続
        self._tree_pane._fav_pane.tab_update_requested.connect(
            self._on_tab_pane_update)
        self._tree_pane._fav_pane.tab_close_requested.connect(
            self._on_tab_pane_close)
        self._tree_pane._fav_pane.tab_select_requested.connect(
            self._on_tab_pane_select)
        splitter.addWidget(self._tree_pane)
        # 前回隠していたなら隠したまま起動する（スレ履歴と揃える）
        if not self._settings.get("tree_visible", True):
            self._tree_pane.hide()

        # 右: URL バー + タブ + 履歴
        right = QWidget()
        self._r_lay = QVBoxLayout(right)
        self._r_lay.setContentsMargins(0, 0, 0, 0); self._r_lay.setSpacing(0)

        # 外側タブ (板単位) ─ 板設定・URLバーは右コーナーウィジェットに配置
        self._outer_tabs = QTabWidget()
        self._outer_tab_history: list = []   # 板タブアクティブ履歴
        self._outer_prev_idx: int = -1       # 直前のアクティブ板タブ
        self._ar_dlg: AutoRefreshDialog | None = None
        self._outer_wrap_bar = WrapTabBar()   # Python 参照を直接保持
        self._outer_wrap_bar._settings = self._settings  # タブ幅設定参照用
        self._outer_tabs.setTabBar(self._outer_wrap_bar)
        self._outer_tabs.setTabsClosable(False)  # WrapTabBar が自前描画
        self._outer_tabs.setMovable(False)
        self._outer_tabs.tabBar().setUsesScrollButtons(False)
        self._outer_wrap_bar.installEventFilter(self)   # 右ボタン＋ホイール（eventFilter）

        # ── 上部バー: 自動更新 NG設定 板設定 設定 | − 100% + | [URL___________] ──
        top_bar = QWidget()
        top_lay = QHBoxLayout(top_bar)
        top_lay.setContentsMargins(2, 1, 4, 1); top_lay.setSpacing(4)

        def _smb(label, w=60):
            b = QPushButton(label); b.setFixedWidth(w); b.setFixedHeight(28)
            b.setStyleSheet("font-size:8pt; padding:0 2px;")
            return b

        ar_btn  = _smb("自動更新", 68)
        ar_btn.clicked.connect(lambda: (
            lambda inner: inner._on_open_ar() if inner else None
        )(self._active_inner()))
        ng_btn  = _smb("NG設定", 60)
        ng_btn.clicked.connect(self._open_ng_settings)
        cfg_btn = _smb("板設定", 60)
        cfg_btn.clicked.connect(self._open_board_settings)
        set_btn = _smb("設定", 52)
        set_btn.clicked.connect(self._open_settings)

        sep1 = QFrame(); sep1.setFrameShape(QFrame.Shape.VLine)
        sep1.setStyleSheet(f"color:{ThemeManager.ui('separator_color','#555')};"); sep1.setFixedWidth(6)

        self._zoom_lbl = QLabel("100%")
        self._zoom_lbl.setFixedWidth(36)
        self._zoom_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._zoom_lbl.setStyleSheet(f"font-size:8pt; color:{ThemeManager.ui('text_muted','#888')};")
        zoom_in  = QPushButton("+"); zoom_in.setFixedWidth(22)
        zoom_out = QPushButton("−"); zoom_out.setFixedWidth(22)
        zoom_in.clicked.connect(lambda: self._change_zoom(+0.1))
        zoom_out.clicked.connect(lambda: self._change_zoom(-0.1))

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.VLine)
        sep2.setStyleSheet(f"color:{ThemeManager.ui('separator_color','#555')};"); sep2.setFixedWidth(6)

        # 板内検索。カタログの検索欄は「常設の絞り込み(正規表現)」として使う欄
        # なので、そこから語を持ってくると絞り込みを一度消す羽目になる。
        # URLバーの隣に独立した欄を置き、絞り込みには一切触れないようにする。
        self._bsearch = _JapaneseLineEdit()
        self._bsearch.setPlaceholderText("板内を検索… (Enter)")
        self._bsearch.setFixedWidth(210)
        self._bsearch.setToolTip(
            "今の板の本文を検索する（カタログの絞り込みとは別）\n"
            "結果は「板内検索」タブに出る。検索先はそのタブで切り替えられる")
        self._bsearch.returnPressed.connect(self._on_board_search_enter)

        sep3 = QFrame(); sep3.setFrameShape(QFrame.Shape.VLine)
        sep3.setStyleSheet(f"color:{ThemeManager.ui('separator_color','#555')};"); sep3.setFixedWidth(6)

        self._url_bar = _JapaneseLineEdit()
        self._url_bar.setPlaceholderText("URL を入力… (Enter で移動)")
        self._url_bar.returnPressed.connect(self._on_url_enter)

        top_lay.addWidget(ar_btn)
        top_lay.addWidget(ng_btn)
        top_lay.addWidget(cfg_btn)
        top_lay.addWidget(set_btn)
        top_lay.addWidget(sep1)
        top_lay.addWidget(zoom_out); top_lay.addWidget(self._zoom_lbl); top_lay.addWidget(zoom_in)
        top_lay.addWidget(sep2)
        top_lay.addWidget(self._bsearch)
        top_lay.addWidget(sep3)
        top_lay.addWidget(self._url_bar, 1)
        self._r_lay.addWidget(top_bar)

        # WrapTabBar の Python Signal に直接接続
        self._outer_tabs.tabBar().tabCloseRequested.connect(self._close_outer_tab)
        self._outer_tabs.tabBar().tabBarDoubleClicked.connect(
            lambda idx: self._close_outer_tab(idx))
        self._outer_tabs.currentChanged.connect(self._on_outer_tab_changed)
        # 2BP プレースホルダ (板が無いときだけ表示 – 起動時は作らない)
        self._ph_widget = QLabel("板ツリーから板をダブルクリックして開いてください")
        self._ph_widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ph_widget.setStyleSheet(f"color:{ThemeManager.ui('text_muted','#888')}; font-size:11pt;")
        # _ph_idx = -1 のまま。全板タブが閉じられた時に _update_placeholder_visibility で追加される

        # ウェルカムタブ
        welcome_w = QWidget()
        wc_lay = QVBoxLayout(welcome_w); wc_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._welcome_lbl = QLabel(
            f"2BP ─ ふたばちゃんねる専用ブラウザ v{APP_VER}\n\n"
            "板一覧を読み込み中…")
        self._welcome_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._welcome_lbl.setStyleSheet("font-size:13pt;")
        wc_lay.addWidget(self._welcome_lbl)
        wc_lay.addSpacing(16)
        self._retry_btn = QPushButton("板一覧を再取得")
        self._retry_btn.setFixedWidth(140)
        self._retry_btn.clicked.connect(self._load_bbsmenu)
        self._retry_btn.setEnabled(False)
        wc_lay.addWidget(self._retry_btn, 0, Qt.AlignmentFlag.AlignCenter)
        self._welcome_idx = self._outer_tabs.addTab(welcome_w, "  2BP  ")
        self._outer_tabs.tabBar().setTabButton(0, QTabBar.ButtonPosition.RightSide, None)
        # 2BPタブ（ウェルカム・案内）には × を描かない。どちらも閉じられず、
        # 板を開けば自動で消えるので、押せる印を出す方が紛らわしい
        try:
            self._outer_tabs.tabBar()._no_close_widgets.update(
                {welcome_w, self._ph_widget})
        except AttributeError:
            pass
        self._r_lay.addWidget(self._outer_tabs, 1)

        # 履歴パネル
        self._hist_pane = ThreadHistoryPane(self._settings, self)
        self._hist_pane.thread_open_requested.connect(self._open_from_history)
        self._hist_pane.hide_requested.connect(self._toggle_history)
        if self._hist_visible:
            self._r_lay.addWidget(self._hist_pane)
        else:
            # 非表示状態で起動した場合は親を外してフローティング表示を防止
            self._hist_pane.setParent(None)

        splitter.addWidget(right)
        splitter.setSizes([210, 1070])

    def _build_menu(self):
        mb = self.menuBar()

        # ショートカットのデフォルト定義 {action_id: default_key}
        self._shortcut_defaults = {
            "exit":             "Alt+F4",
            "catalog":          "F9",
            "refresh_board":    "F6",
            "refresh_current":  "F5",
            "reply":            "Ctrl+D",
            "close_tab":        "Ctrl+W",
            "reopen_tab":       "Ctrl+Shift+T",
            "prev_tab":         "Ctrl+PgUp",
            "next_tab":         "Ctrl+PgDown",
            "prev_board_tab":   "",
            "next_board_tab":   "",
            "find_in_view":     "Ctrl+F",
            "extract_focus":    "Ctrl+Shift+F",
            "open_log":         "Ctrl+Shift+O",
            "toggle_tree":      "F2",
            "toggle_history":   "Shift+F2",
            "scroll_top":       "Alt+Up",
            "scroll_bottom":    "Alt+Down",
            "scroll_new":       "Alt+G",
            "scroll_prev_pos":  "Alt+H",
            "scroll_prev_bm":   "Alt+B",
            "scroll_next_bm":   "Alt+V",
        }

        def _sc(action_id: str) -> QKeySequence:
            """設定に保存されたキー → なければデフォルト"""
            key = getattr(self._settings, "shortcuts", {}).get(
                action_id, self._shortcut_defaults.get(action_id, ""))
            return QKeySequence(key) if key else QKeySequence()

        fm = mb.addMenu("ファイル(&F)")
        self._menu_recent_closed = fm.addMenu("最近閉じたタブ(&R)")
        self._menu_recent_closed.aboutToShow.connect(self._build_recent_closed_menu)
        self._menu_recent_images = fm.addMenu("最近開いた画像(&I)")
        self._menu_recent_images.aboutToShow.connect(self._build_recent_images_menu)
        fm.addSeparator()
        fm.addAction(QAction("終了(&Q)", self, triggered=self.close,
                             shortcut=_sc("exit")))

        bm = mb.addMenu("板・スレッド(&B)")
        bm.addAction(QAction("カタログ(&C)", self,
                             triggered=lambda: self._show_board_catalog(reload=False),
                             shortcut=_sc("catalog")))
        bm.addAction(QAction("この板の更新(&B)", self,
                             triggered=self._refresh_board, shortcut=_sc("refresh_board")))
        bm.addAction(QAction("このビューの更新(&F)", self,
                             triggered=self._refresh_current, shortcut=_sc("refresh_current")))
        bm.addSeparator()
        bm.addAction(QAction("返信(&D)…", self,
                             triggered=self._reply_current, shortcut=_sc("reply")))
        bm.addAction(QAction("スレッド作成(&R)…", self, triggered=self._new_thread))
        bm.addAction(QAction("板内を検索(&S)…", self,
                             triggered=self._focus_board_search))
        bm.addSeparator()
        bm.addAction(QAction("このビューを閉じる(&L)", self,
                             triggered=self._close_current_tab, shortcut=_sc("close_tab")))
        bm.addAction(QAction("閉じたタブを開き直す(&Z)", self,
                             triggered=self._reopen_closed_tab,
                             shortcut=_sc("reopen_tab")))
        bm.addSeparator()
        bm.addAction(QAction("左のタブへ移動(&P)", self,
                             triggered=self._prev_tab, shortcut=_sc("prev_tab")))
        bm.addAction(QAction("右のタブへ移動(&N)", self,
                             triggered=self._next_tab, shortcut=_sc("next_tab")))
        bm.addAction(QAction("左の板タブへ移動", self,
                             triggered=self._prev_board_tab, shortcut=_sc("prev_board_tab")))
        bm.addAction(QAction("右の板タブへ移動", self,
                             triggered=self._next_board_tab, shortcut=_sc("next_board_tab")))
        bm.addSeparator()
        _find_hint = _sc("find_in_view").toString() or "Ctrl+F"
        bm.addAction(QAction(f"スレ内を検索(&F)\t{_find_hint}", self,
                             triggered=self._find_in_view))
        bm.addSeparator()
        log_menu = bm.addMenu("ログを保存(&W)")
        log_menu.addAction(QAction("HTML として保存…", self,
                                   triggered=lambda: self._save_log("html")))
        log_menu.addAction(QAction("MHT として保存…", self,
                                   triggered=lambda: self._save_log("mht")))
        log_menu.addAction(QAction("ZIP として保存…", self,
                                   triggered=lambda: self._save_log("zip")))
        ss_menu = log_menu.addMenu("スクリーンショット(PNG)")
        for _lbl, _kind, _dest in (
                ("ファイルに全体を保存…",           "full",   "file"),
                ("ファイルに選択範囲を保存…",       "region", "file"),
                ("ファイルに表示部分を保存…",       "view",   "file"),
                (None, None, None),
                ("クリップボードに全体をコピー",     "full",   "clip"),
                ("クリップボードに選択範囲をコピー", "region", "clip"),
                ("クリップボードに表示部分をコピー", "view",   "clip")):
            if _lbl is None:
                ss_menu.addSeparator()
                continue
            ss_menu.addAction(QAction(
                _lbl, self,
                triggered=lambda _=False, k=_kind, d=_dest: self._screenshot_action(k, d)))
        bm.addAction(QAction("ログを開く(&O)…", self,
                             triggered=self._open_log_file,
                             shortcut=_sc("open_log")))

        # ── ブックマーク（設定メニューの左） ──
        self._bookmark_menu = mb.addMenu("ブックマーク(&K)")
        self._build_bookmark_menu()

        sm = mb.addMenu("設定(&S)")
        sm.addAction(QAction("2BPの設定(&F)…", self, triggered=self._open_settings))
        sm.addAction(QAction("板の設定(&B)…", self, triggered=self._open_board_settings))
        sm.addAction(QAction("NG設定(&N)…", self, triggered=self._show_ng_settings))
        sm.addSeparator()
        sm.addAction(QAction("板ツリーを表示/非表示(&B)", self,
                             triggered=self._toggle_tree, shortcut=_sc("toggle_tree")))
        sm.addAction(QAction("スレッド履歴を表示/非表示(&H)", self,
                             triggered=self._toggle_history,
                             shortcut=_sc("toggle_history")))
        sm.addSeparator()
        # 板の中を左右に分ける（カタログとスレを並べる）。
        # 今の状態にチェックを付け、同じものをもう一度選ぶと分割をやめる。
        _split_mode = getattr(self._settings, "board_split_mode", "")
        self._act_split_left = QAction("分割(左カタログ)(&L)", self, checkable=True)
        self._act_split_left.setChecked(_split_mode == "cat_left")
        self._act_split_left.triggered.connect(
            lambda _=False: self._toggle_board_split("cat_left"))
        self._act_split_right = QAction("分割(右カタログ)(&R)", self, checkable=True)
        self._act_split_right.setChecked(_split_mode == "cat_right")
        self._act_split_right.triggered.connect(
            lambda _=False: self._toggle_board_split("cat_right"))
        for _a in (self._act_split_left, self._act_split_right):
            _a.setToolTip("板の中を左右に分けて、カタログとスレを並べて出します。\n"
                          "境目をドラッグすると幅を変えられます。\n"
                          "チェックが付いているものをもう一度選ぶと元に戻ります。")
            sm.addAction(_a)
        sm.addSeparator()
        sm.addAction(QAction("お気に入りに追加(&A)", self, triggered=self._add_to_favorites))
        sm.addSeparator()
        # あいもげ（nijiurachan.net）の設定は板設定の「あいもげ」タブにまとめた（v0.9.588）。
        # ここは入り口の1つだけ。下の QAction は、タブの OK・ほかの所から切り替える時に使う
        # （切り替えた時の描き直しなどは toggled につないだ所で行う）。メニューには出さない
        sm.addAction(QAction("あいもげの設定…", self, triggered=self._open_aimg_settings))
        self._act_aimg_auth = QAction("あいもげの書き込みを許可する（ブラウザ）…", self,
                                      triggered=self._aimg_authorize)
        self._act_aimg_revoke = QAction("あいもげの許可を解除する…", self,
                                        triggered=self._aimg_revoke)
        self._act_aimg_banner = QAction("あいもげのカタログの支援バナーを隠す", self, checkable=True)
        self._act_aimg_banner.setChecked(bool(getattr(self._settings, "aimg_banner_hidden", False)))
        self._act_aimg_banner.toggled.connect(self._toggle_aimg_banner)
        self._act_aimg_thread_banner = QAction("あいもげのスレの支援バナーを隠す", self, checkable=True)
        self._act_aimg_thread_banner.setChecked(
            bool(getattr(self._settings, "aimg_thread_banner_hidden", False)))
        self._act_aimg_thread_banner.toggled.connect(self._toggle_aimg_thread_banner)
        self._act_aimg_banner_bottom = QAction("あいもげの支援バナーを下に出す", self, checkable=True)
        self._act_aimg_banner_bottom.setChecked(bool(getattr(self._settings, "aimg_banner_bottom", False)))
        self._act_aimg_banner_bottom.toggled.connect(self._toggle_aimg_banner_bottom)

        hm = mb.addMenu("ヘルプ(&H)")
        hm.addAction(QAction("アップデートを確認(&U)…", self, triggered=self._check_for_update))
        hm.addAction(QAction("GitHub 2BPを開く", self,
            triggered=lambda: _open_url("https://github.com/tougenkyo/2BP")))
        hm.addSeparator()
        hm.addAction(QAction("ショートカットを作る(&S)…", self,
                             triggered=self._make_shortcuts))
        # triggered は checked(bool) を渡してくるので、そのまま繋ぐと activate=False になる
        hm.addAction(QAction("ログウインドウ(&G)", self,
                             triggered=lambda _=False: self._show_log_window()))
        hm.addSeparator()
        hm.addAction(QAction("バージョン情報(&A)…", self, triggered=self._show_about))

        # Ctrl+F は WindowShortcut で一元管理（メニューに表示しない）
        # _build_menu は設定適用のたびに呼ばれる。menuBar().clear() では
        # QShortcut は消えないため、旧インスタンスを明示的に破棄してから作り直す。
        # （残すと同一キーが重複し、Qt が Ambiguous と判定して Ctrl+F が
        #   どれも発火しなくなる＝「検索バーが出ない」不具合になる）
        _old_find = getattr(self, "_sc_find", None)
        if _old_find is not None:
            try:
                _old_find.setEnabled(False)
                _old_find.setParent(None)
                _old_find.deleteLater()
            except RuntimeError:
                pass
        self._sc_find = QShortcut(QKeySequence(_sc("find_in_view") or QKeySequence("Ctrl+F")), self, self._find_in_view)
        self._sc_find.setKeys(_key_seqs(self._sc_find.key().toString()))
        self._apply_enter_alt_shortcuts()

    def _apply_enter_alt_shortcuts(self):
        """Enter を割り当てた項目を、本体のEnterとテンキーのEnterのどちらでも
        効くようにする。Qt では別のキー扱いで、「Ctrl+Enter」と書いても本体の
        Enterでは反応しないため、もう一方も一緒に登録しておく。"""
        for act in self.findChildren(QAction):
            try:
                cur = act.shortcut()
                if cur.isEmpty():
                    continue
                alt = _enter_alt_key(cur.toString())
                if alt:
                    act.setShortcuts([cur, QKeySequence(alt)])
            except RuntimeError:
                pass

    # ── ブックマーク ─────────────────────────────────────────────────────────
    def _build_bookmark_menu(self):
        """ブックマークメニューを設定内容から再構築する。
        最上部に「ブックマークを編集」、区切り線の後に各ブックマークを並べる。"""
        m = getattr(self, "_bookmark_menu", None)
        if m is None:
            return
        m.clear()
        m.addAction(QAction("ブックマークを編集(&E)…", self,
                            triggered=self._open_bookmark_edit))
        m.addSeparator()
        for bm in (getattr(self._settings, "bookmarks", None) or []):
            if bm.get("sep"):
                m.addSeparator()
                continue
            title = bm.get("title", "") or bm.get("url", "")
            url   = bm.get("url", "")
            if not url:
                continue
            m.addAction(QAction(title, self,
                triggered=lambda checked=False, u=url: _open_url(u)))

    def _open_bookmark_edit(self):
        """ブックマーク編集ウィンドウを開き、OKなら保存してメニューを再構築する。"""
        dlg = BookmarkEditDialog(getattr(self._settings, "bookmarks", []) or [], self)
        if dlg.exec():
            self._settings.bookmarks = dlg.bookmarks()
            try:
                self._settings.save()
            except Exception:
                pass
            self._build_bookmark_menu()

    # ── bbsmenu ─────────────────────────────────────────────────────────────

    def _load_bbsmenu(self):
        self._st_log.setText("板一覧を取得中…")
        self._welcome_lbl.setText(
            f"2BP ─ ふたばちゃんねる専用ブラウザ v{APP_VER}\n\n"
            "板一覧を読み込み中…")
        if hasattr(self, "_retry_btn"):
            self._retry_btn.setEnabled(False)
        threading.Thread(target=self._do_load_bbsmenu, daemon=True).start()

    def _do_load_bbsmenu(self):
        # bbsmenu は 10秒でタイムアウト
        orig = self._fetcher.timeout
        self._fetcher.timeout = 10
        try:
            cats = self._fetcher.fetch_board_menu()
        finally:
            self._fetcher.timeout = orig
        self._bbsmenu_signal.emit(cats)  # Signal 経由でメインスレッドに渡す
        # あいもげの板の一覧の控えを、1日に1回だけ取り直す（次の起動から使う）
        try:
            import futaba2b_aimg as _aimg, time as _t
            _age = (_t.time() - _aimg.BOARDS_FILE.stat().st_mtime
                    if _aimg.BOARDS_FILE.exists() else 1e9)
            if _age > 86400:
                _aimg.refresh_board_list(self._fetcher.session)
        except Exception as _e:
            print(f"[AIMG] 板の一覧の控えを更新できません: {_e}")

    def _on_bbsmenu_loaded(self, cats: list):
        if hasattr(self, "_retry_btn"):
            self._retry_btn.setEnabled(True)
        # デフォルト3板がまだ未登録なら追加する（初回起動判定）
        _default_urls = {b.url for b in self._DEFAULT_NIJI_BOARDS}
        _registered_urls = {
            b.get("url", "")
            for g in self._settings.custom_board_groups
            for b in g.get("boards", [])
        }
        # 既存エントリの name が古い場合（"img"等）→「二次元裏」に修正
        _need_save = False
        for _g in self._settings.custom_board_groups:
            for _bd in _g.get("boards", []):
                if _bd.get("url", "") in _default_urls and _bd.get("name") != "二次元裏":
                    _bd["name"] = "二次元裏"
                    _need_save = True
        if not _default_urls.issubset(_registered_urls):
            for _b in self._DEFAULT_NIJI_BOARDS:
                self._settings.add_board_to_group("二次元裏", _b.name, _b.url)
            _need_save = True
        if _need_save:
            self._settings.save()
        if not cats:
            self._st_log.setText("⚠ 板一覧取得失敗 ─ URLバーから直接板を開けます")
            self._welcome_lbl.setText(
                "⚠ 板一覧の取得に失敗しました\n\n"
                "下のフォームに板のURLを入力して開くか、\n"
                "左ツリーのお気に入りから開いてください")
            self._rebuild_tree()
            return
        self._bbsmenu_cats = cats
        self._rebuild_tree()
        total = sum(len(c.boards) for c in cats)
        self._st_log.setText(f"板一覧取得完了: {total} 板")
        self._welcome_lbl.setText(
            f"2BP ─ ふたばちゃんねる専用ブラウザ v{APP_VER}\n\n"
            f"左の板ツリーから板をダブルクリックして開いてください\n"
            f"({total} 板を読み込みました)")

    def _rebuild_tree(self):
        merged, custom_urls = self._merge_categories(self._bbsmenu_cats, self._settings)
        if not merged:
            return
        # デフォルト3板は★・青色表示しない
        _default_urls = {b.url for b in self._DEFAULT_NIJI_BOARDS}
        display_custom_urls = custom_urls - _default_urls
        self._tree_pane.set_categories(merged, display_custom_urls)

    # デフォルト二次元裏板（bbsmenu_cache.html が存在しない場合のフォールバック）
    _DEFAULT_NIJI_BOARDS = [
        BoardInfo(name="二次元裏", url="https://img.2chan.net/b/futaba.htm"),
        BoardInfo(name="二次元裏", url="https://cgi.2chan.net/b/futaba.htm"),
        BoardInfo(name="二次元裏", url="https://dat.2chan.net/b/futaba.htm"),
    ]

    def _merge_categories(self, bbsmenu_cats: list, settings) -> tuple:
        """bbsmenu + カスタムを合成し二次元裏を先頭にまとめる"""
        custom_urls: set = settings.all_custom_urls()
        niji_boards: list = []; niji_seen: set = set()
        for cat in bbsmenu_cats:
            for board in cat.boards:
                if board.name == "二次元裏" and board.url not in niji_seen:
                    # 板名は「二次元裏」のまま持ち、サブドメインは表示側で添える
                    # （ツリーの表示は set_categories、それ以外は
                    #   board_display_name が「二次元裏(may)」を作る）
                    niji_boards.append(BoardInfo(name=board.name, url=board.url))
                    niji_seen.add(board.url)
        cg = settings.get_custom_group("二次元裏")
        if cg:
            for b in cg.get("boards", []):
                url = b.get("url", "")
                if url and url not in niji_seen:
                    niji_boards.append(BoardInfo(name=b.get("name", ""), url=url))
                    niji_seen.add(url)
        filtered = [BoardCategory(name=cat.name,
                                  boards=[b for b in cat.boards if b.name != "二次元裏"])
                    for cat in bbsmenu_cats
                    if any(b.name != "二次元裏" for b in cat.boards)]
        result = []
        if niji_boards:
            result.append(BoardCategory(name="二次元裏", boards=niji_boards))
        # あいもげ（nijiurachan.net）の板。ふたばの板一覧とは別に、二次元裏の次へ置く
        try:
            import futaba2b_aimg as _aimg
            _ab = [BoardInfo(name=_n, url=_aimg.board_url(_s))
                   for _s, _n in _aimg.board_list()]
            if _ab:
                # 全板を混ぜた「総合」を先頭に（カタログ・板内検索・過去ログが全板になる）
                _ab.insert(0, BoardInfo(name=_aimg.MIX_NAME, url=_aimg.board_url(_aimg.MIX_SLUG)))
                result.append(BoardCategory(name=_aimg.GROUP_NAME, boards=_ab))
        except Exception as _e:
            print(f"[AIMG] 板の一覧を出せません: {_e}")
        result.extend(filtered)
        return result, custom_urls

    # ── ナビゲーション ────────────────────────────────────────────────────────

    def _on_board_selected(self, board: BoardInfo):
        self._current_board = board
        self._url_bar.setText(aimg_external_url(board.url))
        self._st_log.setText(
            f"板を開いています: {self._board_display_name(board.name, board.url)}")
        self._show_board_catalog(board)

    def _show_board_catalog(self, board: BoardInfo | None = None,
                            reload: bool = True, activate: bool = True):
        """板のカタログタブを前面に出す（無ければ作る）。

        reload=True なら取り直す（「この板の更新」）。False なら出すだけで
        通信しない（「カタログ表示」）。既に開いているカタログへ戻るだけの
        つもりで取り直していたため、アクションやジェスチャーで戻ると毎回
        更新が走っていた（タブをクリックした時は走らない＝挙動が食い違う）。
        まだ何も出ていないカタログは、reload=False でも一度は取りに行く。

        旧名は _show_board_view(view, board) だったが、view 引数は一度も
        参照されておらず、"board" を渡しても "catalog" と同じ動作だった。
        振り分けているように見えて実際はしていない、という誤解のもとになる
        （マウスジェスチャーの「掲示板を表示する」が黙ってカタログを出して
        いたのがその実例）ため、引数ごと削除した。
        2BPには futaba.htm のスレ一覧ページを表示するビューは無く、板の表示は
        カタログに一本化されている。"""
        # 板の指定が無いとき（メニュー「カタログ」/F9/マウスジェスチャー）は
        # 前面の板タブの板を使う。_current_board は板ツリー・URLバーで板を選んだ
        # 時にしか代入されないので、これを最優先にすると
        #   ・タブ復元しただけで板を選んでいない起動直後は None → 何も起きない
        #   ・別の板タブを見ている時は「最後に選んだ板」のカタログを更新して
        #     そちらの板へ飛ばされる
        # という状態になっていた（他の board 解決箇所と同じ書き方に揃える）。
        if board is None:
            inner = self._active_inner()
            board = getattr(inner, "_board", None) if inner else None
        board = board or self._current_board
        if not board:
            return
        inner = self._get_or_create_board_tab(board, activate=activate)
        if inner is None:
            return
        # 既存カタログを探して再ロード（catset POSTも実行）。
        # 左右に分けている板ではカタログはタブに居ないので、横に出している分も
        # 見る（見ないと二枚目のカタログを作ってしまう）
        _cats = []
        _split_cat = inner.catalog_view() if hasattr(inner, "catalog_view") else None
        if _split_cat is not None:
            _cats.append(_split_cat)
        else:
            _cats = [inner.widget(i) for i in range(inner.count())]
        for w in _cats:
            if isinstance(w, CatalogView):
                _i = inner.indexOf(w)
                if _i >= 0:
                    inner.setCurrentIndex(_i)
                elif hasattr(inner, "focus_catalog"):
                    inner.focus_catalog()   # 横に出ている（タブは切り替えない）
                # 出すだけの時は取り直さない。ただし中身が空（まだ一度も
                # 取れていない）なら取りに行く。
                if not reload and getattr(w, "_all_entries", None):
                    self._st_log.setText(
                        f"カタログ: {self._board_display_name(board.name, board.url)}")
                    return
                self._st_log.setText(
                    f"カタログ更新中: {self._board_display_name(board.name, board.url)}")
                def _catset_existing(_b=board, _v=w):
                    _bs = get_board_settings(_b.base_url)
                    import urllib.parse as _up
                    _bd = _up.urlparse(_b.base_url).hostname or ""
                    ok = self._fetcher.post_catset(_b, _bs)
                    if not ok:
                        self._fetcher.set_cxyl_cookie(_bs.catalog_cxyl_str, board_domain=_bd)
                    else:
                        self._catset_reload_signal.emit(_v, _b)
                w._pending_catset = _catset_existing
                w.load(board)
                return
        # 新規作成
        cat_view = CatalogView(self._fetcher, self._settings, inner)
        self._connect_catalog_view(cat_view, inner)
        _prev_cur = inner.currentIndex()   # 横へ移した後に見ていたタブへ戻すため
        inner.insertTab(0, cat_view, "カタログ"); inner.setCurrentIndex(0)
        _cat_ico = self._catalog_icon()
        if not _cat_ico.isNull():
            inner._wrap_bar.setTabIcon(0, _cat_ico)
        # 左右に分ける設定なら、作ったカタログを横の枠へ移す
        _split = getattr(self._settings, "board_split_mode", "")
        if _split and hasattr(inner, "apply_split_mode"):
            inner.apply_split_mode(_split)
            if 0 <= _prev_cur < inner.count():
                inner.setCurrentIndex(_prev_cur)   # 見ていたタブに戻す

        # カタログを開いたとき自動更新に自動追加（板設定から判断）
        self._auto_add_catalog_to_ar(cat_view, board)

        # まず即座にカタログ取得を開始（白画面を防ぐ）
        # catset POST は fetch 完了後に直列実行（同時HTTP接続によるウィンドウ消え防止）
        def _do_catset_then_reload(_b=board, _v=cat_view):
            _bs = get_board_settings(_b.base_url)
            import urllib.parse as _up
            _bd = _up.urlparse(_b.base_url).hostname or ""
            ok = self._fetcher.post_catset(_b, _bs)
            if not ok:
                self._fetcher.set_cxyl_cookie(_bs.catalog_cxyl_str, board_domain=_bd)
            else:
                self._catset_reload_signal.emit(_v, _b)
        cat_view._pending_catset = _do_catset_then_reload
        cat_view.load(board)
        self._st_log.setText(
            f"カタログ取得中: {self._board_display_name(board.name, board.url)}")

    def _connect_catalog_view(self, cat_view, pane):
        """作ったカタログのシグナルをつなぐ。カタログを作る所
        （_show_board_catalog / _ensure_catalog_exists）は必ずここを通す。
        別々に書いていた頃は、履歴から開いた時・「カタログを開く」で作り直した
        時のカタログだけ、スレタブの水色（新着）・隔離スレのオレンジ・自動更新
        ボタンがつながっていなかった。"""
        # 総合（全板）のカタログから開くスレは、総合の板の中に開く（_hosted）
        cat_view.thread_open.connect(self._hosted(pane, self._open_thread_url))
        cat_view.thread_open_bg.connect(self._hosted(pane, self._open_thread_url_bg))
        cat_view.thread_open_mode.connect(self._hosted(pane, self._open_thread_url_mode))
        cat_view.thread_open_bg_mode.connect(self._hosted(pane, self._open_thread_url_bg_mode))
        cat_view.reverse_ng_open.connect(self._hosted(pane, self._open_reverse_ng_thread))
        cat_view.status_info.connect(self._on_thread_status)
        cat_view.error_band_changed.connect(
            lambda text, p=pane: self._broadcast_error_band(p, text))
        cat_view.catalog_new_arrivals.connect(
            lambda urls, _inner=pane: self._on_catalog_new_arrivals(_inner, urls))
        cat_view.quar_nos_changed.connect(
            lambda nos, _inner=pane, _cv=cat_view: self._recolor_quar_tabs(_inner, _cv))
        cat_view.auto_refresh_requested.connect(
            lambda v=cat_view: self._open_ar_dialog(v))

    # ── あいもげ総合（全板）の中でスレを開く ───────────────────────────────
    # 総合のカタログ・検索の各スレは、本当の板（二次元裏など）のスレ。以前はその板の
    # 板タブを探して（無ければ作って）そこに開いていたので、総合から開くたびに板タブが
    # 増えた。今は総合の板の中のタブとして開く（スレの読み込み・返信は本当の板で行う）。
    # _thread_host に総合の板ペインが入っている間は、あいもげの板のスレを開く所が
    # 全部その板ペインを使う（_get_or_create_board_tab）。

    def _with_host(self, host, fn, *args):
        """host（総合の板ペイン）の中にスレを開くようにして fn を呼ぶ"""
        prev = getattr(self, "_thread_host", None)
        self._thread_host = host
        try:
            return fn(*args)
        finally:
            self._thread_host = prev

    def _hosted(self, pane, fn):
        """pane が総合の板ペインなら、そこから開くスレをその中に開く版の fn を返す
        （ほかの板ペインなら fn をそのまま返す＝今まで通り）"""
        import futaba2b_aimg as _aimg
        if pane is None or not _aimg.is_mix(getattr(pane, "_board", None)):
            return fn
        return lambda *a: self._with_host(pane, fn, *a)

    @staticmethod
    def _same_thread(w, pane, board: BoardInfo, no: int) -> bool:
        """板ペイン pane のタブ w が、板 board の No.no のスレか。
        総合の板には別々の板のスレが入るので、板も比べる（ほかの板は今まで通り No だけ）"""
        import futaba2b_aimg as _aimg
        if not isinstance(w, ThreadView) or getattr(w, "_thread_no", None) != no:
            return False
        if not _aimg.is_mix(getattr(pane, "_board", None)):
            return True
        wb = getattr(w, "_board", None)
        return wb is None or wb.base_url == board.base_url

    def _pane_for_thread(self, board: BoardInfo, no: int, activate: bool = True) -> "BoardPane | None":
        """スレを開く板ペイン。あいもげのスレがもう開いているなら（総合の中でも）その板ペイン"""
        import futaba2b_aimg as _aimg
        if _aimg.is_aimg_board(board) and not _aimg.is_mix(board):
            for i in range(self._outer_tabs.count()):
                p = self._outer_tabs.widget(i)
                if not isinstance(p, BoardPane):
                    continue
                if not (_aimg.is_mix(p._board) or p._board.base_url == board.base_url):
                    continue
                if any(self._same_thread(p.widget(k), p, board, no) for k in range(p.count())):
                    if activate:
                        self._outer_tabs.setCurrentIndex(i)
                    return p
        return self._get_or_create_board_tab(board, activate=activate)

    def _get_or_create_board_tab(self, board: BoardInfo, activate: bool = True) -> "BoardPane | None":
        host = getattr(self, "_thread_host", None)
        if host is not None:
            import futaba2b_aimg as _aimg
            if _aimg.is_aimg_board(board) and not _aimg.is_mix(board):
                _hi = self._outer_tabs.indexOf(host)
                if _hi >= 0:
                    if activate:
                        self._outer_tabs.setCurrentIndex(_hi)
                    return host
        for i in range(self._outer_tabs.count()):
            w = self._outer_tabs.widget(i)
            if isinstance(w, BoardPane) and w._board.url == board.url:
                if activate:
                    self._outer_tabs.setCurrentIndex(i)
                return w
        pane = BoardPane(board, self, self)
        # インナータブ切り替え時にステータスバー + タブペインを更新
        pane._tabs.currentChanged.connect(
            lambda _: self._refresh_status_for_active_tab())
        pane._tabs.currentChanged.connect(
            lambda _: self._refresh_tab_pane())
        pane._tabs.currentChanged.connect(
            lambda idx, _pane=pane: self._on_tab_clicked(_pane, idx))
        pane._tabs.currentChanged.connect(
            lambda idx, _pane=pane: self._on_inner_tab_changed(_pane, idx))
        pane._tabs.tabBar().tabBarClicked.connect(
            lambda idx, _pane=pane: self._on_tab_clicked(_pane, idx))
        pane._tabs.tabBar().installEventFilter(self)   # 右ボタン＋ホイール（eventFilter）
        # 閉じたタブをスタックに積む
        pane.tab_closing.connect(self._on_tab_closing)
        pane.tab_closing.connect(self._ar_mgr.remove_by_view)
        _sm = re.match(r'https?://([^.]+)\.', board.url or '')
        _sv = f"（{_sm.group(1)}）" if _sm else ''
        if "//nijiurachan.net/b/" in (board.url or ''):
            _sv = "（あいもげ）"
        _tab_name = f"{board.name}{_sv}" if board.name else "板"
        # addTab の前にプレースホルダ・ウェルカムタブを削除する
        # （addTab後に removeTab すると一瞬タブが0枚になりウィンドウが消える）
        if self._ph_idx >= 0:
            self._outer_tabs.removeTab(self._ph_idx)
            self._ph_idx = -1
        if self._welcome_idx >= 0:
            for i in range(self._outer_tabs.count()):
                if self._outer_tabs.tabText(i).strip() == "2BP":
                    self._outer_tabs.removeTab(i)
                    self._welcome_idx = -1
                    break
        idx  = self._outer_tabs.addTab(pane, _tab_name)
        if activate:
            self._outer_tabs.setCurrentIndex(idx)
        self._update_placeholder_visibility()
        return pane

    def _on_aimg_announcements(self, loud: list, n_new: int):
        """新しいあいもげの告知が届いた時"""
        if loud:
            self._open_aimg_announcements(loud, select_id=loud[0].get("id"))
        elif n_new:
            try:
                self._st_log.setText(f"あいもげの告知が新しく{n_new}件あります（設定 →「あいもげの告知を読む」）")
            except Exception:
                pass

    def _open_aimg_announcements(self, anns=None, select_id=None):
        """あいもげの告知の窓（止めない窓）。告知を渡されなければ、裏で取ってから開く"""
        import futaba2b_aimg as _aimg
        from futaba2b_dialogs import AimgAnnouncementsDialog
        if anns is None:
            try:
                self._st_log.setText("あいもげの告知を取っています…")
            except Exception:
                pass

            def _run():
                got, err = _aimg.fetch_announcements(self._fetcher.session)
                if got is None:
                    self._main_thread_call.emit(
                        lambda e=err: QMessageBox.warning(QApplication.activeModalWidget() or self,
                                                          "あいもげの告知", f"告知を取れませんでした。\n{e}"))
                    return
                _aimg.mark_announcements_seen(got)
                self._main_thread_call.emit(lambda g=got: self._open_aimg_announcements(g, select_id))
            threading.Thread(target=_run, daemon=True).start()
            return
        try:
            self._st_log.setText("")
        except Exception:
            pass
        old = getattr(self, "_aimg_ann_dlg", None)
        try:
            if old is not None:
                old.close()
        except RuntimeError:
            pass
        # 設定の窓（止める窓）から開いた時は、その窓を親にする。メインの窓を親にすると
        # 設定の窓の後ろに出て、設定の窓を閉じるまで見えず触れなかった
        parent = QApplication.activeModalWidget() or self
        dlg = AimgAnnouncementsDialog(anns, parent, select_id=select_id)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.setModal(False)
        self._aimg_ann_dlg = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _toggle_aimg_banner_bottom(self, bottom: bool):
        """あいもげの支援バナーを、カタログ・スレの下に出すか上に出すか。開いているカタログを
        描き直し、スレのバナーは置き場所を移す（どちらも取り直さない＝表示の数を増やさない）"""
        import futaba2b_aimg as _aimg
        self._settings.aimg_banner_bottom = bool(bottom)
        self._settings.save()
        for v in self._all_thread_views():
            try:
                if getattr(v, "_aimg_banner_html", ""):
                    v.apply_aimg_banner()
            except RuntimeError:
                pass
        for i in range(self._outer_tabs.count()):
            w = self._outer_tabs.widget(i)
            if not isinstance(w, BoardPane) or not _aimg.is_aimg_board(w._board):
                continue
            cv = self._pane_catalog_view(w)
            if cv is not None:
                try:
                    cv._re_render()
                except RuntimeError:
                    pass

    def _toggle_aimg_thread_banner(self, hidden: bool):
        """あいもげのスレの中の支援バナーを隠す／出す（カタログとは別）。開いているスレに反映する
        （出す時、まだ取っていないスレは裏で1枚取ってから入れる）"""
        self._settings.aimg_thread_banner_hidden = bool(hidden)
        self._settings.save()
        for v in self._all_thread_views():
            try:
                if hidden or getattr(v, "_aimg_banner_html", ""):
                    v.apply_aimg_banner()
                else:
                    v._start_aimg_banner(force=getattr(v, "_aimg_banner_state", None) == "done")
            except RuntimeError:
                pass

    def _toggle_aimg_banner(self, hidden: bool):
        """あいもげの支援バナーを隠す／出す。開いているあいもげのカタログを描き直す
        （出す時、まだ取っていない板は裏で1枚取ってから描き直す）"""
        import futaba2b_aimg as _aimg
        self._settings.aimg_banner_hidden = bool(hidden)
        self._settings.save()
        for i in range(self._outer_tabs.count()):
            w = self._outer_tabs.widget(i)
            if not isinstance(w, BoardPane) or not _aimg.is_aimg_board(w._board):
                continue
            cv = self._pane_catalog_view(w)
            if cv is None:
                continue
            slug = _aimg.slug_of(w._board.base_url)
            if hidden or _aimg.banner_for(slug):
                try:
                    cv._re_render()
                except RuntimeError:
                    pass
                continue

            def _run(sl=slug, view=cv):
                _aimg.fetch_banner(self._fetcher.session, sl)

                def _redraw():
                    try:
                        if not getattr(self._settings, "aimg_banner_hidden", False):
                            view._re_render()
                    except RuntimeError:
                        pass            # タブはもう閉じられた
                self._main_thread_call.emit(_redraw)
            threading.Thread(target=_run, daemon=True).start()

    def _show_aimg_notice(self, text: str):
        """あいもげからの本人への知らせ。下の欄に残し、閉じるまで出しておく（止めない窓）"""
        try:
            self._st_log.setText(text.splitlines()[0])
        except Exception:
            pass
        box = QMessageBox(QMessageBox.Icon.Information, "あいもげからの知らせ", text,
                          QMessageBox.StandardButton.Ok, self)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        box.setModal(False)
        box.show()

    def _open_thread_url(self, url: str, target_res: int = 0):
        import futaba2b_aimg as _aimg
        if _aimg.parse_web_thread_url(url)[1]:
            # あいもげのサイトのスレの URL（/b/{板}/thread/{UUID}）。スレ本文の No を
            # 調べてから開く（通信するので裏で）
            _host = getattr(self, "_thread_host", None)   # 総合の中から開いた時はそこへ

            def _resolve(u=url, t=target_res, h=_host):
                tu = _aimg.resolve_web_thread(self._fetcher, u)
                if tu:
                    self._main_thread_call.emit(
                        lambda: self._with_host(h, self._open_thread_url, tu, t))
                else:
                    self._main_thread_call.emit(
                        lambda: self._st_log.setText(f"スレを開けませんでした: {u}"))
            threading.Thread(target=_resolve, daemon=True).start()
            return
        if _aimg.is_aimg_url(url):
            m = re.search(r"res/(\d+)", url)
            if not m:
                return
            base = _aimg.base_url(_aimg.slug_of(url)); no = int(m.group(1))
        else:
            m = re.search(r"(https?://[^/]+/[^/]+/).*?res/(\d+)", url)
            if not m:
                return
            base = m.group(1); no = int(m.group(2))
        board = None
        for i in range(self._outer_tabs.count()):
            w = self._outer_tabs.widget(i)
            if isinstance(w, BoardPane) and url.startswith(w._board.base_url):
                board = w._board; break
        if not board:
            # あいもげの板なら名前も入れておく（総合から開いた時などに板のタブ名が空にならないよう）
            _nm = _aimg.board_name(_aimg.slug_of(url)) if _aimg.is_aimg_url(url) else ""
            board = BoardInfo(name=_nm, url=base + "futaba.htm")
        self._open_thread(board, no, target_res=target_res)

    def _open_thread_url_at(self, url: str, target_res: int):
        """検索結果から: スレを開いて、そのレスまでスクロールして見せる"""
        self._open_thread_url(url, target_res=int(target_res or 0))

    @staticmethod
    def _history_title(thread) -> str:
        """スレッド履歴に載せるスレ名（スレ本文の最初の1行・最大255字）。
        タブ名などは今までどおり thread.title を使う。"""
        from futaba2b_models import thread_history_title
        return thread_history_title(thread)

    def _select_tab_no_reload(self, inner, i: int):
        """開いているスレを開き直す時のタブ切り替え。

        呼んだ側がこのあと自分で読み直す（または見せたいレスへ飛ぶ）ので、
        タブを選んだ時の更新（設定 tab_reload_catalog_new）はここでは
        起こさない。重ねると、実行中の取得の後にもう1回取りに行ってしまう。"""
        self._select_reload_suppressed = True
        try:
            inner.setCurrentIndex(i)
            # 左右分割中はスレ側を操作先にする（もう出ていたタブでも。
            # 選び直しの更新はしない。このあと呼んだ側が読み直す）
            if hasattr(inner, "show_tab_side"):
                inner.show_tab_side()
        finally:
            self._select_reload_suppressed = False

    def _open_thread(self, board: BoardInfo, no: int,
                     open_mode_override: str | None = None,
                     target_res: int = 0):
        """open_mode_override: None=設定に従う / ''=通常モード強制 / 'image' / 'quote'
        target_res: 表示後にそのレスまでスクロールする（0=しない）"""
        inner = self._pane_for_thread(board, no)
        for i in range(inner.count()):
            w = inner.widget(i)
            if self._same_thread(w, inner, board, no):
                self._select_tab_no_reload(inner, i)
                # 見せたいレスが指定されている時は読み直さない。見たいのは
                # そのレスであって最新の状態ではないし、読み直すと位置合わせが
                # 「今見ている場所」に上書きされる。ページに無ければ show_res
                # 側が読み直してから合わせる。
                if target_res:
                    w.show_res(target_res)
                else:
                    w.reload_thread()
                return

        view = ThreadView(self._fetcher, self._settings, inner)
        view._from_restore = bool(getattr(self, "_restoring_tabs", False))
        view.open_reply_window.connect(
            lambda qno, qt, b=board, n=no: self._open_reply(b, n, qno, qt))
        view.open_image_tab.connect(self._open_image_tab)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        view.open_thread_url_requested.connect(self._hosted(inner, self._open_thread_url))
        view.status_info.connect(self._on_thread_status)
        # 更新後のimg_listを同inner内の画像タブに反映
        def _on_img_list_updated(img_list, _inner=inner, _src_view=view):
            found = False
            for i in range(_inner.count()):
                w = _inner.widget(i)
                if isinstance(w, ImageTabView):
                    if w._src_thread_view is _src_view:
                        w.update_img_list(img_list)
                        found = True
            if not found:
                pass
            self._update_image_window_img_list(_src_view, img_list)

        view.img_list_updated.connect(_on_img_list_updated)
        idx = inner.addTab(view, f"No.{no}"); inner.setCurrentIndex(idx)  # ← タブに追加
        self._refresh_tab_pane()  # タブ追加を左ペインに即時反映
        view.thread_loaded.connect(
            lambda no2, cnt, _inner=inner, _view=view:
            self._update_thread_badge(_inner, _view, no2, cnt))
        # 自動更新（背景タブ）での新着も同じ表示に反映する
        view.bg_new_arrival.connect(
            lambda no2, cnt, _inner=inner, _view=view:
            self._update_thread_badge(_inner, _view, no2, cnt))
        # _refresh_tab_pane は _update() 内でタブテキスト設定後に呼ぶため、ここでは接続不要
        # エラー時にタブを赤文字にする（タブ名は変更しない）
        def _set_error_tab(msg, _inner=inner, _view=view):
            idx2 = _inner.indexOf(_view)
            if idx2 < 0:
                return
            # タブ名は変更せず色だけ赤にする（ERR表示しない）
            tb = _inner.tabBar()
            if hasattr(tb, "_tab_colors"):
                tb._tab_colors[idx2] = WrapTabBar.c_error()
                tb.update()
        view.thread_error.connect(_set_error_tab)
        # 復旧時にタブのエラー赤を解除する
        def _clear_error_tab(_inner=inner, _view=view):
            idx2 = _inner.indexOf(_view)
            if idx2 < 0:
                return
            tb = _inner.tabBar()
            if hasattr(tb, "_tab_colors"):
                cur = tb._tab_colors.get(idx2)
                if cur is not None and cur == WrapTabBar.c_error():
                    del tb._tab_colors[idx2]
                    tb._refresh_base_color(idx2)  # ID表示スレならピンクへ復帰
                    tb.update()
        view.thread_recovered.connect(_clear_error_tab)
        view.thread_dead.connect(
            lambda url, _v=view: self._on_thread_dead(url, _v))
        view.scroll_count_updated.connect(self._on_scroll_count_updated)
        view.auto_refresh_requested.connect(
            lambda v=view: self._open_ar_dialog(v))
        # NGスレッド即閉じ
        view.close_requested.connect(
            lambda _v=view, _inner=inner: self._close_ng_thread(_v, _inner))
        view.unread_state_changed.connect(
            lambda has, _inner=inner, _view=view: self._on_unread_state(_inner, _view, has))
        # ── スレを開いた時に自動的に自動更新に追加（板設定から判断）──────────
        self._connect_auto_add_to_ar(view, board)
        if open_mode_override is not None:
            _open_mode = open_mode_override
        else:
            _mode_idx = getattr(self._settings, 'thread_open_mode', 0)
            _mode_map = {0: '', 1: 'image', 2: 'quote'}
            _open_mode = _mode_map.get(_mode_idx, '')
        if target_res:
            # 読み終わったらこのレスへ。_pending_anchor も入れておくと、
            # 位置が決まるまで画面が隠れて先頭が一瞬見えるのを防げる。
            view._jump_res = int(target_res)
            view._pending_anchor = (str(int(target_res)), 0)
        view.load_thread(board, no, open_mode=_open_mode)
        self._settings.add_history(board.name, no, f"No.{no}", board.url)
        self._save_settings_soon(); self._hist_pane.refresh()
        self._st_log.setText(f"スレッド読み込み中: No.{no}")

        # スレ読込完了 → 即タイトル更新 (thread_loaded シグナルで駆動)
        # _refresh_tab_pane は _update() 内でタブテキスト設定「後」に呼ぶ（順序が重要）
        def _update():
            # エラーから正常復旧した場合、タブのエラー赤色をクリアする
            # （_was_error は ThreadView 側で全体再描画時に現在のエラー状態へ更新される）
            if not getattr(view, "_was_error", False):
                idx_e = inner.indexOf(view)
                if idx_e >= 0:
                    tb_e = inner.tabBar()
                    if hasattr(tb_e, "_tab_colors"):
                        cur = tb_e._tab_colors.get(idx_e)
                        if cur is not None and cur == WrapTabBar.c_error():
                            del tb_e._tab_colors[idx_e]
                            tb_e._refresh_base_color(idx_e)  # ID表示スレならピンクへ復帰
                            tb_e.update()
            if view._thread and view._thread.title:
                t = view._thread.title.rsplit(" - ", 1)[0]
                new_title = t[:20] + ("…" if len(t) > 20 else "")
                _pin_safe_set(inner, view, new_title)
                self._settings.add_history(board.name, no, self._history_title(view._thread), board.url)
                self._save_settings_soon(); self._hist_pane.refresh()
                self._st_log.setText(
                    f"スレッド読込完了: {len(view._thread.res_list)} レス  No.{no}")
                if inner.currentWidget() is view:
                    self._update_url_from_active()
            # OP サムネをタブアイコンに設定（titleチェック外・設定でONの場合のみ）
            if view._thread:  # タブアイコンは常に表示
                op_thumb = (view._thread.res_list[0].thumb_url
                            if view._thread.res_list else "")
                if op_thumb:
                    def _load_icon(url=op_thumb, _inner=inner, _view=view):
                        try:
                            data = self._fetcher.fetch_image_bytes(url)
                        except Exception as e:
                            data = None
                        if data:
                            # シグナル経由でメインスレッドに渡す（QTimer.singleShotより確実）
                            self._tab_icon_signal.emit(_inner, _view, data)
                        # 取得済みのサムネを履歴用に保管（追加の通信なし）
                        self._fetcher.save_history_thumb(
                            board.base_url + f"res/{no}.htm", url, data)
                    threading.Thread(target=_load_icon, daemon=True).start()
            # タイトル更新「後」に左ペインを更新（先に呼ぶとNo.数字のまま）
            self._refresh_tab_pane()
        view.thread_loaded.connect(lambda _n, _c: _update())

    def _update_tab_id_flag(self, tb, view, idx: int):
        """ID表示スレ(op-no-id)のピンク基底フラグを _tab_id_set に反映する。
        条件: IDが表示されている かつ OPメール欄が "id表示" 要求でない。
        ※IDの有無は OP(=res_list[0]) の id_str で判定する。
          （JSON差分API mode=json&res= の返信レスは非ID表示スレでも id を持つため、
            any(r.id_str) では誤検出する。OPは常にHTMLパース由来で信頼できる）"""
        if not hasattr(tb, "_tab_id_set") or not isinstance(view, ThreadView):
            return
        _rl = (view._thread.res_list if getattr(view, "_thread", None) else None) or []
        if not _rl:
            tb._tab_id_set.discard(idx)
            return
        _op = _rl[0]
        _op_email = (_op.email or "").strip()
        _enabled = getattr(self._settings, "tab_pink_op_no_id", False)
        _pink = _enabled and bool(_op.id_str) and _op_email.lower() != "id表示"
        if _pink:
            tb._tab_id_set.add(idx)
        else:
            tb._tab_id_set.discard(idx)

    def _update_tab_quar_flag(self, tb, cat_view, view, idx: int):
        """隔離スレ(json∖cat)のオレンジ基底フラグを _tab_quar_set に反映する。
        判定: 同ペイン CatalogView の隔離No集合(_quar_nos)に view のスレNoが含まれるか。"""
        if not hasattr(tb, "_tab_quar_set") or not isinstance(view, ThreadView):
            return
        _quar = False
        if getattr(self._settings, "tab_orange_quarantine", True) and cat_view is not None:
            _th = getattr(view, "_thread", None)
            _no = getattr(_th, "no", None) if _th else None
            # スレ落ち確定(_is_dead)のタブはオレンジにしない。
            # json∖cat には「隔離(生存・カタログ非表示)」だけでなく
            # 「落ちた(消滅)」スレも一時的に混入するため、生死を知る
            # ThreadView 側で除外する（隔離スレは生存中なので _is_dead=False）。
            if (_no is not None
                    and not getattr(view, "_is_dead", False)
                    and _no in getattr(cat_view, "_quar_nos", set())):
                _quar = True
        if _quar:
            tb._tab_quar_set.add(idx)
        else:
            tb._tab_quar_set.discard(idx)

    def _pane_catalog_view(self, inner):
        """インナータブ(QTabWidget)内の CatalogView を返す（無ければ None）。
        左右に分けて横に出している分も返す。"""
        try:
            if hasattr(inner, "catalog_view"):
                return inner.catalog_view()
        except (RuntimeError, AttributeError):
            return None
        try:
            for i in range(inner.count()):
                w = inner.widget(i)
                if isinstance(w, CatalogView):
                    return w
        except Exception:
            pass
        return None

    def _clear_dead_tab_quar(self, view):
        """スレ落ち確定 view のタブについて、隔離(オレンジ)基底色を再評価して解除する。
        _update_tab_quar_flag が _is_dead を見て False を返すため、ここで再評価＋再描画する。"""
        try:
            for i in range(self._outer_tabs.count()):
                pane = self._outer_tabs.widget(i)
                if not isinstance(pane, BoardPane):
                    continue
                inner = pane._tabs
                idx = inner.indexOf(view)
                if idx < 0:
                    continue
                tb = inner.tabBar()
                if not hasattr(tb, "_tab_quar_set"):
                    return
                self._update_tab_quar_flag(tb, self._pane_catalog_view(inner), view, idx)
                tb._refresh_base_color(idx)
                tb.update()
                return
        except Exception:
            pass

    def _recolor_quar_tabs(self, inner, cat_view):
        """隔離No集合の変化時、開いている全スレタブのオレンジ色を再評価する。"""
        tb = inner.tabBar()
        if not hasattr(tb, "_tab_quar_set"):
            return
        for i in range(inner.count()):
            w = inner.widget(i)
            if isinstance(w, ThreadView):
                self._update_tab_quar_flag(tb, cat_view, w, i)
                tb._refresh_base_color(i)
        tb.update()

    def _update_thread_badge(self, inner: "BoardPane", view, no: int, new_count: int):
        """タブに未読レス数バッジを表示"""
        idx = inner.indexOf(view)
        if idx < 0: return
        tb = inner.tabBar()
        if hasattr(tb, "_tab_colors"):
            # ID表示スレのピンク基底色フラグを更新（全表示経路共通・赤/青より下位）
            self._update_tab_id_flag(tb, view, idx)
            # 隔離スレのオレンジ基底色フラグを更新（同上）
            self._update_tab_quar_flag(tb, self._pane_catalog_view(inner), view, idx)
            if new_count > 0:
                # 新着あり → 色を決定（エラー赤は最優先で維持）
                cur = tb._tab_colors.get(idx)
                if cur != WrapTabBar.c_error():
                    if idx in tb._tab_id_set or idx in tb._tab_quar_set:
                        # ID/隔離/両方 は青より優先（#ff80c0 / #ff8800 / #FF0099）
                        if cur and cur == WrapTabBar.c_new():
                            del tb._tab_colors[idx]
                        tb._refresh_base_color(idx)
                    elif view.isVisible():
                        # 表示中（自分が見ている）タブ → 青にせず基底色（=既読扱い）
                        if cur and cur == WrapTabBar.c_new():
                            del tb._tab_colors[idx]
                        tb._refresh_base_color(idx)
                    else:
                        tb._tab_colors[idx] = WrapTabBar.c_new()   # 背景タブの新着 → 青
            else:
                # 新着なし → 青を解除し基底色（ピンク or デフォルト）を反映（エラー赤は維持）
                cur = tb._tab_colors.get(idx)
                if cur and cur == WrapTabBar.c_new():
                    del tb._tab_colors[idx]
                tb._refresh_base_color(idx)
            tb.update()
        base = re.sub(r' \(\+\d+\)$', '', inner.tabText(idx))
        new_text = f"{base} (+{new_count})" if new_count > 0 else base
        if inner.tabText(idx) != new_text:
            inner.setTabText(idx, new_text)
        if new_count > 0:
            # 新着あり → 即座に水色背景をセット（バックグラウンドタブでもDOMに依存しない）
            self._on_unread_state(inner, view, True)
            # 新着到着 → JS側の「末尾を見た（既読）」フラグを解除（全モード共通）
            try:
                view._view.page().runJavaScript("window._unreadSeen=false;")
            except Exception:
                pass
        else:
            # 新着なし → JSに問い合わせて赤帯の有無で判定（100ms後にDOM確定）
            QTimer.singleShot(100, lambda: self._check_unread_bg(inner, view))


    def _on_tab_clicked(self, pane, idx: int):
        """タブクリック時：青文字（新着）だった場合のみ文字色をリセット"""
        tb = pane._tabs.tabBar()
        if not hasattr(tb, "_tab_colors"): return
        cur = tb._tab_colors.get(idx)
        if cur and cur == WrapTabBar.c_new():
            del tb._tab_colors[idx]
            tb._refresh_base_color(idx)  # ID表示スレならピンクへ復帰
            tb.update()

    def _on_inner_tab_changed(self, pane, idx: int):
        """インナータブ切替時：非アクティブになったImageTabViewのメディアを一時停止"""
        for i in range(pane._tabs.count()):
            if i == idx:
                continue
            w = pane._tabs.widget(i)
            if isinstance(w, ImageTabView) and hasattr(w, 'pause_media'):
                w.pause_media()
        self._sync_post_dialog_roll()
        QTimer.singleShot(0, self._refresh_title_bar)
        # アクティブになったビューのステータスバー（nレス数等）を最新化する
        cur = pane._tabs.widget(idx)
        if isinstance(cur, ThreadView):
            cur.refresh_status_info()
        elif isinstance(cur, CatalogView) and hasattr(cur, "_emit_catalog_status"):
            try:
                cur._emit_catalog_status()
            except Exception:
                pass

    def _activate_thread_tab(self, thread_no: int):
        """PostDialogのタイトルバークリック時：対応するThreadViewタブをアクティブにする"""
        for i in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(i)
            if not isinstance(pane, BoardPane):
                continue
            for j in range(pane._tabs.count()):
                w = pane._tabs.widget(j)
                if isinstance(w, ThreadView) and w._thread_no == thread_no:
                    self._outer_tabs.setCurrentIndex(i)
                    pane._tabs.setCurrentIndex(j)
                    self.raise_(); self.activateWindow()
                    return

    def _sync_post_dialog_roll(self):
        """アクティブなThreadViewに対応するPostDialogを復元、他は縮小する"""
        pdlgs = getattr(self, "_post_dialogs", {})
        if not pdlgs:
            return
        # アクティブなThreadViewのthread_noを取得
        active_no = 0
        active_title = ""
        inner = self._active_inner()
        if inner:
            w = inner.currentWidget()
            if isinstance(w, ThreadView):
                active_no = w._thread_no or 0
                if active_no and w._thread:
                    active_title = (w._thread.title or f"No.{active_no}")
        for resto, dlg in list(pdlgs.items()):
            try:
                if not dlg.isVisible():
                    continue
                # 対応するスレタブが無いウインドウは畳まない。畳むと戻す
                # きっかけ（そのタブを選ぶ）が無くなり、畳んだままのウインドウが
                # 画面に残り続けるため。
                if ((active_no and resto == active_no)
                        or not self._thread_tab_exists(resto)):
                    if hasattr(dlg, "roll_restore"):
                        dlg.roll_restore()
                else:
                    if hasattr(dlg, "roll_up"):
                        dlg.roll_up()
            except Exception:
                pass

    def _on_catalog_new_arrivals(self, inner, urls):
        """カタログ更新で +1以上の新着があったスレの、同一板内で開いているタブを
        青文字（#4488ff）＋青背景（水色）にする。
        urls は {スレURL: カタログの返信数}（新着が無い更新では空）。
        返信数はタブに控える。まだ読み込んでいない新着がある間は、スレを
        見ても水色を消さないため（_on_unread_state）。新着と言われなかった
        タブの控えは0に戻す。"""
        try:
            tb = inner.tabBar()
        except Exception:
            return
        if not hasattr(tb, "_tab_colors"):
            return
        urls = urls or {}
        for ii in range(inner.count()):
            w = inner.widget(ii)
            if not isinstance(w, ThreadView) or not w._thread:
                continue
            w._cat_res_count = int(urls.get(w._thread.url, 0) or 0)
            if w._thread.url not in urls:
                continue
            # op-no-idフラグを更新してから文字色を決定（赤は維持）
            self._update_tab_id_flag(tb, w, ii)
            cur = tb._tab_colors.get(ii)
            if cur != WrapTabBar.c_error():
                if ii in tb._tab_id_set:
                    tb._tab_colors[ii] = WrapTabBar.c_id()    # op-no-id は常にピンク
                elif w.isVisible():
                    # 表示中タブ → 青にせず基底色（既読扱い）
                    if cur and cur == WrapTabBar.c_new():
                        del tb._tab_colors[ii]
                    tb._refresh_base_color(ii)
                else:
                    tb._tab_colors[ii] = WrapTabBar.c_new()    # 背景タブ → 青
            # 青背景（水色）
            self._on_unread_state(inner, w, True)
        tb.update()

    @staticmethod
    def _catalog_new_unloaded(view) -> bool:
        """カタログの更新で分かった新着を、このタブがまだ読み込んでいないか。
        カタログのレス数は返信数（OP除く）なので、読み込んだ数もOPを除いて比べる。
        落ちたスレはもう読み込めないので含めない（水色が残り続けないように）。"""
        _cat = int(getattr(view, "_cat_res_count", 0) or 0)
        if _cat <= 0 or getattr(view, "_is_dead", False):
            return False
        # あいもげのカタログは消されたレスも数えるので、通し番号で比べる（_cat_reply_count）
        _loaded = _cat_reply_count(getattr(view, "_thread", None))
        return _cat > _loaded

    def _on_unread_state(self, inner, view, has_unread: bool):
        """未読（赤帯）有無に応じてタブ背景色を水色/デフォルトに切り替える"""
        idx = inner.indexOf(view)
        if idx < 0: return
        tb = inner.tabBar()
        if not hasattr(tb, "_tab_bg_colors"): return
        if not has_unread and self._catalog_new_unloaded(view):
            # カタログで分かった新着をまだ読み込んでいない。ページの末尾が
            # 見えていても、そこは読み込んだ所までなので水色は消さない
            has_unread = True
        if has_unread:
            tb._tab_bg_colors[idx] = WrapTabBar.c_unread_bg()  # 水色・半透明
        else:
            tb._tab_bg_colors.pop(idx, None)
            # 末尾表示＝既読 → 青文字を解除し基底色（ピンク or デフォルト）を反映
            # （バッジ処理の前後どちらで来ても正しくなるよう、ここでもフラグを算出）
            if hasattr(tb, "_tab_colors"):
                self._update_tab_id_flag(tb, view, idx)
                cur = tb._tab_colors.get(idx)
                if cur and cur == WrapTabBar.c_new():
                    del tb._tab_colors[idx]
                if hasattr(tb, "_refresh_base_color"):
                    tb._refresh_base_color(idx)
        tb.update()

    def _check_unread_bg(self, inner, view):
        """JSに問い合わせてnew-resの有無でタブ背景色を更新する"""
        try:
            page = view._view.page()
        except Exception:
            return
        def _cb(count, _inner=inner, _view=view):
            self._on_unread_state(_inner, _view, bool(count))
        page.runJavaScript(
            "(!window._unreadSeen && "
            "document.querySelectorAll('.res.new-res').length>0)?1:0;", _cb)

    def _open_ar_dialog(self, view=None):
        """自動更新ダイアログを開く（スレッド・カタログ両対応）"""
        init_entry = None

        # ── スレッドビューの場合 ──────────────────────────────────────────
        if view and hasattr(view, '_thread') and view._thread:
            th = view._thread
            init_entry = AutoRefreshEntry(
                no=th.no,
                url=th.url or "",
                title=th.title or f"No.{th.no}",
                board_name=(th.board.name if th.board else ""),
                max_saved=(th.board.max_saved if th.board else 0),
            )
        # ── カタログビューの場合 ──────────────────────────────────────────
        elif view and hasattr(view, '_board') and view._board and not hasattr(view, '_thread'):
            board = view._board
            cat_url = board.base_url + "futaba.php?mode=cat"
            init_entry = AutoRefreshEntry(
                no=0,
                url=cat_url,
                title=f"カタログ - {board.name}",
                board_name=board.name,
                is_catalog=True,
                board_url=board.base_url,
            )

        # ── ダイアログの有効性チェック ──────────────────────────────────
        dlg_alive = False
        if self._ar_dlg is not None:
            try:
                dlg_alive = self._ar_dlg.isVisible()
            except RuntimeError:
                self._ar_dlg = None

        if not dlg_alive:
            self._ar_dlg = AutoRefreshDialog(
                self._ar_mgr, self, init_entry=init_entry, init_view=view,
                settings=self._settings)
            self._ar_dlg.finished.connect(
                lambda _=None: setattr(self, '_ar_dlg', None))
            self._ar_dlg.show()
            self._ar_dlg.raise_()
            self._ar_dlg.activateWindow()
        else:
            if init_entry:
                self._ar_dlg.set_entry(init_entry, view)
            # 最小化されていれば元に戻す
            from PySide6.QtCore import Qt as _Qt
            ws = self._ar_dlg.windowState()
            if ws & _Qt.WindowState.WindowMinimized:
                self._ar_dlg.setWindowState(ws & ~_Qt.WindowState.WindowMinimized)
            self._ar_dlg.show()
            self._ar_dlg.raise_()
            self._ar_dlg.activateWindow()
            if init_entry:
                self._ar_dlg._tabs.setCurrentIndex(1)

    def _connect_auto_add_to_ar(self, view, board):
        """板設定「自動更新に自動登録」: 読めたら自動更新に追加する。

        最初の取得がサーバーの一時エラー(5xx)で終わった時も登録しておく。
        読めた時にしか登録しなかったため、逆NGが開いた直後の 502 などで
        一度も読めなかったスレは、自動更新にも入らず放っておかれていた。
        登録しておけば自動更新が取り直す（読めるまでは短い間隔で）。"""
        _bs = get_board_settings(board.base_url)
        if not getattr(_bs, 'auto_add_to_ar', False):
            return
        view.thread_loaded.connect(
            lambda _no, _cnt, _v=view, _b=board:
            self._auto_add_to_ar(_v, _b))
        view.first_load_failed.connect(
            lambda _err, _v=view, _b=board:
            self._auto_add_to_ar(_v, _b, after_failure=True))

    def _auto_add_to_ar(self, view, board, after_failure: bool = False):
        """スレを開いた時に自動的に自動更新に追加する。
        after_failure: 一度も読めないまま取得に失敗した時の呼び出し
        （サーバーの一時エラーなら登録し、すぐ取り直させる）"""
        if not view._thread:
            return
        th  = view._thread
        url = th.url or ""
        if not url:
            return   # URL 未確定
        if self._ar_mgr.has_url(url):
            # 読めないうちに登録した分は、読めた時に題名を入れ直す
            # （登録した時は「No.xxx - 板名」の仮の題名しか無い）
            _e = self._ar_mgr.find_by_url(url)
            if (_e is not None and getattr(_e, "_title_pending", False)
                    and not after_failure and not th.error and th.title):
                _e.title = th.title
                _e._title_pending = False
            return   # 既に登録済み

        # スレが落ちている・1000レス到達の場合は追加しない（サイレント）
        # view._is_dead も見る。手元のモデルから描き直しただけの時に
        # 「読み込めた」扱いでここへ来ると、落ちたスレの自動更新が復活して
        # しまうため（タブ切替でのNG再描画で起きていた）。
        # エラーは、読めないまま失敗した時のサーバーの一時エラー(5xx)だけ通す
        # （404=スレが無い・接続エラーは今まで通り登録しない）。
        _temp_fail = after_failure and is_temporary_server_error(th.error)
        if ((th.error and not _temp_fail) or getattr(th, 'is_full', False)
                or getattr(view, '_is_dead', False)):
            return

        # デフォルト設定 or 最後に使った設定から adaptive_intervals を構築
        from futaba2b_models import AR_ADAPTIVE_DEFAULTS
        adaptive  = [dict(r) for r in AR_ADAPTIVE_DEFAULTS]
        _bs = get_board_settings(board.base_url) if board else None
        if _bs and _bs.ar_use_default_thread:
            vals = list(_bs.ar_default_thread_intervals or [3600, 1800, 600, 120, 60, 30])
            chks = list(_bs.ar_default_thread_checks    or [False]*5)
        else:
            vals = list(getattr(self._settings, "ar_last_intervals", [3600, 1800, 600, 120, 60, 30]))
            chks = list(getattr(self._settings, "ar_last_checks",    [False]*5))
        for i, rule in enumerate(adaptive):
            if i < len(vals):
                # v0.8.078以降は秒単位で統一。interval_min が残っていると
                # _compute_interval_sec がデフォルトの interval_sec を優先して
                # ユーザー設定値が無視されるため、必ず interval_sec に書き込む
                rule["interval_sec"] = max(1, int(vals[i]))
                rule.pop("interval_min", None)
            if i == 0:
                rule["enabled"] = True
            elif (i - 1) < len(chks):
                rule["enabled"] = chks[i - 1]

        # 実際の残り件数%でカウントダウン初期値を決定
        # max_saved はスレHTMLの「保存数はN件」由来だが、稀に拾えず0になる。
        # その場合は板別キャッシュ(カタログ取得で学習)→板設定の順でフォールバック。
        board_url = url.rsplit("/res/", 1)[0] + "/" if "/res/" in url else ""
        max_saved = th.board.max_saved if (th.board and th.board.max_saved) else 0
        if max_saved <= 0 and board_url:
            max_saved = self._settings.max_saved_by_board.get(board_url, 0)
        if max_saved <= 0 and board:
            max_saved = getattr(board, 'max_saved', 0) or 0
        pct       = 100.0
        if max_saved > 0 and board_url:
            o = self._settings.global_max_no_by_board.get(board_url, 0)
            if o > 0:
                remaining = th.no + max_saved - o
                pct       = max(0.0, remaining / max_saved * 100)

        interval_sec = _compute_interval_sec(adaptive, pct)

        entry = AutoRefreshEntry(
            no           = th.no,
            url          = url,
            title        = th.title or f"No.{th.no}",
            board_name   = (th.board.name if th.board else board.name),
            interval_sec = interval_sec,
            max_saved    = max_saved,
            adaptive_intervals = adaptive,
        )
        if _temp_fail:
            # 読めるまでは短い間隔で取り直す（自動更新の _do_refresh が
            # 読めていないタブを見分けて、開いた時と同じ読み込みをやり直させる）
            entry._title_pending = True
            self._ar_mgr.add(entry, view, first_in=AR_FIRST_LOAD_RETRY_SEC)
            self._st_log.setText(
                f"自動更新に追加: No.{th.no}  読めなかったので "
                f"{AR_FIRST_LOAD_RETRY_SEC}秒後に取り直します（{th.error}）")
            return
        self._ar_mgr.add(entry, view)
        _disp = (f"{interval_sec}秒" if interval_sec < 60
                 else f"{interval_sec // 60}分")
        self._st_log.setText(
            f"自動更新に追加: No.{th.no}  間隔 {_disp}")

    def _auto_add_catalog_to_ar(self, cat_view, board: "BoardInfo"):
        """カタログを開いたとき自動的に自動更新に追加する。
        板設定「カタログを開いたとき自動的に自動更新に追加する」が OFF なら何もしない。
        カタログを作る所（_show_board_catalog / _ensure_catalog_exists）は両方ここを呼ぶ
        （履歴から開いた時・「カタログを開く」の時だけ設定が効いていなかった）。"""
        if not board:
            return
        if not getattr(get_board_settings(board.base_url), 'auto_add_catalog_to_ar', False):
            return
        cat_url = board.base_url + "futaba.php?mode=cat"
        if self._ar_mgr.has_url(cat_url):
            return  # 既に登録済み

        from futaba2b_models import AR_ADAPTIVE_DEFAULTS
        # カタログ用デフォルト間隔を使う（板ごとの設定から取得）
        # v0.8.078以降、設定値は秒単位（×60は不要）
        _bs = get_board_settings(board.base_url)
        if _bs.ar_use_default_catalog:
            ivals = list(_bs.ar_default_catalog_intervals or [600])
            interval_sec = max(1, int(ivals[0] if ivals else 600))
        else:
            # OFF = 最後にカタログへ設定した間隔を引き継ぐ。
            # 以前はスレ用の ar_last_intervals[0] を見ていたため、スレを
            # 1分に設定するとカタログまで1分になっていた。
            interval_sec = max(1, int(
                getattr(self._settings, 'ar_last_catalog_interval', 600) or 600))

        adaptive = [dict(r) for r in AR_ADAPTIVE_DEFAULTS]
        # カタログはpct=100の1行のみ使用。interval_secを実際の間隔に合わせる
        for r in adaptive:
            if r.get("pct") == 100:
                r["interval_sec"] = interval_sec
                r.pop("interval_min", None)
                break

        entry = AutoRefreshEntry(
            no=0,
            url=cat_url,
            title=f"カタログ - {board.name}",
            board_name=board.name,
            interval_sec=interval_sec,
            is_catalog=True,
            board_url=board.base_url,
            adaptive_intervals=adaptive,
        )
        self._ar_mgr.add(entry, cat_view)
        _disp = (f"{interval_sec}秒" if interval_sec < 60
                 else f"{interval_sec // 60}分")
        self._st_log.setText(
            f"カタログを自動更新に追加: "
            f"{self._board_display_name(board.name, board.url)}  間隔 {_disp}")

    def _open_reverse_ng_thread(self, url: str, mode: int, background: bool):
        """逆NGがスレを開く。この時に作ったタブにだけ「逆NGが開いた」印を付ける。

        落ちたスレの自動クローズは、逆NGが開いたタブなら設定に関係なく閉じ、
        「開いた時点で落ちていたスレは閉じない」守りも飛ばす。以前はそれを
        「逆NGで開いた」記録（URL・永続）で判定していたため、後からスレッド履歴などで
        自分で開いたスレまで、落ちていると開いた途端に閉じていた。
        開いたタブそのものに印を付けて区別する。もう開いているタブには付けない。"""
        before = {id(v) for v in self._all_thread_views()}
        if background:
            self._open_thread_url_bg_mode(url, mode)
        else:
            self._open_thread_url_mode(url, mode)
        for v in self._all_thread_views():
            if id(v) not in before:
                v._opened_by_reverse_ng = True

    def _all_thread_views(self) -> list:
        """開いているスレタブすべて（全部の板から）"""
        out = []
        for ti in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(ti)
            if not isinstance(pane, BoardPane):
                continue
            for i in range(pane._tabs.count()):
                w = pane._tabs.widget(i)
                if isinstance(w, ThreadView):
                    out.append(w)
        return out

    def _open_thread_url_mode(self, url: str, mode: int):
        """スレをアクティブで開き、読込後に表示モードを切り替える"""
        _mode_map = {0: '', 1: 'image', 2: 'quote'}
        _open_mode = _mode_map.get(mode, '')
        m = re.search(r"(https?://[^/]+/[^/]+/).*?res/(\d+)", url)
        if not m: return
        base = m.group(1); no = int(m.group(2))
        board = None
        import futaba2b_aimg as _aimg
        if _aimg.is_aimg_url(url):
            # あいもげの板はふたばの形では切り出せない（https://nijiurachan.net/b/ になる）
            board, _ = self._bg_board_for_url(url)
        for i in range(self._outer_tabs.count()):
            if board is not None:
                break
            w = self._outer_tabs.widget(i)
            if isinstance(w, BoardPane) and url.startswith(w._board.base_url):
                board = w._board; break
        if not board:
            board = BoardInfo(name="", url=base + "futaba.htm")
        inner = self._pane_for_thread(board, no)
        for i in range(inner.count()):
            w = inner.widget(i)
            if self._same_thread(w, inner, board, no):
                self._select_tab_no_reload(inner, i); w.reload_thread(); return
        from futaba2b_app_qt import ThreadView as _TV
        view = _TV(self._fetcher, self._settings, inner)
        view._from_restore = bool(getattr(self, "_restoring_tabs", False))
        view.open_reply_window.connect(
            lambda qno, qt, b=board, n=no: self._open_reply(b, n, qno, qt))
        view.open_image_tab.connect(self._open_image_tab)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        view.open_thread_url_requested.connect(self._hosted(inner, self._open_thread_url))
        view.status_info.connect(self._on_thread_status)
        def _on_img_list_updated_m(img_list, _inner=inner, _sv=view):
            for i in range(_inner.count()):
                w = _inner.widget(i)
                if isinstance(w, ImageTabView) and w._src_thread_view is _sv:
                    w.update_img_list(img_list)
            self._update_image_window_img_list(_sv, img_list)
        view.img_list_updated.connect(_on_img_list_updated_m)
        idx = inner.addTab(view, f"No.{no}"); inner.setCurrentIndex(idx)
        self._refresh_tab_pane()
        view.thread_loaded.connect(
            lambda no2, cnt, _inner=inner, _view=view:
            self._update_thread_badge(_inner, _view, no2, cnt))
        view.bg_new_arrival.connect(
            lambda no2, cnt, _inner=inner, _view=view:
            self._update_thread_badge(_inner, _view, no2, cnt))
        def _set_err_m(msg, _inner=inner, _view=view):
            idx2 = _inner.indexOf(_view)
            if idx2 < 0: return
            tb = _inner.tabBar()
            if hasattr(tb, "_tab_colors"):
                tb._tab_colors[idx2] = WrapTabBar.c_error()
                tb.update()
        view.thread_error.connect(_set_err_m)
        def _clear_err_m(_inner=inner, _view=view):
            idx2 = _inner.indexOf(_view)
            if idx2 < 0: return
            tb = _inner.tabBar()
            if hasattr(tb, "_tab_colors"):
                cur = tb._tab_colors.get(idx2)
                if cur is not None and cur == WrapTabBar.c_error():
                    del tb._tab_colors[idx2]
                    tb._refresh_base_color(idx2)
                    tb.update()
        view.thread_recovered.connect(_clear_err_m)
        view.thread_dead.connect(
            lambda url, _v=view: self._on_thread_dead(url, _v))
        view.scroll_count_updated.connect(self._on_scroll_count_updated)
        view.auto_refresh_requested.connect(
            lambda v=view: self._open_ar_dialog(v))
        view.close_requested.connect(
            lambda _v=view, _inner=inner: self._close_ng_thread(_v, _inner))
        view.unread_state_changed.connect(
            lambda has, _inner=inner, _view=view: self._on_unread_state(_inner, _view, has))
        # ── 板設定の自動更新自動登録チェック ─────────────────────────────
        self._connect_auto_add_to_ar(view, board)
        def _update_mode():
            if view._thread and view._thread.title:
                t = view._thread.title.rsplit(" - ", 1)[0]
                new_title = t[:20] + ("…" if len(t) > 20 else "")
                _pin_safe_set(inner, view, new_title)
                self._settings.add_history(board.name, no, self._history_title(view._thread), board.url)
                self._save_settings_soon(); self._hist_pane.refresh()
            if view._thread:
                op_thumb = (view._thread.res_list[0].thumb_url
                            if view._thread.res_list else "")
                if op_thumb:
                    def _load_icon_m(url=op_thumb, _inner=inner, _view=view):
                        try:
                            data = self._fetcher.fetch_image_bytes(url)
                        except Exception:
                            data = None
                        if data:
                            self._tab_icon_signal.emit(_inner, _view, data)
                        # 取得済みのサムネを履歴用に保管（追加の通信なし）
                        self._fetcher.save_history_thumb(
                            board.base_url + f"res/{no}.htm", url, data)
                    threading.Thread(target=_load_icon_m, daemon=True).start()
            self._refresh_tab_pane()
        view.thread_loaded.connect(lambda _n, _c: _update_mode())
        view.load_thread(board, no, open_mode=_open_mode)

    def _bg_board_for_url(self, url: str):
        """裏で開くスレの板。(板, 板のタブが無くても開いてよいか)。分からなければ (None, False)。

        あいもげの板は「板名＋本当の板の URL」で作る（以前はふたばの形で切り出していたので
        https://nijiurachan.net/b/ になり、板と合わずに何も開かなかった）。あいもげの板は
        板のタブが無くても開く（総合（全板）から開く時は _thread_host で総合の板の中へ）"""
        import futaba2b_aimg as _aimg
        board = self._find_board_by_url(url)
        if _aimg.is_aimg_url(url):
            if not board:
                _sl = _aimg.slug_of(url)
                board = BoardInfo(name=_aimg.board_name(_sl), url=_aimg.board_url(_sl))
            return board, True
        if not board:
            m = re.match(r"(https?://[^/]+/[^/]+/)", url)
            if not m:
                return None, False
            board = BoardInfo(name="", url=m.group(1))
        return board, False

    def _open_thread_url_bg(self, url: str, target_res: int = 0):
        """スレをバックグラウンドタブで開く (現在タブを切り替えない)
        target_res: 読み終わったらそのレスの位置にしておく（0=しない）"""
        board, _may_create = self._bg_board_for_url(url)
        if not board:
            return
        # 板タブが現在 _outer_tabs に存在しない場合は開かない（あいもげは除く）
        _board_open = any(
            isinstance(self._outer_tabs.widget(i), BoardPane)
            and self._outer_tabs.widget(i)._board.url == board.url
            for i in range(self._outer_tabs.count())
        )
        if not _board_open and not _may_create: return
        m = re.search(r"/res/(\d+)", url)
        if not m: return
        no = int(m.group(1))
        _bg_mode_idx = getattr(self._settings, 'thread_open_bg_mode', 0)
        self._open_thread_url_bg_mode(url, _bg_mode_idx, target_res=target_res)

    def _open_thread_url_bg_mode(self, url: str, mode: int, target_res: int = 0):
        """スレをBGで開き、読込後に表示モードを切り替える"""
        _mode_map = {0: '', 1: 'image', 2: 'quote'}
        _open_mode = _mode_map.get(mode, '')
        board, _may_create = self._bg_board_for_url(url)
        if not board:
            return
        _board_open = any(
            isinstance(self._outer_tabs.widget(i), BoardPane)
            and self._outer_tabs.widget(i)._board.url == board.url
            for i in range(self._outer_tabs.count())
        )
        if not _board_open and not _may_create: return
        m = re.search(r"/res/(\d+)", url)
        if not m: return
        no = int(m.group(1))
        pane = self._pane_for_thread(board, no, activate=False)
        for i in range(pane.count()):
            w = pane.widget(i)
            if self._same_thread(w, pane, board, no):
                return
        view = ThreadView(self._fetcher, self._settings, pane)
        view._from_restore = bool(getattr(self, "_restoring_tabs", False))
        view.open_reply_window.connect(
            lambda qno, qt, b=board, n=no: self._open_reply(b, n, qno, qt))
        view.open_image_tab.connect(self._open_image_tab)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        view.open_thread_url_requested.connect(self._hosted(pane, self._open_thread_url))
        view.status_info.connect(self._on_thread_status)
        def _on_img_list_updated_bg(img_list, _p=pane, _sv=view):
            for i in range(_p.count()):
                w = _p.widget(i)
                if isinstance(w, ImageTabView) and w._src_thread_view is _sv:
                    w.update_img_list(img_list)
            self._update_image_window_img_list(_sv, img_list)
        view.img_list_updated.connect(_on_img_list_updated_bg)
        view.thread_loaded.connect(
            lambda n2, cnt, _p=pane, _v=view:
            self._update_thread_badge(_p, _v, n2, cnt))
        view.bg_new_arrival.connect(
            lambda n2, cnt, _p=pane, _v=view:
            self._update_thread_badge(_p, _v, n2, cnt))
        def _set_err_bg(msg, _p=pane, _v=view):
            idx2 = _p.indexOf(_v)
            if idx2 < 0: return
            tb = _p.tabBar()
            if hasattr(tb, "_tab_colors"):
                tb._tab_colors[idx2] = WrapTabBar.c_error()
                tb.update()
        view.thread_error.connect(_set_err_bg)
        def _clear_err_bg(_p=pane, _v=view):
            idx2 = _p.indexOf(_v)
            if idx2 < 0: return
            tb = _p.tabBar()
            if hasattr(tb, "_tab_colors"):
                cur = tb._tab_colors.get(idx2)
                if cur is not None and cur == WrapTabBar.c_error():
                    del tb._tab_colors[idx2]
                    tb._refresh_base_color(idx2)
                    tb.update()
        view.thread_recovered.connect(_clear_err_bg)
        view.thread_dead.connect(
            lambda url, _v=view: self._on_thread_dead(url, _v))
        view.scroll_count_updated.connect(self._on_scroll_count_updated)
        view.auto_refresh_requested.connect(
            lambda v=view: self._open_ar_dialog(v))
        view.close_requested.connect(
            lambda _v=view, _p=pane: self._close_ng_thread(_v, _p))
        view.unread_state_changed.connect(
            lambda has, _p=pane, _view=view: self._on_unread_state(_p, _view, has))
        # ── 板設定の自動更新自動登録チェック ─────────────────────────────
        self._connect_auto_add_to_ar(view, board)
        _cur = pane.currentIndex()
        pane.addTab(view, f"No.{no}")
        pane.setCurrentIndex(_cur)
        def _bg_update():
            if view._thread and view._thread.title:
                t = view._thread.title.rsplit(" - ", 1)[0]
                new_title = t[:20] + ("…" if len(t) > 20 else "")
                _pin_safe_set(pane, view, new_title)
                self._settings.add_history(board.name, no, self._history_title(view._thread), board.url)
                self._save_settings_soon(); self._hist_pane.refresh()
            if view._thread:
                op_thumb = (view._thread.res_list[0].thumb_url
                            if view._thread.res_list else "")
                if op_thumb:
                    def _load_icon_bg(url=op_thumb, _pane=pane, _view=view):
                        try:
                            data = self._fetcher.fetch_image_bytes(url)
                        except Exception:
                            data = None
                        if data:
                            self._tab_icon_signal.emit(_pane, _view, data)
                        # 取得済みのサムネを履歴用に保管（追加の通信なし）
                        self._fetcher.save_history_thumb(
                            board.base_url + f"res/{no}.htm", url, data)
                    threading.Thread(target=_load_icon_bg, daemon=True).start()
            self._refresh_tab_pane()
        view.thread_loaded.connect(lambda _n, _c: _bg_update())
        if target_res:
            # 裏で開いたタブも、見に行った時点でそのレスの位置にしておく
            view._jump_res = int(target_res)
            view._pending_anchor = (str(int(target_res)), 0)
        view.load_thread(board, no, open_mode=_open_mode)

    def _open_from_history(self, h: dict):
        no        = h.get("no", 0)
        board_url = h.get("url", "")
        board_nm  = h.get("board", "")
        if no and board_url:
            board = BoardInfo(name=board_nm, url=board_url)
            self._ensure_catalog_exists(board)  # 板タブ+カタログを確保
            self._open_thread(board, no)
        elif no:
            inner = self._active_inner()
            board = inner._board if inner else self._current_board
            if board:
                self._open_thread(board, no)
            else:
                self._st_log.setText("履歴に板情報がありません (再ログインして再試行)")

    def _broadcast_error_band(self, pane, text: str):
        """カタログの通信エラー赤帯を、同じ板ペインのスレタブ（返信/画像/引用モード）へ伝播する。"""
        try:
            for i in range(pane.count()):
                w = pane.widget(i)
                if isinstance(w, ThreadView):
                    if text:
                        w._inject_error_band(text)
                    else:
                        w._clear_error_band()
        except Exception:
            pass

    def _ensure_catalog_exists(self, board: BoardInfo):
        """板タブを作成し、カタログタブがなければ追加する。
        左右に分ける設定の時は、作ったカタログを横の枠へ移す。"""
        pane = self._get_or_create_board_tab(board)
        if pane is None:
            return
        # 左右に分けている板ではカタログはタブに居ない。二重に作らないよう、
        # 横に出ている分も含めて探す（catalog_view がどちらも見てくれる）
        if pane.catalog_view() is not None:
            return
        for i in range(pane.count()):
            if isinstance(pane.widget(i), CatalogView): return
        cat = CatalogView(self._fetcher, self._settings, pane)
        self._connect_catalog_view(cat, pane)
        pane.insertTab(0, cat, "カタログ")
        _cat_ico = self._catalog_icon()
        if not _cat_ico.isNull():
            pane._wrap_bar.setTabIcon(0, _cat_ico)
        # 左右に分ける設定なら、作ったカタログを横の枠へ移す
        _split = getattr(self._settings, "board_split_mode", "")
        if _split:
            pane.apply_split_mode(_split)
        # カタログを開いたとき自動更新に自動追加（板設定から判断。_show_board_catalog と同じ）
        self._auto_add_catalog_to_ar(cat, board)
        if True:  # 板を開いたとき常に自動取得
            cat.load(board)

    def _focus_board_search(self):
        """ツールバーの板内検索欄へフォーカスを移す（メニューから）"""
        self._bsearch.setFocus()
        self._bsearch.selectAll()

    def _on_board_search_enter(self):
        """ツールバーの板内検索欄で Enter。今の板を検索して結果タブに出す。"""
        kw = self._bsearch.text().strip()
        if not kw:
            return
        self._open_board_search(None, kw)

    def _open_board_search(self, board: "BoardInfo | None" = None, keyword: str = ""):
        """板内検索タブ（ふたばの検索モード）を開く。

        タブの「＋新しいタブ」で何枚でも増やせる。増えている時は、今見ている
        検索タブを使う。どれか1枚を決め打ちで使うと、残しておいた別のタブの
        結果を勝手に置き換えてしまう。"""
        inner = self._active_inner()
        board = board or (inner._board if inner else self._current_board)
        if not board:
            self._st_log.setText("先に板を開いてください")
            return
        pane = self._get_or_create_board_tab(board)
        _cur = pane.currentWidget()
        view = _cur if isinstance(_cur, BoardSearchView) else None
        if view is None:
            for i in range(pane.count()):
                w = pane.widget(i)
                if isinstance(w, BoardSearchView):
                    view = w
                    break
        if view is None:
            view = self._new_board_search_view(pane, board)
        pane.setCurrentIndex(pane.indexOf(view))
        view.set_board(board)
        if keyword:
            view.search(board, keyword)
        else:
            view.focus_input()

    def _on_del_queue_changed(self, n: int):
        """削除依頼の送信待ち件数をステータスバーの右端に出す（0なら消す）"""
        try:
            self._st_delq.setText(f"削除依頼 待ち {n}件" if n else "")
        except RuntimeError:
            pass

    def _on_del_queue_finished(self, ok, msg, url, no, kind):
        """行列の結果を、それを積んだ板ペインへ配る（タブの右クリック由来）"""
        for i in range(self._outer_tabs.count()):
            w = self._outer_tabs.widget(i)
            if isinstance(w, BoardPane):
                try:
                    w.on_del_queue_finished(ok, msg, url, no, kind)
                except Exception:
                    pass

    def _new_board_search_view(self, pane, board, at: int = -1):
        """板内検索タブを1枚作って板ペインに足す（配線はここに集約）。
        新規に開く時と、前回のタブを戻す時の両方から呼ぶ。
        at に位置を渡すとそこへ差し込む（「＋新しいタブ」を隣に出すため）。"""
        view = BoardSearchView(self._fetcher, self._settings, pane)
        view.set_board(board)
        view.set_del_queue(self._del_queue)
        view.thread_open.connect(self._hosted(pane, self._open_thread_url))
        view.thread_open_bg.connect(self._hosted(pane, self._open_thread_url_bg))
        view.thread_open_at.connect(self._hosted(pane, self._open_thread_url_at))
        view.thread_open_at_bg.connect(self._hosted(
            pane, lambda u, n: self._open_thread_url_bg(u, n)))
        view.status_info.connect(self._on_thread_status)
        view.title_changed.connect(
            lambda t, _p=pane, _v=view: self._set_search_tab_text(_p, _v, t))
        view.new_tab_requested.connect(
            lambda _v, kw, _p=pane, _b=board: self._on_search_new_tab(_p, _b, _v, kw))
        if 0 <= at <= pane.count():
            pane.insertTab(at, view, "板内検索")
        else:
            pane.addTab(view, "板内検索")
        return view

    def _on_search_new_tab(self, pane, board, src_view, keyword: str):
        """板内検索タブの「＋新しいタブ」。今の結果を残したまま、もう1枚開く。

        検索語は引き継いで全選択しておく。同じ語をもう一度引きたい事も、
        少しだけ変えて引き直したい事もあるので、引くかどうかは打つ人に任せる。"""
        _i = pane.indexOf(src_view)
        view = self._new_board_search_view(pane, board,
                                           at=(_i + 1 if _i >= 0 else -1))
        # 検索先（ふたば／手元のキャッシュ）も引き継ぐ。語だけ引き継いで
        # 検索先が戻ると、同じつもりで引いて違う結果が出る
        try:
            _st = dict(src_view.save_state())
        except Exception:
            _st = {}
        if keyword:
            _st["keyword"] = keyword
        view.restore_state(_st)
        pane.setCurrentIndex(pane.indexOf(view))
        self._set_search_tab_text(pane, view, view.tab_label())
        view.focus_input()

    @staticmethod
    def _set_search_tab_text(pane, view, text: str):
        """板内検索タブの見出しを検索語に合わせる（閉じられていたら何もしない）"""
        try:
            idx = pane.indexOf(view)
            if idx >= 0:
                pane.setTabText(idx, text)
        except RuntimeError:
            pass

    # ── タブ操作 ─────────────────────────────────────────────────────────────

    def _update_placeholder_visibility(self):
        """板タブが1枚もなければ 2BP プレースホルダを表示"""  
        has_board = any(isinstance(self._outer_tabs.widget(i), BoardPane)
                        for i in range(self._outer_tabs.count()))
        if not has_board and self._ph_idx < 0:
            self._ph_idx = self._outer_tabs.addTab(self._ph_widget, "2BP")
            self._outer_tabs.tabBar().setTabButton(
                self._ph_idx, self._outer_tabs.tabBar().ButtonPosition.RightSide, None)
            self._outer_tabs.setCurrentIndex(self._ph_idx)
        elif has_board and self._ph_idx >= 0:
            self._outer_tabs.removeTab(self._ph_idx)
            self._ph_idx = -1
        # 板タブが存在したらウェルカムタブも削除
        if has_board and self._welcome_idx >= 0:
            # removeTab すると後ろのインデックスがずれるので widget で検索
            for i in range(self._outer_tabs.count()):
                if self._outer_tabs.tabText(i).strip() == "2BP":
                    self._outer_tabs.removeTab(i)
                    self._welcome_idx = -1
                    break

    def _find_board_by_url(self, url: str) -> "BoardInfo | None":
        """URL から BoardInfo を探す (開いている板タブ → 設定保存板の順)"""
        for i in range(self._outer_tabs.count()):
            w = self._outer_tabs.widget(i)
            if isinstance(w, BoardPane) and url.startswith(w._board.base_url):
                return w._board
        for b in getattr(self._settings, "boards", []):
            try:
                base = b.url.rsplit("/futaba.htm", 1)[0].rstrip("/") + "/"
                if url.startswith(base):
                    return b
            except Exception:
                pass
        return None

    def _set_image_src_view(self, view, inner):
        """画像タブに「開いた元のタブ」を覚えさせる。

        閉じた時にそこへ戻るため、および img_list の更新追跡に使う。
        ・スレでもカタログでも覚える（カタログから開いた画像も戻れるように）
        ・画像タブから開いた時は、その画像タブが覚えている元のタブを引き継ぐ
          （前へ/次へや中クリックで画像を渡り歩いても元のタブへ戻れる）
        参照する側は ThreadView かどうかを都度確かめている。"""
        src = inner.currentWidget() if inner is not None else None
        if isinstance(src, ImageTabView):
            view._src_thread_view = getattr(src, "_src_thread_view", None)
        elif isinstance(src, (ThreadView, CatalogView)):
            view._src_thread_view = src

    def _active_inner(self) -> "BoardPane | None":
        w = self._outer_tabs.currentWidget()
        return w if isinstance(w, BoardPane) else None

    def _freeze_watch_pages(self) -> list:
        """固まった時の記録用: いま見えているスレ・カタログの表示 [(名前, page)]。
        左右に分けている時は横のカタログも"""
        out = []
        pane = self._active_inner()
        if pane is None:
            return out
        try:
            ws = [pane._tabs.currentWidget(), getattr(pane, "_split_cat", None)]
        except RuntimeError:
            return out
        for w in ws:
            try:
                if isinstance(w, ThreadView):
                    label = f"スレ No.{w._thread_no}"
                elif isinstance(w, CatalogView):
                    label = f"カタログ {getattr(getattr(w, '_board', None), 'name', '')}"
                else:
                    continue
                if not w.isVisible():
                    continue
                v = getattr(w, "_view", None)
                page = v.page() if v is not None else None
                if page is not None:
                    out.append((label, page))
            except RuntimeError:
                continue
        return out

    def _close_outer_tab(self, idx: int):
        w = self._outer_tabs.widget(idx)
        # 2BPタブ（板が1枚も無い時の案内）は閉じさせない。閉じられると
        # 「板ツリーから板を～」の案内ごと消えて、次に何をすればいいのか
        # 分からなくなる。板を開けば _update_placeholder_visibility が外す。
        if w is self._ph_widget:
            return
        if not isinstance(w, BoardPane):
            return

        # 履歴から戻り先を決定
        target = -1
        while self._outer_tab_history:
            h = self._outer_tab_history.pop()
            if h == idx:
                continue
            target = h if h < idx else h - 1
            break

        # 板タブごと閉じた時も、中のスレのタブは閉じた事になる。「最近閉じたタブ」
        # には積まない（板が無いと開き直せないので従来どおり）が、スレッド履歴の
        # 「最後に閉じた時間」は付ける
        self._mark_pane_threads_closed(w)
        self._outer_tabs.removeTab(idx)
        self._dispose_pane(w)

        # 履歴内の残りインデックスを補正
        self._outer_tab_history = [
            (h if h < idx else h - 1)
            for h in self._outer_tab_history if h != idx
        ]

        if target >= 0 and target < self._outer_tabs.count():
            self._outer_tabs.setCurrentIndex(target)
        self._update_placeholder_visibility()

    def _dispose_pane(self, pane):
        """板ペイン（BoardPane）をUIスレッドで確実に破棄する。
        内側の各ビューの cleanup()（profile遅延削除等）を先に実行し、
        ペイン自体は deleteLater で子ごとメインスレッド破棄に委ねる。
        参照切れペインを循環GCがBGスレッドで回収すると
        QtWebEngineが非GUIスレッドで破壊されクラッシュするため。"""
        if pane is None or not isinstance(pane, BoardPane):
            return
        try:
            tabs = pane._tabs
            _views = [tabs.widget(i) for i in range(tabs.count())]
            # 左右に分けている板では、カタログはタブに居ないので別に足す
            _sc = getattr(pane, "_split_cat", None)
            if _sc is not None:
                _views.append(_sc)
            for w in _views:
                # 自動更新から先に解除する。板タブごと閉じる経路は個別タブの
                # tab_closing を通らないため、解除しないと破棄済みビューが
                # 自動更新に残り、次の更新でスレ/カタログを触ってクラッシュする。
                try:
                    self._ar_mgr.remove_by_view(w)
                except Exception:
                    pass
                try:
                    if hasattr(w, 'cleanup'):
                        w.cleanup()
                except Exception:
                    pass
        except Exception:
            pass
        try:
            pane.deleteLater()
        except Exception:
            pass
        _schedule_gc()   # 板タブ破棄後に遅延GCで回収

    def _on_scroll_count_updated(self, remaining: int):
        """末尾スクロール残回数をステータスバーに表示"""
        if remaining > 0:
            self._st_scroll.setText(f"↓あと{remaining}回で更新")
        else:
            self._st_scroll.setText("")

    # ── スレ落ち監視 ─────────────────────────────────────────────────────────

    def _on_thread_dead(self, url: str, view):
        """スレ落ち・1000レス検出: 自動更新から削除 + ステータスに表示 + 自動保存 + 自動クローズ"""
        # スレ落ち確定 → このタブの隔離(オレンジ)基底色を即解除する。
        # （json∖cat に落ちたスレが残っている間、次のカタログ更新を待たずに反映）
        self._clear_dead_tab_quar(view)
        thread = (getattr(view, "_last_valid_thread", None)
                  or getattr(view, "_thread", None))
        is_full = bool(thread and getattr(thread, "is_full", False))
        reason = "1000レス到達" if is_full else "スレ落ち"
        # AR削除は url の有無にかかわらず view 基準で必ず実行する。
        # 404キャッシュフォールバック等で thread.url が空文字になる場合があり、
        # `if url:` の旧ガードだと remove_by_url が呼ばれず AR エントリが
        # 残り続け、毎ティック thread_dead が再発火→下の自動クローズが
        # 何度もスケジュールされてしまう（→後述のRuntimeError連発の原因）。
        self._ar_mgr.remove_by_view(view)
        if url:
            self._ar_mgr.remove_by_url(url)
            self._st_log.setText(f"{reason} → 自動更新から削除: {url}")

        # ── 自動保存 ──────────────────────────────────────────────────────
        s = self._settings
        # 1000レス到達時は log_auto_save_full がONのときのみ保存
        _should_save = (getattr(s, "log_auto_save", False)
                        and (not is_full or getattr(s, "log_auto_save_full", False)))
        if _should_save:
            # 二重保存防止（同一URLが既に保存済みならスキップ）
            if url and url in self._auto_save_done:
                return  # 既に保存済み
            else:
                if url:
                    self._auto_save_done.add(url)
                # is_full時は view._thread が有効なスレッドを持っている
                if not thread or not thread.res_list:
                    self._st_log.setText(f"{reason}自動保存: 保存データなし（未読み込み）")
                else:
                    fmts = []
                    if getattr(s, "log_auto_save_html", True): fmts.append("html")
                    if getattr(s, "log_auto_save_mht",  True): fmts.append("mht")
                    if getattr(s, "log_auto_save_zip",  True): fmts.append("zip")
                    if fmts:
                        save_dir = self._log_save_dir()
                        # 保存済みの形式は、原本の取り直しも組み立てもしない。
                        # 全部保存済みなら何もしない（落ちたスレを開き直すたびに
                        # 取りに行っていた）
                        todo = []; skipped = []
                        for fmt in fmts:
                            path = os.path.join(save_dir, self._log_filename(thread, fmt))
                            if os.path.exists(path):
                                skipped.append(os.path.basename(path))
                            else:
                                todo.append((fmt, path))
                        if not todo:
                            self._st_log.setText(
                                f"{reason}自動保存: スキップ（保存済み: {', '.join(skipped)}）")
                        else:
                            # 原本htmの取り直し（ふたばへの通信）と組み立ては裏で行う。
                            # 以前は画面の側で取り直していたため、ふたばの返事が遅いと
                            # 返事が来るまで（最大60秒・やり直し込みでその数倍）2BP
                            # 全体が固まっていた。スレ落ちは自動更新の時に見つかるので、
                            # ちょうどタブを切り替えた時などに固まって見えた。
                            # ビューは裏から触らない。NG判定だけ先に控えて渡す
                            _cur = types.SimpleNamespace(_ng=getattr(view, "_ng", None))

                            def _do_save(_reason=reason, _thread=thread, _todo=todo,
                                         _skipped=skipped, _cur=_cur):
                                import shutil as _shutil, tempfile as _tempfile
                                _ul_dir = _tempfile.mkdtemp(prefix="2bp_ul_")
                                try:
                                    _html = self._build_log_html(_cur, _thread)
                                    saved = []
                                    for fmt, path in _todo:
                                        os.makedirs(os.path.dirname(path), exist_ok=True)
                                        fname = os.path.basename(path)
                                        if os.path.exists(path):
                                            _skipped.append(fname); continue
                                        if fmt == "html":
                                            self._do_save_html(path, _html, _thread, show_progress=False,
                                                               ul_dir=_ul_dir)
                                        elif fmt == "mht":
                                            self._do_save_mht(path, _html, _thread, show_progress=False)
                                        else:
                                            self._do_save_zip(path, _html, _thread, show_progress=False,
                                                              ul_dir=_ul_dir)
                                        saved.append(fname)
                                    if saved:
                                        msg = f"{_reason}自動保存: {', '.join(saved)}"
                                        if _skipped: msg += f"  (スキップ: {', '.join(_skipped)})"
                                    elif _skipped:
                                        msg = f"{_reason}自動保存: スキップ（保存済み: {', '.join(_skipped)}）"
                                    else:
                                        msg = f"{_reason}自動保存: 保存なし"
                                    self._main_thread_call.emit(lambda _m=msg: self._st_log.setText(_m))
                                except Exception as e:
                                    self._main_thread_call.emit(lambda _r=_reason, _e=e:
                                        self._st_log.setText(f"{_r}自動保存エラー: {_e}"))
                                finally:
                                    _shutil.rmtree(_ul_dir, ignore_errors=True)

                            import threading as _threading
                            _threading.Thread(target=_do_save, daemon=True).start()
                            self._st_log.setText(f"{reason}自動保存中...")

        # ── タブ自動クローズ ──────────────────────────────────────────────
        _close_dead = getattr(s, "auto_close_dead_tab", False)
        _close_full = getattr(s, "auto_close_full_tab", False)
        # 逆NG自動オープン由来の落ちスレは、グローバル設定に関わらず閉じてメモリ解放。
        # （多数の逆NGスレが自動オープン→落ち後も残存しメモリが膨張するのを防ぐ。
        #   自動保存されるためタブを閉じても内容は失われない。手動オープン由来は対象外。）
        # 逆NG由来かは、そのタブを逆NGが開いたか（_open_reverse_ng_thread が付ける印）で
        # 決める。「逆NGで開いた」記録（URL・永続）で見ると、後からスレッド履歴などで
        # 自分で開き直したスレまで、落ちていると開いた途端に閉じてしまう。
        # 前回から戻したタブは印を持ち越さないので、そちらだけ記録で判定する。
        _rev_auto_close = (
            getattr(s, "auto_close_dead_reverse_ng", True)
            and (not is_full)
            and (bool(getattr(view, "_opened_by_reverse_ng", False))
                 or (bool(getattr(view, "_from_restore", False))
                     and bool(url)
                     and url in getattr(self._settings, "ng_reverse_opened_urls", set())))
        )
        if _close_dead or _close_full or _rev_auto_close:
            should_close = ((is_full and _close_full)
                            or (not is_full and _close_dead)
                            or _rev_auto_close)
            # カタログから開いた直後（一度も正常表示していない）は自動クローズしない。
            # ただし逆NG自動オープン由来は例外。img板など回転が速い板では、開いた
            # 瞬間に既に404（dead-on-arrival, _known_res_count==0）のスレが大量に
            # 自動オープンされ、放置するとそれらが閉じられず404タブが累積するため、
            # 逆NG由来は開いた直後の404でも閉じる。
            # 前回のタブ状態から戻したタブは「開いた直後」ではないので対象にする
            # （戻した時点でもう落ちていた、を閉じられるようにする）
            if (getattr(view, "_known_res_count", 0) == 0 and not _rev_auto_close
                    and not getattr(view, "_from_restore", False)):
                should_close = False
            # タブを開いた瞬間に既に死んでいた（1000到達済み・最初から404）スレは
            # 自動クローズしない（ユーザーが意図的に開いた死亡スレを勝手に閉じない）。
            # _opened_dead は初回読み込み時に死亡を検出した場合のみ True になる。
            # 逆NG自動オープン由来は「意図的に開いた」ではないため例外（上と同じ理由で閉じる）。
            _od = getattr(view, "_opened_dead", False)
            # ただし次の2つは「意図的に開いた死亡スレ」ではないので閉じてよい。
            #  ・開いた時は1000だっただけ（まだ読めた）で、そのあと実際に落ちた
            #    → 1000到達と落ちたは別のできごと。ここで止めると
            #      「1000行ったスレが落ちても残り続ける」になる
            #  ・前回のタブ状態から戻したタブ
            #    → 自分で開き直したのではなく、前から開いていたもの。
            #      再起動したら落ちていた、は掃除の対象
            if _od and getattr(view, "_opened_dead_full", False) and not is_full:
                _od = False
            if _od and getattr(view, "_from_restore", False):
                _od = False
            if _od and not _rev_auto_close:
                should_close = False
            if should_close:
                # 一度自動クローズ済みのスレは再表示後クローズしない（url基準・既存ロジック維持）
                if url and url in self._auto_close_done:
                    return  # 既にクローズ済み
                # このビューに対して既に自動クローズをスケジュール済みなら何もしない。
                # url が空文字（404キャッシュフォールバック等）の場合、上の url 基準の
                # ガードだけでは毎ティック thread_dead 発火ごとに
                # QTimer.singleShot(_close_thread_view) が積み重なり、
                # 1回目のクローズでviewが破棄された後の2回目以降が
                # 「ThreadView already deleted」のRuntimeErrorとなって
                # 未処理例外が連発 → リソースリークからクラッシュに至るため、
                # view単位のフラグで多重スケジュールを防止する。
                if getattr(view, "_auto_close_scheduled", False):
                    return
                else:
                    skip_pinned = getattr(s, "auto_close_skip_pinned", False)
                    _pinned = False
                    if skip_pinned:
                        for ti in range(self._outer_tabs.count()):
                            pane = self._outer_tabs.widget(ti)
                            if not isinstance(pane, BoardPane):
                                continue
                            if view in getattr(pane, "_pinned", set()):
                                _pinned = True; break
                    if not _pinned:
                        if url:
                            self._auto_close_done.add(url)
                        view._auto_close_scheduled = True
                        QTimer.singleShot(1500, lambda _v=view: self._close_thread_view(_v))

    def _close_thread_view(self, view):
        """ThreadViewのタブを閉じる（自動クローズ用）。

        起動直後のタブ復元中は実行を先送りする。復元はスレタブ＝QWebEngineProfile
        を次々に生成しており、その裏で落ちスレの自動クローズがプロファイル/ページの
        破棄を始めると、生成と破棄が同時に走ってネイティブクラッシュに至る
        （起動直後にタブが開きながら落ちる事象）。復元が終わってから閉じる。
        また連続クローズも間隔を空け、破棄が固まらないようにする。
        QTimer.singleShot(1500, ...) で予約後、その間に別経路で
        view のC++オブジェクトが既に破棄されている場合があり、
        その状態で tabs.indexOf(view) 等を呼ぶと
        RuntimeError: Internal C++ object already deleted で
        未処理例外となり、AutoRefreshManager にゾンビ参照が残って
        無限リフレッシュ→WebEngineProfile解放警告の連発→クラッシュ
        に繋がるため、isValid チェックと例外処理で確実に後始末する。"""
        try:
            from shiboken6 import isValid
            if not isValid(view):
                # C++側は既に破棄済み。AR等の残留参照だけ掃除して終了
                try:
                    self._ar_mgr.remove_by_view(view)
                except Exception:
                    pass
                return
        except ImportError:
            pass
        # 復元中は破棄を始めない（生成と破棄の同時進行を避ける）
        if getattr(self, "_restoring_tabs", False):
            QTimer.singleShot(1000, lambda _v=view: self._close_thread_view(_v))
            return
        # 連続する自動クローズの間隔を空ける（破棄が固まらないように）
        import time as _t
        _now = _t.monotonic()
        _last = getattr(self, "_last_auto_close_at", 0.0)
        if _now - _last < 0.4:
            QTimer.singleShot(400, lambda _v=view: self._close_thread_view(_v))
            return
        self._last_auto_close_at = _now
        try:
            for ti in range(self._outer_tabs.count()):
                pane = self._outer_tabs.widget(ti)
                if not isinstance(pane, BoardPane):
                    continue
                tabs = pane._tabs
                idx = tabs.indexOf(view)
                if idx >= 0:
                    if tabs.count() > 1:
                        # pane.tab_closing を発火して _closed_tabs に積む
                        # （「最近閉じたタブ」から復帰できるように残す）。
                        # ただし自動クローズは落ちたスレ＝再取得しても404であり、
                        # これを Ctrl+Shift+T の対象にすると「自分が閉じたタブ」より
                        # 後に積まれて別のスレが開いてしまうため、印を付けて除外する。
                        view._auto_closed = True
                        pane.tab_closing.emit(view)
                        self._ar_mgr.remove_by_view(view)
                        tabs.removeTab(idx)
                        _dispose_tab_view_later(view)
                    else:
                        # 最後の1枚は閉じない（従来動作）。実際には閉じていないので
                        # 履歴には積まず、_auto_closed の印も付けない。
                        # （印を残すと、後でユーザーが手で閉じた時に自動クローズ扱いに
                        #   なって Ctrl+Shift+T の対象から外れてしまう）
                        self._ar_mgr.remove_by_view(view)
                    return
        except RuntimeError:
            # view のC++オブジェクトが処理中に破棄された場合の保険
            try:
                self._ar_mgr.remove_by_view(view)
            except Exception:
                pass

    def _thread_tab_exists(self, no: int, exclude=None) -> bool:
        """そのスレ番号のタブが開いているか（exclude のタブは数えない）"""
        if not no:
            return False
        for ti in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(ti)
            if not isinstance(pane, BoardPane):
                continue
            for i in range(pane._tabs.count()):
                w = pane._tabs.widget(i)
                if (w is not exclude and isinstance(w, ThreadView)
                        and (getattr(w, "_thread_no", 0) or 0) == no):
                    return True
        return False

    def _close_post_dialog_for(self, view):
        """閉じるスレタブに紐づく返信ウインドウの後始末をする。

        返信ウインドウは表示中のスレタブに合わせて畳んだり戻したりしている
        （_sync_post_dialog_roll）。元のタブが無くなると戻す相手がいなくなり、
        畳んだままのウインドウが画面に残り続ける。書きかけがある時だけ
        確認してから閉じる（黙って捨てない）。"""
        dlgs = getattr(self, "_post_dialogs", None)
        no = (getattr(view, "_thread_no", 0) or 0) if dlgs else 0
        dlg = dlgs.get(no) if no else None
        if dlg is None:
            return
        # 同じスレを別のタブでも開いていれば、そちらで使い続ける
        if self._thread_tab_exists(no, exclude=view):
            return
        try:
            _txt = dlg._comment.toPlainText().strip()
        except (AttributeError, RuntimeError):
            _txt = ""
        if _txt:
            # 畳んだままだと中身が見えないので、聞く前に元へ戻す
            try:
                dlg.roll_restore()
                dlg.raise_(); dlg.activateWindow()
            except (AttributeError, RuntimeError):
                pass
            if QMessageBox.question(
                    self, "返信ウインドウ",
                    "書きかけの返信があります。返信ウインドウも閉じますか？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                    ) != QMessageBox.StandardButton.Yes:
                return           # 残す場合も畳んだままにはしない
        dlgs.pop(no, None)
        try:
            dlg.close()
        except RuntimeError:
            pass

    def _on_tab_closing(self, view):
        """タブが閉じられる直前に情報をスタックに積む"""
        if isinstance(view, BoardSearchView):
            self._push_closed_search(view)
            return
        if not isinstance(view, ThreadView):
            return
        self._close_post_dialog_for(view)
        board = view._board
        if not board:
            return
        thread_no  = view._thread_no or 0
        thread_url = (view._thread.url if view._thread else "") or ""
        # スレタイトルを優先（ERR表示になっていても元のタイトルを使う）
        label = ""
        th = view._thread or getattr(view, '_last_valid_thread', None)
        if th and getattr(th, 'title', ''):
            label = th.title
        # スレタイトルが取れなければタブテキストにフォールバック（ERRは除外）
        if not label:
            for ti in range(self._outer_tabs.count()):
                pane = self._outer_tabs.widget(ti)
                if not isinstance(pane, BoardPane):
                    continue
                idx = pane._tabs.indexOf(view)
                if idx >= 0:
                    tab_text = pane._tabs.tabText(idx).strip()
                    if tab_text and tab_text != "ERR":
                        label = tab_text
                    break
        if not label:
            label = f"No.{thread_no}"
        # 「 - ○○@ふたば」などのサフィックスを除去
        import re as _re
        label = _re.sub(r'\s*-\s*[^-]+@\S+$', '', label).strip()
        # 保存ログとして開いていたタブは（ログ）を付記して区別する
        # （再オープンは通常スレとして取得するため、落ちたスレは404になる）
        if getattr(view, '_is_log', False):
            label = f"{label}（ログ）"
        if thread_no:
            # 自動クローズ（スレ落ち・1000レス到達）で閉じたものは印を付ける。
            # メニューでは（自動閉）と付けるか、別のサブメニューに分ける。
            # 分ける設定の時は Ctrl+Shift+T の対象からも外す。
            _auto = bool(getattr(view, "_auto_closed", False))
            # 総合（全板）の中で開いていたスレは、開き直す時も総合の中へ
            _extra = {}
            import futaba2b_aimg as _aimg
            for ti in range(self._outer_tabs.count()):
                pane = self._outer_tabs.widget(ti)
                if not (isinstance(pane, BoardPane)
                        and _aimg.is_mix(getattr(pane, "_board", None))):
                    continue
                try:
                    _inside = pane.indexOf(view) >= 0
                except Exception:
                    _inside = False
                if _inside:
                    _extra = {"host_url": pane._board.url}
                    break
            self._closed_tabs.append(
                (board.url, board.name, thread_no, thread_url, label, _auto,
                 "thread", _extra))
            self._trim_closed_tabs()
            # スレッド履歴の「最後に閉じた時間」（自分で閉じた・自動で閉じた、どちらも）
            self._mark_history_closed(board, thread_no)

    def _push_closed_search(self, view):
        """閉じた板内検索タブを履歴に積む。

        検索タブは何枚でも開けるようになったので、閉じた時に打った語ごと
        消えてしまうと打ち直しになる。スレと同じ履歴に入れて開き直せるように
        する（結果そのものは持ち越さず、開いた時に引き直す）。
        一度も検索していないタブは覚えない（開き直しても空のままなので）。"""
        board = getattr(view, "_board", None)
        if board is None:
            return
        try:
            st = dict(view.save_state())
        except Exception:
            return
        kw = str(st.get("keyword", "") or "").strip()
        if not kw:
            return
        self._closed_tabs.append(
            (board.url, board.name, 0, "", f"検索: {kw}", False,
             "search", {"keyword": kw, "src": int(st.get("src", 0) or 0)}))
        self._trim_closed_tabs()

    def _mark_history_closed(self, board, thread_no: int):
        """スレッド履歴に「最後に閉じた時間」を付ける。

        閉じ方は問わない（タブの×・中クリック・［タブ］ペイン・スレ落ち等の
        自動クローズ・板タブごと）。終了時に開いていたタブは閉じた事にしない
        （次に起動した時に戻すため）。
        保存は次の保存にまとめる。閉じるたびに設定ファイルを丸ごと書くと、
        落ちたスレが続いた時に重い。"""
        if board is None or not thread_no:
            return
        try:
            _hit = self._settings.mark_history_closed(board.name, thread_no)
        except Exception:
            return
        if _hit:
            self._refresh_history_soon()

    def _mark_pane_threads_closed(self, pane):
        """板タブの中にあるスレのタブすべてに「最後に閉じた時間」を付ける"""
        try:
            tabs = pane._tabs
            for i in range(tabs.count()):
                v = tabs.widget(i)
                if isinstance(v, ThreadView):
                    self._mark_history_closed(getattr(v, "_board", None),
                                              getattr(v, "_thread_no", 0) or 0)
        except (AttributeError, RuntimeError):
            pass

    def _refresh_history_soon(self):
        """スレッド履歴パネルの描き直しを、今の処理が終わった後の1回にまとめる。
        「他のタブを閉じる」などで何十枚も続けて閉じた時に、1枚ごとに
        全行を作り直さないようにする。"""
        if getattr(self, "_hist_refresh_pending", False):
            return
        self._hist_refresh_pending = True

        def _do():
            self._hist_refresh_pending = False
            _p = getattr(self, "_hist_pane", None)
            if _p is None:
                return
            try:
                _p.refresh()
            except RuntimeError:
                pass
        QTimer.singleShot(0, _do)

    @staticmethod
    def _entry_kind(entry) -> str:
        """閉じたタブ情報の種類。古い形式（6要素まで）はスレタブ。"""
        return str(entry[6]) if len(entry) > 6 else "thread"

    @staticmethod
    def _entry_extra(entry) -> dict:
        """種類ごとの付随情報（検索タブなら検索語と検索先）"""
        if len(entry) > 7 and isinstance(entry[7], dict):
            return entry[7]
        return {}

    def _trim_closed_tabs(self):
        """「最近閉じたタブ」を保持件数まで詰める。

        1つの一覧にまとめて並べる時（既定）は、種類を問わず合わせて保持件数まで
        残し、溢れた分は古い方から捨てる（入れたばかりの分は必ず残る）。

        自動で閉じたスレを別メニューに分ける時は、自分で閉じたタブと、
        スレ落ち・逆NGなどで自動で閉じたスレを別々に数え、それぞれ保持件数まで
        残す。溢れた分は同じ種類の古い方から捨てる。落ちたスレが続いても
        自分で閉じたタブは押し出されず（Ctrl+Shift+T が効かなくならない）、
        手で閉じ続けても自動で閉じたスレは押し出されない。

        以前は一つの枠を分け合い、溢れたら自動で閉じた分から捨てていた。
        それだと自分で閉じたタブで枠が埋まった後は、自動で閉じたスレを
        入れた瞬間にそれ自身を捨ててしまい、一件も残らなかった
        （手で閉じるたびに自動の分が押し出されるので、長く使うと必ずそうなる）。"""
        _max = getattr(self._settings, "recent_closed_max", 30)
        try:
            _max = max(1, int(_max))
        except (TypeError, ValueError):
            _max = 30
        if not getattr(self._settings, "recent_closed_split_auto", False):
            if len(self._closed_tabs) > _max:
                del self._closed_tabs[:len(self._closed_tabs) - _max]   # 先頭側＝古い方から
            return
        for _auto in (False, True):
            _mine = [i for i, e in enumerate(self._closed_tabs)
                     if self._entry_auto_closed(e) == _auto]
            if len(_mine) <= _max:
                continue
            _drop = set(_mine[:len(_mine) - _max])     # 先頭側＝古い方から
            self._closed_tabs[:] = [e for i, e in enumerate(self._closed_tabs)
                                    if i not in _drop]

    def _reopen_closed_tab(self):
        """Ctrl+Shift+T: 最後に閉じたタブを再オープン（「最近閉じたタブ」の一番上）。

        1つの一覧にまとめて並べる時（既定）は、スレ落ち等で自動で閉じたスレ
        （自動閉）も対象。自動で閉じたスレを別メニューに分ける時は、最後に
        「自分で閉じた」タブだけが対象（自動で閉じた分はサブメニューから開ける）。"""
        # スレタブ1枚ごとに QWebEngineProfile を1つ作るため、キーリピートや
        # 連打で毎秒何十枚も生成されるとWebEngineのリソースが枯渇して落ちる。
        # 短時間の連続実行は捨てる（押し続けても一定間隔で1枚ずつ開く）。
        import time as _time
        _now = _time.monotonic()
        if _now - getattr(self, "_last_reopen_at", 0.0) < 0.3:
            return
        self._last_reopen_at = _now
        _split = getattr(self._settings, "recent_closed_split_auto", False)
        idx = -1
        for i in range(len(self._closed_tabs) - 1, -1, -1):
            if not (_split and self._entry_auto_closed(self._closed_tabs[i])):
                idx = i
                break
        if idx < 0:
            if self._closed_tabs:
                # 分けている時に、自動クローズ分しか残っていない → メニューから開ける旨を案内する
                self._st_log.setText(
                    "再オープンできるタブがありません"
                    "（自動で閉じたスレは[ファイル]-[最近閉じたタブ]-[自動で閉じたスレ]から開けます）")
            else:
                self._st_log.setText("再オープンできるタブがありません")
            return
        self._reopen_closed_at(idx)

    @staticmethod
    def _entry_auto_closed(entry) -> bool:
        """閉じたタブ情報が自動クローズ由来か（旧形式の5要素タプルは False）。"""
        return bool(entry[5]) if len(entry) > 5 else False

    def _board_display_name(self, board_name: str, board_url: str) -> str:
        """板名表示用：二次元裏の場合にサブドメインを付加する
        （スレッド履歴パネルと同じ表記にするため実装を共通化）"""
        from futaba2b_models import board_display_name
        return board_display_name(board_name, board_url)

    def _build_recent_closed_menu(self):
        """「最近閉じたタブ」サブメニューを動的構築（スレタブと板内検索タブ）。

        既定は、スレ落ち等で自動で閉じたスレも自分で閉じたタブと同じ段に、
        閉じた順で並べる（自動で閉じたスレには（自動閉）と付ける）。
        設定で分けた時は、自動で閉じたスレをサブメニュー「自動で閉じたスレ」に
        まとめる（件数も種類ごとに持つので、落ちたスレが続いても
        自分で閉じたタブが埋もれない）。件数の数え方は _trim_closed_tabs。"""
        menu = self._menu_recent_closed
        menu.clear()
        if not self._closed_tabs:
            a = menu.addAction("（なし）")
            a.setEnabled(False)
            return
        if not getattr(self._settings, "recent_closed_split_auto", False):
            # 新しい順（末尾が最新）で表示
            for entry in reversed(self._closed_tabs):
                self._add_closed_entry_action(
                    menu, entry, mark_auto=self._entry_auto_closed(entry))
            self._add_clear_closed_action(menu)
            return
        manual = [e for e in self._closed_tabs if not self._entry_auto_closed(e)]
        auto   = [e for e in self._closed_tabs if self._entry_auto_closed(e)]
        if auto:
            # サブメニューは先頭に置く。手で閉じたタブ（最大99件）の後ろだと
            # 画面に収まらず、下へ送らないと見えなかった（残っていないように見える）。
            # サブメニューは使い回す。開くたびに作ると、外した方が親メニューの
            # 子として残り続ける（clear() は項目を外すだけで、サブメニューは消さない）
            sub = getattr(self, "_menu_recent_closed_auto", None)
            if sub is None:
                sub = QMenu(menu)
                self._menu_recent_closed_auto = sub
            sub.clear()
            sub.setTitle(f"自動で閉じたスレ（{len(auto)}）")
            for entry in reversed(auto):
                self._add_closed_entry_action(sub, entry)
            menu.addMenu(sub)
            if manual:
                menu.addSeparator()
        # 新しい順（末尾が最新）で表示
        for entry in reversed(manual):
            self._add_closed_entry_action(menu, entry)
        self._add_clear_closed_action(menu)

    def _add_clear_closed_action(self, menu):
        """「最近閉じたタブ」の末尾に「すべてクリア」を足す（自動で閉じた分も消える）"""
        menu.addSeparator()
        menu.addAction("すべてクリア").triggered.connect(
            lambda: (self._closed_tabs.clear(),
                     self._st_log.setText("閉じたタブの履歴をクリアしました")))

    def _add_closed_entry_action(self, menu, entry, mark_auto: bool = False):
        """閉じたタブ1件ぶんの項目をメニューに足す。
        mark_auto: 自動で閉じたスレに（自動閉）と付ける（1つの段にまとめて並べる時）"""
        board_url, board_name, thread_no, thread_url, label = entry[:5]
        bdn = self._board_display_name(board_name, board_url)
        text = f"{bdn} / {label}" if label else f"{bdn} / No.{thread_no}"
        if mark_auto:
            text += "（自動閉）"
        act = menu.addAction(text)
        # インデックスではなくエントリ自体を渡す。メニュー表示中に自動
        # クローズ等でスタックが変化すると、控えた添字が別のスレを指す。
        act.triggered.connect(
            lambda checked=False, _e=entry: self._reopen_closed_entry(_e))

    def _reopen_closed_at(self, idx: int):
        """指定インデックスの閉じたタブを再オープン"""
        if idx < 0 or idx >= len(self._closed_tabs):
            return
        self._reopen_closed_entry(self._closed_tabs[idx])

    def _reopen_closed_entry(self, entry):
        """閉じたタブ情報から再オープンする。エントリ自体で位置を特定するため、
        メニュー表示中にスタックが変化しても別のスレを開かない。"""
        try:
            idx = self._closed_tabs.index(entry)
        except ValueError:
            self._st_log.setText("この項目は既に開き直されています")
            return
        board_url, board_name, thread_no, thread_url, label = entry[:5]
        # 総合（全板）の中で開いていたスレ: 総合の板タブがあればその中へ
        if self._entry_kind(entry) == "thread":
            _host_url = (self._entry_extra(entry) or {}).get("host_url")
            if _host_url:
                for ti in range(self._outer_tabs.count()):
                    pane = self._outer_tabs.widget(ti)
                    if isinstance(pane, BoardPane) and pane._board.url == _host_url:
                        self._closed_tabs.pop(idx)
                        self._with_host(pane, self._open_thread,
                                        BoardInfo(name=board_name, url=board_url), thread_no)
                        return
        board_base = board_url.rsplit("/futaba.htm", 1)[0].rstrip("/") + "/"
        target_board = None
        target_pane  = None
        for ti in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(ti)
            if isinstance(pane, BoardPane) and pane._board:
                if pane._board.base_url == board_base:
                    target_board = pane._board; target_pane = pane; break
        if target_board is None:
            # 板タブが閉じられている場合はスタックに残したまま中止する
            self._st_log.setText("板タブが閉じられているため復元できません: "
                                 f"{self._board_display_name(board_name, board_url)}")
            return
        self._closed_tabs.pop(idx)
        if self._entry_kind(entry) == "search":
            self._reopen_search_tab(target_pane, target_board,
                                    self._entry_extra(entry))
            return
        self._open_thread(target_board, thread_no)

    def _reopen_search_tab(self, pane, board, st: dict):
        """閉じた板内検索タブを開き直す。必ず新しく1枚作る。

        今ある検索タブを使い回すと、残しておいた別の検索の結果を
        置き換えてしまう。結果は持ち越していないので、その場で引き直す。"""
        view = self._new_board_search_view(pane, board)
        view.restore_state(st or {})
        self._set_search_tab_text(pane, view, view.tab_label())
        pane.setCurrentIndex(pane.indexOf(view))
        if (st or {}).get("keyword"):
            view.run_search()

    def _build_recent_images_menu(self):
        """「最近開いた画像」サブメニューを動的構築"""
        self._menu_recent_images.clear()
        if not self._recent_images:
            a = self._menu_recent_images.addAction("（なし）")
            a.setEnabled(False)
            return
        for rec in self._recent_images:
            url  = rec.get("url", "")
            name = rec.get("name", "") or url.split("/")[-1]
            bname = rec.get("board_name", "")
            burl  = rec.get("board_url", "")
            if bname:
                bdn = self._board_display_name(bname, burl)
                text = f"{bdn} / {name[:40]}"
            else:
                text = name[:50]
            act = self._menu_recent_images.addAction(text)
            act.setToolTip(url)
            act.triggered.connect(lambda checked=False, u=url: self._open_recent_image(u))

        # ホバー時にサムネをQToolTipで表示
        _thumb_cache: dict = {}   # url -> QPixmap (取得済み) or None (失敗)

        def _thumb_url(url: str) -> str:
            """/src/XXX.ext → /thumb/XXXs.jpg に変換"""
            import re as _re
            m = _re.match(r'(https?://.+)/src/(.+?)(\.[^.]+)$', url)
            if m:
                return f"{m.group(1)}/thumb/{m.group(2)}s.jpg"
            return url

        def _on_hovered(action):
            url = action.toolTip()
            if not url:
                return
            turl = _thumb_url(url)
            if turl in _thumb_cache:
                _show_thumb(action, turl)
                return
            # BGスレッドでサムネ取得
            def _fetch():
                try:
                    data = self._fetcher.fetch_image_bytes(turl)
                    # QPixmapはGUIスレッド専用のためBGスレッドではQImageを使う
                    img = QImage()
                    if data and img.loadFromData(data):
                        img = img.scaled(120, 120, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                        _thumb_cache[turl] = img
                    else:
                        _thumb_cache[turl] = None
                except Exception:
                    _thumb_cache[turl] = None
                # BGスレッドからのQTimer.singleShotは禁止 → Signal経由
                self._main_thread_call.emit(lambda u=turl, a=action: _show_thumb(a, u))
            threading.Thread(target=_fetch, daemon=True).start()

        def _show_thumb(action, url):
            img = _thumb_cache.get(url)
            if img is None:
                return
            # QToolTipはHTMLを表示できるのでimg埋め込み
            from PySide6.QtCore import QBuffer, QByteArray, QIODevice
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            img.save(buf, "PNG")
            b64 = buf.data().toBase64().data().decode()
            QToolTip.showText(
                self._menu_recent_images.pos()
                + self._menu_recent_images.actionGeometry(action).topRight(),
                f'<img src="data:image/png;base64,{b64}">',
                self._menu_recent_images)

        self._menu_recent_images.hovered.connect(_on_hovered)
        self._menu_recent_images.addSeparator()
        self._menu_recent_images.addAction("すべてクリア").triggered.connect(
            lambda: (self._recent_images.clear(),
                     self._st_log.setText("開いた画像の履歴をクリアしました")))

    def _open_recent_image(self, url: str):
        """最近開いた画像をImageTabViewで開く"""
        _mode = getattr(self._settings, "image_display_mode", 0)
        if _mode == 2 and url.startswith(("http://", "https://")):  # 外部ブラウザ
            _open_url(url)
            return
        inner = self._active_inner()
        if not inner:
            self._st_log.setText("画像を開ける板タブがありません")
            return
        # 既存の画像タブに同一URLがあれば切り替え
        for i in range(inner.count()):
            w = inner.widget(i)
            if isinstance(w, ImageTabView) and w._img_list and 0 <= w._idx < len(w._img_list):
                if w._img_list[w._idx].get("url") == url:
                    inner.setCurrentIndex(i); return
        name = url.split("/")[-1][:14]
        img_list = [{"url": url, "name": url.split("/")[-1]}]
        view = ImageTabView(url, img_list, 0, self._fetcher, inner, self._settings)
        self._set_image_src_view(view, inner)
        view.set_settings(self._settings)
        view.open_settings.connect(lambda: self._open_settings("画像保存"))
        view.image_navigated.connect(self._record_recent_image)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        if _mode == 3:  # 隣タブ
            i = inner.insertTab(inner.currentIndex() + 1, view, f"🖼 {name}")
        else:
            i = inner.addTab(view, f"🖼 {name}")
        inner.setCurrentIndex(i)

    def _close_ng_thread(self, view, inner):
        """NGスレッドを開いたら即閉じる"""
        idx = inner.indexOf(view)
        if idx >= 0:
            inner.removeTab(idx)
            _dispose_tab_view_later(view)

    def _step_tab(self, delta: int):
        """スレタブを左右に移動する。端まで来たら反対の端へ回り込む。
        板ペインが無い時（ようこそタブ等）は板タブを移動対象にする。"""
        inner = self._active_inner()
        tabs  = inner if inner is not None else self._outer_tabs
        n = tabs.count()
        if n < 2:
            return
        cur = tabs.currentIndex()
        tabs.setCurrentIndex((cur + delta) % n)

    def _prev_tab(self):
        self._step_tab(-1)

    def _next_tab(self):
        self._step_tab(+1)

    def _step_board_tab(self, delta: int):
        """上の段の板タブを左右に移動する（要望4029）。端まで来たら反対の端へ回り込む。
        隠してあるタブ（ようこそ・板が無い時の案内）は飛ばす"""
        tabs = self._outer_tabs
        n = tabs.count()
        if n < 2:
            return
        cur = tabs.currentIndex()
        i = cur
        for _ in range(n):
            i = (i + delta) % n
            if i == cur:
                return
            try:
                if not tabs.isTabVisible(i) or not tabs.isTabEnabled(i):
                    continue
            except Exception:
                pass
            tabs.setCurrentIndex(i)
            return

    def _prev_board_tab(self):
        self._step_board_tab(-1)

    def _next_board_tab(self):
        self._step_board_tab(+1)

    # ── 右ボタン＋ホイールでタブ移動 ──────────────────────────────────────
    def eventFilter(self, obj, ev):
        """右ボタンを押したままのホイールを拾って前後のタブへ移動する。

        ページ内のJSで拾うとタブが切り替わった瞬間に「右ボタン押下中」の情報が
        新しいページへ引き継がれず、1回しか動かない。アプリ全体のイベント
        フィルタなら押下状態はQt側が持つので、押しっぱなしのまま何回でも送れる。
        マウスの横のボタン（戻る・進む）を 2BP 自身が描くページに渡さないのもここ。"""
        try:
            _t = ev.type()
            # ページの表示部品が中に部品（Chromium の描画部品）を作ったら、そちらにも
            # 見張りを付ける。マウスやホイールを受け取るのはこの中の部品
            # （レンダラーが入れ替わると作り直されることがある）
            if _t == QEvent.Type.ChildAdded:
                if isinstance(obj, QWebEngineView):
                    _c = ev.child()
                    if _c is not None and _c.isWidgetType():
                        _c.installEventFilter(self)
                return False
            # マウスの「戻る」「進む」ボタン（横のボタン）は、スレ・カタログ・板内検索・
            # 画像の表示に渡さない。どれも描き直すたびに一時ファイルを作り直して前の
            # ファイルを消すので、Chromium が履歴を戻ると消えたファイルを読みに行って
            # エラーページになり、スレはその後の更新で新着を足せなくなっていた
            if (_t in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                       QEvent.Type.MouseButtonDblClick)
                    and ev.button() in (Qt.MouseButton.BackButton,
                                        Qt.MouseButton.ForwardButton)
                    and self._in_own_view(obj)):
                return True
            if (_t == QEvent.Type.Wheel
                    and (ev.buttons() & Qt.MouseButton.RightButton)
                    and isinstance(obj, QWidget) and self.isAncestorOf(obj)):
                dy = ev.angleDelta().y()
                if dy:
                    # 押した時点で既にメニューが開いていることがある
                    # （QtWebEngineの「ソースを表示」等）。まず閉じる。
                    self._close_open_popup()
                    self._step_tab(1 if dy < 0 else -1)   # 下=次 / 上=前
                    self._arm_context_menu_block()
                return True      # ページはスクロールさせない
            # 返信ウインドウを開いている間もスレをスクロールできるようにする。
            # Windowsはホイールを「今フォーカスのあるウィンドウ」へ送るので、
            # 返信ウインドウが前面だとカーソルがスレの上にあっても動かない。
            if _t == QEvent.Type.Wheel and self._wheel_to_hovered_view(ev):
                return True
            # タブを移動した後にボタンを離すと、そのままでは移動先のページで
            # 右クリックメニューが出る。メニュー要求をQt側で握り潰す。
            if _t == QEvent.Type.ContextMenu and self._ctx_block_armed():
                self._rb_wheel_armed = 0.0
                return True
            # 右ボタンを押し直したら（＝新しい操作の始まり）抑止を解除する
            if (_t == QEvent.Type.MouseButtonPress
                    and ev.button() == Qt.MouseButton.RightButton):
                self._rb_wheel_armed = 0.0
                _clear_ctx_suppress()
            # 右ボタンを離した＝ジェスチャー終了。QtWebEngineのメニュー要求は
            # ここから少し遅れて届くので、それだけ捨ててすぐ普段どおりに戻す。
            if (_t == QEvent.Type.MouseButtonRelease
                    and ev.button() == Qt.MouseButton.RightButton
                    and self._ctx_block_armed()):
                _suppress_ctx_menu(0.8)
        # SystemError は、別の場所（破棄済みウィジェットに触った等）で出た例外が
        # Pythonのエラー状態として残っている時に、最初の ev.type() で出る誤報。
        # ここで死ぬとその回のイベント処理ごと落ちるので飲み込む。
        except (AttributeError, RuntimeError, SystemError):
            pass
        return super().eventFilter(obj, ev)

    @staticmethod
    def _in_own_view(obj) -> bool:
        """obj が、2BP 自身が描くページ（スレ・カタログ・板内検索・画像）の中か。
        画像の窓（ImageWindow）の中の画像タブも含む。ログのタブ（一般のHTML）は、
        リンクで移った先から戻るのに使えるので含めない"""
        w = obj if isinstance(obj, QWidget) else None
        while w is not None:
            if isinstance(w, (ThreadView, CatalogView, BoardSearchView, ImageTabView)):
                return True
            w = w.parentWidget()
        return False

    def _wheel_to_hovered_view(self, ev) -> bool:
        """返信ウインドウにフォーカスがある時、カーソルの下のスレ/カタログを
        スクロールする。処理したら True を返す（本家2Bと同じ操作感）。

        本体のウィンドウが前面の時は何もしない（そのままChromiumが処理する）。
        返信ウインドウ自身の上にカーソルがある時も何もしない。"""
        from PySide6.QtWidgets import QApplication as _QA
        if self.isActiveWindow():
            return False
        _aw = _QA.activeWindow()
        if _aw is None or _aw is self:
            return False
        # 返信ウインドウ（PostDialog）が前面の時だけ横取りする。
        # 設定ダイアログ等でスレが動くと戸惑うので対象を絞る。
        if type(_aw).__name__ != "PostDialog":
            return False
        _gp = ev.globalPosition().toPoint()
        w = _QA.widgetAt(_gp)
        if w is None or _aw.isAncestorOf(w) or w is _aw:
            return False
        # カーソルの下がスレ/カタログ/板内検索なら、その中身を動かす
        view = None
        p = w
        while p is not None:
            if isinstance(p, (ThreadView, CatalogView, BoardSearchView)):
                view = p; break
            p = p.parentWidget()
        if view is None or not self.isAncestorOf(view):
            return False
        dy = ev.angleDelta().y()
        if not dy:
            return False
        try:
            mul = int(getattr(self._settings, "wheel_scroll_mul", 100) or 100)
        except (TypeError, ValueError):
            mul = 100
        # Qtのホイール1目盛は120。Chromiumの既定に合わせて100pxを基準にする。
        step = int(-dy / 120.0 * 100 * max(50, min(500, mul)) / 100)
        _v = getattr(view, "_view", None)
        if _v is None:
            return False
        # ページには wheel が届かないので、末尾/先頭のスクロール更新の回数は
        # ここから数えさせる（動かす前の位置で数える＝本物の wheel と同じ順）。
        # ポップアップの上なら数えないよう、カーソルの下の要素も渡す
        try:
            _lp = _v.mapFromGlobal(_gp)
            _z = float(_v.zoomFactor() or 1.0)
            _x, _y = int(_lp.x() / _z), int(_lp.y() / _z)
        except (AttributeError, RuntimeError, TypeError, ValueError, ZeroDivisionError):
            _x = _y = -1
        _safe_run_js(
            _v,
            "if(typeof window._sbWheel==='function'){"
            f"window._sbWheel({-dy},"
            f"({_x}>=0?document.elementFromPoint({_x},{_y}):null));}}"
            f"window.scrollBy(0,{step});")
        return True

    def _ctx_block_armed(self) -> bool:
        """右ボタン+ホイールの直後か。取りこぼした時に無関係な右クリックまで
        抑止しないよう、時間でも打ち切る。"""
        import time as _t
        _armed = getattr(self, "_rb_wheel_armed", 0.0)
        return bool(_armed) and (_t.monotonic() - _armed) < 5.0

    def _arm_context_menu_block(self):
        """タブ移動後の右クリックメニューを抑止する。

        Qt側（メニュー要求の握り潰し）・ページ側（JSで作る独自メニュー）・
        アプリ側（スレ/カタログ/画像のメニュー組み立て）の3つに効かせる。
        QtWebEngine が自前で出すメニュー（「ソースを表示」等）は、要求が
        ボタンを離した後に非同期で届くうえ、押したビューと移動先のビューが
        別物になるため、ビューを狙わず時刻で見張って作らせない。"""
        import time as _t
        self._rb_wheel_armed = _t.monotonic()
        # 押しっぱなしのまま何回でも送れるよう長めに掛ける。離した時点で
        # 0.8秒に縮め、押し直した時は即解除する（eventFilter を参照）。
        _suppress_ctx_menu(10.0)
        inner = self._active_inner()
        w = inner.currentWidget() if inner else None
        view = getattr(w, "_view", None)
        if view is not None:
            try:
                view.page().runJavaScript("window._mgSuppressCtx=true;")
            except (AttributeError, RuntimeError):
                pass

    def _close_open_popup(self):
        """開いているポップアップメニューがあれば閉じる"""
        try:
            from PySide6.QtWidgets import QApplication as _QA
            p = _QA.activePopupWidget()
            while p is not None:
                p.close()
                _p2 = _QA.activePopupWidget()
                if _p2 is p:
                    break
                p = _p2
        except (AttributeError, RuntimeError):
            pass

    def _close_current_tab(self):
        """Ctrl+W / メニュー / マウスジェスチャーで今のタブを閉じる。

        以前はここで直接 removeTab していたため、×ボタン・中クリック
        （BoardPane._on_close_tab）にある保護と後処理が全て抜けていた。
        具体的には、カタログタブとピン留めしたタブが閉じられてしまい、
        画像タブを閉じても元のタブへ戻らず、タブ履歴の補正も
        「最近閉じたタブ」への記録も行われていなかった。
        同じ経路へ通して挙動を揃える。"""
        inner = self._active_inner()
        if inner:
            inner._on_close_tab(inner.currentIndex())
        else:
            # 外側（板）タブも ×・中クリックと同じ _close_outer_tab へ通す。
            # 直接 removeTab していた頃は、Ctrl+W だけ 2BPタブを閉じられて
            # 「板ツリーから板を～」の案内ごと消えていた。
            self._close_outer_tab(self._outer_tabs.currentIndex())

    def _on_outer_tab_changed(self, _idx: int):
        # 外側タブ履歴（閉じたとき前のタブに戻る用）
        if hasattr(self, '_outer_prev_idx'):
            _old = self._outer_prev_idx
            if _old >= 0 and _old != _idx:
                if not self._outer_tab_history or self._outer_tab_history[-1] != _old:
                    self._outer_tab_history.append(_old)
        self._outer_prev_idx = _idx
        # 非アクティブになった板ペイン内のImageTabViewのメディアを一時停止
        for i in range(self._outer_tabs.count()):
            if i == _idx:
                continue
            pane = self._outer_tabs.widget(i)
            if not isinstance(pane, BoardPane):
                continue
            for j in range(pane._tabs.count()):
                w = pane._tabs.widget(j)
                if isinstance(w, ImageTabView) and hasattr(w, 'pause_media'):
                    w.pause_media()
        self._update_url_from_active()
        self._refresh_tab_pane()
        QTimer.singleShot(0, self._refresh_status_for_active_tab)
        QTimer.singleShot(0, self._refresh_title_bar)
        self._sync_post_dialog_roll()
        # 保留中の再描画を、切替先板の現在タブでも消化する。
        # インナータブ切替は BoardPane._on_tab_changed が消化するが、アウター
        # (板ペイン)切替では BoardPane 側のシグナルが飛ばないため、ここで補完する。
        # NG再描画だけでなく自動更新でたまった新着(_pending_frags)も対象。
        # 補完しないと「別の板に行って帰ってくるとレスが飛ぶ」ことになる。
        cur_pane = self._outer_tabs.widget(_idx)
        if isinstance(cur_pane, BoardPane):
            cur_pane.consume_pending_for(cur_pane._tabs.currentWidget())

    def _refresh_tab_pane(self):
        """タブペインを現在のタブ構成で更新（メインスレッド保証）。
        まだ動いていない描き直しの予約があれば、重ねて予約しない。描き直しは
        動いた時のタブの様子を読むので、1回にまとめても結果は同じ
        （タブを足す・選ぶ・読み込むが続くと、同じ描き直しを何度も繰り返していた）"""
        if threading.current_thread() is not threading.main_thread():
            QTimer.singleShot(0, self._do_refresh_tab_pane)   # 今まで通り（印は使わない）
            return
        if getattr(self, "_tab_pane_refresh_pending", False):
            return
        self._tab_pane_refresh_pending = True
        QTimer.singleShot(0, self._do_refresh_tab_pane)

    def _save_settings_soon(self):
        """スレを開いた・読み込んだ時の設定の保存を、少し待って1回にまとめる
        （スレの読み込みで既読の数を保存する分とも同じ1回にまとまる）。
        起動時に何十枚も読み込むと、そのたびに設定ファイル（1MB を超える）を
        丸ごと書いて画面が止まっていた"""
        save_settings_soon(self._settings)

    def _do_refresh_tab_pane(self):
        # 予約の印は描き直す前に下ろす（描き直しの途中で来た分は、次の予約で拾う）
        self._tab_pane_refresh_pending = False
        try:
            self._tree_pane._tab_pane.refresh(self._outer_tabs)
            self._tree_pane._fav_pane.refresh(self._outer_tabs)
        except Exception as e:
            print(f"[_refresh_tab_pane] ERROR: {e}")

    def _catalog_icon(self) -> "QIcon":
        """カタログタブ用アイコン。設定OFFならQIcon()。theme/catalog.pngがなければQIcon()。"""
        if False:  # カタログアイコンは常に表示（設定削除済み）
            return QIcon()
        if self._catalog_icon_checked:
            return self._catalog_icon_cache or QIcon()
        self._catalog_icon_checked = True
        from pathlib import Path as _Path
        _theme_root = _Path(__file__).parent / "theme"
        # テーマフォルダ優先 → theme/直下 fallback
        _found = None
        for _d in [ThemeManager.theme_dir(), _theme_root]:
            for ext in ("png", "svg", "ico", "jpg"):
                _p = _d / f"catalog.{ext}"
                if _p.exists():
                    _found = _p; break
            if _found:
                break
        if _found:
            pix = QPixmap(str(_found))
            if not pix.isNull():
                pix = pix.scaled(16, 16,
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
                self._catalog_icon_cache = QIcon(pix)
                return self._catalog_icon_cache
        return QIcon()

    def _on_tab_icon_ready(self, inner, view, data: bytes):
        """BGスレッドから届いた画像データをメインスレッドでタブアイコンに設定"""
        try:
            pix = QPixmap()
            ok = pix.loadFromData(data)
            if ok and not pix.isNull():
                scaled = pix.scaled(16, 16,
                                    Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
                idx2 = inner.indexOf(view)
                if idx2 >= 0:
                    inner.setTabIcon(idx2, scaled)
        except Exception as e:
            pass

    def _on_tab_pane_update(self, url: str):
        """タブペインの[更新]ボタン"""
        for ti in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(ti)
            if not isinstance(pane, BoardPane):
                continue
            for ii in range(pane._tabs.count()):
                w = pane._tabs.widget(ii)
                if isinstance(w, ThreadView) and w._thread and w._thread.url == url:
                    w.reload_thread(); return
                if isinstance(w, CatalogView) and pane._board and pane._board.url == url:
                    # 手で押した更新なので、F5 等と同じ load を通す（自動更新の残り時間も戻る。
                    # reload は自動更新から呼ぶ方で、残り時間を戻さない）
                    w.load(pane._board); return

    def _on_tab_pane_close(self, url: str):
        """タブペインの[×]ボタン"""
        for ti in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(ti)
            if not isinstance(pane, BoardPane):
                continue
            for ii in range(pane._tabs.count()):
                w = pane._tabs.widget(ii)
                if isinstance(w, ThreadView) and w._thread and w._thread.url == url:
                    if pane._tabs.count() > 1:
                        # タブの×と同じく、閉じる前に知らせる。知らせないと
                        # 「最近閉じたタブ」に積まれず、返信ウインドウも残り、
                        # 自動更新からも外れない
                        pane.tab_closing.emit(w)
                        # 書きかけの返信を確かめている間に並びが変わる事がある
                        _ii = pane.indexOf(w)
                        if _ii >= 0:
                            pane._tabs.removeTab(_ii)
                            _dispose_tab_view_later(w)
                    self._refresh_tab_pane(); return

    def _on_tab_pane_select(self, url: str):
        """タブペインのアイテムクリック → 該当タブをアクティブに"""
        for ti in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(ti)
            if not isinstance(pane, BoardPane):
                continue
            for ii in range(pane._tabs.count()):
                w = pane._tabs.widget(ii)
                if isinstance(w, ThreadView) and w._thread and w._thread.url == url:
                    self._outer_tabs.setCurrentIndex(ti)
                    pane._tabs.setCurrentIndex(ii); return
        self._update_zoom_label()
        self._refresh_status_for_active_tab()

    def _refresh_status_for_active_tab(self):
        """アクティブなビューのステータス情報をステータスバーに反映"""
        inner = self._active_inner()
        if not inner:
            self._clear_thread_status(); return
        view = inner.currentWidget()
        if isinstance(view, ThreadView) and getattr(view, '_thread', None):
            view._emit_status_info(view._thread, 0)
        elif isinstance(view, CatalogView):
            view._emit_catalog_status()
        else:
            self._clear_thread_status()


    def _change_zoom(self, delta: float):
        """現在の ThreadView / CatalogView のズームを変更し表示を更新"""
        inner = self._active_inner()
        if not inner:
            return
        cur = inner.currentWidget()
        views = []
        if hasattr(cur, "_view"):
            views.append(cur._view)
        # 全タブの view も更新
        if inner:
            for i in range(inner.count()):
                w = inner.widget(i)
                if hasattr(w, "_view"):
                    views.append(w._view)
        if not views:
            return
        cur_zoom = views[0].zoomFactor()
        new_zoom = max(0.5, min(3.0, round(cur_zoom + delta, 1)))
        for v in views:
            v.setZoomFactor(new_zoom)
        self._zoom_lbl.setText(f"{int(new_zoom*100)}%")

    def _update_zoom_label(self):
        """アクティブビューのズーム率を表示"""
        inner = self._active_inner()
        if not inner:
            self._zoom_lbl.setText(f"{int(_default_zoom()*100)}%")
            return
        cur = inner.currentWidget()
        if hasattr(cur, "_view"):
            z = cur._view.zoomFactor()
            self._zoom_lbl.setText(f"{int(round(z*100))}%")
        else:
            self._zoom_lbl.setText(f"{int(_default_zoom()*100)}%")

    def _update_url_from_active(self, _=None):
        """アクティブなビューに合わせて URL バーを更新"""
        inner = self._active_inner()
        if not inner:
            return
        w = inner.currentWidget()
        # あいもげは 2BP の中だけの形（…/res/No.htm）ではなく、サイトで開ける URL を出す
        # （コピーしてブラウザで開くとエラーになっていた。打ち込んで開くのはどちらの形でも開ける）
        if isinstance(w, ThreadView) and w._thread:
            self._url_bar.setText(aimg_external_url(w._thread.url or ""))
        elif isinstance(w, CatalogView) and inner._board:
            self._url_bar.setText(aimg_external_url(inner._board.catalog_url))
        else:
            self._url_bar.clear()

    # ── アクション ────────────────────────────────────────────────────────────

    def _refresh_current(self):
        inner = self._active_inner()
        if not inner: return
        # 左右に分けている時は最後に触った側（ツールバーの［更新］と同じ）。
        # currentWidget はタブ側しか返さないので、カタログ側で F5 を押してもスレの方を
        # 更新していた（カタログは更新されず、自動更新の残り時間も戻らない）
        w = (inner.active_view() if hasattr(inner, "active_view")
             else inner.currentWidget())
        if isinstance(w, ThreadView):       w.reload_thread()
        elif isinstance(w, CatalogView) and inner._board: w.load(inner._board)
        elif isinstance(w, BoardSearchView): w.reload()

    def _refresh_board(self):
        inner = self._active_inner()
        if inner: self._show_board_catalog(inner._board)

    def _open_reply(self, board: BoardInfo, resto: int, quote_no: int, qt: str):
        inner = self._active_inner()

        def _on_success(new_no: int = 0):
            """投稿成功後: 該当スレッドを自動更新"""
            if not inner:
                return
            # 自分のレスとして記録
            if new_no and new_no > 0:
                thread_url = board.base_url + f"res/{resto}.htm"
                nos = self._settings.my_post_nos.setdefault(thread_url, [])
                if new_no not in nos:
                    nos.append(new_no)
            # スレッド履歴に「最後に書き込んだ日時」を記録
            self._settings.mark_history_posted(board.name, resto)
            self._settings.save()
            if getattr(self, "_hist_pane", None) is not None:
                try: self._hist_pane.refresh()
                except Exception: pass
            for i in range(inner.count()):
                w = inner.widget(i)
                if isinstance(w, ThreadView) and w._thread_no == resto:
                    # 投稿後スクロール設定がONなら、更新完了後に最下部へ送るフラグを立てる
                    if getattr(self._settings, "scroll_after_post", True):
                        w._scroll_bottom_after_update = True
                    w.reload_thread()
                    return

        # 同一restoのダイアログが既に開いていれば前面表示して引用追記
        if not hasattr(self, '_post_dialogs'):
            self._post_dialogs = {}
        existing = self._post_dialogs.get(resto)
        if existing is not None and existing.isVisible():
            if qt:
                existing.append_quote(qt)
            else:
                existing.raise_()
                existing.activateWindow()
            return

        # スレタイ取得（同一restoのThreadViewから）
        _thread_title = ""
        if inner:
            for _i in range(inner.count()):
                _w = inner.widget(_i)
                if isinstance(_w, ThreadView) and _w._thread_no == resto and _w._thread:
                    _thread_title = _w._thread.title or f"No.{resto}"
                    break
        dlg = PostDialog(board, self._fetcher, self._settings,
                         resto=resto, quote_text=qt,
                         on_success=_on_success, parent=self)
        dlg._thread_title = _thread_title
        self._post_dialogs[resto] = dlg
        # ダイアログが閉じたら辞書から削除
        dlg.finished.connect(lambda _, r=resto: self._post_dialogs.pop(r, None))
        # タイトルバークリック → 対応スレタブをアクティブ化
        dlg.activate_tab.connect(lambda r=resto: self._activate_thread_tab(r))
        # 投稿後ピン留め設定がONなら、投稿成功時に書き込んだスレのタブをピン打ち
        dlg.pin_after_post.connect(
            lambda no, r=resto: self._pin_posted_tab(int(no) or r))
        # 投稿後最下部スクロールは ThreadView._scroll_bottom_after_update フラグで
        # 更新完了後に行う（_on_success 内でセット）。旧 scroll_after_post の
        # 固定遅延スクロールは更新完了前に走り最下部に届かないため接続しない。
        # 返信ウインドウが前面の時のホイールを、カーソルの下のスレへ回す（eventFilter）
        dlg.installEventFilter(self)
        dlg.setModal(False); dlg.show()

    def _pin_posted_tab(self, resto: int, _tries: int = 0):
        """書き込んだスレのタブをピン留めする（投稿後ピン留め設定がONの時）。

        以前は「今表示しているタブ」を留めていた。返信ウインドウを開いたまま
        別のタブ・別の板を見ていると関係ないタブにピンが付き、書いたスレには
        マークが出ない（別のタブに切り替えるとそちらに付いている）。
        書き込んだスレ番号でタブを探して留める。

        スレ立ての直後は、そのスレのタブがまだ開かれていない（投稿成功の
        少しあとに開く）。見つからないうちは短い間だけ待って探し直す。"""
        if resto:
            for ti in range(self._outer_tabs.count()):
                pane = self._outer_tabs.widget(ti)
                if not isinstance(pane, BoardPane):
                    continue
                for i in range(pane._tabs.count()):
                    w = pane._tabs.widget(i)
                    if isinstance(w, ThreadView) and (w._thread_no or 0) == resto:
                        pane._pin_tab(w)
                        return
            # まだ開かれていないだけかもしれないので、少し待って探し直す
            if _tries < 30:
                QTimer.singleShot(
                    100, lambda r=resto, t=_tries: self._pin_posted_tab(r, t + 1))
            # それでも無い＝そのスレのタブを閉じた後。関係ないタブに付けると
            # 別のスレが留まってしまうので、この場合は何もしない。
            return
        # スレ番号が分からなかった時だけ、従来どおり表示中のスレタブを留める
        pane = self._active_inner()
        if pane is None:
            return
        w = pane.currentWidget()
        if isinstance(w, ThreadView):
            pane._pin_tab(w)

    def _reply_current(self):
        inner = self._active_inner()
        if not inner: return
        w = inner.currentWidget()
        if isinstance(w, ThreadView) and inner._board:
            # 総合（全板）の中のスレは、そのスレの本当の板へ書く
            self._open_reply(getattr(w, "_board", None) or inner._board, w._thread_no, 0, "")

    def _new_thread(self):
        inner = self._active_inner()
        if not inner:
            QMessageBox.information(self, "情報", "先に板を選択してください"); return
        board = inner._board
        import futaba2b_aimg as _aimg
        if _aimg.is_mix(board):
            QMessageBox.information(self, "スレッド作成",
                                    f"{_aimg.MIX_NAME}では、スレを立てられません。\n"
                                    "立てたい板を開いてから「スレッド作成」を押してください。")
            return

        def _on_new_thread_success(new_no: int):
            if new_no:
                print(f'[new_thread] 新スレ立て成功 No.{new_no} → タブで開く')
                # 新スレはレス1件のみのため、画像/引用モード設定だと空表示に
                # なってしまう → 通常モードを強制して開く
                self._open_thread(board, new_no, open_mode_override='')
                # 新スレ作成も「書き込み」として履歴に記録（エントリが未作成なら作る）
                if not self._settings.mark_history_posted(board.name, new_no):
                    self._settings.add_history(board.name, new_no, f"No.{new_no}", board.url)
                    self._settings.mark_history_posted(board.name, new_no)
                self._settings.save()
                if getattr(self, "_hist_pane", None) is not None:
                    try: self._hist_pane.refresh()
                    except Exception: pass
                # PostDialog等の背後に隠れないようメインウィンドウを前面化
                self.raise_()
                self.activateWindow()
            else:
                # No.が取れなかった場合はカタログを更新して対応
                print('[new_thread] 新スレNo.不明 → カタログ更新')
                # 左右に分けている時はカタログはタブに居ないので catalog_view で探す。
                # 手で立てた後の取り直しなので、自動更新の残り時間も戻す方を呼ぶ
                cur = (inner.catalog_view() if hasattr(inner, 'catalog_view')
                       else inner.widget(0))
                if hasattr(cur, '_manual_reload'):
                    cur._manual_reload()
                elif hasattr(cur, 'reload'):
                    cur.reload()

        _dlg = PostDialog(board, self._fetcher, self._settings,
                          resto=0, on_success=_on_new_thread_success, parent=self)
        # スレ立てでもピン留め設定を効かせる（従来は繋いでおらず必ず付かなかった）。
        # 新スレのタブが開くのは投稿成功の少しあとなので、_pin_posted_tab 側で
        # 開かれるのを待ってから留める。
        _dlg.pin_after_post.connect(lambda no: self._pin_posted_tab(int(no)))
        _dlg.installEventFilter(self)   # ホイールをカーソルの下のスレへ（eventFilter）
        _dlg.show()

    def _open_image_tab(self, url: str, img_list: list, idx: int):
        _mode = getattr(self._settings, "image_display_mode", 0)
        # 外部ブラウザ (http系URLのみ。ログ内相対パスはタブ表示)
        if _mode == 2 and url.startswith(("http://", "https://")):
            _open_url(url)
            return
        # 画像表示モード=ウインドウ → 専用ウインドウで開く
        if _mode == 1:
            self._open_image_window(url, img_list, idx)
            return
        inner = self._active_inner()
        if not inner: return
        # 既存の画像タブに同一URLがあれば切り替えるだけ
        for i in range(inner.count()):
            w = inner.widget(i)
            if isinstance(w, ImageTabView) and w._img_list and 0 <= w._idx < len(w._img_list):
                if w._img_list[w._idx].get("url") == url:
                    inner.setCurrentIndex(i); return
        view = ImageTabView(url, img_list, idx, self._fetcher, inner, self._settings)
        self._set_image_src_view(view, inner)
        view.set_settings(self._settings)
        view.open_settings.connect(lambda: self._open_settings("画像保存"))
        view.image_navigated.connect(self._record_recent_image)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        name = (img_list[idx].get("name", "画像")[:14]
                if img_list and 0 <= idx < len(img_list) else "画像")
        if _mode == 3:  # 隣タブ
            i = inner.insertTab(inner.currentIndex() + 1, view, f"🖼 {name}")
        else:
            i = inner.addTab(view, f"🖼 {name}")
        inner.setCurrentIndex(i)
        self._record_recent_image(url, img_list, idx)

    def _open_image_tab_bg(self, url: str, img_list: list, idx: int):
        """中クリック：画像タブを非アクティブ（バックグラウンド）で開く。既存タブがあれば何もしない。"""
        _mode = getattr(self._settings, "image_display_mode", 0)
        if _mode == 2 and url.startswith(("http://", "https://")):  # 外部ブラウザ
            _open_url(url)
            return
        # 画像表示モード=ウインドウ → 専用ウインドウで開く（フォアグラウンドにはしない）
        if _mode == 1:
            self._open_image_window(url, img_list, idx, activate=False)
            return
        inner = self._active_inner()
        if not inner: return
        # 既存の画像タブに同一URLがあれば開かない
        for i in range(inner.count()):
            w = inner.widget(i)
            if isinstance(w, ImageTabView) and w._img_list and 0 <= w._idx < len(w._img_list):
                if w._img_list[w._idx].get("url") == url:
                    return
        view = ImageTabView(url, img_list, idx, self._fetcher, inner, self._settings)
        self._set_image_src_view(view, inner)
        view.set_settings(self._settings)
        view.open_settings.connect(lambda: self._open_settings("画像保存"))
        view.image_navigated.connect(self._record_recent_image)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        name = (img_list[idx].get("name", "画像")[:14]
                if img_list and 0 <= idx < len(img_list) else "画像")
        if _mode == 3:  # 隣タブ
            inner.insertTab(inner.currentIndex() + 1, view, f"🖼 {name}")   # 非アクティブ
        else:
            inner.addTab(view, f"🖼 {name}")   # setCurrentIndex しない → 非アクティブ
        self._record_recent_image(url, img_list, idx)

    def _open_image_window(self, url: str, img_list: list, idx: int, activate: bool = True):
        """画像表示モード=ウインドウ。専用ウインドウ(1つのみ)で画像を開く。
        既存ウインドウがあれば再利用し、新しい画像に差し替える。"""
        # 元のThreadView（img_list更新追跡用）
        src = None
        inner = self._active_inner()
        if inner is not None:
            cw = inner.currentWidget()
            if isinstance(cw, ThreadView):
                src = cw
        win = self._image_window
        # 既存ウインドウが破棄済み(参照切れ)なら作り直す
        try:
            import shiboken6
            if win is not None and not shiboken6.isValid(win):
                win = self._image_window = None
        except Exception:
            pass
        if win is None:
            view = ImageTabView(url, img_list, idx, self._fetcher, None, self._settings)
            view._src_thread_view = src
            view.set_settings(self._settings)
            view.open_settings.connect(lambda: self._open_settings("画像保存"))
            view.image_navigated.connect(self._record_recent_image)
            # ウインドウモード中の中クリックは同じウインドウに表示
            view.open_image_tab_bg.connect(
                lambda u, l, i: self._open_image_window(u, l, i, activate=False))
            # 親を渡さない（独立トップレベル）。親を持つウインドウはWindowsでは
            # 常に親より前面に固定され、本体ウインドウの裏に回せないため。
            # 参照は self._image_window が保持し、終了時に closeEvent で破棄する。
            win = ImageWindow(view, self._settings, None)
            self._image_window = win
            # 初回は ImageTabView の構築時に画像がロードされる。表示は showEvent →
            # _refit_on_show が再コンポジットまで面倒を見る。
            win.show()
            self._raise_image_window(win, activate)
        else:
            view = win.image_view
            view._src_thread_view = src
            view.set_settings(self._settings)
            # ── 先に可視化・前面化してから画像を差し替える ──────────────────
            # 逆順にすると、まだ裏（未露出）のウインドウ上で <img>.src 差し替えと
            # __imgloaded__ → _force_recomposite が走ってしまう。QtWebEngine の
            # コンポジタは未露出ウインドウに新フレームを出さないため、その後 raise
            # しても前の画像が残る（ウインドウを動かすと直る）。
            win.show()
            self._raise_image_window(win, activate)
            # 画像ウインドウは使い回すため、新しい画像を開く時は初期倍率に戻す
            view.apply_default_zoom()
            view.load_image(url, img_list, idx)
        self._record_recent_image(url, img_list, idx)

    def _raise_image_window(self, win, activate: bool):
        """サムネイルクリック等での明示オープン時のみ前面へ。
        常時最前面にはしない（本体ウインドウをクリックすれば裏に回る）。"""
        if not activate:
            return
        if win.isMinimized():
            win.showNormal()
        win.raise_()
        win.activateWindow()

    def _update_image_window_img_list(self, src_view, img_list):
        """画像ウインドウ(ウインドウモード)の画像が src_view 由来なら img_list を更新する。"""
        win = getattr(self, "_image_window", None)
        if win is None:
            return
        try:
            import shiboken6
            if not shiboken6.isValid(win):
                self._image_window = None
                return
        except Exception:
            pass
        try:
            iv = win.image_view
            if iv is not None and iv._src_thread_view is src_view:
                iv.update_img_list(img_list)
        except Exception:
            pass

    def _record_recent_image(self, url: str, img_list: list, idx: int):
        """最近開いた画像を記録する"""
        # data:URI（MHTログ内蔵画像）は数MBのbase64文字列そのもの。記録すると
        # recent_images_list 経由で settings.json が肥大化し、以後の settings.save()
        # （スレ表示・カタログ更新のたび）が巨大JSON書き出しになってアプリ全体が
        # 遅くなるため記録しない（メニューから開き直す用途にも適さない）。
        if (url or "").startswith("data:"):
            return
        name = img_list[idx].get("name", "") if img_list and 0 <= idx < len(img_list) else ""
        # アクティブ板の情報を取得
        pane = self._active_inner()
        board_name = pane._board.name if pane and pane._board else ""
        board_url  = pane._board.url  if pane and pane._board else ""
        # 重複除去（同じURLは先頭に移動）
        self._recent_images = [r for r in self._recent_images if r.get("url") != url]
        self._recent_images.insert(0, {
            "url": url, "name": name,
            "board_name": board_name, "board_url": board_url,
        })
        _max = getattr(self._settings, "recent_images_max", 30)
        if len(self._recent_images) > _max:
            self._recent_images = self._recent_images[:_max]

    # ── ログ保存 共通 ────────────────────────────────────────────────────────
    def _log_save_dir(self) -> str:
        """保存先ディレクトリを返す（設定がなければ実行ファイル隣の logs/）。
        設定先が作成できない場合（ドライブ未接続等）は既定の logs/ にフォールバックし、
        保存ダイアログの表示まで処理を継続させる。"""
        import sys, os
        base_default = os.path.join(
            os.path.dirname(os.path.abspath(sys.argv[0])), "logs")
        d = getattr(self._settings, "log_save_dir", "").strip() or base_default
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as e:
            print(f"[LOG] 保存先が見つかりません: {d} ({e}) → 既定の logs/ にフォールバック")
            d = base_default
            try:
                os.makedirs(d, exist_ok=True)
            except OSError:
                pass
            try:
                self._st_log.setText("ログ保存先が見つかりません → 既定のlogsフォルダを使用")
            except Exception:
                pass
        return d

    def _log_full_path(self, thread, ext: str) -> str:
        """保存先ディレクトリ + テンプレートから完全パスを返し、必要なフォルダを作成する"""
        base = self._log_save_dir()
        rel  = self._log_filename(thread, ext)   # 例: "20240601_123456/No.123_title.html"
        full = os.path.join(base, rel)
        try:
            os.makedirs(os.path.dirname(full), exist_ok=True)
        except OSError:
            pass   # 作成不可でもパスは返す（保存ダイアログで選び直せる）
        return full

    def _log_filename(self, thread, ext: str) -> str:
        """設定のテンプレートに従いファイル名を生成する。
        変数: {no} {title} {board} {date} {time} {datetime} {逆NG}
        テンプレートに '/' が含まれる場合、先頭部分をサブフォルダとして扱う。"""
        import re, datetime
        tpl = getattr(self._settings, "log_filename_template", "No.{no}_{title}")
        now  = datetime.datetime.now()
        no   = thread.no
        # board名（二次元裏の場合はサブドメインを付加）
        if hasattr(thread, 'board') and thread.board:
            board = self._board_display_name(thread.board.name or "",
                                             getattr(thread.board, 'url', '') or "")
        else:
            board = ""
        # OP1行目
        title = ""
        if thread.res_list:
            op   = thread.res_list[0]
            raw  = (op.comment_text or "").strip()
            lines_raw = raw.splitlines()
            lines = []
            skip_bracket = False
            for _l in lines_raw:
                _s = _l.strip()
                if not _s:
                    continue
                if _s == '[':
                    skip_bracket = True
                    continue
                if skip_bracket:
                    if re.match(r'^[\w.\-:]+$', _s):
                        continue
                    if _s == ']':
                        skip_bracket = False
                        continue
                    skip_bracket = False
                if re.match(r'^\[[\w.\-:]+\]$', _s):
                    continue
                lines.append(_s)
            line = lines[0] if lines else ""
            line = re.sub(r'[\\/:*?"<>|]', '', line)
            title = line[:40]
        # 逆NG: OPがマッチした逆NGワード（レススコープ＋カタログスコープ、重複除去）
        revng = ""
        _ngf = getattr(self._settings, "ng_filter", None)
        if _ngf is not None and thread.res_list:
            _op = thread.res_list[0]
            _pats = []
            _seen: set = set()
            def _collect(_lst):
                for _w in (_lst or []):
                    _p = (_w.get("pattern") or "").strip() if isinstance(_w, dict) else ""
                    if _p and _p not in _seen:
                        _seen.add(_p)
                        _pats.append(_p)
            try:
                _collect(_ngf.get_matched_reverse_ng_words(_op))
            except Exception:
                pass
            try:
                _t = (getattr(_op, "subject", "") or "").strip() or title
                if _t:
                    class _CE:        # get_matched_reverse_ng_words_catalog は .title のみ参照
                        pass
                    _ce = _CE(); _ce.title = _t
                    _collect(_ngf.get_matched_reverse_ng_words_catalog(_ce))
            except Exception:
                pass
            revng = re.sub(r'[\\/:*?"<>|]', '', "_".join(_pats))[:60]

        # {逆NG} と {逆NG:代替文字} を先に解決する。
        # ・マッチあり → マッチ語、・マッチなし → ':' 以降の代替文字（無ければ空）。
        # str.format は {逆NG:...} を書式指定と誤解するため、ここで literal 化しておく。
        def _resolve_revng(m):
            _d = m.group(1)                       # ':' 以降（無ければ None）
            _v = revng if revng else (_d if _d is not None else "")
            return _v.replace("{", "{{").replace("}", "}}")
        tpl = re.sub(r'\{(?:逆NG|revng)(?::([^}]*))?\}', _resolve_revng, tpl)

        # テンプレート変数展開
        vars_ = dict(
            no       = no,
            title    = title,
            board    = re.sub(r'[\\/:*?"<>|]', '', board),
            date     = now.strftime("%Y%m%d"),
            time     = now.strftime("%H%M%S"),
            datetime = now.strftime("%Y%m%d_%H%M%S"),
        )
        try:
            expanded = tpl.format(**vars_)
        except (KeyError, IndexError, ValueError):
            # 未知の変数等で失敗した場合は既定テンプレートにフォールバック
            expanded = "{date}/{date}_No.{no}_{title}".format(**vars_)
        # '/' でフォルダとファイル名に分割
        parts = expanded.split('/')
        file_part = parts[-1]
        folder_parts = parts[:-1]
        # 各パートからファイル名不正文字を除去
        def _clean_part(s):
            return re.sub(r'[\\:*?"<>|]', '', s).strip("_. ")
        file_part    = _clean_part(file_part)
        folder_parts = [_clean_part(p) for p in folder_parts if p.strip()]
        return os.path.join(*folder_parts, f"{file_part}.{ext}") if folder_parts \
               else f"{file_part}.{ext}"

    def _get_thread_for_log(self):
        """アクティブな ThreadView とスレッドデータを返す。なければ None,None"""
        inner = self._active_inner()
        if not inner: return None, None
        cur = inner.currentWidget()
        if not isinstance(cur, ThreadView): return None, None
        thread = getattr(cur, '_thread', None)
        if not thread:
            self.statusBar().showMessage("スレッドが読み込まれていません", 3000)
            return None, None
        return cur, thread

    def _build_log_html(self, cur, thread) -> str:
        """方式A: ふたば原本HTMLを取得し、広告のみ除去した素のhtmを返す。
        ・user.css / THREAD_CSS / [google]Lensリンク等のアプリ要素は一切含まない
        ・NGは無視（原本どおり全レス・全画像を残す）
        ・保存時に1回フルGETして最新を取得（差分込みで完全化、失敗時はキャッシュ原本）
        ・「サムネ保存しない」加工・画像のローカル化・URL絶対化は _do_save_* 側で適用
        取得もキャッシュも無い場合、または取得した原本htmのレス数が
        モデル(全レス保持)より少ない場合は、完全なモデルから描画する。"""
        raw = None
        try:
            raw = self._fetcher.fetch_raw_thread_html(thread.board, thread.no)
        except Exception as e:
            print(f"[LOG] 原本html取得失敗: {e}")
        if not raw:
            return self._set_log_title(
                self._strip_nosave_images(
                    self._build_log_html_rendered(cur, thread), thread), thread)
        # 自動更新は差分APIのみで生htmキャッシュを更新しないため、フルGET失敗時に
        # 古いキャッシュ(=開いた時点の少ないレス数)へフォールバックすることがある。
        # 原本htmのレス数(OP1 + class=rtd) がモデルより少なければ、
        # 不足分のレスを「ふたば生htm形式」で末尾に補完する（方式A形式を維持）。
        # ※ 従来は方式B(アプリ描画)へフォールバックしていたため、保存ログに
        #   [google]等のアプリ要素が混入し「サムネ保存しない」も不発になっていた。
        model_n = len(thread.res_list)
        if model_n > 1:
            raw_n = raw.count("class=rtd") + raw.count('class="rtd"') + 1  # +1=OP
            if raw_n < model_n:
                print(f"[LOG] 原本htmレス不足 raw≈{raw_n} < model={model_n} "
                      f"→ 不足レスを生htm形式で補完")
                raw = self._append_missing_res_raw(raw, thread, raw_n)
        raw = self._apply_sodane_to_raw(raw, thread)
        return self._set_log_title(
            self._strip_nosave_images(self._strip_futaba_ads(raw), thread), thread)

    # 生htm内のそうだねリンク: <a ... class=sod id=sd12345>そうだねx7</a> / >+</a>
    _SOD_ANCHOR_RE = re.compile(
        r'<a\b([^>]*\bid=["\']?sd(\d+)["\']?[^>]*)>(.*?)</a>',
        re.IGNORECASE | re.DOTALL)
    _SOD_TEXT_RE = re.compile(r"そうだねx(\d+)")

    def _apply_sodane_to_raw(self, raw: str, thread) -> str:
        """生htmのそうだね数をモデルの最新値で書き戻す。

        自動更新は差分APIのみで生htmキャッシュを更新しないため、スレ落ち時の
        自動保存では fetch_raw_thread_html が404→キャッシュへフォールバックし、
        そうだね数がスレを開いた時点の古い値のまま保存されてしまう。
        （差分から補完したレスも生成時は常に「+」になる）
        モデル(res.sodane)は差分APIのsd値で更新され続けているため、これを反映する。
        原本htmの方が新しいこともあるので、大きい方を採用して減少させない。"""
        if not raw or not getattr(thread, "res_list", None):
            return raw
        model = {}
        for r in thread.res_list:
            try:
                model[int(r.no)] = int(getattr(r, "sodane", 0) or 0)
            except (TypeError, ValueError):
                pass
        if not model:
            return raw

        def _sub(m):
            attrs, no_s, inner = m.group(1), m.group(2), m.group(3)
            if "sod" not in attrs.lower():
                return m.group(0)
            try:
                cnt = model[int(no_s)]
            except (KeyError, ValueError):
                return m.group(0)
            cur = self._SOD_TEXT_RE.search(inner)
            if cur:
                cnt = max(cnt, int(cur.group(1)))
            if cnt <= 0:
                return m.group(0)
            return f"<a{attrs}>そうだねx{cnt}</a>"

        try:
            return self._SOD_ANCHOR_RE.sub(_sub, raw)
        except Exception as e:
            print(f"[LOG] そうだね反映エラー: {e}")
            return raw

    def _op_thread_name(self, thread) -> str:
        """0レスめ(OP)のスレ名（ブラウザtitle用）。OPコメント先頭の有効行→題名→
        thread.title の順でフォールバック。ファイル名生成と同じくOP先頭行を優先する。"""
        import re as _re
        try:
            op = thread.res_list[0]
        except Exception:
            op = None
        if op is not None:
            _txt = getattr(op, "comment_text", "") or ""
            # IP表示（・3・等）の先頭 [ホスト名] を除去。保存ログでは
            # [<font>host</font>] の構造が get_text で「[」「host」「]」に行分割され、
            # 行単位のスキップ（下のフルライン判定）をすり抜けて先頭行が「[」になる
            # ため、改行を跨いだ括弧ブロックごと取り除く。誤除去防止のため内容は
            # ASCIIのホスト/IP形状＝「ドット1個以上（host/IPv4）またはコロン2個
            # 以上（IPv6）」に限定（[雑談]や[2:22]のようなタイトル括弧は保持）。
            _txt = _re.sub(
                r'^\s*\[\s*(?=[^\]]*(?:\.|:[^\]]*:))[A-Za-z0-9.\-:\s]+\]\s*', '', _txt)
            for _l in _txt.splitlines():
                _s = _l.strip()
                if _s and not _re.match(r'^\[[\w.\-:]+\]$', _s):
                    return _s[:80]
            sub = (getattr(op, "subject", "") or "").strip()
            if sub:
                return sub[:80]
        t = (getattr(thread, "title", "") or "").rsplit(" - ", 1)[0].strip()
        return t[:80] or f"No.{getattr(thread, 'no', '')}"

    def _set_log_title(self, html: str, thread) -> str:
        """保存HTMLの<title>を0レスめのスレ名に置換する（無ければ</head>直前に挿入）。
        原本futabaの切り詰め/汎用title・空titleのままだとブラウザのタブに
        ファイル名(20260625_No…)が出てしまうのを防ぐ。"""
        import re as _re, html as _hm
        name = self._op_thread_name(thread)
        if not name:
            return html
        tag = f"<title>{_hm.escape(name)}</title>"
        if _re.search(r"<title>.*?</title>", html, _re.I | _re.S):
            return _re.sub(r"<title>.*?</title>", lambda _m: tag, html,
                           count=1, flags=_re.I | _re.S)
        if _re.search(r"</head>", html, _re.I):
            return _re.sub(r"</head>", lambda _m: tag + "</head>", html,
                           count=1, flags=_re.I)
        return html

    def _append_missing_res_raw(self, raw: str, thread, raw_n: int) -> str:
        """生futaba htm に、モデルの不足レス(res_list[raw_n:])を
        ふたば生htm形式の返信ブロックとして末尾(スレッド終了直前)に挿入する。
        方式Aの構造(<a href=本画像><img src=サムネ>)を保つため、
        「サムネ保存しない」差し替え・メディア収集・ローカル化が正しく機能する。"""
        try:
            missing = thread.res_list[raw_n:]
        except Exception:
            return raw
        if not missing:
            return raw
        blocks = []
        # 名前欄の無い板（img 等）は原本にも「無念 Name としあき」が無いので書かない
        _hn = getattr(getattr(thread, "board", None), "has_name_field", True)
        for r in missing:
            if getattr(r, "is_op", False):
                continue
            blocks.append(self._res_to_raw_reply_html(r, has_name_field=_hn))
        if not blocks:
            return raw
        inject = "".join(blocks)
        # 挿入アンカー（優先順）: clear:left div → スレッド終了コメント → </body>
        for anchor in ('<div style="clear:left"></div>',
                       '<!--スレッド終了-->',
                       '</body>'):
            pos = raw.find(anchor)
            if pos >= 0:
                return raw[:pos] + inject + raw[pos:]
        return raw + inject

    def _res_to_raw_reply_html(self, res, has_name_field: bool = True) -> str:
        """ResData 1件を、ふたば生htm形式の返信ブロック(<table>...</table>)に変換する。"""
        import html as _hm
        no   = res.no
        name = _hm.escape(res.name or "としあき")
        dts  = _hm.escape(res.datetime_str or "")
        ids  = res.id_str or ""
        # cnw = 日時 + " ID:xxxx"（datetime_str に既に ID: を含む場合は二重付与しない）
        if ids and "ID:" not in dts:
            cnw = f"{dts} ID:{_hm.escape(ids)}"
        else:
            cnw = dts
        rsc = res.res_idx if res.res_idx else ""
        # 画像部
        img_part = ""
        bq_style = ""
        if res.image_url:
            iu    = res.image_url
            tu    = res.thumb_url or iu
            iname = _hm.escape(res.image_name or iu.rsplit("/", 1)[-1])
            fsz   = res.file_size_bytes or 0
            tw    = getattr(res, "thumb_w", 0) or 0
            th    = getattr(res, "thumb_h", 0) or 0
            if tw > 0 and th > 0:
                _wh     = f" width={tw} height={th}"
                _istyle = ""
            else:
                # サムネ寸法が無い差分追記レスは width/height が付かず、かつ /src/(原寸)を
                # 参照するため外部ブラウザで等倍表示になる。CSSでサムネ相当(250px)に
                # 上限を掛けて縮小する（アスペクト比はブラウザが維持）。
                _wh     = ""
                _istyle = " style=\"max-width:250px;max-height:250px;width:auto;height:auto\""
            img_part = (
                f"<br> &nbsp; &nbsp; <a href=\"{iu}\" target='_blank'>{iname}</a>"
                f"-({fsz} B) <br>"
                f"<a href=\"{iu}\" target='_blank'>"
                f"<img src='{tu}' border=0 align=left{_wh}{_istyle} hspace=20 "
                f"alt=\"{fsz} B\" loading=\"lazy\"></a>"
            )
            bq_style = ' style="margin-left:286px;"'
        comment = res.comment_html or ""
        # そうだね数（0なら原本と同じ「+」表記）
        try:
            _sod_n = int(getattr(res, "sodane", 0) or 0)
        except (TypeError, ValueError):
            _sod_n = 0
        _sod_txt = f"そうだねx{_sod_n}" if _sod_n > 0 else "+"
        _name_part = (f'<span class="csb">{_hm.escape(res.csb or "無念")}</span>Name'
                      f'<span class="cnm">{name}</span>') if has_name_field else ""
        return (
            f"<table border=0><tr><td class=rts>…</td><td class=rtd>"
            f'<span id="delcheck{no}" class="rsc">{rsc}</span>'
            f'{_name_part}'
            f'<span class="cnw">{cnw}</span>'
            f'<span class="cno">No.{no}</span>'
            f'<a href="javascript:void(0);" onclick="sd({no});return(false);" '
            f'class=sod id=sd{no}>{_sod_txt}</a>'
            f"{img_part}"
            f"<blockquote{bq_style}>{comment}</blockquote>"
            f"</td></tr></table>\n"
        )

    def _strip_futaba_ads(self, html: str) -> str:
        """ふたば原本HTMLから広告・トラッキングを除去する。
        ・<script>/<iframe>/<ins>/<noscript> を全除去（広告・計測・SPタグはここに集約）
        ・既知の広告ブロック(id/class)を除去
        本文(レスのtable構造・画像リンク・フォーム)は残す。"""
        try:
            from bs4 import BeautifulSoup, Comment
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return html
        # コメントノードを除去（ふたばのコメントは広告コードやレイアウトマーカーのみで
        # 本文価値が無く、コメント内に閉じ込められた広告ブートストラップを一掃する）
        for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
            try:
                c.extract()
            except Exception:
                pass
        for tag in soup.find_all(["script", "iframe", "ins", "noscript"]):
            try:
                tag.decompose()
            except Exception:
                pass
        _AD_IDS = {"rightad", "rightadfloat", "radtop"}
        _AD_CLASSES = {"tue2", "dmps", "rad", "radabs"}
        # 親を先に除去すると子(リスト内)が無効化されるため、先に対象を収集する
        targets = []
        for el in soup.find_all(id=True):
            _id = el.get("id", "")
            if _id in _AD_IDS or _id.startswith("ads-") or (
                    len(_id) == 32 and all(c in "0123456789abcdef" for c in _id)):
                targets.append(el)
        for el in soup.find_all(class_=True):
            cls = el.get("class", [])
            if isinstance(cls, str):
                cls = cls.split()
            if any(c in _AD_CLASSES for c in cls):
                targets.append(el)
        for el in targets:
            try:
                if getattr(el, "decomposed", False) or el.attrs is None:
                    continue
                el.decompose()
            except Exception:
                pass
        return str(soup)

    def _strip_nosave_images(self, html: str, thread) -> str:
        """保存対象外レスの画像（サムネ/本画像リンク）を保存HTMLから除去する。
        対象 = 削除レス(is_deleted) ＋ NGレス（NGワード/NG画像マッチ、または
        手動NG登録 ng_hidden_res_nos = フッタNG・delして非表示で登録したレス）。
        これらの画像/サムネのファイル名(basename)で一致する <img>・<a href> を削るので、
        保存ログに対象レスの画像が残らず、後段のメディア収集(URL正規表現)にも
        引っかからずダウンロード/埋め込みもされない。レス本文はそのまま残す。"""
        if not thread:
            return html
        _ng = getattr(self._settings, "ng_filter", None)
        _hidden = set(self._settings.ng_hidden_res_nos.get(getattr(thread, "url", "") or "", []))
        def _is_nosave(r) -> bool:
            if getattr(r, "is_deleted", False):
                return True
            if getattr(r, "no", None) in _hidden:
                return True
            if _ng is not None:
                try:
                    if _ng.is_ng(r):
                        return True
                    if getattr(r, "image_url", "") and _ng.is_ng_image(r):
                        return True
                except Exception:
                    pass
            return False
        names: set[str] = set()
        for r in getattr(thread, "res_list", []) or []:
            if not _is_nosave(r):
                continue
            for u in (getattr(r, "image_url", ""), getattr(r, "thumb_url", "")):
                if u:
                    bn = u.rsplit("/", 1)[-1].split("?")[0]
                    if bn:
                        names.add(bn)
        if not names:
            return html
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return html
        def _bn(u: str) -> str:
            return (u or "").rsplit("/", 1)[-1].split("?")[0]
        # サムネ<img>（多くは <a href=本画像> に内包）→ 内包する<a>ごと削除
        for img in list(soup.find_all("img", src=True)):
            if _bn(img.get("src", "")) in names:
                a = img.find_parent("a")
                try:
                    (a or img).decompose()
                except Exception:
                    pass
        # 本画像へのテキストリンク（ファイル名リンク）→ 削除
        for a in list(soup.find_all("a", href=True)):
            if _bn(a.get("href", "")) in names:
                try:
                    a.decompose()
                except Exception:
                    pass
        return str(soup)

    def _replace_thumb_urls_with_src_raw(self, html: str) -> str:
        """方式A「サムネ保存しない」用: 原本htm内の画像レスについて、
        サムネ<img>のsrcを本画像URL(同<a>のhref)に差し替える。
        ・<a href="本画像"><img src="サムネ" width=W height=H></a> 構造を対象
        ・動画(.mp4/.webm等)のサムネは差し替えない（thumb/に保存して参照）
        ・width/heightはサムネ寸法のまま残し、本画像を縮小表示させる"""
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return html
        import re as _re
        _vid = _re.compile(r'\.(mp4|webm|mov|avi|mkv)$', _re.IGNORECASE)
        _img = _re.compile(r'\.(jpg|jpeg|png|gif|webp|bmp)$', _re.IGNORECASE)
        for a in soup.find_all("a", href=True):
            img = a.find("img")
            if not img or not img.get("src"):
                continue
            href = a["href"]
            base = href.split("?")[0]
            if _vid.search(base):
                continue            # 動画サムネは保持
            if not _img.search(base):
                continue            # 画像以外のリンクは対象外
            img["src"] = href       # サムネ→本画像（寸法はそのまま）
        return str(soup)

    def _build_local_html_raw(self, html: str, thread, folder_name: str,
                              no_thumb: bool = False,
                              show_progress: bool = True,
                              ul_dir: str = ""):
        """方式A: 原本htm内のメディア(本画像/動画 = /src/、サムネ = /thumb/)を
        ローカルにDLし、htm内のURL参照を相対パスに書き換えた
        (html_local, media_files) を返す。NGは無視（原本どおり全て保存）。
        ul_dir を渡し「うｐろだも含める」が入なら、本文のうｐろだのファイルも
        取って folder/uploader/ に入れる（その分の値は _LogFile＝手元の場所）。"""
        import re
        from urllib.parse import urljoin
        media_files: dict = {}
        if not thread:
            return html, media_files
        save_img = getattr(self._settings, "log_save_images", True)
        save_vid = getattr(self._settings, "log_save_videos", True)
        base = thread.board.base_url
        _vid = re.compile(r'\.(mp4|webm|mov|avi|mkv)$', re.IGNORECASE)
        _src_re   = re.compile(r'(?:href|src)=["\']([^"\']*?/src/[^"\']+)["\']', re.IGNORECASE)
        _thumb_re = re.compile(r'src=["\']([^"\']*?/thumb/[^"\']+)["\']', re.IGNORECASE)
        # rel(原本htmの記述) -> (絶対URL, ファイル名)
        src_set: dict = {}
        thumb_set: dict = {}
        for m in _src_re.finditer(html):
            rel = m.group(1)
            absu = urljoin(base, rel)
            fn = absu.rsplit('/', 1)[-1].split('?')[0]
            is_v = bool(_vid.search(fn))
            if is_v and not save_vid:
                continue
            if (not is_v) and not save_img:
                continue
            src_set[rel] = (absu, fn)
        # サムネ収集: 通常は全サムネ。no_thumb時は画像サムネは本画像に差替済みなので
        # 残るthumb参照(=動画サムネ)のみ収集される
        for m in _thumb_re.finditer(html):
            rel = m.group(1)
            absu = urljoin(base, rel)
            fn = absu.rsplit('/', 1)[-1].split('?')[0]
            thumb_set[rel] = (absu, fn)
        all_items = list(src_set.values()) + list(thumb_set.values())
        media_data = (self._download_media(all_items, show_progress=show_progress)
                      if all_items else {})
        for rel, (absu, fn) in src_set.items():
            raw = media_data.get(absu)
            if not raw:
                continue
            relpath = f"{folder_name}/src/{fn}"
            media_files[relpath] = raw
            html = html.replace(rel, relpath)
        for rel, (absu, fn) in thumb_set.items():
            raw = media_data.get(absu)
            if not raw:
                continue
            relpath = f"{folder_name}/thumb/{fn}"
            media_files[relpath] = raw
            html = html.replace(rel, relpath)
        if ul_dir and getattr(self._settings, "log_save_uploader", True):
            try:
                html = self._localize_uploader_files(
                    html, folder_name, media_files, ul_dir, show_progress)
            except Exception as e:
                print(f"[LOG] うｐろだのファイルの保存でエラー（飛ばします）: {e}")
        return html, media_files

    # ── ログ保存: うｐろだのファイル ────────────────────────────────────────
    # 本文の文字として書かれたうｐろだのファイル名（f391939.zip など）を拾い、
    # ファイルを取ってログに入れ、名前をそのファイルへのリンクにする。
    # 中身が何でも入れる（zip・動画・画像…）。うｐろだから消えていたら飛ばす。
    _UL_NOTEXT_TAGS = ("script", "style", "title", "textarea")
    _UL_TOKEN_RE = re.compile(r'(<!--.*?-->|<[^>]*>)', re.S)
    _UL_TAG_RE   = re.compile(r'<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9]*)')

    def _uploader_patterns(self):
        """[(正規表現, うｐろだ, 取れるか)]。取れる＝URL の最後がファイル名そのもの
        （中継のページや認証付きの所は、取ってもファイルにならない）"""
        from futaba2b_html import _UL_FLAGS
        out = []
        for ul in getattr(self._settings, "uploader_links", None) or []:
            try:
                rx = re.compile(ul["pattern"], _UL_FLAGS)
            except Exception:
                continue
            tpl = ul.get("url") or ""
            out.append((rx, ul, tpl.endswith("/$MATCH") and tpl.count("$MATCH") == 1))
        return out

    @staticmethod
    def _uploader_matches(text: str, pats) -> list:
        """text 中のうｐろだの名前 [(開始, 終了, 名前, URL か None)]。
        重なりは返信の画面（_apply_uploaders）と同じく先に始まる方。取れない所は URL None"""
        ms = []
        for rx, ul, ok in pats:
            for m in rx.finditer(text):
                ms.append((m.start(), m.end(), m.group(0), ul, ok))
        ms.sort(key=lambda x: x[0])
        out, pos = [], 0
        for st, en, name, ul, ok in ms:
            if st < pos:
                continue
            pos = en
            out.append((st, en, name, ul["url"].replace("$MATCH", name) if ok else None))
        return out

    def _localize_uploader_files(self, html: str, folder_name: str,
                                 media_files: dict, ul_dir: str,
                                 show_progress: bool = True) -> str:
        pats = self._uploader_patterns()
        if not any(ok for _rx, _ul, ok in pats):
            return html
        toks = self._UL_TOKEN_RE.split(html)
        # 1) 拾う（<a> の中の文字も拾う。アプリで描いた控えのログでは名前がリンクの中）
        depth = {t: 0 for t in self._UL_NOTEXT_TAGS + ("a",)}
        items, seen = [], set()
        text_at = []          # (トークンの位置, <a> の中か)
        for i, tok in enumerate(toks):
            if not tok:
                continue
            if tok.startswith("<"):
                m = self._UL_TAG_RE.match(tok)
                if m and m.group(2).lower() in depth and not tok.endswith("/>"):
                    name = m.group(2).lower()
                    depth[name] = max(0, depth[name] + (-1 if m.group(1) else 1))
                continue
            if any(depth[t] for t in self._UL_NOTEXT_TAGS):
                continue
            ms = self._uploader_matches(tok, pats)
            if not ms:
                continue
            text_at.append((i, depth["a"] > 0, ms))
            for _st, _en, name, url in ms:
                if url and url not in seen:
                    seen.add(url); items.append((url, name))
        if not items:
            return html
        # 2) 取る（消えていたら飛ばす）
        got = self._fetch_uploader_files(items, ul_dir, show_progress=show_progress)
        if not got:
            return html
        rel_of, used = {}, set()
        for url, name in items:
            if url not in got:
                continue
            fn = re.sub(r'[\\/:*?"<>|]', "_", name) or "file"
            base, n = fn, 2
            while fn.lower() in used:            # 別のうｐろだの同じ名前
                fn = f"{n}_{base}"; n += 1
            used.add(fn.lower())
            rel = f"{folder_name}/uploader/{fn}"
            rel_of[url] = rel
            media_files[rel] = _LogFile(got[url])
        # 3) 名前をリンクにする（もうリンクの中にある名前はそのまま）
        for i, in_a, ms in text_at:
            if in_a:
                continue
            tok, out, pos = toks[i], [], 0
            for st, en, name, url in ms:
                rel = rel_of.get(url) if url else None
                if not rel:
                    continue
                out.append(tok[pos:st])
                out.append(f'<a href="{rel}" class="ul-local">{name}</a>')
                pos = en
            if out:
                out.append(tok[pos:])
                toks[i] = "".join(out)
        html = "".join(toks)
        # 元からそのファイルの URL へのリンクだった所も手元へ。印が無ければ付ける
        # （2BP で開き直した時に、相対のままのリンクにならないように）
        def _a_tag(m):
            tag = m.group(0)
            for url, rel in rel_of.items():
                if f'"{url}"' in tag:
                    tag = tag.replace(f'"{url}"', f'"{rel}"')
                    if "class=" not in tag:
                        tag = tag[:-1].rstrip("/").rstrip() + ' class="ul-local">'
                    break
            return tag
        html = re.sub(r'<a\b[^>]*>', _a_tag, html)
        # アプリで描いた控えのログ: リンク・サムネの URL も手元へ
        for url, rel in rel_of.items():
            html = (html.replace(f'"{url}"', f'"{rel}"')
                        .replace(f'"{url}#', f'"{rel}#')
                        .replace(f"'{url}'", f"'{rel}'"))
        return html

    def _fetch_uploader_files(self, items: list, ul_dir: str,
                              show_progress: bool = True) -> dict:
        """[(url, 名前)] を ul_dir に取る。{url: 置いた場所}（取れた物だけ）。
        大きいことがあるので、画像の控えには入れず少しずつファイルへ書く。
        同じ ul_dir なら一度取った物・取れなかった物は取りに行かない
        （自動保存で HTML と ZIP の両方を作る時に二度取らない）。"""
        import concurrent.futures, time as _time
        from threading import Lock
        got, lock = {}, Lock()
        done, canceled = [0], [False]
        dlg = None
        if show_progress:
            from PySide6.QtWidgets import QProgressDialog
            dlg = QProgressDialog("うｐろだのファイルを取っています...", "キャンセル",
                                  0, len(items), self)
            dlg.setWindowModality(Qt.WindowModality.WindowModal)
            dlg.setMinimumDuration(300)
            dlg.setValue(0)

        def _one(item):
            url, name = item
            path = None
            try:
                path = self._fetch_uploader_file(url, ul_dir, canceled)
            except Exception as e:
                print(f"[LOG] うｐろだのファイルでエラー（飛ばします）: {url} {e}")
            with lock:
                if path:
                    got[url] = path
                done[0] += 1
                if dlg is not None:
                    self._main_thread_call.emit(lambda n=done[0], f=name:
                        (dlg.setValue(n), dlg.setLabelText(f)))

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            futs = [ex.submit(_one, it) for it in items]
            while not all(f.done() for f in futs):
                if dlg is not None:
                    QApplication.processEvents()
                    if dlg.wasCanceled():
                        canceled[0] = True
                _time.sleep(0.05)
        if dlg is not None:
            dlg.setValue(len(items))
        if canceled[0]:
            return {}
        return got

    def _fetch_uploader_file(self, url: str, ul_dir: str, canceled) -> str | None:
        """1つ取って置いた場所を返す。消えていた・取れない時は None（飛ばす）。
        うｐろだから取れなくても、2BP が控えている物（見た画像など）があればそれを使う。"""
        import hashlib, shutil, time as _time
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
        dst = os.path.join(ul_dir, key)
        none_mark = dst + ".none"
        if os.path.exists(dst):
            return dst
        if os.path.exists(none_mark):
            return None
        f = self._fetcher
        net_url, hdr = f._image_request(url)
        # 中身はそのまま欲しい（画像の Accept だと .jpg に WebP が返る所がある）
        hdr["Accept"] = "*/*"
        part = dst + ".part"
        why = ""
        for attempt in range(2):
            if canceled[0]:
                return None
            try:
                with f.session.get(net_url, headers=hdr, timeout=f.timeout,
                                   stream=True) as r:
                    if r.status_code in (403, 404, 410):
                        why = f"HTTP {r.status_code}"
                        break
                    r.raise_for_status()
                    ctype = (r.headers.get("content-type") or "").lower()
                    if ("text/html" in ctype and not url.lower().split("?")[0]
                            .endswith((".htm", ".html"))):
                        why = "ファイルの代わりにページが返った"
                        break
                    n = 0
                    with open(part, "wb") as fp:
                        for chunk in r.iter_content(256 * 1024):
                            if canceled[0]:
                                raise IOError("中止")
                            if chunk:
                                fp.write(chunk); n += len(chunk)
                    if n == 0:
                        why = "空"
                        break
                    if not f.content_length_ok(r.headers, n):
                        raise IOError(f"途中までしか届きませんでした "
                                      f"({n}/{r.headers.get('content-length')} バイト)")
                os.replace(part, dst)
                print(f"[LOG] うｐろだのファイルを保存 {url} {n // 1024}KB")
                return dst
            except Exception as e:
                why = str(e)
                if attempt == 0 and not canceled[0]:
                    _time.sleep(2)
                    continue
        try:
            if os.path.exists(part):
                os.remove(part)
        except OSError:
            pass
        if canceled[0]:
            return None
        try:
            data = f._img_cache.get(url)
            if data:
                with open(dst, "wb") as fp:
                    fp.write(data)
                return dst
            cp = f._img_disk_path(url)
            if cp.exists():
                shutil.copyfile(str(cp), dst)
                print(f"[LOG] うｐろだから取れず、控えを使いました {url}（{why}）")
                return dst
        except Exception:
            pass
        try:
            open(none_mark, "w").close()
        except OSError:
            pass
        print(f"[LOG] うｐろだのファイルを取れませんでした（飛ばします） {url}（{why}）")
        return None

    def _absolutize_futaba_urls(self, html: str, base_url: str) -> str:
        """ローカル化後に残るルート相対(/...)・プロトコル相対(//...)のURLを
        サーバ基準で絶対URL化する。ローカル化済みパス(folder/...)は純相対のため対象外。"""
        import re
        from urllib.parse import urlparse
        try:
            pu = urlparse(base_url)
            origin = f"{pu.scheme}://{pu.netloc}"
        except Exception:
            return html
        def _repl(m):
            attr, q, val = m.group(1), m.group(2), m.group(3)
            if val.startswith("//"):
                return f'{attr}={q}{pu.scheme}:{val}{q}'
            if val.startswith("/"):
                return f'{attr}={q}{origin}{val}{q}'
            return m.group(0)
        return re.sub(r'\b(href|src|action)=(["\'])([^"\']*)\2', _repl, html)

    def _build_log_html_rendered(self, cur, thread) -> str:
        """旧方式(アプリ描画)。原本htmが取得もキャッシュもできない場合のフォールバック。
        スレッドHTMLを生成してbody中身を返す（広告除去済み）"""
        from futaba2b_html import thread_to_html, THREAD_CSS
        import re, html as _hm
        _ul = getattr(self._settings, "uploader_links", [])
        _ng = getattr(cur, '_ng', None) or self._settings.ng_filter
        html_body, _ = thread_to_html(
            thread,
            ng_filter=_ng,
            hidden_nos=self._settings.ng_hidden_res_nos.get(thread.url, []),
            ng_settings=self._settings,
            uploaders=_ul,
            for_save=True,   # 新着セパレータをログに残さない
        )
        clean = re.sub(r'<script\b[^>]*>.*?</script>', '', html_body,
                       flags=re.DOTALL | re.IGNORECASE)
        clean = re.sub(r'<ins\b[^>]*>.*?</ins>', '', clean,
                       flags=re.DOTALL | re.IGNORECASE)
        clean = re.sub(r'<iframe\b[^>]*>.*?</iframe>', '', clean,
                       flags=re.DOTALL | re.IGNORECASE)
        # 新着帯（new-res クラス）を除去して保存
        clean = re.sub(r'\bnew-res\b', '', clean)
        m = re.search(r'<body[^>]*>(.*?)</body>', clean, re.DOTALL | re.IGNORECASE)
        body_content = m.group(1) if m else clean
        # スレタイを使用（ｷﾀ━スレなど <title> が板名になるケース対策）
        _title_text = thread.title or f"No.{thread.no}"
        title = _hm.escape(_title_text)
        return (
            '<!DOCTYPE html>\n<html lang="ja">\n<head>\n'
            '<meta charset="utf-8">\n'
            f'<title>{title}</title>\n'
            f'<style>\n{THREAD_CSS}\n</style>\n'
            '</head>\n<body>\n'
            f'{body_content}\n'
            '</body>\n</html>\n'
        )

    def _download_media(self, urls: list[tuple[str,str]],
                        parent=None,
                        show_progress: bool = True) -> dict[str,bytes]:
        """(url, filename) リストを並列ダウンロード。{url: bytes} を返す。
        show_progress=False の場合はダイアログを作らない（バックグラウンドスレッドから安全に呼べる）。
        fetcher の메모리/ディスクキャッシュを活用し、ThreadPoolExecutor で並列取得。"""
        import concurrent.futures
        from threading import Lock

        if not urls:
            return {}

        data: dict[str, bytes] = {}
        lock = Lock()
        completed = [0]
        canceled  = [False]

        # プログレスダイアログ（メインスレッドからの呼び出し時のみ）
        dlg = None
        if show_progress:
            from PySide6.QtWidgets import QProgressDialog
            from PySide6.QtCore import Qt
            dlg = QProgressDialog("画像・動画をダウンロード中...", "キャンセル",
                                   0, len(urls), parent or self)
            dlg.setWindowModality(Qt.WindowModality.WindowModal)
            dlg.setMinimumDuration(300)
            dlg.setValue(0)

        def _fetch_one(item):
            url, fname = item
            if canceled[0]:
                return
            raw = None
            try:
                # fetch_image_bytes はメモリ→ディスク→HTTPの順でキャッシュ活用
                # スレ落ち直後の一時的404を救済するため retry_404=True
                raw = self._fetcher.fetch_image_bytes(url, retry_404=True)
            except Exception:
                pass
            with lock:
                if raw:
                    data[url] = raw
                completed[0] += 1
                if dlg is not None:
                    # プログレスはメインスレッドから更新（BGスレッドからのQTimerは禁止）
                    self._main_thread_call.emit(lambda n=completed[0], f=fname:
                        (dlg.setValue(n), dlg.setLabelText(f)))

        workers = min(getattr(self._settings, 'download_workers', 4), len(urls))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_fetch_one, item) for item in urls]
            import time as _time
            while not all(f.done() for f in futures):
                if dlg is not None:
                    QApplication.processEvents()
                    if dlg.wasCanceled():
                        canceled[0] = True
                        break
                _time.sleep(0.05)
            concurrent.futures.wait(futures, timeout=30)

        if dlg is not None:
            dlg.setValue(len(urls))
        return data

    # ── HTML 保存 ────────────────────────────────────────────────────────────
    def _save_log(self, fmt: str = "html"):
        """fmt: 'html' | 'mht' | 'zip'"""
        cur, thread = self._get_thread_for_log()
        if not thread: return

        ext_map  = {"html": "html", "mht": "mht", "zip": "zip"}
        flt_map  = {
            "html": "HTML ファイル (*.html *.htm);;すべてのファイル (*)",
            "mht":  "MHT ファイル (*.mht *.mhtml);;すべてのファイル (*)",
            "zip":  "ZIP ファイル (*.zip);;すべてのファイル (*)",
        }
        ext = ext_map[fmt]
        default_path = self._log_full_path(thread, ext)

        path, _ = QFileDialog.getSaveFileName(
            self, "ログを保存", default_path, flt_map[fmt])
        if not path: return

        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            save_html = self._build_log_html(cur, thread)
            if fmt == "html":
                self._do_save_html(path, save_html, thread)
            elif fmt == "mht":
                self._do_save_mht(path, save_html, thread)
            else:
                self._do_save_zip(path, save_html, thread)
            self.statusBar().showMessage(f"保存しました: {path}", 5000)
        except Exception as e:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "保存エラー", str(e))

    # ── スクリーンショット保存 ────────────────────────────────────────────
    def _get_view_for_screenshot(self):
        """スクショ対象ビュー（ThreadView/CatalogView）と既定保存パスを返す。
        対象タブでなければ (None, "")。"""
        inner = self._active_inner()
        # 左右に分けている時は、最後に触った側（カタログ側も）を撮る
        cur = None
        if inner is not None:
            cur = (inner.active_view() if hasattr(inner, "active_view")
                   else inner.currentWidget())
        if isinstance(cur, ThreadView):
            thread = getattr(cur, '_thread', None)
            if thread:
                return cur, self._log_full_path(thread, "png")
        elif isinstance(cur, CatalogView):
            import re as _re, datetime as _dt
            b = getattr(cur, '_board', None)
            name = _re.sub(r'[\\/:*?"<>|]', '_', getattr(b, 'name', '') or 'catalog')
            ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            full = os.path.join(self._log_save_dir(), f"カタログ_{name}_{ts}.png")
            try:
                os.makedirs(os.path.dirname(full), exist_ok=True)
            except OSError:
                pass
            return cur, full
        return None, ""

    def _screenshot_action(self, kind: str, dest: str):
        """スクリーンショット共通入口（メニューバー/保存ボタンメニューから）。
        kind: full=全体（分割保存対応） / region=選択範囲 / view=表示部分
        dest: file=PNG保存 / clip=クリップボード"""
        tview, default_path = self._get_view_for_screenshot()
        if not tview:
            self.statusBar().showMessage(
                "スレッドまたはカタログのタブで実行してください", 4000)
            return
        if kind == "full":
            if dest == "clip":
                self._capture_thread_screenshot(tview, "", to_clipboard=True)
            else:
                path = self._ask_screenshot_path(default_path)
                if path:
                    self._capture_thread_screenshot(tview, path)
        elif kind == "view":
            self._capture_viewport(tview, default_path, dest == "clip")
        elif kind == "region":
            self._capture_region(tview, default_path, dest == "clip")

    def _ask_screenshot_path(self, default_path: str) -> str:
        """PNG保存先を選ばせて返す（キャンセルは空文字）"""
        path, _ = QFileDialog.getSaveFileName(
            self, "スクリーンショットで保存", default_path,
            "PNG 画像 (*.png);;すべてのファイル (*)")
        if path:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
            except Exception:
                pass
        return path

    def _hide_scrollbar_then(self, page, fn):
        """スクロールバー非表示CSSを注入し、描画反映後に fn() を実行する（grab用）"""
        page.runJavaScript(
            "if(!document.getElementById('_sscap')){"
            "var s=document.createElement('style');s.id='_sscap';"
            "s.textContent='::-webkit-scrollbar{display:none!important}';"
            "document.head.appendChild(s);}")
        QTimer.singleShot(80, fn)

    @staticmethod
    def _restore_scrollbar(page):
        page.runJavaScript("var e=document.getElementById('_sscap');if(e)e.remove();")

    def _capture_viewport(self, tview, default_path: str, to_clipboard: bool):
        """表示部分（ビューポート）を1枚キャプチャして保存/コピー"""
        web = tview._view
        page = web.page()
        def _shot():
            pm = web.grab()
            self._restore_scrollbar(page)
            if pm.isNull() or pm.height() == 0:
                QMessageBox.warning(self, "スクリーンショット",
                                    "画面のキャプチャに失敗しました。")
                return
            self._output_pixmap(pm, default_path, to_clipboard, "表示部分")
        self._hide_scrollbar_then(page, _shot)

    def _capture_region(self, tview, default_path: str, to_clipboard: bool):
        """範囲選択オーバーレイで指定した範囲をキャプチャして保存/コピー。
        ドラッグで画面の上下端に近づくとページが自動スクロールし、
        1画面を超える縦長の範囲も選択できる（スクロールしながら結合撮影）。"""
        web = tview._view
        page = web.page()
        def _begin():
            def _with_scroll(y0):
                try:
                    y0 = int(y0 or 0)
                except Exception:
                    y0 = 0
                def _done(rect):
                    if rect is None:
                        # キャンセル: 自動スクロールした分を元に戻す
                        self._restore_scrollbar(page)
                        page.runJavaScript(f"window.scrollTo(0,{y0});")
                        return
                    self._capture_page_region(tview, rect, y0,
                                              default_path, to_clipboard)
                _RegionSelectOverlay(tview, web, _done,
                                     page=page, scroll_base=y0)
            page.runJavaScript("window.scrollY", _with_scroll)
        self._hide_scrollbar_then(page, _begin)

    def _capture_page_region(self, tview, rect, y0: int,
                             default_path: str, to_clipboard: bool):
        """ページ座標(表示時scrollY=y0原点)の矩形 rect をスクロールしながら
        キャプチャして1枚に結合し、保存/コピーする。撮影後は y0 に復帰。"""
        import math
        from PySide6.QtGui import QImage, QPainter
        web = tview._view
        page = web.page()
        SEG_MAX = 28000   # 出力1枚の最大高さ（デバイスpx。QImage/PNG上限の安全圏）
        WAIT = 250        # スクロール後の描画待ち(ms)
        top_abs = y0 + rect.top()
        bottom_abs = y0 + rect.bottom() + 1
        st = {"img": None, "painter": None, "dev_y": 0, "k": 1.0,
              "pos": top_abs, "first": True, "trunc": False, "x_dev": 0, "w_dev": 0}

        def _finish(ok: bool, msg: str = ""):
            try:
                if st["painter"]:
                    st["painter"].end(); st["painter"] = None
            except Exception:
                pass
            self._restore_scrollbar(page)
            page.runJavaScript(f"window.scrollTo(0,{y0});")
            if not ok:
                if msg:
                    QMessageBox.warning(self, "スクリーンショット", msg)
                return
            out = st["img"]
            if out is None:
                return
            if st["dev_y"] < out.height():
                out = out.copy(0, 0, out.width(), max(1, st["dev_y"]))
            what = "選択範囲" + ("（下端は上限で打ち切り）" if st["trunc"] else "")
            self._output_pixmap(QPixmap.fromImage(out), default_path,
                                to_clipboard, what)

        def _grab_at(y_act: float):
            nonlocal bottom_abs
            try:
                y_act = int(y_act)
            except Exception:
                y_act = 0
            pm = web.grab()
            if pm.isNull() or pm.height() == 0:
                _finish(False, "画面のキャプチャに失敗しました。"); return
            if st["first"]:
                st["first"] = False
                st["k"] = pm.height() / max(1, web.height())
                k = st["k"]
                st["x_dev"] = max(0, int(rect.left() * k))
                st["w_dev"] = min(pm.width() - st["x_dev"],
                                  max(1, int(math.ceil(rect.width() * k))))
                h_dev = int(math.ceil((bottom_abs - top_abs) * k))
                if h_dev > SEG_MAX:
                    h_dev = SEG_MAX
                    bottom_abs = top_abs + int(SEG_MAX / k)
                    st["trunc"] = True
                img = QImage(max(1, st["w_dev"]), max(1, h_dev),
                             QImage.Format.Format_RGB32)
                img.fill(0xFF222222)
                st["img"] = img
                st["painter"] = QPainter(img)
            k = st["k"]
            # このgrabに写っている範囲は [y_act, y_act+ビュー高]。必要位置 pos が
            # 末尾クランプ等でgrab上部より下にある場合は crop_top で切り出す
            crop_top = int(round((st["pos"] - y_act) * k))
            if crop_top >= pm.height():
                _finish(True); return   # これ以上進めない（保険）
            avail = pm.height() - max(0, crop_top)
            need = st["img"].height() - st["dev_y"]
            draw_h = min(avail, need)
            if draw_h > 0:
                st["painter"].drawPixmap(
                    0, st["dev_y"], pm,
                    st["x_dev"], max(0, crop_top), st["w_dev"], draw_h)
                st["dev_y"] += draw_h
                st["pos"] += draw_h / k
            if st["dev_y"] >= st["img"].height() or st["pos"] >= bottom_abs - 0.5:
                _finish(True)
            else:
                _scroll_step()

        def _scroll_step():
            page.runJavaScript(f"window.scrollTo(0,{int(st['pos'])});")
            QTimer.singleShot(WAIT, lambda: page.runJavaScript(
                "window.scrollY", _grab_at))

        _scroll_step()

    def _output_pixmap(self, pm, default_path: str, to_clipboard: bool, what: str):
        """QPixmap をクリップボードまたはPNGファイルへ出力する"""
        if to_clipboard:
            QGuiApplication.clipboard().setPixmap(pm)
            self.statusBar().showMessage(f"{what}をクリップボードにコピーしました", 5000)
            return
        path = self._ask_screenshot_path(default_path)
        if not path:
            return
        if pm.save(path, "PNG"):
            self.statusBar().showMessage(f"保存しました: {path}", 8000)
        else:
            QMessageBox.warning(self, "スクリーンショット", "PNGの保存に失敗しました。")

    def _capture_thread_screenshot(self, tview, path, to_clipboard: bool = False):
        """WebEngineViewをスクロールしながら分割キャプチャしてPNG保存する。
        非同期ステートマシン（メインスレッドのみ・QTimer駆動）。
        1ファイルの最大高さは SEG_MAX デバイスpx（QImage/PNG上限32767の安全圏）。
        超える場合は path_001.png, path_002.png ... に分割する。
        to_clipboard=True なら保存せずクリップボードへ1枚コピーする
        （SEG_MAXを超える長さは先頭部分のみ・打ち切りを通知）。"""
        import math
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtWidgets import QProgressDialog, QMessageBox

        web  = tview._view
        page = web.page()
        SEG_MAX    = 28000   # 1セグメント最大高さ（デバイスpx）
        SCROLL_WAIT = 300    # スクロール後の描画待ち(ms)

        st = {
            "total": 0, "vh": 0, "k": 1.0, "total_dev": 0, "nfiles": 1,
            "prev_end": 0,            # キャプチャ済み末尾(JS px)
            "seg_img": None, "seg_painter": None,
            "seg_dev_y": 0, "seg_idx": 0, "files": [],
            "clip_imgs": [], "clip_trunc": False,
            "orig_scroll": 0, "cancelled": False, "first": True,
        }

        dlg = QProgressDialog("スクリーンショットを撮影中...", "キャンセル", 0, 100, self)
        dlg.setWindowTitle("スクリーンショットで保存")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.canceled.connect(lambda: st.__setitem__("cancelled", True))

        def _seg_path(idx: int) -> str:
            if st["nfiles"] <= 1:
                return path
            base, ext = os.path.splitext(path)
            return f"{base}_{idx+1:03d}{ext or '.png'}"

        def _open_segment():
            # 残り全体高さ = total_dev - 保存済み高さ
            saved_dev = sum_saved()
            h = min(SEG_MAX, max(1, st["total_dev"] - saved_dev))
            img = QImage(web.grab().width(), h, QImage.Format.Format_RGB32)
            img.fill(0xFF222222)
            st["seg_img"] = img
            st["seg_painter"] = QPainter(img)
            st["seg_dev_y"] = 0

        def sum_saved() -> int:
            return st["seg_idx"] * SEG_MAX

        def _flush_segment():
            try:
                if st["seg_painter"]:
                    st["seg_painter"].end()
                    st["seg_painter"] = None
            except Exception:
                pass
            if st["seg_img"] is not None:
                # 実際に書き込んだ高さまで切り出して保存
                out = st["seg_img"] if st["seg_dev_y"] >= st["seg_img"].height() \
                      else st["seg_img"].copy(0, 0, st["seg_img"].width(), max(1, st["seg_dev_y"]))
                if to_clipboard:
                    st["clip_imgs"].append(out)
                else:
                    fp = _seg_path(st["seg_idx"])
                    out.save(fp, "PNG")
                    st["files"].append(fp)
                st["seg_img"] = None
                st["seg_idx"] += 1

        def _finish(ok: bool, msg: str = ""):
            try:
                if st["seg_painter"]:
                    st["seg_painter"].end(); st["seg_painter"] = None
            except Exception:
                pass
            if ok and st["seg_img"] is not None and st["seg_dev_y"] > 0:
                _flush_segment()
            # スクロールバー復元・元位置に戻す
            page.runJavaScript(
                "var e=document.getElementById('_sscap');if(e)e.remove();"
                f"window.scrollTo(0,{st['orig_scroll']});")
            dlg.close()
            if ok and to_clipboard and st["clip_imgs"]:
                QGuiApplication.clipboard().setImage(st["clip_imgs"][0])
                m = "全体をクリップボードにコピーしました"
                if st["clip_trunc"]:
                    m += "（長すぎるため先頭部分のみ）"
                self.statusBar().showMessage(m, 6000)
            elif ok and st["files"]:
                n = len(st["files"])
                self.statusBar().showMessage(
                    f"保存しました: {st['files'][0]}"
                    + (f" ほか {n-1} ファイル" if n > 1 else ""), 8000)
            elif not ok and msg:
                QMessageBox.warning(self, "スクリーンショット保存", msg)

        def _grab_chunk(y_req: int):
            if st["cancelled"]:
                _finish(False); return
            if not web.isVisible():
                _finish(False, "キャプチャ中にタブが非表示になりました。\n"
                               "スレッドタブを表示したまま実行してください。")
                return
            pm = web.grab()
            if pm.isNull() or pm.height() == 0:
                _finish(False, "画面のキャプチャに失敗しました。"); return

            if st["first"]:
                st["first"] = False
                st["k"] = pm.height() / max(1, st["vh"])
                st["total_dev"] = int(math.ceil(st["total"] * st["k"]))
                if to_clipboard and st["total_dev"] > SEG_MAX:
                    # クリップボードは1枚のみ: SEG_MAX で打ち切り
                    st["total_dev"] = SEG_MAX
                    st["total"] = int(SEG_MAX / st["k"])
                    st["clip_trunc"] = True
                st["nfiles"] = max(1, math.ceil(st["total_dev"] / SEG_MAX))
                _open_segment()

            # ブラウザは total-vh までしかスクロールできない → 実位置をクランプ
            y_act = min(y_req, max(0, st["total"] - st["vh"]))
            overlap_js = max(0, st["prev_end"] - y_act)
            crop_top = int(round(overlap_js * st["k"]))
            chunk_h  = pm.height() - crop_top
            if chunk_h > 0:
                src_y = crop_top
                while chunk_h > 0:
                    if st["seg_img"] is None:
                        _open_segment()
                    space = st["seg_img"].height() - st["seg_dev_y"]
                    draw_h = min(space, chunk_h)
                    st["seg_painter"].drawPixmap(
                        0, st["seg_dev_y"], pm,
                        0, src_y, pm.width(), draw_h)
                    st["seg_dev_y"] += draw_h
                    src_y   += draw_h
                    chunk_h -= draw_h
                    if st["seg_dev_y"] >= st["seg_img"].height():
                        _flush_segment()

            st["prev_end"] = y_act + st["vh"]
            dlg.setValue(min(99, int(st["prev_end"] / max(1, st["total"]) * 100)))

            if st["prev_end"] >= st["total"]:
                _finish(True)
            else:
                _scroll_to(st["prev_end"])

        def _scroll_to(y: int):
            if st["cancelled"]:
                _finish(False); return
            page.runJavaScript(f"window.scrollTo(0,{y});")
            QTimer.singleShot(SCROLL_WAIT, lambda: _grab_chunk(y))

        def _on_metrics(res):
            try:
                # Qt6.11のQtWebEngineは配列/オブジェクトの戻り値がコールバックに
                # 空文字列で渡される（数値・文字列は正常）ため、JSON文字列で受けて
                # Python側でデコードする。list で来る環境（旧Qt）もそのまま扱える。
                if isinstance(res, str):
                    import json as _json
                    res = _json.loads(res)
                total, vh, sy = int(res[0]), int(res[1]), int(res[2])
            except Exception:
                _finish(False, "ページ情報の取得に失敗しました。"); return
            if total <= 0 or vh <= 0:
                _finish(False, "ページ情報の取得に失敗しました。"); return
            st["total"] = total; st["vh"] = vh; st["orig_scroll"] = sy
            _scroll_to(0)

        # スクロールバーを隠してページ寸法を取得
        page.runJavaScript(
            "(function(){"
            "var s=document.createElement('style');s.id='_sscap';"
            "s.textContent='::-webkit-scrollbar{display:none!important}';"
            "document.head.appendChild(s);"
            "return JSON.stringify([Math.max(document.body.scrollHeight,"
            "document.documentElement.scrollHeight),"
            "window.innerHeight, window.scrollY]);})()",
            _on_metrics)

    def _save_html_view(self, view, thread):
        """ThreadViewから呼ばれるHTML保存"""
        save_html = self._build_log_html(view, thread)
        path, _ = QFileDialog.getSaveFileName(
            self, "HTMLとして保存",
            self._log_full_path(thread, "html"),
            "HTML (*.html *.htm)")
        if not path: return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self._do_save_html(path, save_html, thread)
            self.statusBar().showMessage(f"保存しました: {path}", 5000)
        except Exception as e:
            QMessageBox.warning(self, "保存エラー", str(e))

    def _save_zip_view(self, view, thread):
        """ThreadViewから呼ばれるZIP保存"""
        save_html = self._build_log_html(view, thread)
        path, _ = QFileDialog.getSaveFileName(
            self, "ZIPとして保存",
            self._log_full_path(thread, "zip"),
            "ZIP (*.zip)")
        if not path: return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self._do_save_zip(path, save_html, thread)
            self.statusBar().showMessage(f"保存しました: {path}", 5000)
        except Exception as e:
            QMessageBox.warning(self, "保存エラー", str(e))

    def _save_mht_view(self, view, thread):
        """ThreadViewから呼ばれるMHT保存（_save_html_view/_save_zip_viewと同パターン）"""
        save_html = self._build_log_html(view, thread)
        path, _ = QFileDialog.getSaveFileName(
            self, "MHTとして保存",
            self._log_full_path(thread, "mht"),
            "MHT (*.mht *.mhtml)")
        if not path: return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self._do_save_mht(path, save_html, thread)
            self.statusBar().showMessage(f"保存しました: {path}", 5000)
        except Exception as e:
            QMessageBox.warning(self, "保存エラー", str(e))

    def _do_save_html(self, path: str, html: str, thread=None, show_progress: bool = True,
                      ul_dir: str = ""):
        """HTML保存(方式A)。原本htmのサムネ→folder/thumb/、本画像・動画→folder/src/、
        うｐろだのファイル→folder/uploader/。
        「サムネ保存しない」時はサムネを本画像に差し替えてから保存する。
        ul_dir: うｐろだのファイルを取って置く所（渡さなければ一時フォルダを作って消す）"""
        import shutil, tempfile
        own = not ul_dir
        if own:
            ul_dir = tempfile.mkdtemp(prefix="2bp_ul_")
        try:
            no_thumb = getattr(self._settings, "log_save_no_thumb", False)
            if no_thumb:
                html = self._replace_thumb_urls_with_src_raw(html)
            folder_name = os.path.splitext(os.path.basename(path))[0]
            html_local, media_files = self._build_local_html_raw(
                html, thread, folder_name, no_thumb=no_thumb, show_progress=show_progress,
                ul_dir=ul_dir)
            if thread:
                html_local = self._absolutize_futaba_urls(html_local, thread.board.base_url)
            for rel, raw in media_files.items():
                dest = os.path.join(os.path.dirname(path), rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if isinstance(raw, _LogFile):
                    shutil.copyfile(raw, dest)
                else:
                    with open(dest, 'wb') as f:
                        f.write(raw)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(html_local)
        finally:
            if own:
                shutil.rmtree(ul_dir, ignore_errors=True)

    def _inject_log_fallback_js(self, html: str) -> str:
        """ログ保存用HTML: 外部ブラウザで画像を新タブで開くフォールバックJSを注入する。"""
        import re as _re_fb
        fallback = (
            "<script>\n"
            "// 外部ブラウザ用フォールバック: _b ブリッジが無い場合に画像を新タブで開く\n"
            "if (typeof _b === 'undefined') {\n"
            "  function openImg(url, idx)   { window.open(url, '_blank'); }\n"
            "  function openImgBg(url, idx) { window.open(url, '_blank'); }\n"
            "}\n"
            "</script>\n"
        )
        if _re_fb.search(r'</head>', html, _re_fb.IGNORECASE):
            return _re_fb.sub(r'(</head>)', fallback + r'\1', html, count=1, flags=_re_fb.IGNORECASE)
        if _re_fb.search(r'<body', html, _re_fb.IGNORECASE):
            return _re_fb.sub(r'(<body)', fallback + r'\1', html, count=1, flags=_re_fb.IGNORECASE)
        return fallback + html

    def _do_save_mht(self, path: str, html: str, thread, show_progress: bool = True):
        """MHTML (multipart/related) として保存(方式A)。
        原本htmのメディアURLを絶対化し、絶対URLでメディアを取得して埋め込む。"""
        import base64, mimetypes, uuid, re as _re_mht
        from urllib.parse import urljoin
        _no_thumb = getattr(self._settings, "log_save_no_thumb", False)
        if _no_thumb:
            html = self._replace_thumb_urls_with_src_raw(html)
        if thread:
            html = self._absolutize_futaba_urls(html, thread.board.base_url)
        boundary = f"----=_2B_{uuid.uuid4().hex}"
        html_b64 = base64.b64encode(html.encode('utf-8')).decode('ascii')
        html_b64_wrapped = "\r\n".join(html_b64[i:i+76] for i in range(0, len(html_b64), 76))
        lines = [
            "MIME-Version: 1.0",
            f'Content-Type: multipart/related; type="text/html"; boundary="{boundary}"',
            "",
            f"--{boundary}",
            'Content-Type: text/html; charset="utf-8"',
            "Content-Transfer-Encoding: base64",
            f"Content-Location: {thread.url if thread else 'index.htm'}",
            "",
            html_b64_wrapped,
        ]
        # 絶対URL化済みhtmから埋め込み対象メディア(絶対URL)を収集
        save_img = getattr(self._settings, "log_save_images", True)
        save_vid = getattr(self._settings, "log_save_videos", True)
        _vid = _re_mht.compile(r'\.(mp4|webm|mov|avi|mkv)$', _re_mht.IGNORECASE)
        _src_re   = _re_mht.compile(r'(?:href|src)=["\'](https?://[^"\']*?/src/[^"\']+)["\']', _re_mht.IGNORECASE)
        _thumb_re = _re_mht.compile(r'src=["\'](https?://[^"\']*?/thumb/[^"\']+)["\']', _re_mht.IGNORECASE)
        seen, media_urls = set(), []
        for m in _src_re.finditer(html):
            u = m.group(1)
            if u in seen: continue
            fn = u.rsplit('/', 1)[-1].split('?')[0]
            is_v = bool(_vid.search(fn))
            if is_v and not save_vid: continue
            if (not is_v) and not save_img: continue
            seen.add(u); media_urls.append((u, fn))
        for m in _thumb_re.finditer(html):
            u = m.group(1)
            if u in seen: continue
            seen.add(u); media_urls.append((u, u.rsplit('/', 1)[-1].split('?')[0]))
        if media_urls:
            media_data = self._download_media(media_urls, show_progress=show_progress)
            for url, fname in media_urls:
                raw = media_data.get(url)
                if not raw: continue
                mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
                b64  = base64.b64encode(raw).decode('ascii')
                b64_wrapped = "\r\n".join(b64[i:i+76] for i in range(0, len(b64), 76))
                lines += [f"--{boundary}", f"Content-Type: {mime}",
                           "Content-Transfer-Encoding: base64",
                           f"Content-Location: {url}", "", b64_wrapped]
        lines += [f"--{boundary}--", ""]
        with open(path, 'wb') as f:
            f.write("\r\n".join(lines).encode('ascii'))

    def _do_save_zip(self, path: str, html: str, thread, show_progress: bool = True,
                     ul_dir: str = ""):
        """ZIP保存(方式A)。index.htm + thumb/ src/ uploader/ を格納。
        ul_dir は _do_save_html と同じ。"""
        import zipfile, shutil, tempfile
        own = not ul_dir
        if own:
            ul_dir = tempfile.mkdtemp(prefix="2bp_ul_")
        try:
            no_thumb = getattr(self._settings, "log_save_no_thumb", False)
            if no_thumb:
                html = self._replace_thumb_urls_with_src_raw(html)
            folder_name = os.path.splitext(os.path.basename(path))[0]
            html_local, media_files = self._build_local_html_raw(
                html, thread, folder_name, no_thumb=no_thumb, show_progress=show_progress,
                ul_dir=ul_dir)
            if thread:
                html_local = self._absolutize_futaba_urls(html_local, thread.board.base_url)
            # zip内はindex.htm基準の相対参照にするため folder_name/ プレフィックスを除去
            html_local = html_local.replace(f"{folder_name}/", "")
            with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("index.htm", html_local.encode('utf-8'))
                for rel, raw in media_files.items():
                    arc = rel[len(folder_name) + 1:] if rel.startswith(folder_name + "/") else rel
                    if isinstance(raw, _LogFile):
                        # うｐろだのファイルは大きいことがあり、zip・動画などは縮まないので
                        # そのまま入れる（メモリにも読み込まない）
                        zf.write(raw, arc, compress_type=zipfile.ZIP_STORED)
                    else:
                        zf.writestr(arc, raw)
        finally:
            if own:
                shutil.rmtree(ul_dir, ignore_errors=True)
    # ── ログを開く ───────────────────────────────────────────────────────────
    def _open_log_file(self, path: str = ""):
        """MHT / ZIP / HTML ログファイルを開く。
        path を省略するとファイル選択ダイアログを開く（メニュー用）。
        path を指定するとそのファイルを直接開く（D&D用）。"""
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "ログを開く", self._log_save_dir(),
                "ログファイル (*.mht *.mhtml *.zip *.html *.htm);;すべてのファイル (*)")
        if not path: return
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext in ('.mht', '.mhtml'):
                self._open_log_mht(path)
            elif ext == '.zip':
                self._open_log_zip(path)
            else:
                self._open_log_html(path)
        except Exception as e:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "読み込みエラー", str(e))

    def _recover_log_thread_info(self, html: str):
        """保存ログHTMLから (board, no, thread_url) を復元する。
        <link rel="canonical" href=".../res/NNNN.htm"> を優先。失敗時 None。"""
        import re
        m = re.search(r'rel=["\']canonical["\']\s+href=["\']'
                      r'(https?://[^/]+/[^/"\']+/)res/(\d+)\.htm', html, re.IGNORECASE)
        if not m:
            m = re.search(r'(https?://[^/"\']+/[^/"\']+/)res/(\d+)\.htm', html)
        if not m:
            return None
        base = m.group(1); no = int(m.group(2))
        thread_url = base + f"res/{no}.htm"
        board = self._find_board_by_url(thread_url)
        if not board:
            tm = re.search(r'<title>(.*?)</title>', html, re.IGNORECASE | re.DOTALL)
            bname = ""
            if tm:
                parts = tm.group(1).rsplit(" - ", 1)
                bname = parts[-1].strip() if len(parts) > 1 else ""
            board = BoardInfo(name=bname, url=base + "futaba.htm")
        return board, no, thread_url

    def _open_thread_log(self, html: str, media_base_url: str, tab_label: str,
                         media_map: dict = None):
        """保存ログを通常スレと同じ ThreadView で開く（オフライン表示）。
        投稿/自動更新/そうだね送信/スレ落ち処理は配線せず無効化する。"""
        info = self._recover_log_thread_info(html)
        if not info:
            raise ValueError("ログHTMLからスレッド情報を復元できませんでした")
        board, no, thread_url = info
        inner = self._get_or_create_board_tab(board)
        if not inner:
            self.statusBar().showMessage("板タブを開いてからログを開いてください", 3000)
            return
        view = ThreadView(self._fetcher, self._settings, inner)
        view._from_restore = bool(getattr(self, "_restoring_tabs", False))
        # 表示・ローカル操作系のみ配線（投稿/AR/スレ落ち/NG即閉じは配線しない）
        view.open_image_tab.connect(self._open_image_tab)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        view.open_thread_url_requested.connect(self._open_thread_url)
        view.status_info.connect(self._on_thread_status)

        def _on_img_list_updated(img_list, _inner=inner, _src_view=view):
            for i in range(_inner.count()):
                w = _inner.widget(i)
                if isinstance(w, ImageTabView) and w._src_thread_view is _src_view:
                    w.update_img_list(img_list)
        view.img_list_updated.connect(_on_img_list_updated)

        short = (tab_label or f"No.{no}")[:20]
        idx = inner.addTab(view, f"📄 {short}")
        inner.setCurrentIndex(idx)
        self._refresh_tab_pane()
        view.load_log_thread(board, no, html, media_base_url, thread_url, media_map)
        # 保存ログのタブ名はファイル名のままになるため、読み込み後に
        # 0レスめ(OP)のスレ名へ更新する（通常スレの _pin_safe_set 相当）。
        _th = getattr(view, '_thread', None)
        if _th is not None:
            _op = self._op_thread_name(_th)
            if _op:
                _pin_safe_set(inner, view, f"📄 {_op[:20]}")

    @staticmethod
    def _is_futaba_log(html: str) -> bool:
        """保存ログがふたば構造(方式A)か判定。Falseなら旧アプリ描画(方式B)ログ。"""
        return ('class="thre"' in html or "class='thre'" in html
                or 'class="rtd"' in html or "class=rtd" in html)

    def _open_log_html(self, path: str):
        with open(path, encoding="utf-8", errors="replace") as f:
            html = f.read()
        from PySide6.QtCore import QUrl
        if not self._is_futaba_log(html):
            # 方式B(アプリ描画)ログ → 従来の静的表示
            self._open_log_view(QUrl.fromLocalFile(path), os.path.basename(path))
            return
        base = QUrl.fromLocalFile(os.path.dirname(path) + os.sep).toString()
        self._open_thread_log(
            html, base, os.path.splitext(os.path.basename(path))[0])

    def _open_log_mht(self, path: str):
        """MHTをemailで解析し、メディアをdata:URL化したHTMLとして通常スレ表示する。"""
        import email as _email, base64, re
        with open(path, 'rb') as f:
            raw = f.read()
        try:
            msg = _email.message_from_bytes(raw)
        except Exception as e:
            raise ValueError(f"MHTの解析に失敗しました: {e}")
        html_part = None; html_charset = 'utf-8'
        media: dict[str, str] = {}   # Content-Location → data:URL
        for part in msg.walk():
            ct = part.get_content_type()
            cl = part.get('Content-Location', '') or ''
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            if ct == 'text/html' and html_part is None:
                html_charset = part.get_content_charset('utf-8') or 'utf-8'
                html_part = payload.decode(html_charset, errors='replace')
            elif cl:
                b64 = base64.b64encode(payload).decode('ascii')
                media[cl] = f"data:{ct};base64,{b64}"
        if not html_part:
            raise ValueError("MHTファイルから HTML を抽出できませんでした")
        if not self._is_futaba_log(html_part):
            # 方式B(非ふたば)ログ: URLをdata:に置換した上で静的表示する
            html_replaced = html_part
            for orig_url, data_url in media.items():
                esc = re.escape(orig_url)
                html_replaced = re.sub(
                    f'(src|href)="{esc}"',
                    lambda m, d=data_url: f'{m.group(1)}="{d}"', html_replaced)
            import tempfile
            from PySide6.QtCore import QUrl
            with tempfile.NamedTemporaryFile(
                    'w', suffix='.html', encoding='utf-8', delete=False) as tf:
                tf.write(html_replaced); tmp_path = tf.name
            self._open_log_view(QUrl.fromLocalFile(tmp_path), os.path.basename(path))
            return
        # ふたば構造ログ: 元(絶対)URLのままパースさせて拡張子/サイズを取得し、
        # media(元URL→data:) を media_map として渡して表示・再生時に data: を使う。
        self._open_thread_log(
            html_part, "", os.path.splitext(os.path.basename(path))[0],
            media_map=media)

    def _open_log_zip(self, path: str):
        """ZIP から index.htm を取り出し一時ディレクトリに展開して通常スレ表示する"""
        import zipfile, tempfile
        tmp = tempfile.mkdtemp(prefix="2b_log_")
        with zipfile.ZipFile(path, 'r') as zf:
            zf.extractall(tmp)
        index = os.path.join(tmp, "index.htm")
        if not os.path.exists(index):
            for name in os.listdir(tmp):
                if name.endswith(('.htm', '.html')):
                    index = os.path.join(tmp, name)
                    break
        with open(index, encoding="utf-8", errors="replace") as f:
            html = f.read()
        from PySide6.QtCore import QUrl
        if not self._is_futaba_log(html):
            self._open_log_view(QUrl.fromLocalFile(index), os.path.basename(path))
            return
        base = QUrl.fromLocalFile(tmp + os.sep).toString()
        self._open_thread_log(
            html, base, os.path.splitext(os.path.basename(path))[0])

    def _open_log_view(self, url, tab_label: str):
        """ログHTMLをシンプルな WebEngineView タブで表示"""
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineSettings
        inner = self._active_inner()
        if not inner:
            self.statusBar().showMessage("板タブを開いてからログを開いてください", 3000)
            return
        profile = QWebEngineProfile(self)  # off-the-record: ディスクキャッシュなし
        profile.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)

        from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineDownloadRequest)
        from PySide6.QtGui import QDesktopServices
        def _on_download(req: QWebEngineDownloadRequest):
            req.cancel()
            QDesktopServices.openUrl(req.url())
        profile.downloadRequested.connect(_on_download)

        page = QWebEnginePage(profile, profile)

        def _create_window(wtype):
            dummy_page = QWebEnginePage(profile, profile)
            def _nav(req):
                QDesktopServices.openUrl(req.url())
                dummy_page.deleteLater()
            dummy_page.navigationRequested.connect(_nav)
            return dummy_page
        page.createWindow = _create_window

        # 閉じた時にページ→プロファイルの順で片付けるビュー（今まではビューだけが
        # 消え、ページとプロファイルは終了まで残っていた）
        from futaba2b_app_qt import _RendererWatch, _OwnPageWebView, watch_view_input
        view = _OwnPageWebView(page, self)
        watch_view_input(view)      # 右ボタン＋ホイールのタブ移動
        # 表示を作る部分（レンダラー）が落ちたら、ログに書いて同じログを開き直す
        view._renderer_watch = _RendererWatch(
            view, page, lambda _l=tab_label[:20]: f"ログ {_l}",
            lambda _v=view: (_v.reload(), True)[1])
        view.load(url)
        # まずファイル名でタブを追加
        short = tab_label[:20]
        i = inner.addTab(view, f"📄 {short}")
        inner.setCurrentIndex(i)

        # ページロード後にOPコメントを取得してタブ名を「(ログ)スレ文」に更新
        _inner_ref = inner   # クロージャキャプチャ
        _tab_idx   = i
        def _update_title():
            js = (
                "(function(){"
                # .comment を最優先（csb は「無念」等の感情欄なので使わない）
                "  var com = document.querySelector('.res.op .comment');"
                "  if(com){"
                "    var t = com.textContent.trim().replace(/\\s+/g,' ');"
                "    if(t) return t.slice(0,40);"
                "  }"
                "  return document.title || '';"
                "})()"
            )
            page.runJavaScript(
                js,
                lambda title: _inner_ref.setTabText(
                    _tab_idx,
                    f"📄 (ログ){title[:40]}" if title else f"📄 (ログ){short}"
                )
            )
        view.loadFinished.connect(lambda _ok: _update_title())

    # ── URL バー ──────────────────────────────────────────────────────────────

    # ── あいもげの書き込みの許可 ─────────────────────────────────────────────
    def _update_aimg_menu(self):
        """設定メニューを開いた時、許可の状態（期限）を出す"""
        try:
            import futaba2b_aimg_post as _ap
            _slug = self._aimg_slug_now()
            if _ap.is_authorized(_slug):
                exp = (_ap.credential_info(_slug).get("expiresAt") or "")[:10]
                self._act_aimg_auth.setText(f"あいもげの書き込みを許可し直す（ブラウザ）…　［許可済み・{exp} まで］")
                self._act_aimg_revoke.setEnabled(True)
            else:
                self._act_aimg_auth.setText("あいもげの書き込みを許可する（ブラウザ）…")
                self._act_aimg_revoke.setEnabled(False)
        except Exception as e:
            print(f"[AIMG] メニューを整えられません: {e}")

    def _aimg_slug_now(self) -> str:
        """許可を頼む板: 前に出ている板があいもげの板ならその板、でなければ二次元裏"""
        import futaba2b_aimg as _ag
        try:
            w = self._outer_tabs.currentWidget()
            b = getattr(w, "_board", None) or self._current_board
            if b is not None and _ag.is_aimg_board(b):
                return _ag.slug_of(b.base_url)
        except Exception:
            pass
        return "aimg"

    def _aimg_authorize(self):
        from futaba2b_dialogs import run_aimg_authorize
        run_aimg_authorize(self, self._fetcher, slug=self._aimg_slug_now())

    def _aimg_revoke(self):
        r = QMessageBox.question(
            self, "あいもげの許可を解除",
            "あいもげへの書き込みの許可を解除しますか？\n"
            "（もう一度書き込む時は、ブラウザで許可し直します）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        import futaba2b_aimg_post as _ap

        def _run():
            _ok, msg = _ap.revoke(self._fetcher.session)
            self._main_thread_call.emit(
                lambda: QMessageBox.information(self, "あいもげの許可を解除", msg))
        threading.Thread(target=_run, daemon=True).start()

    def _on_url_enter(self):
        url = self._url_bar.text().strip()
        if not url: return
        # http → https に統一
        if url.startswith("http://"):
            url = "https://" + url[7:]
            self._url_bar.setText(url)
        import futaba2b_aimg as _aimg
        if _aimg.parse_web_thread_url(url)[1] or (_aimg.is_aimg_url(url) and "/res/" in url):
            self._open_thread_url(url)          # あいもげのスレ
            return
        if re.match(r"https?://(?:www\.)?nijiurachan\.net/mix/?(?:$|[?#])", url):
            # サイトの総合（全板）のページ → 2BP の総合
            self._on_board_selected(BoardInfo(name=_aimg.MIX_NAME, url=_aimg.board_url(_aimg.MIX_SLUG)))
            return
        _am = re.match(r"https?://(?:www\.)?nijiurachan\.net/b/([A-Za-z0-9_-]+)/?(?:$|[?#]|futaba\.htm)", url)
        if _am:
            # あいもげの板（サイトの板の URL でも 2BP の中の形でも）
            _slug = _am.group(1)
            _name = dict(_aimg.board_list()).get(_slug, _slug)
            self._on_board_selected(BoardInfo(name=_name, url=_aimg.board_url(_slug)))
            return
        if "futaba.htm" in url:
            parts = urllib.parse.urlparse(url)
            name  = parts.path.split("/")[-2]
            self._on_board_selected(BoardInfo(name=name, url=url))
        elif "/res/" in url:
            m = re.search(r"res/(\d+)\.htm", url)
            if m:
                no   = int(m.group(1))
                base = url.rsplit("/res/", 1)[0].rstrip("/") + "/futaba.htm"
                self._open_thread(BoardInfo(name="", url=base), no)
        elif "mode=cat" in url:
            base = url.rsplit("futaba.php", 1)[0]
            self._on_board_selected(BoardInfo(name="", url=base + "futaba.htm"))

    # ── 設定・表示切替 ─────────────────────────────────────────────────────────

    def _toggle_tree(self):
        """板ツリーの表示切替。スレ履歴と同じく、次の起動でも同じ状態にする。"""
        vis = not self._tree_pane.isVisible()
        self._tree_pane.setVisible(vis)
        self._settings.set("tree_visible", vis)
        self._settings.save()

    # ── 板の中の左右分割（カタログとスレを並べる）──────────────────────────
    def _toggle_board_split(self, mode: str):
        """設定メニューの「分割(左カタログ)」「分割(右カタログ)」。
        同じものをもう一度選ぶと分割をやめる（チェックが外れる）。"""
        cur = getattr(self._settings, "board_split_mode", "")
        new = "" if cur == mode else mode
        self._settings.board_split_mode = new
        try:
            self._settings.save()
        except Exception:
            pass
        self._apply_board_split_all()
        self._st_log.setText(
            "板の表示を元に戻しました" if not new else
            ("カタログを左、スレを右に並べます" if new == "cat_left"
             else "スレを左、カタログを右に並べます"))

    def _apply_board_split_all(self):
        """今の分割の設定を、開いている板すべてとメニューのチェックに反映する"""
        mode = getattr(self._settings, "board_split_mode", "")
        for _a, _m in ((getattr(self, "_act_split_left", None), "cat_left"),
                       (getattr(self, "_act_split_right", None), "cat_right")):
            if _a is not None:
                try:
                    _a.setChecked(mode == _m)
                except RuntimeError:
                    pass
        for i in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(i)
            if not isinstance(pane, BoardPane):
                continue
            try:
                # 分けるにはカタログが要る。前の版の保存から戻した等で
                # 持っていない板には、ここで作る（板タブは切り替えない）
                if mode and pane.catalog_view() is None and pane._board is not None:
                    self._show_board_catalog(pane._board, reload=True, activate=False)
                pane.apply_split_mode(mode)
            except RuntimeError:
                pass

    # ── タイトルバー更新 ────────────────────────────────────────────────────────

    @staticmethod
    def _board_label_for_title(board) -> str:
        """板名。二次元裏のみ may/img/cgi/dat 等のサブドメインを付加する。
        例: 「二次元裏(may)」「二次元裏(img)」それ以外は「板名」のみ。
        表記は履歴パネル等と揃える（board_display_name に一本化）。"""
        if not board:
            return ""
        from futaba2b_models import board_display_name
        return board_display_name(board.name or "", getattr(board, "url", "") or "")

    def _refresh_title_bar(self, info: dict | None = None):
        """ウィンドウタイトルを更新する。
        info が None（タブ切替等）のとき: アクティブビューから直接取得。
        info が dict（status_info シグナル）のとき: シグナル内の情報を使用。

        書式: 板名 (サブドメイン)　スレタイトル (+新着) 　消滅予定 - 2BP v{VER}
        """
        from futaba2b_app_qt import APP_VER
        base_title = f"2BP v{APP_VER}"

        if info is not None:
            # status_info シグナル経由
            board     = info.get('board')
            title     = info.get('title', '')
            new_count = info.get('new_count', 0)
            die_time  = info.get('die_time', '')
        else:
            # タブ切替等の直接呼び出し
            board, title, new_count, die_time = None, '', 0, ''
            inner = self._active_inner()
            if inner:
                w = inner.currentWidget()
                if isinstance(w, ThreadView) and getattr(w, '_thread', None):
                    th = w._thread
                    board     = th.board
                    title     = th.title or f"No.{th.no}"
                    die_time  = th.die_time or th.expiry or ''
                elif isinstance(w, CatalogView) and inner._board:
                    board = inner._board

        parts = []
        if board:
            parts.append(self._board_label_for_title(board))
        if title:
            new_str = f" (+{new_count})" if new_count > 0 else ''
            parts.append(f"{title}{new_str}")
        if die_time:
            parts.append(die_time)

        if parts:
            self.setWindowTitle("　".join(parts) + f" - {base_title}")
        else:
            self.setWindowTitle(base_title)

    def _on_thread_status(self, info: dict):
        """ThreadView.status_info シグナルを受けてステータスバーを更新"""
        sender_view = info.get('view')
        inner  = self._active_inner()
        active = inner.currentWidget() if inner else None
        match  = active is sender_view
        if sender_view is not None and not match:
            return

        self._st_viewers.setText(info.get('viewers',  ''))
        self._st_expiry.setText( info.get('expiry',   ''))
        self._st_saved.setText(  info.get('saved',    ''))
        self._st_momentum.setText(info.get('momentum',''))
        self._st_rescount.setText(info.get('rescount',''))
        if info.get('log'):
            self._st_log.setText(info['log'])
        self._refresh_title_bar(info)

    def _clear_thread_status(self):
        """スレッド非選択時にステータスバーをクリア"""
        for w in [self._st_viewers, self._st_expiry, self._st_saved,
                  self._st_momentum, self._st_rescount]:
            w.setText('')
        self._st_log.setText('')
        self._st_progress.hide()

    def _toggle_history(self):
        if self._hist_visible:
            self._r_lay.removeWidget(self._hist_pane)
            self._hist_pane.setParent(None)
            self._hist_visible = False
        else:
            self._r_lay.addWidget(self._hist_pane)
            self._hist_pane.show()
            self._hist_visible = True
        self._settings._app["hist_visible"] = self._hist_visible
        self._settings.save()

    def _add_to_favorites(self):
        inner = self._active_inner()
        board = inner._board if inner else self._current_board
        if board:
            self._settings.add_favorite(board.name, board.url)
            self._tree_pane.refresh_favorites()
            self._st_log.setText(
                f"お気に入りに追加: {self._board_display_name(board.name, board.url)}")

    def _open_settings(self, tab_name: str = ""):
        s = self._settings
        # あいもげの設定（あいもげの全部の板で共通）。OK の後に変わった物だけ反映する
        _keys = ("aimg_show_tags", "aimg_show_ai_title", "aimg_show_ai_summary",
                 "aimg_banner_hidden", "aimg_thread_banner_hidden", "aimg_banner_bottom")
        _before = {k: bool(getattr(s, k, k == "aimg_show_tags")) for k in _keys}
        _ai_before = bool(getattr(s, "ai_summary_enabled", False))
        _ulv_before = bool(getattr(s, "ul_video_thumb", False))
        _tanim_before = (bool(getattr(s, "thread_gif_anim", False)),
                         bool(getattr(s, "aimg_thread_gif_anim", True)))
        # カタログの見え方の設定（変えたら開いているカタログを描き直す。既定が入の物は True で読む）
        _gif_keys = ("catalog_gif_anim", "aimg_catalog_gif_anim", "aimg_catalog_tags",
                     "aimg_catalog_board_icon")
        _gif_on = ("aimg_catalog_gif_anim", "aimg_catalog_tags", "aimg_catalog_board_icon")
        _gif_before = tuple(bool(getattr(s, k, k in _gif_on)) for k in _gif_keys)
        dlg = AppSettingsDialog(s, on_apply=self._on_settings_applied,
                                parent=self, aimg=self._aimg_settings_hooks())
        if tab_name:
            nb = dlg.findChild(QTabWidget)
            if nb:
                for i in range(nb.count()):
                    if nb.tabText(i) == tab_name:
                        nb.setCurrentIndex(i); break
        dlg.exec()
        _after = {k: bool(getattr(s, k, k == "aimg_show_tags")) for k in _keys}
        if _after != _before:
            self._apply_aimg_settings(_before, _after)
        if tuple(bool(getattr(s, k, k in _gif_on)) for k in _gif_keys) != _gif_before:
            # カタログの動く GIF・あいもげのタグ・板のアイコンを変えた →開いているカタログを描き直す（取り直さない）
            for i in range(self._outer_tabs.count()):
                inner = self._outer_tabs.widget(i)
                if not isinstance(inner, BoardPane):
                    continue
                for j in range(inner.count()):
                    cv = inner.widget(j)
                    if isinstance(cv, CatalogView) and getattr(cv, "_all_entries", None):
                        try:
                            cv._re_render_light()
                        except RuntimeError:
                            pass
        if bool(getattr(s, "ai_summary_enabled", False)) != _ai_before:
            # AI要約を使う・使わないを変えた → 開いているスレの要約の欄を出し入れする
            for v in self._all_thread_views():
                try:
                    if hasattr(v, "apply_ai_summary"):
                        v.apply_ai_summary()
                except RuntimeError:
                    pass
        if bool(getattr(s, "ul_video_thumb", False)) and not _ulv_before:
            # あぷの動画のサムネを作る設定を入れた → 開いているスレの「▶」の絵をすぐ頼み直す
            for v in self._all_thread_views():
                try:
                    if hasattr(v, "rescan_ul_video_thumbs"):
                        v.rescan_ul_video_thumbs()
                except RuntimeError:
                    pass
        if (bool(getattr(s, "thread_gif_anim", False)),
                bool(getattr(s, "aimg_thread_gif_anim", True))) != _tanim_before:
            # スレの動く画像を動かす設定を変えた → 開いているスレへすぐ反映する（入なら動かし、切ならサムネに戻す）
            for v in self._all_thread_views():
                try:
                    if hasattr(v, "apply_anim_thumbs"):
                        v.apply_anim_thumbs()
                except RuntimeError:
                    pass

    def _apply_aimg_settings(self, before: dict, after: dict):
        """設定［あいもげ］を変えた後: 支援バナーは描き直し・出し入れ、タグ・AI はスレを読み直す"""
        # 支援バナー: 設定には窓が書いた。切り替えの元（QAction）を合わせると、つないだ所が
        # 描き直す（同じ値を設定に書き直すだけなので害はない）
        for act, key in ((self._act_aimg_banner, "aimg_banner_hidden"),
                         (self._act_aimg_thread_banner, "aimg_thread_banner_hidden"),
                         (self._act_aimg_banner_bottom, "aimg_banner_bottom")):
            if act.isChecked() != after[key]:
                act.setChecked(after[key])
        if any(before[k] != after[k] for k in ("aimg_show_tags", "aimg_show_ai_title", "aimg_show_ai_summary")):
            self._reload_all_aimg_threads()

    def _open_board_settings(self, tab_name: str = "", board: "BoardInfo | None" = None):
        """板の設定ダイアログを開く（カタログ・自動更新・スタイル）。board を渡さなければ今の板。
        あいもげの設定は全部の板で共通なので、設定の窓（_open_settings の「あいもげ」タブ）にある"""
        if board is None:
            inner = self._active_inner()
            board = inner._board if inner else self._current_board
        if not board:
            return
        board_key = board.base_url
        display_name = self._board_display_name(board.name, board.url)
        bs = get_board_settings(board_key)

        def _on_apply(updated_bs):
            self._on_board_settings_applied(board, updated_bs)

        dlg = BoardSettingsDialog(bs, display_name, on_apply=_on_apply, parent=self)
        if tab_name:
            dlg.show_tab(tab_name)
        dlg.exec()

    def _aimg_settings_hooks(self) -> dict:
        """設定の窓の「あいもげ」タブのボタンから呼ぶ所（許可・解除・告知と、許可の状態）"""
        slug = self._aimg_slug_now()

        def _auth_text(sl):
            import futaba2b_aimg_post as _ap
            if _ap.is_authorized(sl):
                exp = (_ap.credential_info(sl).get("expiresAt") or "")[:10]
                return f"書き込みは許可済みです（{exp} まで）", True
            return "書き込みはまだ許可していません（書き込む時にも許可を頼めます）", False

        def _authorize(sl):
            from futaba2b_dialogs import run_aimg_authorize
            run_aimg_authorize(self, self._fetcher, slug=sl)

        return {"slug": slug, "authorize": _authorize, "revoke": self._aimg_revoke,
                "announce": lambda: self._open_aimg_announcements(), "auth_text": _auth_text}

    def _open_aimg_settings(self):
        """設定メニューの「あいもげの設定…」: 設定の窓の「あいもげ」タブを開く"""
        self._open_settings("あいもげ")

    def _reload_all_aimg_threads(self):
        """タグ・AI の出し方を変えた → 開いているあいもげのスレを全部読み直す（総合の中のスレも）"""
        import futaba2b_aimg as _aimg
        for v in self._all_thread_views():
            try:
                vb = getattr(v, "_board", None)
                if (vb is not None and _aimg.is_aimg_board(vb) and getattr(v, "_thread_no", 0)
                        and not getattr(v, "_is_log", False)):
                    v.reload_thread()
            except RuntimeError:
                pass

    def _on_board_settings_applied(self, board, bs):
        """板設定適用後: 開いているカタログを catset POST → 再取得"""
        from futaba2b_app_qt import CatalogView
        _posted = False
        inner = self._active_inner()
        if not inner or inner._board.url != board.url:
            return
        # サムネぼかしのON/OFFはこの板の開いているスレへ即時反映する（再読込不要）
        for j in range(inner.count()):
            w = inner.widget(j)
            if hasattr(w, 'apply_blur_setting'):
                w.apply_blur_setting()
        for j in range(inner.count()):
            w = inner.widget(j)
            if not isinstance(w, CatalogView):
                continue
            if not _posted:
                _posted = True
                def _do_catset(_w=w, _b=board, _bs=bs):
                    import urllib.parse as _up
                    _bd = _up.urlparse(_b.base_url).hostname or ""
                    ok = self._fetcher.post_catset_bs(_b, _bs)
                    if ok:
                        self._catset_reload_signal.emit(_w, _b)
                    else:
                        self._fetcher.set_cxyl_cookie(_bs.catalog_cxyl_str, board_domain=_bd)
                        self._catset_cxyl_signal.emit(_w, _bs.catalog_cxyl_str)
                import threading
                threading.Thread(target=_do_catset, daemon=True).start()

    def _find_in_view(self):
        """現在のビュー（ThreadView / CatalogView）の検索バーを表示"""
        inner = self._active_inner()
        if not inner:
            return
        cur = inner.currentWidget()
        if not hasattr(cur, "_find_bar"):
            return
        fb = cur._find_bar
        # 先に検索バーを確実に表示する。runJavaScript のコールバックは
        # WebEngine の状態によっては発火しないことがあり、表示をそれに
        # 依存させると「Ctrl+Fで出ない」事象が起きるため、表示は同期で行う。
        fb.show_and_focus()
        # 選択テキストがあれば後追いで反映（ベストエフォート）
        view = getattr(cur, "_view", None)
        if view and hasattr(view, "page"):
            def _apply(sel):
                if sel:
                    fb.show_and_focus(sel)
            try:
                view.page().runJavaScript("window.getSelection().toString()", _apply)
            except Exception:
                pass

    def _open_ng_settings(self):
        from futaba2b_dialogs import NgSettingsDialog
        dlg = NgSettingsDialog(self._settings, parent=self)
        dlg.exec()
        # NGフィルタ変更を全開きスレッドに即時反映
        self._settings.invalidate_ng_cache()
        self._settings.save()
        self._redraw_all_threads_with_ng()

    def _redraw_all_threads_with_ng(self, only_images=None, why: str = ""):
        """開いているThreadViewにNG再描画をディスパッチする。
        only_images（画像URLの集合）を渡すと、その画像のあるスレだけにする。
        - 可視タブ（現在アクティブ板の現在タブ）だけ即再描画
        - 非可視タブは _ng_dirty=True を立て、アクティブ化時に消化
        （v0.9.235以前は全タブ同期でフル再描画→WebEngineロード連鎖でGUIが固まる
        主要ボトルネックだった。多タブ×多NG語×多レス時ほど顕著）"""
        active_thread_view = None
        active_pane = self._outer_tabs.currentWidget()
        if isinstance(active_pane, BoardPane):
            _cur = active_pane._tabs.currentWidget()
            if isinstance(_cur, ThreadView):
                active_thread_view = _cur
        for i in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(i)
            if not isinstance(pane, BoardPane):
                continue
            for j in range(pane._tabs.count()):
                w = pane._tabs.widget(j)
                if not (isinstance(w, ThreadView) and hasattr(w, 'redraw_with_ng')):
                    continue
                if only_images is not None and not any(
                        r.image_url in only_images
                        for r in list(getattr(w._thread, "res_list", None) or [])):
                    continue
                if w is active_thread_view:
                    # 見えているタブは即再描画
                    w._pending_frags = []   # 差分追記はNG起因の全再描画に飲まれるため破棄
                    if why:
                        w._redraw_why = why
                    w.redraw_with_ng()
                else:
                    # 非可視タブはフラグを立てるだけ。アクティブ化時に _consume_ng_dirty
                    # で消化する（インナー切替は BoardPane._on_tab_changed、
                    # アウター切替は _on_outer_tab_changed が消化）。
                    w._ng_dirty = True

    def _on_dhash_batch_done(self, hits=()):
        """類似画像NG用のハッシュが一段落した → 当たった画像のあるスレだけ描き直す。

        hits は新しく調べた画像のうちNG・逆NGに当たった物。当たらなかった画像は
        見え方が変わらないので何もしない。以前は何を調べた時も見ているスレを
        描き直していたため、カタログに新しいスレが増えるたび（サムネを調べるたび）に
        スレが読み込み直されていた（要望4041）。
        続けて当たっても描き直しが連発しないよう2秒の間隔を空ける。"""
        self._dhash_hits.update(hits or ())
        # 見ているスレの画像で、描いた後に届いた物を調べる
        pane = self._outer_tabs.currentWidget()
        if isinstance(pane, BoardPane):
            self.queue_thread_dhash(pane._tabs.currentWidget())
        if not self._dhash_hits or self._dhash_timer.isActive():
            return
        import time as _t
        _wait = 2.0 - (_t.monotonic() - self._dhash_redraw_at)
        if _wait > 0:
            self._dhash_timer.start(int(_wait * 1000) + 1)
        else:
            self._flush_dhash_hits()

    def _flush_dhash_hits(self):
        """当たった画像のあるスレを描き直す"""
        import time as _t
        _hits, self._dhash_hits = self._dhash_hits, set()
        if not _hits:
            return
        self._dhash_redraw_at = _t.monotonic()
        try:
            self._redraw_all_threads_with_ng(_hits, "似ている画像のNG")
        except Exception as e:
            print(f"[類似画像] 再描画に失敗: {e}")

    def queue_thread_dhash(self, view):
        """スレの画像のうち、まだ「似ている画像」のNGで調べていない物を裏で調べる"""
        if not isinstance(view, ThreadView) or view._thread is None:
            return
        try:
            self._settings.ng_filter.queue_dhash(
                [r.image_url for r in list(view._thread.res_list)])
        except Exception as e:
            print(f"[類似画像] スレの画像を調べられませんでした: {e}")

    def mark_all_threads_ng_dirty(self, keep_view=None):
        """開いている全ThreadViewに「NG再描画が要る」印を付ける。

        NG画像の登録はDOMを直接書き換えて即座に消すが、それだけだと
        モデルから作り直した瞬間（_last_html からの再ロード・モード切替）に
        元へ戻ってしまう。登録済みタブは _last_html だけ作り直させ、
        他のタブはアクティブ化時に再描画させる。"""
        for i in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(i)
            if not isinstance(pane, BoardPane):
                continue
            for j in range(pane._tabs.count()):
                w = pane._tabs.widget(j)
                if not isinstance(w, ThreadView):
                    continue
                if w is keep_view:
                    # 既にDOMへ反映済み。再描画は要らないが、次に
                    # _last_html を使う時に作り直させる
                    w._last_html_dirty = True
                else:
                    w._ng_dirty = True

    def _on_settings_applied(self):
        # ショートカット設定変更を反映（メニュー再構築）
        self.menuBar().clear()
        self._build_menu()
        # ログ（ウインドウ・テキストファイル）の ON/OFF を反映
        self._apply_log_settings()
        # 開いている全BoardPaneのショートカットを更新
        for i in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(i)
            if isinstance(pane, BoardPane) and hasattr(pane, 'update_shortcuts'):
                pane.update_shortcuts(self._settings)
            # ツールバーの文字表示ON/OFFを即時反映
            if isinstance(pane, BoardPane) and hasattr(pane, 'apply_toolbar_labels'):
                pane.apply_toolbar_labels(self._settings)
            # マウスジェスチャーのON/OFFを開いている全ビューへ即時反映
            if isinstance(pane, BoardPane):
                for _j in range(pane._tabs.count()):
                    _v = pane._tabs.widget(_j)
                    if hasattr(_v, 'apply_mouse_gesture_setting'):
                        _v.apply_mouse_gesture_setting()
                    # ホイールのスクロール量も再読込なしで反映
                    if hasattr(_v, 'apply_wheel_scroll_setting'):
                        _v.apply_wheel_scroll_setting()
                    # テーマを変えたらページの地の色も合わせ直す
                    # （合わせないと、次に読み込み直す時だけ前の色が出る）
                    if hasattr(_v, '_view'):
                        apply_page_bg(_v._view)
        # テーマ変更をステータスバーへ再適用（個別styleSheetはアプリ全体スタイルより
        # 優先されるため、明示的に塗り直さないと色が変わらない）
        self._apply_statusbar_theme()
        # 最近閉じたタブ・最近開いた画像のリストを新しいmax件数でトリム
        self._trim_closed_tabs()   # まとめる時は合わせて・分ける時は種類ごとに、古い方から捨てる
        _max_images = getattr(self._settings, "recent_images_max", 30)
        if len(self._recent_images) > _max_images:
            self._recent_images = self._recent_images[-_max_images:]
        # スレッド履歴の保持件数を即時反映（減らした場合は古い方を切り捨て）
        _hist_before = len(self._settings.thread_history)
        self._settings.trim_thread_history()
        if len(self._settings.thread_history) != _hist_before:
            if getattr(self, "_hist_pane", None) is not None:
                self._hist_pane.refresh()
        # スクロール末尾カウント設定を開いている全ThreadView/CatalogViewに即時反映
        for i in range(self._outer_tabs.count()):
            inner = self._outer_tabs.widget(i)
            if not isinstance(inner, BoardPane):
                continue
            for j in range(inner.count()):
                w = inner.widget(j)
                if isinstance(w, (ThreadView, CatalogView)):
                    w.apply_scroll_count_setting()
        # 開いている全カタログビューに対して catset POST → 再取得
        _posted_boards: set = set()  # 板ごとに1回だけ POST
        for i in range(self._outer_tabs.count()):
            inner = self._outer_tabs.widget(i)
            if not isinstance(inner, BoardPane):
                continue
            board = inner._board
            for j in range(inner.count()):
                w = inner.widget(j)
                if not isinstance(w, CatalogView):
                    continue
                # catset POST (板ごとに1回) - 板ごとのBoardSettingsを使う
                if board and board.url not in _posted_boards:
                    def _do_catset(_b=board, _w=w):
                        import urllib.parse as _up
                        _bd = _up.urlparse(_b.base_url).hostname or ""
                        _bs = get_board_settings(_b.base_url)
                        ok = self._fetcher.post_catset(_b, _bs)
                        if ok:
                            self._catset_reload_signal.emit(_w, _b)
                        else:
                            cxyl = _bs.catalog_cxyl_str
                            self._fetcher.set_cxyl_cookie(cxyl, board_domain=_bd)
                            self._catset_cxyl_signal.emit(_w, cxyl)
                    threading.Thread(target=_do_catset, daemon=True).start()
                    _posted_boards.add(board.url)
        # タブ幅設定変更 → 全WrapTabBarのキャッシュクリア＆再描画
        self._outer_wrap_bar._tab_width_cache.clear()
        self._outer_wrap_bar._tab_rects_cache_key = None
        self._outer_wrap_bar.update()
        for i in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(i)
            if isinstance(pane, BoardPane) and hasattr(pane, '_wrap_bar'):
                pane._wrap_bar._tab_width_cache.clear()
                pane._wrap_bar._tab_rects_cache_key = None
                pane._wrap_bar.update()
        # テーマ変更時: catalog.png / pin.png / icon.png のキャッシュをリセット
        # → 次回 _catalog_icon() / WrapTabBar.paintEvent / _load_window_icon() で再読み込み
        self._catalog_icon_checked = False
        self._catalog_icon_cache = None
        for i in range(self._outer_tabs.count()):
            pane = self._outer_tabs.widget(i)
            if isinstance(pane, BoardPane) and hasattr(pane, '_wrap_bar'):
                pane._wrap_bar._pin_pixmap_loaded = False
                pane._wrap_bar._pin_pixmap = None
                pane._wrap_bar.update()
        self._outer_wrap_bar._pin_pixmap_loaded = False
        self._outer_wrap_bar._pin_pixmap = None
        self._outer_wrap_bar.update()
        self._load_window_icon()

    def _show_ng_settings(self):
        NgSettingsDialog(self._settings, self).exec()

    def _load_window_icon(self):
        """テーマフォルダ優先で icon.ico/icon.png を読み込みウインドウアイコンに設定する。
        起動時は main() から、テーマ変更時は _on_settings_applied から呼ばれる。"""
        from PySide6.QtWidgets import QApplication
        _theme_root = Path(__file__).parent / "theme"
        for _d in [ThemeManager.theme_dir(), _theme_root]:
            for _ext in ("ico", "png"):
                _ic = _d / f"icon.{_ext}"
                if _ic.exists():
                    icon = QIcon(str(_ic))
                    if not icon.isNull():
                        QApplication.instance().setWindowIcon(icon)
                        self.setWindowIcon(icon)
                        return

    def _make_shortcuts(self):
        """デスクトップとスタートメニューに 2BP のショートカットを作る。

        2BP は python.exe から起動するので、実行中の窓をそのままタスクバーへ
        ピン留めすると Python 本体が登録されてしまい、そこから 2BP を起動できない。
        ここで作るショートカットには起動時と同じ AppUserModelID を書き込むので、
        これをピン留めすれば実行中の窓と同じボタンにまとまる。"""
        import futaba2b_shortcut as _sc_mod
        if sys.platform != "win32":
            QMessageBox.information(self, "ショートカットを作る",
                                    "ショートカットの作成は Windows のみ対応です。")
            return
        ret = QMessageBox.question(
            self, "ショートカットを作る",
            "デスクトップとスタートメニューに 2BP のショートカットを作ります。\n"
            "よろしいですか？\n\n"
            "（同じ名前のショートカットがある場合は作り直します）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if ret != QMessageBox.StandardButton.Yes:
            return
        # ウインドウアイコンと同じ絵を .ico にして使う（.lnk は png を扱えない）
        _png = ""
        _theme_root = Path(__file__).parent / "theme"
        for _d in [ThemeManager.theme_dir(), _theme_root]:
            _p = _d / "icon.png"
            if _p.exists():
                _png = str(_p)
                break
        r = _sc_mod.install_shortcuts(Path(__file__).parent, _png)
        if not r["created"]:
            QMessageBox.warning(
                self, "ショートカットを作る",
                "ショートカットを作れませんでした。\n\n"
                + "\n".join(r["failed"]))
            return
        _msg = ("ショートカットを作りました。\n\n"
                + "\n".join("　" + p for p in r["created"]) + "\n\n"
                "タスクバーに置くときは、作られた 2BP のショートカットを右クリック\n"
                "→「詳細」→「タスクバーにピン留めする」を選んでください。\n\n"
                "起動中の 2BP のボタンを直接ピン留めすると、2BP ではなく\n"
                "Python 本体が登録されてしまいます。")
        if r["failed"]:
            _msg += "\n\n作れなかった場所:\n" + "\n".join("　" + p for p in r["failed"])
        QMessageBox.information(self, "ショートカットを作る", _msg)

    def _show_about(self):
        QMessageBox.information(self, "バージョン情報",
            f"2BP ─ ふたばちゃんねる専用ブラウザ\nバージョン {APP_VER}\n\n"
            "PySide6 + QtWebEngine 版\n旧 tkinter 版から全機能を移行")

    # ── ログウインドウ ──────────────────────────────────────────────────
    # 以前の黒いコンソールの代わり（futaba2b_log.py）。閉じても隠れるだけで、
    # 2BP は終わらない。

    def _show_log_window(self, activate: bool = True):
        """ログウインドウを開く（［ヘルプ］→［ログウインドウ］、設定でONの時は起動時）"""
        import futaba2b_log as _log
        if not _log.installed():
            return                  # ログを集めていない（テストから本体を作った時など）
        w = self._log_window
        if w is None:
            w = self._log_window = _log.LogWindow(self._settings)
        if w.isMinimized():
            w.showNormal()
        # 起動時は本体の窓の方を手前・入力先にする
        w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        w.show()
        w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        if activate:
            w.raise_()
            w.activateWindow()

    def _apply_log_settings(self):
        """設定のログ（ウインドウ・テキスト）を再起動なしで反映する。
        ウインドウは「表示する」を切り替えた時だけ開け閉めする（OFFのまま
        ［ヘルプ］から開いていた窓を、ほかの設定を変えただけで閉じないように）"""
        import futaba2b_log as _log
        if not _log.installed():
            return
        s = self._settings
        _log.set_file_output(bool(getattr(s, "log_to_file", False)))
        want = bool(getattr(s, "log_window", False))
        if want != self._log_window_pref:
            if want:
                self._show_log_window()
            elif self._log_window is not None:
                self._log_window.hide()
        self._log_window_pref = want

    # ── アップデート ────────────────────────────────────────────────────

    @staticmethod
    def _ver_tuple(ver: str):
        try:
            return tuple(int(x) for x in ver.strip().split("."))
        except Exception:
            return (0,)

    def _check_for_update(self):
        """GitHub上のfutaba2b_app_qt.pyからAPP_VERを取得し、現在のバージョンと比較する。"""
        self._st_log.setText("アップデートを確認中...")

        def _job():
            try:
                import requests
                r = requests.get(_UPDATE_VERSION_URL, headers={"User-Agent": UA}, timeout=10)
                r.raise_for_status()
                m = re.search(r'APP_VER\s*=\s*"([0-9.]+)"', r.text)
                if not m:
                    raise ValueError("バージョン情報の取得に失敗しました（形式不正）")
                remote_ver = m.group(1)
                self._main_thread_call.emit(
                    lambda v=remote_ver: self._on_update_check_result(v, None))
            except Exception as e:
                self._main_thread_call.emit(
                    lambda e=e: self._on_update_check_result(None, e))

        threading.Thread(target=_job, daemon=True).start()

    def _on_update_check_result(self, remote_ver, error):
        if error is not None:
            self._st_log.setText("アップデートの確認に失敗しました")
            QMessageBox.warning(self, "アップデート確認",
                "アップデートの確認に失敗しました。\n"
                "ネットワーク接続を確認してください。\n\n"
                f"{error}")
            return

        local_ver = APP_VER
        if self._ver_tuple(remote_ver) <= self._ver_tuple(local_ver):
            self._st_log.setText("お使いのバージョンは最新です")
            QMessageBox.information(self, "アップデート確認",
                f"お使いのバージョンは最新です。\n\n現在のバージョン: v{local_ver}")
            return

        self._st_log.setText(f"新しいバージョン v{remote_ver} が利用可能です")
        box = QMessageBox(self)
        box.setWindowTitle("アップデート")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(
            "新しいバージョンが公開されています。\n\n"
            f"現在のバージョン: v{local_ver}\n"
            f"最新バージョン　: v{remote_ver}\n\n"
            "ダウンロードして適用します。\n"
            "適用後、2BPは自動的に再起動します。\n\n"
            "バージョンアップしますか？")
        box.setStandardButtons(QMessageBox.StandardButton.Yes
                               | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        chk = QCheckBox("CSS（theme/user.css）は更新しない")
        chk.setChecked(bool(getattr(self._settings, "update_skip_css", True)))
        chk.setToolTip(
            "自分で編集した user.css をそのまま残します。\n"
            "本体側の表示が変わったバージョンでは、新しいCSSと食い違って\n"
            "見た目が崩れることがあります。その時は old/ 内のバックアップと\n"
            "見比べて調整してください。\n"
            "（チェックを外しても、更新前のCSSは old/ に退避されます）")
        box.setCheckBox(chk)
        if box.exec() == QMessageBox.StandardButton.Yes:
            skip_css = chk.isChecked()
            self._settings.update_skip_css = skip_css
            try:
                self._settings.save()
            except Exception:
                pass
            self._start_update(remote_ver, skip_css)
        else:
            self._st_log.setText("")

    def _start_update(self, remote_ver: str, skip_css: bool = True):
        """GitHubリポジトリのzipをダウンロードする（適用はPython側で行う・update.bat不要）。"""
        self._st_log.setText("アップデートをダウンロード中...")

        def _job():
            try:
                import requests
                r = requests.get(_UPDATE_ZIP_URL, headers={"User-Agent": UA}, timeout=60)
                r.raise_for_status()
                content = r.content
                if not content:
                    raise ValueError("ダウンロードしたデータが空です")
                self._main_thread_call.emit(
                    lambda c=content: self._on_update_downloaded(c, None, skip_css))
            except Exception as e:
                self._main_thread_call.emit(
                    lambda e=e: self._on_update_downloaded(None, e, skip_css))

        threading.Thread(target=_job, daemon=True).start()

    def _on_update_downloaded(self, content, error, skip_css: bool = True):
        if error is not None or not content:
            self._st_log.setText("アップデートのダウンロードに失敗しました")
            QMessageBox.warning(self, "アップデート",
                f"アップデートのダウンロードに失敗しました。\n\n{error or 'データが空です'}")
            return
        self._apply_update(content, skip_css)

    def _apply_update(self, content: bytes, skip_css: bool = True):
        """ダウンロードしたzipをPythonで直接展開・上書きし、再起動する（update.bat不要）。
        ① 現行 futaba2b_* と上書き対象のCSSを old/{日時}.zip にバックアップ
        ② リポジトリの全ファイルを base 直下に展開・上書き
           skip_css=True のときは、既にある .css を残す（無ければ配置する）
           設定 update_skip_theme のときは、自分で書き換えた theme.json を残す
        ③ 旧プロセスの終了を待って新プロセスを起動する一時ランチャを起動し、自分は終了"""
        import zipfile, io, datetime, sys, subprocess, tempfile, os as _os
        base = Path(__file__).resolve().parent
        try:
            src = zipfile.ZipFile(io.BytesIO(content))
            names = src.namelist()
            if not names:
                raise ValueError("ダウンロードしたZIPが空です")
            # GitHubのzipは「リポジトリ名-ブランチ名/」のフォルダを含むため除去する
            prefix = names[0].split("/")[0] + "/"

            # ① バックアップ: 現行 futaba2b_* と上書き対象のCSSを old/{日時}.zip へ
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            old_dir = base / "old"
            old_dir.mkdir(exist_ok=True)
            _update_backup(src, prefix, base, old_dir / f"{ts}.zip")

            # ② 展開・上書き（プレフィックス除去・サブフォルダ作成）
            _update_extract(src, prefix, base, skip_css,
                            bool(getattr(self._settings, "update_skip_theme", True)))
        except Exception as e:
            self._st_log.setText("アップデートの適用に失敗しました")
            QMessageBox.warning(self, "アップデート",
                f"アップデートの適用に失敗しました。\n更新は行われていません。\n\n{e}")
            return

        # ③ 再起動: 旧プロセス(自分)の終了を待ってから新プロセスを起動する
        #    一時ランチャを生成して起動する（単一起動ロックの衝突を避けるため）
        qt_path = str(base / "futaba2b_qt.py")
        launcher_src = (
            "import sys, time, subprocess\n"
            "pid = int(sys.argv[1]); app = sys.argv[2]; cwd = sys.argv[3]\n"
            "try:\n"
            "    import psutil\n"
            "    alive = lambda p: psutil.pid_exists(p)\n"
            "except Exception:\n"
            "    alive = lambda p: False\n"
            "for _ in range(150):\n"          # 最大15秒、旧プロセス終了を待つ
            "    if not alive(pid):\n"
            "        break\n"
            "    time.sleep(0.1)\n"
            "time.sleep(0.5)\n"               # ロックファイル解放の猶予
            "subprocess.Popen([sys.executable, app], cwd=cwd)\n"
        )
        try:
            launcher_path = Path(tempfile.gettempdir()) / f"2bp_update_launcher_{_os.getpid()}.py"
            launcher_path.write_text(launcher_src, encoding="utf-8")
            kwargs = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                    getattr(subprocess, "DETACHED_PROCESS", 0))
            # 標準出力は捨て場(NUL)で渡す。何も渡さないと今のログファイルを
            # 引き継ぎ、起動し直した 2BP まで握ったままになる
            subprocess.Popen(
                [sys.executable, str(launcher_path), str(_os.getpid()), qt_path, str(base)],
                cwd=str(base), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, **kwargs)
        except Exception as e:
            QMessageBox.warning(self, "アップデート",
                f"更新は完了しましたが再起動の起動に失敗しました。\n"
                f"手動で2BPを起動し直してください。\n\n{e}")
            return
        self._st_log.setText("アップデートを適用しました。再起動します...")
        # closeEvent経由でタブ状態・設定を保存してから終了する
        self.close()

    # ── タブ状態 保存・復元 ────────────────────────────────────────────────────

    def _save_tab_state(self):
        state = {"boards": []}
        active_outer = self._outer_tabs.currentIndex()
        for i in range(self._outer_tabs.count()):
            inner = self._outer_tabs.widget(i)
            if not isinstance(inner, BoardPane):
                continue
            tabs_info = []
            # 保存できないタブ（ログ表示など）があるとインデックスがずれるため、
            # アクティブ位置は「保存する並びの中での位置」で数え直す。
            _active_w = inner.currentWidget()
            _active_j = 0
            # 左右に分けている板ではカタログがタブに居ない。覚えておかないと
            # 次の起動でカタログが作られず、分割にならない。タブバーに出している
            # カタログタブの位置（このタブ番号の前）に入れる
            _sc = getattr(inner, "_split_cat", None)
            _cat_info = ({"type": "catalog", "no": 0, "pinned": (_sc in inner._pinned)}
                         if _sc is not None else None)
            _cat_at = inner.split_catalog_pos() if _cat_info is not None else -1
            for j in range(inner.count()):
                if _cat_info is not None and j >= _cat_at:
                    tabs_info.append(_cat_info)
                    _cat_info = None
                w = inner.widget(j)
                is_pinned = (w in inner._pinned)
                if isinstance(w, CatalogView):
                    tabs_info.append({"type": "catalog", "no": 0, "pinned": is_pinned})
                elif isinstance(w, ThreadView):
                    _ti = {"type": "thread", "no": w._thread_no, "pinned": is_pinned}
                    # 総合（全板）の中のスレは、どの板のスレかも覚える
                    _wb = getattr(w, "_board", None)
                    if _wb is not None and _wb.url != inner._board.url:
                        _ti["board_url"] = _wb.url
                        _ti["board_name"] = _wb.name
                    tabs_info.append(_ti)
                elif isinstance(w, (BoardSearchView, ImageTabView)):
                    # 終了処理の途中で呼ばれても、覚えられないタブを飛ばすだけにする
                    try:
                        _st = w.save_state()
                    except Exception:
                        continue
                    if isinstance(w, BoardSearchView):
                        if not _st.get("keyword"):
                            continue    # 一度も検索していないタブは覚えない
                        _st.update({"type": "search", "no": 0, "pinned": is_pinned})
                    else:
                        if not _st:
                            continue    # 見せるものが無いタブは覚えない
                        _st.update({"type": "image", "no": 0, "pinned": is_pinned})
                    tabs_info.append(_st)
                else:
                    continue
                if w is _active_w:
                    _active_j = len(tabs_info) - 1
            if _cat_info is not None:
                tabs_info.append(_cat_info)     # カタログタブが最後尾
            state["boards"].append({
                "board_name":  inner._board.name,
                "board_url":   inner._board.url,
                "active":      (i == active_outer),
                "active_inner": _active_j,
                "inner_tabs":  tabs_info,
            })
        # 復元の途中で終了した場合は、まだ開けていないタブを足し戻す
        self._merge_pending_tabs(state)
        self._settings.tab_state = state

    @staticmethod
    def _tab_state_key(t: dict):
        """保存するタブ情報の同一判定用。足し戻しで同じタブを重複させない"""
        _ty = t.get("type", "")
        if _ty == "image":
            return ("image", str(t.get("url", "") or ""))
        if _ty == "search":
            # 検索タブは何枚でも開ける。no は全部 0 なので、語で見分けないと
            # 足し戻しの時に1枚へまとめられてしまう。
            return ("search", str(t.get("keyword", "") or ""))
        try:
            _no = int(t.get("no", 0) or 0)
        except (TypeError, ValueError):
            _no = 0
        if t.get("board_url"):
            # 総合（全板）の中のスレ。別の板の同じ No と分ける
            return (_ty, _no, str(t.get("board_url")))
        return (_ty, _no)

    def _merge_pending_tabs(self, state: dict):
        """復元しきれずに終了した時、まだ開いていないタブを保存状態へ戻す。

        終了時は「今開いているタブ」を保存するので、起動直後の復元中に
        終了すると、そこまでに開けたぶんしか次回に残らなかった（残りの板は
        タブが1枚も無い状態で復元され、以後ずっと戻ってこない）。
        開く前のタブを足し戻して、次の起動でまた最初から復元できるようにする。"""
        pending = getattr(self, "_restore_pending", None)
        if not pending:
            return
        _by_url = {e.get("board_url", ""): e for e in state["boards"]}
        for board, tab in pending:
            burl = getattr(board, "url", "")
            if not burl:
                continue
            ent = _by_url.get(burl)
            if ent is None:
                # 板タブを作る前に終了した板。板ごと足し戻す
                ent = {"board_name": getattr(board, "name", ""),
                       "board_url":  burl,
                       "active": False, "active_inner": 0, "inner_tabs": []}
                state["boards"].append(ent)
                _by_url[burl] = ent
            _key = self._tab_state_key(tab)
            if any(self._tab_state_key(x) == _key for x in ent["inner_tabs"]):
                continue          # もう開けていたぶんは足さない
            ent["inner_tabs"].append(dict(tab))
        # どの板もアクティブでない（＝板タブが1枚も無いうちに終了した）なら、
        # 復元前のアクティブ板を引き継ぐ
        if state["boards"] and not any(e.get("active") for e in state["boards"]):
            _au = getattr(self, "_restore_active_url", "")
            for e in state["boards"]:
                if e.get("board_url") == _au:
                    e["active"] = True
                    break

    def _startup_cache_cleanup(self):
        """起動3秒後にバックグラウンドでキャッシュクリーンアップを実行。
        画像・動画・スレHTMLの3種別を設定（日数/サイズ上限）に従って削除し、
        旧named profile時代のQtWebEngineディスクキャッシュも掃除する。"""
        s = self._settings
        jobs = []   # (label, dir, max_days, max_bytes, keep) — メインスレッドで設定値を確定
        from futaba2b_network import (IMAGE_CACHE_DIR, VIDEO_CACHE_DIR,
                                      THREAD_CACHE_DIR)
        # 開いたままだった画像タブのぶんは消さない（次の起動でそのまま出せるように）
        _keep_img, _keep_vid = self._tab_state_media_keep()
        if getattr(s, "cache_img_days_enabled", True) or getattr(s, "cache_img_size_enabled", False):
            jobs.append(("画像", IMAGE_CACHE_DIR,
                getattr(s, "cache_max_days", 7) if getattr(s, "cache_img_days_enabled", True) else 0,
                getattr(s, "cache_img_size_mb", 500) * 1048576 if getattr(s, "cache_img_size_enabled", False) else 0,
                _keep_img))
        if getattr(s, "cache_video_days_enabled", True) or getattr(s, "cache_video_size_enabled", False):
            jobs.append(("動画", VIDEO_CACHE_DIR,
                getattr(s, "cache_video_days", 3) if getattr(s, "cache_video_days_enabled", True) else 0,
                getattr(s, "cache_video_size_mb", 1024) * 1048576 if getattr(s, "cache_video_size_enabled", False) else 0,
                _keep_vid))
        if getattr(s, "cache_thread_days_enabled", False) or getattr(s, "cache_thread_size_enabled", False):
            jobs.append(("スレHTML", THREAD_CACHE_DIR,
                getattr(s, "cache_thread_days", 30) if getattr(s, "cache_thread_days_enabled", False) else 0,
                getattr(s, "cache_thread_size_mb", 200) * 1048576 if getattr(s, "cache_thread_size_enabled", False) else 0,
                ()))
        import threading
        def _run():
            # ⓪ 履歴サムネの保管（画像キャッシュから救出）と掃除。
            #    画像キャッシュの日数削除より先に行い、まだ残っているサムネを
            #    履歴用の保管庫へ移しておく。
            self._sync_history_thumbs()
            # ① 旧 QtWebEngine ディスクキャッシュの掃除
            #    v0.8.090以降は全プロファイルが off-the-record / メモリキャッシュの
            #    ため新規には作られないが、過去のnamed profile時代の残骸
            #    （AppData/Local/<org>/<app>/cache/QtWebEngine 等、数十GBに達する）
            #    を起動のたびに削除する。存在しなければ即終了するので低コスト。
            self._purge_legacy_webengine_cache()
            # ② 画像・動画・スレHTMLのクリーンアップ
            from futaba2b_network import cleanup_cache_dir
            for label, cdir, days, max_bytes, keep in jobs:
                cnt, sz = cleanup_cache_dir(cdir, max_days=days,
                                            max_bytes=max_bytes, keep=keep)
                if cnt > 0:
                    if sz >= 1048576:
                        print(f"[Cache] {label}自動クリーンアップ: {cnt}件 ({sz/1048576:.0f} MB) 削除")
                    else:
                        print(f"[Cache] {label}自動クリーンアップ: {cnt}件 ({sz/1024:.0f} KB) 削除")
        threading.Thread(target=_run, daemon=True).start()

    def _sync_history_thumbs(self):
        """スレッド履歴のOPサムネを履歴用保管庫にそろえ、履歴外のぶんを掃除する。

        ・保管庫に無いスレは、スレHTMLキャッシュからサムネURLを求め、画像キャッシュに
          実体が残っていればコピーする（通信はしない。既に消えていれば諦める）
        ・履歴から外れたスレのサムネは削除する（履歴の保持件数で頭打ちになる）
        起動時にバックグラウンドで実行する。"""
        try:
            hist = list(self._settings.thread_history)
        except Exception:
            return
        keep, saved = [], 0
        for h in hist:
            burl = str(h.get("url", "") or "")
            try:
                no = int(h.get("no", 0) or 0)
            except (TypeError, ValueError):
                continue
            if not burl or no <= 0:
                continue
            try:
                turl = BoardInfo(name="", url=burl).base_url + f"res/{no}.htm"
            except Exception:
                continue
            keep.append(turl)
            try:
                thumb = self._fetcher.cached_op_thumb(turl)
                if not thumb:
                    continue
                # 画像キャッシュに残っている時だけ拾う（通信はしない）
                if not self._fetcher.cached_image_file_url(thumb):
                    continue
                if self._fetcher.save_history_thumb(turl, thumb):
                    saved += 1
            except Exception:
                pass
        if not keep:
            # 残すスレが1つも無い＝設定を読めなかった等の可能性がある。
            # ここで掃除すると保管庫を丸ごと消してしまうので何もしない。
            # 本当に履歴0件なら、次に何か開いたときの掃除で追いつく。
            if saved:
                print(f"[HistThumb] 保管: {saved}件")
            return
        try:
            removed = self._fetcher.prune_history_thumbs(keep)
        except Exception:
            removed = 0
        if saved or removed:
            print(f"[HistThumb] 保管: {saved}件 / 履歴外を削除: {removed}件")

    @staticmethod
    def _purge_legacy_webengine_cache():
        """過去バージョンのnamed profileが残したQtWebEngineディスクキャッシュを削除する。
        対象（QStandardPathsベース）:
          - <CacheLocation>/QtWebEngine    (例: AppData/Local/futaba2b/2BP/cache/QtWebEngine)
          - <AppDataLocation>/QtWebEngine  (例: AppData/Roaming/futaba2b/2BP/QtWebEngine)
        現行プロファイルは off-the-record のためこれらを使用せず、削除しても安全。
        """
        import shutil
        from pathlib import Path
        from PySide6.QtCore import QStandardPaths
        targets = []
        for loc in (QStandardPaths.StandardLocation.CacheLocation,
                    QStandardPaths.StandardLocation.AppDataLocation):
            base = QStandardPaths.writableLocation(loc)
            if base:
                targets.append(Path(base) / "QtWebEngine")
        for d in targets:
            try:
                if d.is_dir():
                    # サイズ計測は重い（数十GB/数万ファイル）ため省略し即削除
                    shutil.rmtree(d, ignore_errors=True)
                    print(f"[Cache] 旧QtWebEngineキャッシュを削除: {d}")
            except Exception as e:
                print(f"[Cache] 旧QtWebEngineキャッシュ削除失敗: {d} ({e})")

    def _webengine_warmup(self):
        """QtWebEngineのGPU/レンダラープロセスとrequestsの初回TCP接続を事前起動。
        MainWindowの子QWebEngineViewを生成することでWebEngine初期化に伴うhwnd変更を
        板表示前に完了させ、タスクバーからウィンドウが消える現象を防ぐ。"""
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtCore import QUrl
        # MainWindowの子として生成（トップレベルだとCatalogView生成時にhwndが変わる）
        dummy = QWebEngineView(self)
        dummy.setFixedSize(1, 1)
        dummy.move(0, 0)
        dummy.lower()   # 最背面に
        dummy.show()
        dummy.load(QUrl("about:blank"))
        self._warmup_view = dummy
        dummy.loadFinished.connect(self._on_warmup_done)
        # requestsの初回TCP接続（SSLハンドシェイク）をBGスレッドで事前実行
        # 前回開いていた板ドメイン + www.2chan.net に接続してコネクションプールを温める
        import threading, urllib.parse as _up
        def _tcp_warmup():
            import time as _time
            _t0 = _time.perf_counter()
            # 前回タブ状態から板URLを収集してドメインを抽出
            warmup_domains = set()
            warmup_domains.add("www.2chan.net")
            for entry in self._settings.tab_state.get("boards", []):
                _burl = entry.get("board_url", "")
                _h = _up.urlparse(_burl).hostname
                if _h:
                    warmup_domains.add(_h)
            # お気に入りのドメインも追加
            for fav in self._settings.favorites:
                _h = _up.urlparse(fav.get("url", "")).hostname if isinstance(fav, dict) else None
                if _h:
                    warmup_domains.add(_h)
            import concurrent.futures
            def _conn(domain):
                try:
                    self._fetcher.session.get(
                        f"https://{domain}/",
                        timeout=5,
                        headers={"Cache-Control": "no-store"},
                        allow_redirects=False,
                    )
                except Exception:
                    pass
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                list(ex.map(_conn, warmup_domains))
        threading.Thread(target=_tcp_warmup, daemon=True).start()

    def _on_warmup_done(self, _ok):
        if hasattr(self, '_warmup_view'):
            self._warmup_view.hide()
            self._warmup_view.deleteLater()
            del self._warmup_view

    def _restore_search_tab(self, board, tab: dict):
        """前回開いていた板内検索タブを戻す。検索語と検索先をそのままに引き直す
        （結果そのものは持ち越さない。ふたば側もキャッシュ側も変わるため）。

        検索タブは何枚でも開けるので、同じ語のタブが既にある時だけ飛ばす。"""
        pane = self._get_or_create_board_tab(board, activate=False)
        if pane is None:
            return
        _kw = str(tab.get("keyword", "") or "")
        for i in range(pane.count()):
            w = pane.widget(i)
            if not isinstance(w, BoardSearchView):
                continue
            try:
                _k = str(w.save_state().get("keyword", "") or "")
            except Exception:
                continue
            if _k == _kw:
                return                      # 同じ語のタブはもうある
        view = self._new_board_search_view(pane, board)
        view.restore_state(tab)
        self._set_search_tab_text(pane, view, view.tab_label())
        if tab.get("keyword"):
            view.run_search()

    def _restore_image_tab(self, board, tab: dict, foreground: bool):
        """前回開いていた画像タブを戻す。

        画像タブは data/img のキャッシュを見せる作りなので、ふたば側から
        元画像が消えていてもキャッシュが残っていればそのまま表示できる
        （残るように _tab_state_media_keep で自動削除から外している）。"""
        pane = self._get_or_create_board_tab(board, activate=False)
        if pane is None:
            return
        url = str(tab.get("url", "") or "")
        if not url:
            return
        lst = [e for e in (tab.get("list") or []) if e.get("url")]
        if not lst:
            lst = [{"url": url, "name": url.rsplit("/", 1)[-1].split("?")[0],
                    "res_no": ""}]
        try:
            idx = int(tab.get("idx", 0) or 0)
        except (TypeError, ValueError):
            idx = 0
        if not (0 <= idx < len(lst)) or lst[idx].get("url") != url:
            idx = next((i for i, e in enumerate(lst) if e.get("url") == url), 0)
        for i in range(pane.count()):          # 同じ画像のタブが既にあれば作らない
            w = pane.widget(i)
            if (isinstance(w, ImageTabView) and w._img_list
                    and 0 <= w._idx < len(w._img_list)
                    and w._img_list[w._idx].get("url") == url):
                return
        view = ImageTabView(url, lst, idx, self._fetcher, pane, self._settings)
        view.set_settings(self._settings)
        view.open_settings.connect(lambda: self._open_settings("画像保存"))
        view.image_navigated.connect(self._record_recent_image)
        view.open_image_tab_bg.connect(self._open_image_tab_bg)
        name = (lst[idx].get("name") or "画像")[:14]
        i = pane.addTab(view, f"🖼 {name}")
        if foreground:
            pane.setCurrentIndex(i)

    def _tab_state_media_keep(self):
        """前回開いたままだった画像タブが見せている画像・動画のパスを集める。

        画像タブはキャッシュ(data/img・video_cache)を表示しているので、
        起動時の自動クリーンアップで消えると、ふたば側から元が消えたあとに
        見返せなくなる。開いたままにしていたぶんだけ削除対象から外す。
        Returns: (画像のパス集合, 動画のパス集合)"""
        imgs, vids = set(), set()
        try:
            boards = self._settings.tab_state.get("boards", [])
        except Exception:
            return imgs, vids
        for entry in boards:
            for t in entry.get("inner_tabs", []):
                if t.get("type") != "image":
                    continue
                url = str(t.get("url", "") or "")
                if not url.lower().startswith(("http://", "https://")):
                    continue
                base = url.split("?", 1)[0].lower()
                try:
                    if base.endswith((".webm", ".mp4", ".mov", ".m4v")):
                        vids.add(VideoPlayerWindow._cache_path(url))
                    else:
                        imgs.add(self._fetcher._img_disk_path(url))
                except Exception:
                    pass
        return imgs, vids

    def _restore_tab_state(self):
        boards = self._settings.tab_state.get("boards", [])
        if not boards:
            return

        active_url = next((b["board_url"] for b in boards if b.get("active")), "")
        self._restore_active_url = active_url
        # 1枚目を開く前に終了されても丸ごと残せるよう、先に全部を控えておく
        self._restore_pending = [
            (BoardInfo(name=b.get("board_name", ""), url=b.get("board_url", "")), t)
            for b in boards for t in b.get("inner_tabs", [])
            if b.get("board_url")]

        # ① 板タブを保存順で先に全部作成（addTabの順序＝表示順を保証）
        for entry in boards:
            board = BoardInfo(name=entry.get("board_name", ""),
                              url=entry.get("board_url", ""))
            if board.url:
                self._get_or_create_board_tab(board, activate=False)

        # ② タスクを「アクティブ板を先に・各板内は保存順のまま」並べる
        #    → 板内のタブ並び（位置）が終了前と一致する。アクティブ板優先で初期表示も速い
        tasks_active = []   # アクティブ板のタブ（保存順）
        tasks_rest   = []   # その他の板のタブ（保存順）
        for entry in boards:
            board = BoardInfo(name=entry.get("board_name", ""),
                              url=entry.get("board_url", ""))
            if not board.url:
                continue
            inner_tabs   = entry.get("inner_tabs", [])
            active_inner = entry.get("active_inner", 0)
            is_active_board = (board.url == active_url)
            bucket = tasks_active if is_active_board else tasks_rest
            for j, tab in enumerate(inner_tabs):
                # アクティブ板のアクティブタブだけは前面表示で開く（残りはBG）
                foreground = is_active_board and (j == active_inner)
                bucket.append((board, tab, foreground, entry))

        tasks = tasks_active + tasks_rest
        n_active = len(tasks_active)

        # 復元は1枚ずつ間隔を空けて行う。スレタブ1枚につき QWebEngineProfile を
        # 1つ作り、さらに取得スレッドを1本起こすため、singleShot(0) で一気に
        # 開くと数十枚ぶんが同時に走る。低スペック機ではここでリソースが枯渇し、
        # 「起動直後にタブが開きながら落ちる」ネイティブクラッシュになる。
        # （タブ数が多いほど間隔を空ける。UIは待ちの間も操作できる）
        _gap_ms = 0 if len(tasks) <= 8 else (80 if len(tasks) <= 24 else 150)

        def _restore_pins_and_active():
            """全タブ生成後に、保存時の type/no で実タブを照合して
            並び順・ピン留め・アクティブ内側タブを復元する"""
            def _match_widget(_pane, _t):
                _type, _no = _t.get("type"), _t.get("no")
                # 左右に分けている板のカタログはタブに居ない（横の枠）
                _sc = getattr(_pane, "_split_cat", None)
                if _type == "catalog" and _sc is not None:
                    return _sc
                for k in range(_pane.count()):
                    wv = _pane.widget(k)
                    if _type == "catalog" and isinstance(wv, CatalogView):
                        return wv
                    if (_type == "thread" and isinstance(wv, ThreadView)
                            and getattr(wv, "_thread_no", None) == _no
                            and (not _t.get("board_url")
                                 or getattr(getattr(wv, "_board", None), "url", "") == _t["board_url"])):
                        return wv
                    if _type == "search" and isinstance(wv, BoardSearchView):
                        # 検索タブは何枚でも開けるので、語で見分ける
                        try:
                            _k = str(wv.save_state().get("keyword", "") or "")
                        except Exception:
                            _k = ""
                        if _k == str(_t.get("keyword", "") or ""):
                            return wv
                        continue
                    if (_type == "image" and isinstance(wv, ImageTabView)
                            and wv._img_list and 0 <= wv._idx < len(wv._img_list)
                            and wv._img_list[wv._idx].get("url") == _t.get("url")):
                        return wv
                return None
            for entry in boards:
                burl = entry.get("board_url", "")
                if not burl:
                    continue
                pane = None
                for i in range(self._outer_tabs.count()):
                    w = self._outer_tabs.widget(i)
                    if isinstance(w, BoardPane) and w._board.url == burl:
                        pane = w; break
                if pane is None:
                    continue
                saved = entry.get("inner_tabs", [])
                # 並び順の復元。タブは保存順に addTab しているので普通はその
                # ままだが、カタログだけは作る時に必ず先頭へ差し込まれるので
                # （_show_board_catalog）、放っておくと左端に寄ってしまう。
                # 保存した並びに合わせて入れ替える。開けなかったタブは飛ばす。
                _order = []
                for t in saved:
                    wv = _match_widget(pane, t)
                    if wv is not None and wv not in _order:
                        _order.append(wv)
                _bar = pane._tabs.tabBar()
                if _order and hasattr(_bar, "reorder_tabs"):
                    if _bar.reorder_tabs(_order):
                        pane._refresh_tab_bar()
                # 左右に分けている板は、タブバーのカタログタブを保存した位置へ
                # （カタログはタブに居ないので上の並べ替えでは動かない）
                _sc = getattr(pane, "_split_cat", None)
                if _sc is not None and _sc in _order:
                    pane.set_split_catalog_pos(sum(
                        1 for _w in _order[:_order.index(_sc)]
                        if pane.indexOf(_w) >= 0))
                # ピン留め復元
                for t in saved:
                    if t.get("pinned"):
                        wv = _match_widget(pane, t)
                        if wv:
                            pane._pin_tab(wv)
                # 画像タブを元スレへ結び直す。スレが読み終わると画像一覧が
                # 届き、保存しきれなかったぶんも含めて前へ/次へが元通りになる。
                for t in saved:
                    if t.get("type") != "image" or not t.get("src_no"):
                        continue
                    wv = _match_widget(pane, t)
                    if wv is None:
                        continue
                    for k in range(pane.count()):
                        tv = pane.widget(k)
                        if (isinstance(tv, ThreadView)
                                and getattr(tv, "_thread_no", None) == t["src_no"]):
                            wv._src_thread_view = tv
                            if getattr(tv, "_img_list", None):
                                wv.update_img_list(tv._img_list)
                            break
                # アクティブ内側タブ復元
                ai_saved = entry.get("active_inner", 0)
                if 0 <= ai_saved < len(saved):
                    wv = _match_widget(pane, saved[ai_saved])
                    if wv:
                        ai = pane._tabs.indexOf(wv)
                        if ai >= 0:
                            pane._tabs.setCurrentIndex(ai)

        def _finalize():
            self._restoring_tabs = False   # 以後は自動クローズを許可する
            self._restore_pending = []     # 全部開けた＝足し戻すものは無い
            # アクティブ外側（板）タブを選択
            if active_url:
                for i in range(self._outer_tabs.count()):
                    w = self._outer_tabs.widget(i)
                    if isinstance(w, BoardPane) and w._board.url == active_url:
                        self._outer_tabs.setCurrentIndex(i); break
            # 全タブ生成完了後にピン留め・アクティブ内側タブを一括復元
            _restore_pins_and_active()
            # 左右に分ける設定なら、戻した板すべてに反映する
            # （復元の途中でカタログが作られるので、最後にまとめて）
            if getattr(self._settings, "board_split_mode", ""):
                self._apply_board_split_all()
            self._st_log.setText("前回のタブ状態を復元しました")

        def _open_next(idx: int):
            if idx >= len(tasks):
                _finalize()
                return

            board, tab, foreground, entry = tasks[idx]
            # ここから先はまだ開いていない。途中で終了しても次の起動で
            # やり直せるよう、残りを控えておく（_merge_pending_tabs が使う）
            self._restore_pending = [(t[0], t[1]) for t in tasks[idx:]]

            # 1枚しくじっても残りの復元を止めない。止まると以降のタブが
            # 開かれないまま保存され、次の起動でも戻ってこなくなる
            try:
                if tab["type"] == "catalog":
                    self._show_board_catalog(board)
                elif tab["type"] == "thread" and tab.get("no"):
                    # 総合（全板）の中のスレは、そのスレの板で読み、総合の板の中に開く
                    _host = None
                    _tb = board
                    if tab.get("board_url"):
                        _tb = BoardInfo(name=tab.get("board_name", ""), url=tab["board_url"])
                        _host = self._get_or_create_board_tab(board, activate=False)
                    if foreground:
                        self._with_host(_host, self._open_thread, _tb, tab["no"])
                    else:
                        # バックグラウンドで開く（レンダリングコスト削減・タブ位置は追加順を維持）
                        base = _tb.url.rsplit("/futaba.htm", 1)[0].rstrip("/") + "/"
                        thread_url = f"{base}res/{tab['no']}.htm"
                        self._with_host(_host, self._open_thread_url_bg, thread_url)
                elif tab["type"] == "search":
                    self._restore_search_tab(board, tab)
                elif tab["type"] == "image":
                    self._restore_image_tab(board, tab, foreground)
            except Exception:
                pass

            # アクティブ板のタブを開き終えたら一旦アクティブ板を前面に出してUIを使える状態に
            if idx == n_active - 1:
                if active_url:
                    for i in range(self._outer_tabs.count()):
                        w = self._outer_tabs.widget(i)
                        if isinstance(w, BoardPane) and w._board.url == active_url:
                            self._outer_tabs.setCurrentIndex(i); break

            QTimer.singleShot(_gap_ms, lambda i=idx+1: _open_next(i))

        # 復元中は落ちスレの自動クローズ（＝WebEngineの破棄）を止める。
        # 生成と破棄が同時に走るとネイティブクラッシュの原因になる。
        self._restoring_tabs = True
        # 途中で例外等により _finalize に到達しなかった場合の保険
        _guard_ms = len(tasks) * max(_gap_ms, 50) + 30000
        QTimer.singleShot(_guard_ms,
                          lambda: setattr(self, "_restoring_tabs", False))
        if len(tasks) > 8:
            self._st_log.setText(f"前回のタブ状態を復元中... ({len(tasks)}件)")
        _open_next(0)

    # ── 終了処理 ─────────────────────────────────────────────────────────────

    def dragEnterEvent(self, event):
        """ログファイル（zip/mht/mhtml/html/htm）のD&Dを受け付ける"""
        urls = event.mimeData().urls()
        if any(u.isLocalFile() and os.path.splitext(u.toLocalFile())[1].lower()
               in ('.zip', '.mht', '.mhtml', '.html', '.htm')
               for u in urls):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        """ドロップされたログファイルを開く"""
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            ext  = os.path.splitext(path)[1].lower()
            if ext not in ('.zip', '.mht', '.mhtml', '.html', '.htm'):
                continue
            try:
                if ext in ('.mht', '.mhtml'):
                    self._open_log_mht(path)
                elif ext == '.zip':
                    self._open_log_zip(path)
                else:
                    self._open_log_html(path)
            except Exception as e:
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.warning(self, "読み込みエラー", str(e))
        event.acceptProposedAction()

    def showEvent(self, event):
        super().showEvent(event)
        self._fix_taskbar_style()

    def _fix_taskbar_style(self):
        """WS_EX_APPWINDOWを強制設定してタスクバーから消えないようにする。
        QtWebEngineの子ウィンドウがフォーカスを得たときにメインウィンドウが
        タスクバーから外れるWindowsの挙動を防ぐ。"""
        import sys
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = int(self.winId())
            GWL_EXSTYLE   = -20
            WS_EX_APPWINDOW = 0x00040000
            cur = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, cur | WS_EX_APPWINDOW)
        except Exception as e:
            pass

    def closeEvent(self, event):
        # 普通に閉じた事をログに残す（無いまま途切れていれば、落ちたか強制終了）
        print("[LOG] 終了処理を始めます", flush=True)
        # 固まった時の記録を止める（後片付けで画面の処理が長く止まるのは普通の事）
        try:
            _fw = getattr(self, "_freeze_watch", None)
            if _fw is not None:
                _fw.stop()
        except Exception:
            pass
        # ── 終了処理の最初にバックグラウンド更新を全停止する ──────────────────
        # 1日運用でタブ（＝WebEngineプロファイル）が多いと破棄に時間がかかり、
        # その間も自動更新スレッドが破棄途中のビューを触ってクラッシュ
        # (0xC0000005) していた。終了フラグを立て、自動更新タイマーと先読みを
        # 止めて、以後のバックグラウンド由来のビュー操作を黙らせる。
        from futaba2b_app_qt import set_app_shutting_down
        set_app_shutting_down()
        # 少し待ってまとめる保存の予約は取り消す（この後でまとめて保存する）
        cancel_settings_save_soon()
        # 裏で書いている設定を書き終えてから、以後の保存はその場で書く
        # （最後の保存を裏に回さず、確実にディスクへ届けてから閉じる）
        from futaba2b_settings import finish_background_saves
        finish_background_saves()
        try:
            # 破棄中のビューを触らせない。計算済みハッシュは書き出しておく
            _nf = self._settings.ng_filter
            _nf.dhash_batch_done = None
            self._dhash_timer.stop()
            _nf.fetch_bytes = None       # 終了中に取りに行かせない
            _nf.stop_dhash_worker()
            _nf.save_dhash_memo()
        except Exception:
            pass
        try:
            if getattr(self, "_ar_mgr", None) is not None:
                self._ar_mgr.stop()
        except Exception:
            pass
        try:
            # 終了中に削除依頼を送り直しに行かせない（待ちは持ち越さない）
            if getattr(self, "_del_queue", None) is not None:
                self._del_queue.stop()
        except Exception:
            pass
        try:
            if getattr(self, "_fetcher", None) is not None:
                self._fetcher.shutdown_prefetch()
        except Exception:
            pass
        self._save_tab_state()          # ← タブ状態を保存
        # 最近閉じたタブ・最近開いた画像を永続化
        self._settings.recent_closed_list = [
            {"board_url": t[0], "board_name": t[1],
             "thread_no": t[2], "thread_url": t[3], "label": t[4],
             "auto_closed": self._entry_auto_closed(t),
             "kind": self._entry_kind(t), "extra": self._entry_extra(t)}
            for t in self._closed_tabs
        ]
        self._settings.recent_images_list = list(self._recent_images)
        self._settings.window_geometry = self.saveGeometry().toHex().data().decode()
        if hasattr(self, "_splitter"):
            self._settings.window_splitter = self._splitter.saveState().toHex().data().decode()
        # ログウインドウは位置を覚えて隠す（残っていると終わっていないように見える）
        _lw = getattr(self, "_log_window", None)
        if _lw is not None:
            try:
                _lw.save_geometry()
                _lw.hide()
            except RuntimeError:
                pass
        self._settings.save()
        # 画像ウインドウ（ウインドウモード）の WebEngine を明示クリーンアップ
        win = getattr(self, "_image_window", None)
        if win is not None:
            try:
                win._save_geometry()
            except Exception:
                pass
            try:
                win.image_view.cleanup()
            except Exception:
                pass
            try:
                # 親なしトップレベルなので、表示されたままだと最後のウインドウが
                # 閉じられずアプリが終了しない。deleteLaterは非同期なので明示的に隠す。
                win.hide()
            except Exception:
                pass
            try:
                win.deleteLater()
            except Exception:
                pass
            self._image_window = None
        super().closeEvent(event)

    def _restore_window_state(self):
        from PySide6.QtCore import QByteArray
        if self._settings.window_geometry:
            try:
                self.restoreGeometry(QByteArray.fromHex(
                    self._settings.window_geometry.encode()))
            except Exception: pass
        if self._settings.window_splitter and hasattr(self, "_splitter"):
            try:
                self._splitter.restoreState(QByteArray.fromHex(
                    self._settings.window_splitter.encode()))
            except Exception: pass


# ══════════════════════════════════════════════════════════════════════════════
# エントリポイント
# ══════════════════════════════════════════════════════════════════════════════

def _disable_console_quickedit() -> None:
    """Windowsコンソールの「簡易編集モード」を切る。

    このモードが有効だと、コンソールを1回クリックしただけで出力が一時停止し、
    以降の print が戻らなくなる。2BPはログを出しながら起動するので、そのまま
    起動の途中で固まる（アップデート直後に「[VER] 起動:」から進まない、と
    いう報告の原因）。誤クリックで止まらないよう切っておく。
    文字を選んでコピーしたい時は、ウィンドウメニューの「編集→範囲指定」か、
    logs/console に残るログファイルを使う。
    2BP はふだんコンソールを持たない。開発用に BP2_NO_RESPAWN=1 で
    コンソールに残した時だけ使う。"""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        if not k32.GetConsoleWindow():
            return                      # コンソールが無い（pythonw等）
        h = k32.GetStdHandle(-10)       # STD_INPUT_HANDLE
        if h in (0, -1, None):
            return
        mode = wintypes.DWORD()
        if not k32.GetConsoleMode(h, ctypes.byref(mode)):
            return
        ENABLE_QUICK_EDIT_MODE = 0x0040
        ENABLE_EXTENDED_FLAGS  = 0x0080   # これを立てないと簡易編集の変更が効かない
        new = (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS
        if new != mode.value and k32.SetConsoleMode(h, new):
            print("[LOG] コンソールの簡易編集モードを切りました"
                  "（クリックで出力が止まり起動が固まるため）", flush=True)
    except Exception as e:
        print(f"[LOG] 簡易編集モードの解除に失敗: {e}", flush=True)


def _version_lines(app_ver: str) -> list:
    """ログの頭に出す版数・環境（不具合報告のログから特定できるように）"""
    import platform as _pf
    import datetime as _dt
    try:
        from PySide6 import __version__ as _PSV
        from PySide6.QtCore import qVersion as _qv
        _qt = f"PySide6 {_PSV} / Qt {_qv()}"
    except Exception:
        _qt = "PySide6 ?"
    return [f"[VER] 2BP v{app_ver}",
            f"[VER] {_qt} / Python {_pf.python_version()}",
            f"[VER] {_pf.platform()}",
            f"[VER] 起動: {_dt.datetime.now():%Y-%m-%d %H:%M:%S}"]


def main():
    # ── ログ（print の出力）を 2BP の中へ集める ─────────────────────────────
    # 2BP はコンソールを持たずに動く（futaba2b_qt.py が pythonw.exe で起動し
    # 直す）。print はログウインドウとテキストファイルへ配る（futaba2b_log.py）。
    # futaba2b_qt.py から来た時はもう入っている（何度呼んでもよい）。
    import futaba2b_log as _log
    try:
        _log.install()
    except Exception:
        pass
    from futaba2b_app_qt import APP_VER
    print(f"2BP v{APP_VER}  起動", flush=True)

    # ── タスクバーの識別子（AppUserModelID）──────────────────────────────
    # Windows はタスクバーのボタンとピン留めをこの識別子で結び付ける。
    # 何もしないと python.exe のものになるため、実行中の窓をピン留めすると
    # 2BP ではなく Python 本体が登録されてしまう。ヘルプ →「ショートカットを
    # 作る」で作る .lnk にも同じ識別子を書き込むので、そちらをピン留めすれば
    # 実行中の窓と同じボタンにまとまる。窓を作る前に呼ぶ必要がある。
    try:
        import futaba2b_shortcut as _sc_mod
        _sc_mod.set_process_app_id()
    except Exception:
        pass

    # ── ログの出し方 ─────────────────────────────────────────────────────
    # テキストファイルに書くかは設定（その他 → ログ）。起動の最初から書くため、
    # 設定は futaba2b_settings.json から先読みする。ログウインドウは本体の窓を
    # 作った後で開く（どちらも後から設定で切り替えるとすぐ反映される）。
    try:
        import json as _jc
        from pathlib import Path as _Pc
        _log_to_file = False
        _scf = _Pc(__file__).parent / "futaba2b_settings.json"
        if _scf.exists():
            _scd = _jc.loads(_scf.read_text(encoding="utf-8"))
            # 以前は「ログを出力する（黒いコンソール）」1つで窓とテキストの両方だった
            _log_to_file = bool(_scd.get("log_to_file", _scd.get("show_console", False)))
        _log.print_header(_version_lines(APP_VER))
        if _log_to_file:
            _log.set_file_output(True)
    except Exception:
        pass
    # Qt の警告もログへ（コンソールが無いと、どこにも出ない）
    _log.install_qt_handler()
    # コンソールが残っている時
    #   ・BP2_NO_RESPAWN=1 で起動（開発用にコンソールへ出したい）→ 出したまま。
    #     誤クリックで出力が止まり起動が固まるのを防ぐ
    #   ・pythonw.exe で起動し直せなかった → 隠す（保険。従来のコンソール ホスト
    #     の窓だけ隠せる。Windows ターミナル配下では GetConsoleWindow() が
    #     見えない代理の窓を返すので効かない）
    if sys.platform.startswith("win"):
        try:
            import ctypes
            _hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if _hwnd:
                if os.environ.get("BP2_NO_RESPAWN"):
                    _disable_console_quickedit()
                else:
                    ctypes.windll.user32.ShowWindow(_hwnd, 0)  # SW_HIDE
        except Exception:
            pass
    # ─────────────────────────────────────────────────────────────────────

    # FFmpeg の詳細ログを抑制（swscaler警告・hwaccel通知等を非表示）
    import os as _os
    _os.environ.setdefault("AV_LOG_FORCE_NOCOLOR", "1")
    _os.environ.setdefault("LIBAV_LOG_LEVEL", "16")   # AV_LOG_ERROR=16
    _os.environ.setdefault("AV_LOG_LEVEL",    "16")

    from PySide6.QtWebEngineCore import QWebEngineUrlScheme
    scheme = QWebEngineUrlScheme(b"futaba")
    scheme.setFlags(QWebEngineUrlScheme.Flag.SecureScheme |
                    QWebEngineUrlScheme.Flag.CorsEnabled)
    QWebEngineUrlScheme.registerScheme(scheme)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")          # OS間のUI差異を解消（3299行目）
    app.setApplicationName("2BP"); app.setOrganizationName("futaba2b")
    # 変換中(未確定)の文字を、塗りつぶしではなく下線で示す
    # （塗りつぶしだと入力欄の色づかいによっては文字が読めなくなる）
    from futaba2b_app_qt import install_ime_underline
    install_ime_underline(app)

    # ── defaultProfile をメモリキャッシュ化 ──────────────────────────────
    # 各ビューは off-the-record プロファイルだが、warmup用ダミービュー等
    # page指定なしの生成は defaultProfile（ディスク永続）を使うため、
    # こちらもディスクに書かないよう設定する。
    from PySide6.QtWebEngineCore import QWebEngineProfile as _QWEP
    _defp = _QWEP.defaultProfile()
    _defp.setHttpCacheType(_QWEP.HttpCacheType.MemoryHttpCache)
    _defp.setPersistentCookiesPolicy(_QWEP.PersistentCookiesPolicy.NoPersistentCookies)
    # ─────────────────────────────────────────────────────────────────────

    # ── 循環GCをメインスレッドに固定（0xC0000005対策） ──────────────────
    # Pythonの循環GCは任意のスレッド（自動保存・画像DL等のBGスレッド）で
    # 発動し、参照循環に含まれるQtオブジェクト（QWebEngineView等）を
    # 非GUIスレッドで破壊してアクセス違反クラッシュの原因になる。
    # 自動GCを無効化し、メインスレッドのQTimerから定期実行することで
    # Qtオブジェクトの破棄を常にGUIスレッドで行う。
    import gc as _gc
    _gc.disable()
    # 掃除にかかった時間を測る（長い時・30 分ごとのまとめをログへ。掃除は同じ）
    from futaba2b_freeze import gc_collect_timed as _gc_timed
    _gc_timer = QTimer()
    _gc_timer.setInterval(10_000)   # 10秒ごと
    _gc_timer.timeout.connect(lambda: _gc_timed("定期"))
    # Python 3.14 で None・True・False の参照カウントのずれを戻す（ほかの版では繋がない）
    from futaba2b_freeze import singleton_refcount_setup, singleton_refcount_check
    if singleton_refcount_setup():
        _gc_timer.timeout.connect(singleton_refcount_check)
    _gc_timer.start()
    app._gc_timer = _gc_timer       # 参照保持（GC/破棄防止）
    # ─────────────────────────────────────────────────────────────────────

    # ── テーマ読み込み & 適用 ─────────────────────────────────────────────
    # 設定ファイルからテーマ名を読む（設定未ロード時は dark をデフォルト）
    _theme_name = "dark"
    try:
        import json as _j
        from pathlib import Path as _P
        _sf = _P(__file__).parent / "futaba2b_settings.json"
        if _sf.exists():
            _sd = _j.loads(_sf.read_text(encoding="utf-8"))
            _theme_name = _sd.get("theme", "dark")
    except Exception:
        pass
    # 配られたままの theme.json の写しを作っておく（アップデートで、自分で
    # 書き換えた theme.json を見分けて残すため）。無いテーマにだけ作る
    ThemeManager.save_originals()
    ThemeManager.load(_theme_name)
    app.setStyleSheet(ThemeManager.qt_stylesheet())
    # ─────────────────────────────────────────────────────────────────────

    # ── 複数起動チェック ───────────────────────────────────────────────────
    import tempfile as _tf
    from PySide6.QtCore import QLockFile
    _lock_path = str(Path(_tf.gettempdir()) / "futaba2b_single_instance.lock")
    _pid_path  = str(Path(_tf.gettempdir()) / "futaba2b_single_instance.pid")
    _lock = QLockFile(_lock_path)
    _lock.setStaleLockTime(0)
    if not _lock.tryLock(200):
        # 前のプロセスのPIDを読む
        _prev_pid = None
        try:
            with open(_pid_path) as _pf:
                _prev_pid = int(_pf.read().strip())
        except Exception:
            pass
        ret = QMessageBox.question(
            None, "2BP ─ 既に起動しています",
            "2BP は既に起動しています。\n\n"
            "前のウィンドウを閉じて新しく起動しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            sys.exit(0)
        # 前のプロセスを終了
        if _prev_pid:
            try:
                import subprocess as _sp
                _sp.call(["taskkill", "/F", "/PID", str(_prev_pid)],
                         stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
            except Exception:
                pass
        import time as _time; _time.sleep(0.8)
        _lock.setStaleLockTime(0)
        if not _lock.tryLock(1500):
            QMessageBox.critical(None, "エラー",
                                 "前のウィンドウを終了できませんでした。\n"
                                 "タスクマネージャーで手動で終了してください。")
            sys.exit(1)
    # 自分のPIDを書き込む
    try:
        import os as _os2
        with open(_pid_path, 'w') as _pf:
            _pf.write(str(_os2.getpid()))
    except Exception:
        pass
    app._single_instance_lock = _lock   # GC されないよう保持
    # ─────────────────────────────────────────────────────────────────────

    # テーマフォルダからアイコンを読み込む（テーマフォルダ優先 → theme/直下 fallback）
    _theme_root_icon = Path(__file__).parent / "theme"
    _icon_found = False
    for _d in [ThemeManager.theme_dir(), _theme_root_icon]:
        for _ext in ("ico", "png"):
            _ic = _d / f"icon.{_ext}"
            if _ic.exists():
                app.setWindowIcon(QIcon(str(_ic)))
                _icon_found = True
                break
        if _icon_found:
            break

    win = MainWindow()
    # ログウインドウ（設定で ON の時）。本体の窓を手前・入力先にしたいので先に出す
    if getattr(win._settings, "log_window", False):
        win._show_log_window(activate=False)
    win.show()
    # 固まった時の記録（画面の処理が止まったら、その時の処理場所をログへ）。
    # 終了処理の最初（closeEvent）で止める
    try:
        from futaba2b_freeze import FreezeWatch
        win._freeze_watch = FreezeWatch(pages_fn=win._freeze_watch_pages, parent=win)
        win._freeze_watch.start()
    except Exception as e:
        print(f"[固まり] 見張りを始められませんでした: {e}", flush=True)
    _rc = app.exec()
    # Qt の警告の受け口を外してから後片付けに入る（Python が先に片付いた後で
    # Qt が警告を出すと、受け口の呼び出しで落ちるため）
    _log.uninstall_qt_handler()
    # 普通に終わった印（これが無いまま途切れていれば、落ちたか強制終了）
    import datetime as _dt_end
    print(f"[VER] 終了: {_dt_end.datetime.now():%Y-%m-%d %H:%M:%S}", flush=True)
    sys.exit(_rc)


if __name__ == "__main__":
    main()
