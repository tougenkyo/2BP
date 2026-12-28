"""
futaba2b_dialogs.py ─ スタンドアロン ダイアログ群
    ThreadHistoryPane / PostDialog / NgSettingsDialog / AppSettingsDialog
"""
from __future__ import annotations
import threading
import os
import re
import configparser

from PySide6.QtCore    import (Qt, QTimer, Signal, QSize, QPoint, QRect, QEvent,
                               QObject, Slot, QFile, QIODevice)
from PySide6.QtGui     import QPixmap, QIcon, QImage, QColor, QTextCursor, QKeySequence
from PySide6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout, QGroupBox,
    QLabel, QLineEdit, QTextEdit, QPushButton, QFileDialog, QMessageBox,
    QDialogButtonBox, QTableWidget, QTableWidgetItem, QHeaderView,
    QTabWidget, QTabBar, QScrollArea, QSpinBox, QCheckBox, QComboBox,
    QButtonGroup, QRadioButton, QListWidget, QListWidgetItem, QInputDialog,
    QApplication, QStyle, QStylePainter, QStyleOptionTab, QSizePolicy,
    QListView, QToolButton, QMenu, QStyledItemDelegate,
    QAbstractSpinBox, QSlider, QPlainTextEdit, QFrame,
)

from futaba2b_models   import BoardInfo
from futaba2b_network  import FutabaFetcher
from futaba2b_settings import (AppSettings, NgFilter, BoardSettings, get_board_settings,
                               TEGAKI_DEFAULTS, TEGAKI_BG)
from futaba2b_const    import ThemeManager as _TM


def _flash_popup(anchor: QWidget, text: str, msec: int = 2500) -> QLabel:
    """ボタンの上に少しの間だけ出て消える知らせ（押す必要のない、確かめるだけの知らせ用）"""
    lbl = QLabel(text, anchor.window(),
                 Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
    lbl.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    lbl.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    lbl.setStyleSheet("QLabel{background:#333;color:#fff;padding:6px 12px;"
                      "border:1px solid #555;border-radius:4px;font-size:10pt;}")
    lbl.adjustSize()
    lbl.move(anchor.mapToGlobal(QPoint(0, -lbl.height() - 4)))
    lbl.show()
    QTimer.singleShot(int(msec), lbl.close)
    return lbl


class _TegakiBridge(QObject):
    """手書きキャンバス(JS) → Python の設定保存ブリッジ。
    色・太さ・手ブレ補正・ペン先・W/H が変わるたびに JS から呼ばれる。
    settings.save() はスライダー操作で連続発火するため、デバウンスして書き出す。"""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(800)
        self._timer.timeout.connect(self._flush)

    @Slot(str)
    def saveState(self, json_str: str):
        import json as _json
        try:
            st = _json.loads(json_str)
        except Exception:
            return
        if not isinstance(st, dict):
            return
        merged = dict(TEGAKI_DEFAULTS)
        for k, dv in TEGAKI_DEFAULTS.items():
            v = st.get(k, dv)
            if isinstance(dv, int) and not isinstance(v, bool):
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    v = dv
            elif isinstance(dv, str) and not isinstance(v, str):
                v = dv
            merged[k] = v
        self._settings.tegaki_state = merged
        self._timer.start()   # 連続変更をまとめて1回だけ保存

    def _flush(self):
        try:
            self._settings.save()
        except Exception:
            pass

    def flush_now(self):
        """ダイアログを閉じる時に、保留中の保存を即座に確定させる。"""
        if self._timer.isActive():
            self._timer.stop()
        self._flush()



def _TAB_MIN_WIDTH() -> int:
    """「タブ最大幅」に指定できる下限。定義は WrapTabBar 側（循環importを避けて遅延取得）。"""
    try:
        from futaba2b_app_qt import TAB_MIN_WIDTH
        return int(TAB_MIN_WIDTH)
    except Exception:
        return 1


# 貼付け形式（クリップボード画像）の色分け。一覧と表示部の両方で使う。
# lightテーマの一覧(#e0e0e0)・darkテーマの一覧(#333333)のどちらでも読める明るさ。
_CLIP_FMT_COLOR = {"jpg": "#d64430", "png": "#229a48"}


class _NoWheelSpinBox(QSpinBox):
    def wheelEvent(self, e): e.ignore()

class _NoWheelComboBox(QComboBox):
    def wheelEvent(self, e): e.ignore()

class _VerticalTabBar(QTabBar):
    """West位置での縦文字タブバー（テキストを90度回転して表示）"""
    def tabSizeHint(self, index: int) -> QSize:
        s = super().tabSizeHint(index)
        return QSize(s.height(), s.width())

    def paintEvent(self, event):
        painter = QStylePainter(self)
        opt = QStyleOptionTab()
        for i in range(self.count()):
            self.initStyleOption(opt, i)
            painter.drawControl(QStyle.ControlElement.CE_TabBarTabShape, opt)
            painter.save()
            s = opt.rect.size(); s.transpose()
            r = QRect(QPoint(), s)
            r.moveCenter(opt.rect.center())
            opt.rect = r
            c = self.tabRect(i).center()
            painter.translate(c)
            painter.rotate(90)
            painter.translate(-c)
            painter.drawControl(QStyle.ControlElement.CE_TabBarTabLabel, opt)
            painter.restore()


class _VertTabLabel(QLabel):
    """縦文字タブの1項目（クリックでタブ切り替え）"""
    clicked = Signal(int)

    def __init__(self, text: str, idx: int, parent=None):
        super().__init__(parent)
        self._idx = idx
        self.setText("\n".join(list(text)))   # 1文字ずつ改行
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        self.setFixedWidth(18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_active(False)

    def set_active(self, active: bool):
        if active:
            self.setStyleSheet(
                f"font-weight:bold; color:{_TM.ui('btn_checked_fg','#fff')}; background:{_TM.ui('btn_checked_bg','#555')};"
                "border-radius:3px; padding:2px 0;")
        else:
            self.setStyleSheet(
                f"color:{_TM.ui('text_muted','#999')}; background:transparent; padding:2px 0;")

    def mousePressEvent(self, event):
        self.clicked.emit(self._idx)
        super().mousePressEvent(event)


class _VertSideBar(QWidget):
    """コメント/手書きのサイドバー（─ 区切り＋縦文字）"""
    currentChanged = Signal(int)

    def __init__(self, labels: list, parent=None):
        super().__init__(parent)
        self.setFixedWidth(20)
        self._current = 0
        self._btns: list = []
        v = QVBoxLayout(self)
        v.setContentsMargins(1, 4, 1, 4)
        v.setSpacing(0)

        def _sep():
            lbl = QLabel("─")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("color:#666; font-size:7pt;")
            lbl.setFixedWidth(18)
            return lbl

        for i, text in enumerate(labels):
            v.addWidget(_sep())
            btn = _VertTabLabel(text, i, self)
            btn.clicked.connect(self._on_click)
            v.addWidget(btn)
            self._btns.append(btn)

        v.addWidget(_sep())
        v.addStretch()
        self._update()

    def _on_click(self, idx: int):
        self._current = idx
        self._update()
        self.currentChanged.emit(idx)

    def _update(self):
        for i, btn in enumerate(self._btns):
            btn.set_active(i == self._current)

    def setCurrentIndex(self, idx: int):
        self._on_click(idx)

# ── テーブル列幅 保存/復元ユーティリティ ─────────────────────────────────────
import json as _json

def _save_col_widths(table, settings, attr: str):
    """QTableWidget の全列幅を AppSettings に保存する"""
    widths = [table.columnWidth(c) for c in range(table.columnCount())]
    setattr(settings, attr, _json.dumps(widths))
    settings.save()

def _restore_col_widths(table, settings, attr: str):
    """AppSettings から列幅を復元する。保存値がなければ何もしない"""
    raw = getattr(settings, attr, "")
    if not raw:
        return
    try:
        widths = _json.loads(raw)
    except Exception:
        return
    for c, w in enumerate(widths):
        if c < table.columnCount() and isinstance(w, int) and w > 0:
            table.setColumnWidth(c, w)

class ThreadHistoryPane(QWidget):
    thread_open_requested = Signal(dict)
    hide_requested        = Signal()

    _MIN_H = 60    # 履歴テーブル高さの下限(px)
    _MAX_H = 800   # 同上限(px)

    # 列の並び: (見出し, 履歴エントリのキー, 既定の幅)。並びを変える時はここだけ直す
    _COLS = (
        ("板",                   "board",  70),
        ("スレッド",             "title",  200),
        ("最後に閉じた時間",     "closed", 120),
        ("最後に更新した時間",   "time",   120),
        ("最後に書き込んだ日付", "posted", 120),
    )
    # 列幅を「並び順のリスト」で保存していた頃の並び（長さで見分ける）。
    # 今は列の中身ごとに保存するので、並びを変えても幅が別の列へずれない
    _OLD_WIDTH_ORDERS = {
        4: ("board", "title", "time", "posted"),             # v0.9.486 まで
        5: ("board", "title", "time", "posted", "closed"),   # v0.9.487
    }

    def __init__(self, settings: AppSettings, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._build()

    def eventFilter(self, obj, ev):
        """ヘッダーバーの上下ドラッグで履歴パネル（テーブル）の高さを調整する。
        パネルはウインドウ下部にあるため、上へドラッグ＝拡大。離した時に保存。
        ×ボタンはヘッダーの子ウィジェットなのでこのフィルタを通らず影響しない。"""
        if obj is getattr(self, "_hdr", None):
            t = ev.type()
            if (t == QEvent.Type.MouseButtonPress
                    and ev.button() == Qt.MouseButton.LeftButton):
                self._drag_y0 = ev.globalPosition().y()
                self._drag_h0 = self._table.height()
                return True
            if t == QEvent.Type.MouseMove and self._drag_y0 is not None:
                dy = self._drag_y0 - ev.globalPosition().y()
                h = int(max(self._MIN_H, min(self._MAX_H, self._drag_h0 + dy)))
                self._table.setFixedHeight(h)
                return True
            if t == QEvent.Type.MouseButtonRelease and self._drag_y0 is not None:
                self._drag_y0 = None
                self._settings.history_pane_height = self._table.height()
                self._settings.save()
                return True
        return super().eventFilter(obj, ev)

    def _build(self):
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 2); lay.setSpacing(0)

        # ヘッダー（上下ドラッグで履歴パネルの高さを調整するハンドルを兼ねる）
        hdr = QWidget(); hdr.setStyleSheet(f"background:{_TM.ui('panel_header_bg','#B0B0B0')};")
        hdr.setCursor(Qt.CursorShape.SizeVerCursor)
        hdr.setToolTip("ドラッグで高さを調整")
        h_lay = QHBoxLayout(hdr); h_lay.setContentsMargins(6, 2, 2, 2)
        lbl = QLabel("スレッド履歴"); lbl.setStyleSheet("font-weight:bold;font-size:8pt;")
        h_lay.addWidget(lbl)
        # スレッド名フィルタ（入力即時で絞り込み。ヘッダードラッグの高さ調整は
        # 子ウィジェットのため影響を受けない）
        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText("スレッド名で絞り込み")
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.setFixedWidth(220)
        self._filter_edit.setFixedHeight(20)
        self._filter_edit.setStyleSheet("font-size:8pt;")
        self._filter_edit.textChanged.connect(self._apply_filter)
        h_lay.addSpacing(8)
        h_lay.addWidget(self._filter_edit)
        h_lay.addStretch()
        close_btn = QPushButton("×"); close_btn.setFixedSize(20, 20)
        close_btn.setFlat(True); close_btn.clicked.connect(self.hide_requested.emit)
        close_btn.setCursor(Qt.CursorShape.ArrowCursor)
        h_lay.addWidget(close_btn); lay.addWidget(hdr)
        self._hdr = hdr
        self._drag_y0 = None   # ドラッグ開始時のグローバルY（None=非ドラッグ中）
        self._drag_h0 = 0      # ドラッグ開始時のテーブル高さ
        hdr.installEventFilter(self)

        # テーブル
        self._table = QTableWidget(0, len(self._COLS))
        self._table.setHorizontalHeaderLabels([c[0] for c in self._COLS])
        _th = self._table.horizontalHeader()
        _th.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        _th.setSortIndicatorShown(True)
        _th.sectionClicked.connect(self._sort_table)
        self._sort_col = -1
        self._sort_asc = True
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        # 高さは固定値ではなく保存値（ヘッダーの上下ドラッグで調整・永続化）
        _h = int(getattr(self._settings, "history_pane_height", 120) or 120)
        self._table.setFixedHeight(max(self._MIN_H, min(self._MAX_H, _h)))
        self._table.verticalHeader().setDefaultSectionSize(17)
        self._table.cellDoubleClicked.connect(self._on_double)
        # 列幅: 既定の幅を置いてから、保存しておいた幅で上書きする。
        # 幅が変わった時に覚える処理は、その後でつなぐ。先につなぐと既定の幅を
        # 置いた時点で保存値が上書きされ、前回の幅が一度も戻らなかった
        for c, (_lbl, _key, _w) in enumerate(self._COLS):
            self._table.setColumnWidth(c, _w)
        self._restore_widths()
        self._width_save_timer = QTimer(self)
        self._width_save_timer.setSingleShot(True)
        self._width_save_timer.setInterval(500)
        self._width_save_timer.timeout.connect(lambda: self._settings.save())
        _th.sectionResized.connect(self._on_col_resized)
        lay.addWidget(self._table)
        self.refresh()

    def _col_of(self, key: str) -> int:
        """その中身（履歴エントリのキー）が何列目にあるか"""
        for c, (_lbl, k, _w) in enumerate(self._COLS):
            if k == key:
                return c
        return -1

    def _restore_widths(self):
        """保存しておいた列幅を戻す。列の中身ごとに戻すので、並びを変えても
        幅が別の列へずれない。並び順のリストで保存していた頃の値も読む。"""
        raw = getattr(self._settings, "table_col_widths_history", "") or ""
        try:
            saved = _json.loads(raw) if raw else None
        except (ValueError, TypeError):
            return
        if isinstance(saved, list):
            order = self._OLD_WIDTH_ORDERS.get(len(saved))
            saved = dict(zip(order, saved)) if order else None
        if not isinstance(saved, dict):
            return
        for c, (_lbl, key, _w) in enumerate(self._COLS):
            w = saved.get(key)
            if isinstance(w, int) and w > 0:
                self._table.setColumnWidth(c, w)

    def _on_col_resized(self, *_):
        """列幅が変わったら覚える（列の中身ごと）。
        設定ファイルへの書き出しは少し待ってまとめる。境目をドラッグしている間は
        1pxごとに呼ばれ、そのたびに設定を丸ごと書くと重い。
        覚えるのはその場なので、待っている間に終了しても終了時の保存に入る。"""
        self._settings.table_col_widths_history = _json.dumps(
            {key: self._table.columnWidth(c)
             for c, (_lbl, key, _w) in enumerate(self._COLS)})
        self._width_save_timer.start()

    @staticmethod
    def _board_label(h: dict) -> str:
        """板列の表示名。二次元裏はサブドメインを括弧書きで付ける。"""
        from futaba2b_models import board_display_name
        return board_display_name(str(h.get("board", "")), str(h.get("url", "")))

    def refresh(self):
        import html as _html
        self._table.setRowCount(0)
        for h in self._settings.thread_history:
            row = self._table.rowCount(); self._table.insertRow(row)
            for c, (_lbl, key, _w) in enumerate(self._COLS):
                text = (self._board_label(h) if key == "board"
                        else str(h.get(key, "") or ""))
                item = QTableWidgetItem(text)
                if key == "title" and text:
                    # スレ名は本文の1行を255字まで持つので列に収まらない。
                    # 指したら全文を出す（リッチテキストにすると折り返して出る）
                    item.setToolTip(f"<qt>{_html.escape(text)}</qt>")
                self._table.setItem(row, c, item)
        self._apply_filter()   # 再構築後もフィルタを維持

    def _apply_filter(self, *_):
        """フィルタボックスの内容でスレッド名（タイトル列）を即時絞り込み。
        行の非表示のみでインデックスは変えない（ダブルクリックの行→履歴対応を維持）。"""
        q = (self._filter_edit.text() if hasattr(self, "_filter_edit") else "").strip().lower()
        _tc = self._col_of("title")
        for row in range(self._table.rowCount()):
            it = self._table.item(row, _tc)
            title = (it.text() if it else "").lower()
            self._table.setRowHidden(row, bool(q) and q not in title)

    def _on_double(self, row: int, _col: int):
        if row < len(self._settings.thread_history):
            self.thread_open_requested.emit(self._settings.thread_history[row])

    def _sort_table(self, col: int):
        """ヘッダクリックでスレッド履歴をソート（データも並び替え）"""
        if self._sort_col == col:
            self._sort_asc = not self._sort_asc
        else:
            self._sort_col = col
            self._sort_asc = True
        key_name = self._COLS[col][1] if 0 <= col < len(self._COLS) else "time"

        def _key(h):
            # 板列は表示どおり（二次元裏はサブドメイン付き）で並べる。
            # 生の板名で並べると may / img が混ざって見える。
            if key_name == "board":
                return self._board_label(h).lower()
            return str(h.get(key_name, "")).lower()

        self._settings.thread_history.sort(key=_key, reverse=not self._sort_asc)
        self.refresh()


# ══════════════════════════════════════════════════════════════════════════════
# 投稿ダイアログ (画像・件名・削除キー対応)
# ══════════════════════════════════════════════════════════════════════════════

class _ScaledPreviewLabel(QLabel):
    """リサイズ時に常にアスペクト比を維持しながら全体フィット表示するプレビューラベル。
    画像をセットしても枠を押し広げない（枠に収まるようスケーリングする）。"""
    clicked = Signal()   # 画像セット中に左クリックで発火

    def __init__(self, parent=None):
        super().__init__(parent)
        self._orig_pix: QPixmap | None = None
        # ウィジェットが画像サイズに引っ張られないよう Ignored に設定
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(1, 1)

    def set_preview(self, pix: QPixmap):
        self._orig_pix = pix
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rescale()

    def clear_preview(self):
        self._orig_pix = None
        self.unsetCursor()
        self.clear()

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self._orig_pix and not self._orig_pix.isNull()
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._orig_pix:
            self._rescale()

    def sizeHint(self):
        # 元画像サイズを返さず固定値を返すことでsplitterへの影響をゼロにする
        from PySide6.QtCore import QSize
        return QSize(200, 80)

    def _rescale(self):
        if not self._orig_pix or self._orig_pix.isNull():
            return
        # スタイルシートの padding/border を除いた実描画領域(contentsRect)に収める。
        # self.width()/height() を基準にすると padding 分だけ画像が大きくなり、
        # 縦横比次第で上下（または左右）が見切れていた。
        cr = self.contentsRect()
        scaled = self._orig_pix.scaled(
            max(1, cr.width() - 2), max(1, cr.height() - 2),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        super().setPixmap(scaled)


class _CommentEdit(QTextEdit):
    """コメント入力欄。Ctrl+V は画像優先・プレーンテキスト専用。
    画像/動画ファイルのD&Dは添付ファイル欄に転送する。"""

    _DD_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'webm', 'mp4'}

    def __init__(self, dialog: "PostDialog", parent=None):
        super().__init__(parent)
        self._dlg = dialog
        self.setAcceptDrops(True)

    def keyPressEvent(self, event):
        # Shift+Enter → 投稿
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and
                event.modifiers() == Qt.KeyboardModifier.ShiftModifier):
            self._dlg._post()
            return
        if (event.key() == Qt.Key.Key_V and
                event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            cb = QApplication.clipboard()
            img = cb.image()
            if not img.isNull():
                self._dlg._paste_clipboard_image(img)
                return
            text = cb.text()
            if text:
                self.insertPlainText(text)
                return
        if self._move_to_edge(event):
            return
        super().keyPressEvent(event)

    def _move_to_edge(self, event) -> bool:
        """先頭行で↑なら文頭へ、末尾行で↓なら文末へカーソルを移す。

        Qt の既定では行が無いので何も起きず、押しても動かない。
        折り返し行があっても正しく判定できるよう、実際に1行動かしてみて
        位置が変わらなかった時だけ端へ飛ばす（通常の上下移動は素通しするので、
        列位置の記憶など既定の挙動は変わらない）。"""
        key = event.key()
        if key not in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            return False
        mods = event.modifiers()
        # Shift（選択）だけ許容。Ctrl/Alt付きは既定の動作に任せる
        if mods & ~Qt.KeyboardModifier.ShiftModifier:
            return False
        cur = self.textCursor()
        up = (key == Qt.Key.Key_Up)
        # 先頭/末尾の段落に居ることを先に確かめる。レイアウトが未確定だと
        # movePosition が動かないことがあり、それだけを根拠にすると
        # 途中の行から文頭・文末へ飛んでしまう。
        if up:
            if cur.blockNumber() != 0:
                return False
        elif cur.blockNumber() != self.document().blockCount() - 1:
            return False
        probe = QTextCursor(cur)
        probe.movePosition(QTextCursor.MoveOperation.Up if up
                           else QTextCursor.MoveOperation.Down)
        if probe.position() != cur.position():
            return False        # 折り返しでまだ上/下に行がある → 既定に任せる
        mode = (QTextCursor.MoveMode.KeepAnchor
                if mods & Qt.KeyboardModifier.ShiftModifier
                else QTextCursor.MoveMode.MoveAnchor)
        cur.movePosition(QTextCursor.MoveOperation.Start if up
                         else QTextCursor.MoveOperation.End, mode)
        self.setTextCursor(cur)
        event.accept()
        return True

    def insertFromMimeData(self, source):
        """ドロップ/ペーストで画像が混入しないようプレーンテキストのみ受付。
        ただしファイルURLは _dlg に転送するため、ここでは何もしない。"""
        if source.hasUrls():
            # ファイルURLは dragEnterEvent/dropEvent で処理済みなのでここでは無視
            return
        if source.hasText():
            self.insertPlainText(source.text())

    def _is_media_url(self, url) -> str:
        """ローカルファイルURLなら対応拡張子のパスを返す、それ以外は空文字"""
        path = url.toLocalFile()
        if path:
            ext = path.rsplit('.', 1)[-1].lower() if '.' in path else ''
            if ext in self._DD_EXTS:
                return path
        return ''

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if md.hasUrls():
            for u in md.urls():
                if self._is_media_url(u):
                    event.acceptProposedAction()
                    return
        # メディアファイル以外はデフォルト処理（テキストD&Dを許可）
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        md = event.mimeData()
        if md.hasUrls():
            for u in md.urls():
                if self._is_media_url(u):
                    event.acceptProposedAction()
                    return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        md = event.mimeData()
        if md.hasUrls():
            for u in md.urls():
                path = self._is_media_url(u)
                if path:
                    self._dlg._set_file_path(path)
                    event.acceptProposedAction()
                    return
        # メディアファイル以外はデフォルト処理
        super().dropEvent(event)


# ──────────────────────────────────────────────────────────────────────────────
# フォルダビューアパネル（PostDialogのプレビュー右側）
# ──────────────────────────────────────────────────────────────────────────────
class _FolderViewerPanel(QWidget):
    """登録フォルダをボタン一覧で表示し、押すとそのフォルダをサムネ大で開くウィジェット"""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self._settings = settings
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(3)
        lay.addWidget(QLabel("📁 フォルダ"))
        # スクロールエリアの中にボタングリッドを配置
        from PySide6.QtWidgets import QScrollArea
        self._btn_area = QWidget()
        self._btn_lay  = QGridLayout(self._btn_area)
        self._btn_lay.setContentsMargins(0, 0, 0, 0)
        self._btn_lay.setSpacing(2)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setWidget(self._btn_area)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(sa, 1)
        self._rebuild()

    def _rebuild(self):
        """設定からフォルダボタンを再構築"""
        # 既存ボタンを削除
        while self._btn_lay.count():
            item = self._btn_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        folders   = getattr(self._settings, "image_save_folders", [])
        wrap      = max(1, getattr(self._settings, "image_save_btn_wrap", 3))
        label_len = getattr(self._settings, "image_save_label_len", 0)
        for i, folder in enumerate(folders):
            import os
            base = os.path.basename(folder) or folder
            lbl  = (base[:label_len] if label_len > 0 else base)
            btn  = QPushButton(lbl)
            btn.setToolTip(folder)
            btn.setFixedHeight(28)
            btn.clicked.connect(lambda _=None, f=folder: self._open_folder(f))
            row, col = divmod(i, wrap)
            self._btn_lay.addWidget(btn, row, col)
        self._btn_lay.setRowStretch(
            (len(folders) - 1) // wrap + 1 if folders else 0, 1)

    def _open_folder(self, folder: str):
        """フォルダの標準ファイル選択ダイアログを開き、選択画像を添付欄にセット"""
        import os
        if not os.path.isdir(folder):
            self._show_folder_error(f"フォルダが見つかりません:\n{folder}")
            return
        fdlg = QFileDialog(self.window(), "画像を選択", folder,
                           "画像/動画 (*.jpg *.jpeg *.png *.gif *.webp *.webm *.mp4);;全て (*)")
        fdlg.setFileMode(QFileDialog.FileMode.ExistingFile)
        fdlg.setViewMode(QFileDialog.ViewMode.Detail)
        # 大アイコン表示に切り替え
        for lv in fdlg.findChildren(QListView):
            lv.setViewMode(QListView.ViewMode.IconMode)
            lv.setIconSize(QSize(96, 96))
            break
        if fdlg.exec() != QDialog.DialogCode.Accepted:
            return
        paths = fdlg.selectedFiles()
        if not paths:
            return
        path = paths[0]
        post_dlg = self.window()
        if isinstance(post_dlg, PostDialog) and hasattr(post_dlg, "_set_file_path"):
            post_dlg._set_file_path(path)

    def _show_folder_error(self, msg: str):
        """フォルダが存在しない時の赤点滅ポップアップ"""
        win = self.window()
        dlg = QDialog(win, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        dlg.setModal(False)
        lbl = QLabel(dlg)
        import html as _html
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setText(_html.escape(msg).replace("\n", "<br>"))
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setContentsMargins(16, 12, 16, 12)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(lbl)
        _N = "QDialog{background:#EFDFD6;border:2px solid #7B0004;border-radius:6px;}QLabel{color:#7B0004;font-size:12px;font-weight:bold;}"
        _B = "QDialog{background:#FFAAAA;border:2px solid #7B0004;border-radius:6px;}QLabel{color:#7B0004;font-size:12px;font-weight:bold;}"
        dlg.setStyleSheet(_N)
        dlg.adjustSize()
        wr = win.geometry()
        dlg.move(wr.x() + (wr.width() - dlg.width()) // 2,
                 wr.y() + 80)
        dlg.show()
        _st = [0]
        def _blink():
            _st[0] += 1
            dlg.setStyleSheet(_B if _st[0] % 2 == 1 else _N)
            if _st[0] < 4:
                QTimer.singleShot(300, _blink)
        QTimer.singleShot(200, _blink)
        dlg.mousePressEvent = lambda _e: dlg.close()
        QTimer.singleShot(5000, dlg.close)

    def _update_btn_width(self):
        """splitterで幅が変わった時にボタン幅を均等調整する"""
        wrap = max(1, getattr(self._settings, "image_save_btn_wrap", 3))
        # 利用可能幅 = パネル幅 - マージン - スペーシング
        avail = self.width() - 4 - 2 * (wrap - 1)
        btn_w = max(40, avail // wrap)
        for i in range(self._btn_lay.count()):
            item = self._btn_lay.itemAt(i)
            if item and item.widget():
                item.widget().setFixedWidth(btn_w)

    def refresh(self):
        """設定変更後に呼び出してボタンを再構築"""
        self._rebuild()


# ──────────────────────────────────────────────────────────────────────────────
# フォルダサムネイルダイアログ
# ──────────────────────────────────────────────────────────────────────────────
_IMG_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp',
             '.mp4', '.webm', '.mov', '.m4v'}

class _FolderThumbDialog(QDialog):
    """登録フォルダの画像をサムネ大で一覧表示し選択できるダイアログ"""

    image_selected = Signal(str)   # ダブルクリックで選択 → フルパスを通知
    _thumb_ready   = Signal(int, object, str)  # BGスレッド→UI サムネ完成通知 (i, QImage, fname)
    _THUMB = 160  # サムネ表示サイズ

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        import os
        self._folder = folder
        self.setWindowTitle(f"📁 {os.path.basename(folder) or folder}")
        self.resize(780, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        # パス表示
        lbl_path = QLabel(folder)
        lbl_path.setStyleSheet("font-size:8pt;color:#aaa;")
        lay.addWidget(lbl_path)
        # リストウィジェット（アイコン大）
        self._lw = QListWidget()
        self._lw.setViewMode(QListWidget.ViewMode.IconMode)
        self._lw.setIconSize(QSize(self._THUMB, self._THUMB))
        self._lw.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._lw.setSpacing(6)
        self._lw.setWordWrap(True)
        self._lw.setDragEnabled(False)
        self._lw.itemDoubleClicked.connect(self._on_item_dblclick)
        lay.addWidget(self._lw, 1)
        # フォルダを開くボタン
        btn_row = QHBoxLayout()
        btn_open = QPushButton("フォルダを開く"); btn_open.setFixedWidth(120)
        btn_open.clicked.connect(lambda: self._open_explorer())
        btn_row.addWidget(btn_open); btn_row.addStretch()
        # 選択ヒント
        hint = QLabel("ダブルクリックで添付に設定")
        hint.setStyleSheet("font-size:8pt;color:#888;")
        btn_row.addWidget(hint)
        lay.addLayout(btn_row)
        # 非同期でサムネを読み込む
        self._thumb_ready.connect(self._set_thumb)
        self._files = []   # _load_thumbs で設定
        self._load_thumbs()

    def _load_thumbs(self):
        import os, threading
        files = sorted(
            [f for f in os.listdir(self._folder)
             if os.path.splitext(f)[1].lower() in _IMG_EXTS],
            key=lambda f: os.path.getmtime(os.path.join(self._folder, f)),
            reverse=True
        )
        self._files = files   # ダブルクリック時にインデックスからパスを取得するため保持
        # まずアイテムだけ追加（プレースホルダ）
        for fname in files:
            item = QListWidgetItem(fname)
            item.setSizeHint(QSize(self._THUMB + 10, self._THUMB + 28))
            self._lw.addItem(item)

        # バックグラウンドでサムネ生成
        def _worker():
            # QPixmapはGUIスレッド専用 → BGスレッドではQImageを使う
            # BGスレッドからのQTimer.singleShotは禁止 → Signal経由でUIスレッドへ
            for i, fname in enumerate(files):
                path = os.path.join(self._folder, fname)
                img = QImage()
                ext = os.path.splitext(fname)[1].lower()
                if ext in ('.mp4', '.webm', '.mov', '.m4v'):
                    # 動画はフィルムアイコン的なテキストで代替
                    pass
                else:
                    try:
                        img.load(path)
                    except Exception:
                        pass
                if not img.isNull():
                    img = img.scaled(self._THUMB, self._THUMB,
                                     Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
                self._thumb_ready.emit(i, img, fname)
        threading.Thread(target=_worker, daemon=True).start()

    def _set_thumb(self, i: int, img, fname: str):
        if i < self._lw.count():
            item = self._lw.item(i)
            if item:
                if img is not None and not img.isNull():
                    item.setIcon(QIcon(QPixmap.fromImage(img)))
                else:
                    item.setText(f"🎞 {fname}")

    def _on_item_dblclick(self, item):
        """アイテムをダブルクリックしたらフルパスをシグナルで通知して閉じる"""
        import os
        row = self._lw.row(item)
        if 0 <= row < len(self._files):
            path = os.path.join(self._folder, self._files[row])
            self.image_selected.emit(path)
            self.accept()

    def _open_explorer(self):
        import subprocess, sys, os
        folder = self._folder
        if sys.platform == 'win32':
            os.startfile(folder)
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', folder])
        else:
            subprocess.Popen(['xdg-open', folder])


# ── アニメーション画像（GIF / APNG / アニメWebP）の展開 ──────────────────────
# Qt は GIF しか動かせず APNG は1コマ目しか読めないため、Pillow でコマに展開して
# 自前で送る。フレームは実寸のまま持つので、大きすぎるものは途中で打ち切る。
_ANIM_MAX_FRAMES = 500
_ANIM_MAX_BYTES  = 192 * 1024 * 1024


def _decode_animation(path: str):
    """アニメーション画像を [(QPixmap, 表示ms), ...] と ループ回数(0=無限) に展開する。
    静止画・非対応・失敗時は ([], 0) を返す（呼び出し側は従来どおり静止画で表示）。"""
    if not path:
        return [], 0
    try:
        from PIL import Image as _PILImage, ImageSequence as _PILSeq
    except Exception:
        return [], 0
    try:
        with _PILImage.open(path) as im:
            if not getattr(im, "is_animated", False):
                return [], 0
            loop = int(im.info.get("loop", 0) or 0)
            frames, total = [], 0
            for fr in _PILSeq.Iterator(im):
                w, h = fr.size
                total += w * h * 4
                if total > _ANIM_MAX_BYTES or len(frames) >= _ANIM_MAX_FRAMES:
                    break
                buf = fr.convert("RGBA").tobytes("raw", "RGBA")
                qi = QImage(buf, w, h, w * 4,
                            QImage.Format.Format_RGBA8888).copy()
                # 0ms や極端に短い指定はブラウザ同様 100ms に丸める
                d = int(fr.info.get("duration", 0) or 0)
                frames.append((QPixmap.fromImage(qi), d if d >= 10 else 100))
            return (frames, loop) if len(frames) >= 2 else ([], 0)
    except Exception:
        return [], 0


class _SampleImageWindow(QDialog):
    """返信ウインドウのプレビュー（サンプル）クリックで開く画像ビューア。
    クリックで「フィット ↔ 等倍」切替。等倍中はドラッグで表示位置を移動できる。
    GIF / APNG / アニメWebP はここでアニメーション再生する。
    サイズ・位置を設定に記憶し、次回の初期サイズ・位置に反映する。既定 600x400。"""
    def __init__(self, pix: QPixmap, settings, parent=None, path: str = ""):
        super().__init__(parent)
        self._settings = settings
        self._orig_pix = pix
        self._fit_mode = True          # True=フィット表示, False=等倍表示
        self._dragging = False
        self._drag_moved = False
        self._drag_pos = None
        self._frames = []              # [(QPixmap, ms)] アニメ時のみ
        self._frame_idx = 0
        self._loops_left = 0           # 0=無限
        self._anim_timer = QTimer(self)
        self._anim_timer.setSingleShot(True)
        self._anim_timer.timeout.connect(self._next_frame)
        self.setWindowTitle("プレビュー")
        self.setWindowFlags(Qt.WindowType.Window)
        self.setSizeGripEnabled(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)

        # スクロールエリア（等倍時のパン用）
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(False)
        self._scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._lbl = QLabel()
        self._lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll.setWidget(self._lbl)
        lay.addWidget(self._scroll)

        self._load_source(pix, path)
        self._apply_fit()
        self.resize(600, 400)
        _sz = getattr(settings, "post_sample_view_size", [])
        if isinstance(_sz, list) and len(_sz) == 2:
            try: self.resize(int(_sz[0]), int(_sz[1]))
            except Exception: pass
        _pos = getattr(settings, "post_sample_view_pos", [])
        if isinstance(_pos, list) and len(_pos) == 2:
            try: self.move(int(_pos[0]), int(_pos[1]))
            except Exception: pass

    def set_image(self, pix: QPixmap, path: str = ""):
        self._load_source(pix, path)
        self._fit_mode = True
        self._apply_fit()
        QTimer.singleShot(0, self._apply_fit)

    # ── アニメーション ────────────────────────────────────────────────────
    def _load_source(self, pix: QPixmap, path: str):
        """表示する絵を差し替える。アニメーションなら再生を始める。"""
        self._anim_timer.stop()
        self._orig_pix = pix
        self._frames = []
        self._frame_idx = 0
        frames, loop = _decode_animation(path)
        if frames:
            self._frames = frames
            self._loops_left = loop
            self._orig_pix = frames[0][0]
            self._anim_timer.start(frames[0][1])

    def _next_frame(self):
        if not self._frames:
            return
        nxt = self._frame_idx + 1
        if nxt >= len(self._frames):
            if self._loops_left > 0:             # 回数指定つき
                self._loops_left -= 1
                if self._loops_left <= 0:
                    self._loops_left = -1        # 再生し終わり（最終コマで停止）
                    return
            nxt = 0
        self._frame_idx = nxt
        self._orig_pix = self._frames[nxt][0]
        if self._fit_mode:
            self._apply_fit()
        else:
            # 等倍中はスクロール位置を保ったまま絵だけ差し替える
            self._lbl.setPixmap(self._orig_pix)
            self._lbl.resize(self._orig_pix.size())
        self._anim_timer.start(self._frames[nxt][1])

    # ── 表示モード ────────────────────────────────────────────────────────
    def _apply_fit(self):
        """ウインドウに収まるよう縮小表示（拡大はしない）。
        元画像がビューポートより小さければ等倍のまま、大きければ
        アスペクト比を保って縮小する。常にビューポート内に全体が収まる
        ため上下左右が欠けない。"""
        if not self._orig_pix or self._orig_pix.isNull():
            return
        vp = self._scroll.viewport().size()
        avail_w = max(1, vp.width())
        avail_h = max(1, vp.height())
        ow = max(1, self._orig_pix.width())
        oh = max(1, self._orig_pix.height())
        # ビューポートに収まる倍率と 1.0（=等倍）の小さい方 → 拡大しない
        scale = min(avail_w / ow, avail_h / oh, 1.0)
        if scale >= 1.0:
            scaled = self._orig_pix                 # 等倍（拡大なし）
        else:
            scaled = self._orig_pix.scaled(
                max(1, int(ow * scale)), max(1, int(oh * scale)),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
        self._lbl.setPixmap(scaled)
        self._lbl.resize(scaled.size())
        self._scroll.setWidgetResizable(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _apply_actual(self):
        """等倍（100%）表示"""
        if not self._orig_pix or self._orig_pix.isNull():
            return
        self._lbl.setPixmap(self._orig_pix)
        self._lbl.resize(self._orig_pix.size())
        self._scroll.setWidgetResizable(False)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # 中央にスクロール
        vp = self._scroll.viewport().size()
        h = self._scroll.horizontalScrollBar()
        v = self._scroll.verticalScrollBar()
        h.setValue((h.maximum()) // 2)
        v.setValue((v.maximum()) // 2)

    def _toggle_mode(self):
        self._fit_mode = not self._fit_mode
        if self._fit_mode:
            self._apply_fit()
        else:
            self._apply_actual()

    # ── イベント ──────────────────────────────────────────────────────────
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._fit_mode:
                # 等倍モード: ドラッグ開始準備
                self._dragging = True
                self._drag_moved = False
                self._drag_pos = event.globalPosition().toPoint()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging and self._drag_pos is not None:
            delta = event.globalPosition().toPoint() - self._drag_pos
            if abs(delta.x()) > 3 or abs(delta.y()) > 3:
                self._drag_moved = True
            self._drag_pos = event.globalPosition().toPoint()
            h = self._scroll.horizontalScrollBar()
            v = self._scroll.verticalScrollBar()
            h.setValue(h.value() - delta.x())
            v.setValue(v.value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            was_dragging = self._dragging
            self._dragging = False
            self._drag_pos = None
            if was_dragging and not self._drag_moved:
                # ドラッグなしクリック → フィットに戻す
                self._toggle_mode()
            elif was_dragging:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                # フィットモードでクリック → 等倍に切替
                self._toggle_mode()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fit_mode:
            # 即時フィット（ドラッグ追従用）に加え、レイアウト確定後に再フィット。
            # リサイズ直後は viewport().size() が旧サイズのままのことがあり、
            # 縮小時に画像が新ビューポートをはみ出して上下が欠けるのを防ぐ。
            self._apply_fit()
            QTimer.singleShot(0, self._apply_fit)

    def showEvent(self, event):
        super().showEvent(event)
        # 表示直後はレイアウトが確定してから全体フィットさせる
        if self._fit_mode:
            QTimer.singleShot(0, self._apply_fit)
        if (self._frames and self._loops_left >= 0
                and not self._anim_timer.isActive()):
            self._anim_timer.start(self._frames[self._frame_idx][1])

    def hideEvent(self, event):
        # 見えていない間は動かさない（閉じた後も止まる）
        self._anim_timer.stop()
        super().hideEvent(event)

    def _save_geometry(self):
        self._settings.post_sample_view_size = [self.width(), self.height()]
        self._settings.post_sample_view_pos  = [self.x(), self.y()]
        self._settings.save()

    def closeEvent(self, event):
        self._save_geometry()
        super().closeEvent(event)


# ── JPEG EXIF 埋め込みサムネイル 検出／ロスレス除去 ────────────────────────────
# IFD0(向き等)は保持し、IFD1とサムネイル本体のみ除去する。本画像スキャンデータは不変。
_TIFF_TYPE_SIZE = {1:1, 2:1, 3:2, 4:4, 5:8, 6:1, 7:1, 8:2, 9:4, 10:8, 11:4, 12:8}


def _find_exif_app1(data: bytes):
    """(app1_start, seg_end, tiff_bytes) を返す。EXIF APP1 が無ければ None。"""
    if len(data) < 2 or data[:2] != b'\xff\xd8':
        return None
    i, n = 2, len(data)
    while i + 4 <= n and data[i] == 0xFF:
        marker = data[i+1]
        if marker in (0xDA, 0xD9):                       # SOS/EOI 以降は画像データ
            break
        if marker == 0xD8 or 0xD0 <= marker <= 0xD7:     # 長さフィールド無し
            i += 2; continue
        seg_len = int.from_bytes(data[i+2:i+4], 'big')
        seg_end = i + 2 + seg_len
        seg = data[i+4:seg_end]
        if marker == 0xE1 and seg[:6] == b'Exif\x00\x00':
            return i, seg_end, seg[6:]
        i = seg_end
    return None


def _tiff_ifd1_offset(tiff: bytes):
    """(endian, ifd0_off, next_off_pos, ifd1_off) を返す。壊れていれば None。"""
    if len(tiff) < 8:
        return None
    bo = tiff[:2]
    if bo == b'II': en = 'little'
    elif bo == b'MM': en = 'big'
    else: return None
    if int.from_bytes(tiff[2:4], en) != 42:
        return None
    ifd0 = int.from_bytes(tiff[4:8], en)
    if ifd0 + 2 > len(tiff): return None
    cnt = int.from_bytes(tiff[ifd0:ifd0+2], en)
    next_pos = ifd0 + 2 + cnt * 12
    if next_pos + 4 > len(tiff): return None
    ifd1 = int.from_bytes(tiff[next_pos:next_pos+4], en)
    return en, ifd0, next_pos, ifd1


class AimgAnnouncementsDialog(QDialog):
    """あいもげの告知を読む窓（左に題名の一覧、右に本文）。
    本文は Markdown の原文で、生の HTML が混じる事がある（運営の注意書き）ので、
    HTML は読まずに Markdown として出す。リンクはふだんのブラウザで開く。"""

    _LEVEL = {"emergency": ("【緊急】", "#ff5050"), "important": ("【重要】", "#ffb040")}

    def __init__(self, anns: list, parent=None, select_id=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QTextBrowser, QSplitter
        self.setWindowTitle("あいもげの告知")
        self.resize(820, 520)
        self._anns = [a for a in (anns or []) if isinstance(a, dict)]
        lay = QVBoxLayout(self)
        sp = QSplitter(Qt.Orientation.Horizontal)
        self._list = QListWidget()
        for a in self._anns:
            mark, color = self._LEVEL.get(a.get("level"), ("", ""))
            d = str(a.get("publishedAt") or a.get("updatedAt") or "")[:10].replace("-", "/")
            it = QListWidgetItem(f"{mark}{a.get('title') or ''}\n{d}")
            if color:
                it.setForeground(QColor(color))
            self._list.addItem(it)
        self._view = QTextBrowser()
        self._view.setOpenExternalLinks(True)
        sp.addWidget(self._list)
        sp.addWidget(self._view)
        sp.setSizes([300, 520])
        lay.addWidget(sp)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.close)
        bb.button(QDialogButtonBox.StandardButton.Close).setText("閉じる")
        lay.addWidget(bb)
        self._list.currentRowChanged.connect(self._show_row)
        row = next((i for i, a in enumerate(self._anns) if a.get("id") == select_id), 0)
        if self._anns:
            self._list.setCurrentRow(row)
        else:
            self._view.setPlainText("告知はありません。")

    def _show_row(self, row: int):
        if not 0 <= row < len(self._anns):
            return
        from PySide6.QtGui import QTextDocument
        a = self._anns[row]
        mark, _c = self._LEVEL.get(a.get("level"), ("", ""))
        sig = a.get("authorSignature") or ""
        when = str(a.get("publishedAt") or a.get("updatedAt") or "").replace("T", " ")[:16]
        body = a.get("bodyMarkdown") or ""
        # 生の HTML は使わない: script/style は中身ごと捨て、ほかのタグは外して中の文字だけ残す
        body = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>", "", body)
        body = re.sub(r"(?s)<!--.*?-->", "", body)
        # （<https://…> の自動リンクはタグではないので残す）
        body = re.sub(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>", "", body)
        md = (f"## {mark}{a.get('title') or ''}\n\n" + body
              + f"\n\n---\n\n{sig}　{when}")
        try:
            feats = (QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                     | QTextDocument.MarkdownFeature.MarkdownNoHTML)
            self._view.document().setMarkdown(md, feats)
        except Exception:
            self._view.setPlainText(md)


def run_aimg_authorize(parent, fetcher, ask: bool = True, slug: str = "aimg") -> bool:
    """あいもげの書き込みの許可（ブラウザで「許可」を押してもらう）。許可されたら True。

    許可の画面は、利用者がふだん使うブラウザで開く（あいもげのガイドの決まり。
    2BP の中の画面では開かない）。待つ間は「やめる」で止められる。"""
    import futaba2b_aimg_post as _ap
    from PySide6.QtWidgets import QProgressDialog
    from PySide6.QtCore import QEventLoop, QUrl
    from PySide6.QtGui import QDesktopServices
    if ask:
        r = QMessageBox.question(
            parent, "あいもげの書き込みの許可",
            _ap.NEED_AUTH + "\n\n"
            "ふだん使っているブラウザで、あいもげの許可の画面を開きます。\n"
            "そこで「許可」を押すと、2BP で書き込めるようになります。\n"
            "（運営への登録や申請は要りません。許可は最長21日で切れます）\n\n"
            "開きますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if r != QMessageBox.StandardButton.Yes:
            return False
    cancel = threading.Event()
    box: dict = {}
    urls: list = []

    def _run():
        try:
            box["res"] = _ap.authorize(fetcher.session, urls.append, cancel, slug=slug or "aimg")
        except Exception as e:
            box["res"] = (False, f"許可できませんでした: {e}")

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    dlg = QProgressDialog(
        "ブラウザに出た、あいもげの画面で「許可」を押してください。\n"
        "（許可の画面は10分で期限が切れます）", "やめる", 0, 0, parent)
    dlg.setWindowTitle("あいもげの書き込みの許可")
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.canceled.connect(cancel.set)
    dlg.show()
    loop = QEventLoop()

    def _tick():
        while urls:
            QDesktopServices.openUrl(QUrl(urls.pop(0)))
        if not th.is_alive():
            loop.quit()

    tm = QTimer()
    tm.timeout.connect(_tick)
    tm.start(150)
    loop.exec()
    tm.stop()
    try:
        dlg.canceled.disconnect()
    except Exception:
        pass
    dlg.close()
    ok, msg = box.get("res", (False, "やめました"))
    if ok:
        exp = (_ap.credential_info(slug).get("expiresAt") or "")[:10]
        QMessageBox.information(parent, "あいもげの書き込みの許可",
                                "許可されました。あいもげに書き込めます。"
                                + (f"\n（許可の期限: {exp}）" if exp else ""))
    elif msg != "やめました":
        QMessageBox.warning(parent, "あいもげの書き込みの許可", msg)
    return ok


def jpeg_has_embedded_thumbnail(data: bytes) -> bool:
    """EXIF IFD1 に JPEGInterchangeFormat(0x0201) 付きサムネがあるか。"""
    app1 = _find_exif_app1(data)
    if not app1:
        return False
    tiff = app1[2]
    info = _tiff_ifd1_offset(tiff)
    if not info:
        return False
    en, ifd0, next_pos, ifd1 = info
    if ifd1 == 0 or ifd1 + 2 > len(tiff):
        return False
    cnt1 = int.from_bytes(tiff[ifd1:ifd1+2], en)
    for k in range(cnt1):
        ent = ifd1 + 2 + k * 12
        if ent + 12 > len(tiff): break
        if int.from_bytes(tiff[ent:ent+2], en) == 0x0201:      # JPEGInterchangeFormat
            return int.from_bytes(tiff[ent+8:ent+12], en) > 0
    return False


def jpeg_strip_thumbnail(data: bytes):
    """IFD1(サムネ)のみ除去した JPEG bytes を返す。サムネ無し/不能なら None。
    IFD0(向き等)は保持し、可能ならサムネ実バイトも切り捨てる。本画像は不変。"""
    if not jpeg_has_embedded_thumbnail(data):
        return None
    app1 = _find_exif_app1(data)
    if not app1:
        return None
    a_start, a_end, tiff = app1
    info = _tiff_ifd1_offset(tiff)
    if not info:
        return None
    en, ifd0, next_pos, ifd1 = info
    if ifd1 == 0:
        return None
    cnt = int.from_bytes(tiff[ifd0:ifd0+2], en)
    # IFD0 のデータ参照が ifd1 以降に食い込まないか（安全に切り捨てできるか）
    max_ref = next_pos + 4
    for k in range(cnt):
        ent = ifd0 + 2 + k * 12
        typ = int.from_bytes(tiff[ent+2:ent+4], en)
        num = int.from_bytes(tiff[ent+4:ent+8], en)
        size = num * _TIFF_TYPE_SIZE.get(typ, 1)
        if size > 4:
            max_ref = max(max_ref, int.from_bytes(tiff[ent+8:ent+12], en) + size)
    zero = (0).to_bytes(4, en)
    if max_ref <= ifd1:
        new_tiff = bytearray(tiff[:ifd1])            # サムネ含む末尾を切り捨て
        new_tiff[next_pos:next_pos+4] = zero
    else:
        new_tiff = bytearray(tiff)                   # 切り捨て不可 → 論理切り離しのみ
        new_tiff[next_pos:next_pos+4] = zero
    body = b'Exif\x00\x00' + bytes(new_tiff)
    new_len = len(body) + 2
    if new_len > 0xFFFF:
        return None
    new_app1 = b'\xFF\xE1' + new_len.to_bytes(2, 'big') + body
    return data[:a_start] + new_app1 + data[a_end:]


class UploaderHistoryDialog(QDialog):
    """うｐろだへ上げたファイルの一覧。ここから削除できる。

    削除にはアップロード時に使った削除キーが要る。キーを入れずに上げたものは
    2BPからは消せない（うｐろだ側の仕様）。"""

    _del_done = Signal(int, bool, str)   # row, ok, message

    def __init__(self, fetcher, settings, parent=None):
        super().__init__(parent)
        self._fetcher = fetcher
        self._settings = settings
        self.setWindowTitle("うｐろだ ─ アップロード履歴")
        self.resize(720, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            "2BPから上げたファイルの一覧です。削除にはアップロード時の削除キーが要ります。"))
        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(
            ["日時", "うｐろだ", "ファイル名", "削除キー", "状態"])
        self._table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self._table, 1)

        btns = QHBoxLayout()
        self._btn_del = QPushButton("選択したものをうｐろだから削除")
        self._btn_del.clicked.connect(self._delete_selected)
        btns.addWidget(self._btn_del)
        _btn_open = QPushButton("ブラウザで開く")
        _btn_open.clicked.connect(self._open_selected)
        btns.addWidget(_btn_open)
        _btn_forget = QPushButton("一覧から消す（うｐろだは触らない）")
        _btn_forget.clicked.connect(self._forget_selected)
        btns.addWidget(_btn_forget)
        btns.addStretch()
        _bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        _bb.rejected.connect(self.reject)
        btns.addWidget(_bb)
        lay.addLayout(btns)

        self._del_done.connect(self._on_del_done)
        self._reload()

    def _rows(self) -> list:
        return list(getattr(self._settings, "uploader_uploads", []) or [])

    def _reload(self):
        ups = self._rows()
        self._table.setRowCount(0)
        _names = {"up2": "あぷ小", "up": "あぷ"}
        for u in ups:
            r = self._table.rowCount()
            self._table.insertRow(r)
            _key = u.get("key", "")
            for c, v in enumerate([
                    u.get("time", ""),
                    _names.get(u.get("uploader", ""), u.get("uploader", "")),
                    u.get("name", ""),
                    ("あり" if _key else "なし（削除不可）"),
                    u.get("state", "")]):
                self._table.setItem(r, c, QTableWidgetItem(str(v)))

    def _selected_rows(self) -> list:
        return sorted({i.row() for i in self._table.selectedIndexes()})

    def _open_selected(self):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl as _QUrl
        ups = self._rows()
        for r in self._selected_rows():
            if 0 <= r < len(ups) and ups[r].get("url"):
                QDesktopServices.openUrl(_QUrl(ups[r]["url"]))

    def _forget_selected(self):
        ups = self._rows()
        keep = [u for i, u in enumerate(ups) if i not in set(self._selected_rows())]
        self._settings.uploader_uploads = keep
        try:
            self._settings.save()
        except Exception:
            pass
        self._reload()

    def _delete_selected(self):
        import threading
        rows = self._selected_rows()
        if not rows:
            return
        ups = self._rows()
        targets = [(r, ups[r]) for r in rows if 0 <= r < len(ups)]
        _nokey = [u for _, u in targets if not u.get("key")]
        if _nokey:
            QMessageBox.warning(
                self, "うｐろだ",
                f"削除キーが記録されていないものが {len(_nokey)} 件あります。\n"
                "うｐろだ側の仕様で、キーが無いものは削除できません。")
        targets = [(r, u) for r, u in targets if u.get("key")]
        if not targets:
            return
        if QMessageBox.question(
                self, "うｐろだ",
                f"{len(targets)} 件をうｐろだから削除します。よろしいですか？\n"
                "（この操作は取り消せません）") != QMessageBox.StandardButton.Yes:
            return
        self._btn_del.setEnabled(False)

        def _work():
            for r, u in targets:
                try:
                    ok, msg = self._fetcher.delete_from_uploader(
                        u.get("delno", ""), u.get("key", ""),
                        u.get("uploader", "up2"))
                except Exception as e:
                    ok, msg = False, str(e)
                self._del_done.emit(r, ok, msg)

        threading.Thread(target=_work, daemon=True).start()

    def _on_del_done(self, row: int, ok: bool, msg: str):
        ups = self._rows()
        if 0 <= row < len(ups):
            ups[row]["state"] = ("削除済み" if ok else f"失敗: {msg[:40]}")
            self._settings.uploader_uploads = ups
            try:
                self._settings.save()
            except Exception:
                pass
        self._reload()
        self._btn_del.setEnabled(True)


class PostDialog(QDialog):
    _result_signal = Signal(bool, str, int)  # 投稿結果 thread-safe (ok, msg, new_thread_no)
    _post_checking = Signal()                # 通信が切れた → 載ったか確かめ始めた
    # 通信が切れてから、スレを読み直すまで待つ秒数（ふたばが書き終えるのを待つ）
    _CUT_CHECK_WAIT = 3.0
    _upload_done     = Signal(object)        # うｐろだ結果 thread-safe (結果dictのlist)
    _upload_progress = Signal(int, int)      # うｐろだ進捗 (完了数, 総数)
    _url_attach_done = Signal(str, str, str) # URLから添付した結果 (url, 一時ファイル, エラー)
    pin_after_post    = Signal(int)     # 投稿成功後にピン留め要求（スレ番号）
    scroll_after_post = Signal()        # 投稿成功後に最下部スクロール要求
    activate_tab      = Signal(int)     # タイトルバークリック → 対応タブをアクティブ化
    _aimg_limits_ready = Signal(object) # あいもげの保持期間の上限が届いた（BG→UI）
    _typo_done = Signal(object)         # AI の誤字チェックの結果（BG→UI。dict）

    def _is_aimg_board(self) -> bool:
        try:
            import futaba2b_aimg as _ag
            return _ag.is_aimg_board(getattr(self, "_board", None))
        except Exception:
            return False

    def _aimg_adjust_fields(self, is_new_thread: bool, form=None) -> None:
        """あいもげの板では、使えない欄を押せなくする。
        名前・題名はあいもげに無く、入れても送られない（以前は黙って捨てていた）。
        スレ立てのメール欄は「id表示」だけ効く（ip表示・・3・ は無い）。"""
        if not self._is_aimg_board():
            return
        for w, ph in ((self._name, "あいもげには名前欄がありません"),
                      (self._sub, "あいもげには題名がありません")):
            w.setEnabled(False)
            w.setPlaceholderText(ph)
            w.setToolTip(ph)
        if is_new_thread:
            for b in list(self._mail_btns):
                if b.text() != "id表示":
                    b.setVisible(False)
            if form is not None:
                form.addRow("あいもげ", self._build_aimg_thread_opts())
                form.addRow("検閲", self._build_aimg_moderation())
                form.addRow("", self._build_aimg_thread_extra())
                self._start_aimg_limits()
        elif form is not None:
            form.addRow("あいもげ", self._build_aimg_reply_opts())

    def _aimg_mini_button(self, text: str, tip: str, slot) -> QPushButton:
        b = QPushButton(text)
        b.setAutoDefault(False)
        b.setDefault(False)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    def _build_aimg_reply_opts(self) -> QWidget:
        """あいもげの返信だけにある選択（スレ主として書く・age・アンケート）"""
        import futaba2b_aimg as _ag
        w = QWidget()
        h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(8)
        self._aimg_chk_owner = QCheckBox("スレ主として書く")
        _meta = _ag.thread_meta(_ag.slug_of(self._board.base_url), self._resto)
        if _meta.get("owner"):
            self._aimg_chk_owner.setToolTip("レスに [スレ主] が付きます（このスレを立てた本人だけ）")
        else:
            self._aimg_chk_owner.setEnabled(False)
            self._aimg_chk_owner.setToolTip(
                "このスレを立てた本人（同じ削除キー・許可）だけが使えます。\n"
                "スレを読み直すと、使えるかどうかを確かめ直します")
        self._aimg_chk_age = QCheckBox("age")
        self._aimg_chk_age.setToolTip(
            "板の「上げる回数の制限」を受けずにスレを上げます。\n"
            "メール欄が sage の時は sage が優先されます")
        h.addWidget(self._aimg_chk_owner)
        h.addWidget(self._aimg_chk_age)
        h.addWidget(self._build_aimg_poll_button())
        h.addStretch()
        return w

    def _aimg_reply_opts(self) -> dict:
        """返信の時に送る選択（あいもげの板の返信でなければ空）"""
        if not self._resto or not self._is_aimg_board() or not hasattr(self, "_aimg_chk_owner"):
            return {}
        return {"showThreadOwner": self._aimg_chk_owner.isEnabled() and self._aimg_chk_owner.isChecked(),
                "age": self._aimg_chk_age.isChecked()}

    def _build_aimg_thread_opts(self) -> QWidget:
        """あいもげのスレ立てだけにある選択（レスへの画像・次スレの自動作成・スレNG）"""
        w = QWidget()
        h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(8)
        self._aimg_chk_img = QCheckBox("レスに画像を許す")
        self._aimg_chk_img.setChecked(True)
        self._aimg_chk_img.setToolTip("外すと、このスレのレスには画像を付けられなくなります")
        self._aimg_chk_relay = QCheckBox("次スレを自動で立てる")
        self._aimg_chk_relay.setToolTip(
            "スレが期限で落ちた時、スレ本文のそうだねが10件以上なら、\n"
            "あいもげが次のスレを自動で立てます")
        self._aimg_ng_words: list = []
        self._aimg_btn_ng = self._aimg_mini_button(
            "スレNG(0)",
            "このスレのレスで、拒否する本文（正規表現・1行に1つ・20個まで）。\n"
            "スレを立てた後は変えられません",
            self._edit_aimg_ng_words)
        for x in (self._aimg_chk_img, self._aimg_chk_relay, self._aimg_btn_ng):
            h.addWidget(x)
        h.addStretch()
        return w

    def _build_aimg_moderation(self) -> QWidget:
        """スレごとの検閲の設定（サイトのスレ立てと同じ既定）。
        性的な文・R-18画像は、板が R-18 のスレを許している時だけ選べる"""
        import futaba2b_aimg as _ag
        w = QWidget()
        h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(6)

        def _combo(items, cur, tip):
            c = QComboBox()
            for k, label in items:
                c.addItem(label, k)
            c.setCurrentIndex(max(0, [k for k, _ in items].index(cur)))
            c.setToolTip(tip)
            return c
        _lv = list(_ag.MODERATION_LEVELS)
        _yn = [("on", "禁止"), ("off", "許可")]
        self._aimg_mod_excl = _combo(_lv, "standard", "排他・自治（仲間外れ・自治厨など）の書き込みを、どのくらい強く止めるか")
        self._aimg_mod_abuse = _combo(_lv, "lenient", "誹謗中傷・脅迫の書き込みを、どのくらい強く止めるか")
        self._aimg_mod_sexual = _combo(_yn, "on", "性的な文（R-18 のスレを許している板だけ選べます）")
        self._aimg_mod_nsfw = _combo(_yn, "on", "R-18 画像（許すとスレに R18 のタグが付きます。\n"
                                               "R-18 のスレを許している板だけ選べます）")
        for c in (self._aimg_mod_sexual, self._aimg_mod_nsfw):
            c.setEnabled(False)
        for label, c in (("排他・自治", self._aimg_mod_excl), ("誹謗中傷・脅迫", self._aimg_mod_abuse),
                         ("性的な文", self._aimg_mod_sexual), ("R-18画像", self._aimg_mod_nsfw)):
            h.addWidget(QLabel(label))
            h.addWidget(c)
        h.addStretch()
        return w

    def _build_aimg_thread_extra(self) -> QWidget:
        """保持期間とアンケート。
        保持期間は、利用者が前に変えた値（aimg_thread_duration）があればそれ、
        無ければサイトと同じ既定（今の上限の半分）を、上限が届いた時に入れる"""
        from PySide6.QtGui import QIntValidator
        w = QWidget()
        h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(4)
        h.addWidget(QLabel("保持期間"))
        self._aimg_dur_h = QLineEdit(); self._aimg_dur_h.setFixedWidth(44)
        self._aimg_dur_h.setValidator(QIntValidator(0, 9999, self._aimg_dur_h))
        self._aimg_dur_m = QLineEdit(); self._aimg_dur_m.setFixedWidth(32)
        self._aimg_dur_m.setValidator(QIntValidator(0, 59, self._aimg_dur_m))
        h.addWidget(self._aimg_dur_h); h.addWidget(QLabel("時間"))
        h.addWidget(self._aimg_dur_m); h.addWidget(QLabel("分"))
        # 利用者が手で変えたか（変えた時だけ、次からもその値を使う）
        self._aimg_dur_edited = False
        for _e in (self._aimg_dur_h, self._aimg_dur_m):
            _e.textEdited.connect(lambda _t: setattr(self, "_aimg_dur_edited", True))
        self._aimg_dur_lbl = QLabel("（空なら上限の半分）")
        self._aimg_dur_lbl.setStyleSheet("color:#888;")
        h.addWidget(self._aimg_dur_lbl)
        h.addSpacing(10)
        h.addWidget(self._build_aimg_poll_button())
        h.addStretch()
        return w

    def _start_aimg_limits(self) -> None:
        """保持期間の上限・R-18 のスレを立てられるかを裏で聞く（窓はすぐ開く）"""
        import futaba2b_aimg as _ag
        self._aimg_limits_ready.connect(self._apply_aimg_limits)
        fetcher, slug = self._fetcher, _ag.slug_of(self._board.base_url)
        import weakref as _wr2
        ref = _wr2.ref(self)

        def _run():
            try:
                lim = _ag.thread_limits(fetcher, slug)
            except Exception as e:
                print(f"[AIMG] 保持期間の上限: {e}")
                lim = None
            d = ref()
            if d is not None:
                try:
                    d._aimg_limits_ready.emit(lim)
                except RuntimeError:
                    pass            # 窓はもう閉じられた
        threading.Thread(target=_run, daemon=True).start()

    def _apply_aimg_limits(self, lim) -> None:
        try:
            if not isinstance(lim, dict):
                self._aimg_fill_duration(0, 0, 0)
                self._aimg_dur_lbl.setText("（上限を聞けませんでした。空なら上限の半分）")
                return
            import futaba2b_aimg as _ag
            hi = round(float(lim.get("durationHours") or 0) * 60)
            lo = int(lim.get("minimumMinutes") or 0)
            note = self._aimg_fill_duration(hi, lo, _ag.default_duration_minutes(lim))
            self._aimg_dur_lbl.setText(
                (f"（上限 {hi // 60}:{hi % 60:02d}・最小{lo}分{note}）" if hi else "（空なら上限の半分）"))
            if lim.get("allowR18ThreadCreation"):
                for c in (self._aimg_mod_sexual, self._aimg_mod_nsfw):
                    c.setEnabled(True)
                # サイトと同じく、R-18 を許す板では性的な文は「許可」から始める
                self._aimg_mod_sexual.setCurrentIndex(1)
            else:
                for c in (self._aimg_mod_sexual, self._aimg_mod_nsfw):
                    c.setCurrentIndex(0)
                    c.setEnabled(False)
        except RuntimeError:
            pass                    # 窓はもう閉じられた

    def _aimg_fill_duration(self, hi: int, lo: int, dflt: int) -> str:
        """保持期間の欄に、前に変えた値か既定（上限の半分）を入れる。ラベルに足す文を返す。
        利用者がもう打ち始めていたら触らない。hi/lo/dflt は分（分からなければ 0）"""
        if getattr(self, "_aimg_dur_edited", False):
            return ""
        if self._aimg_dur_h.text().strip() or self._aimg_dur_m.text().strip():
            return ""
        note = ""
        mins = 0
        saved = str(getattr(self._settings, "aimg_thread_duration", "") or "").strip()
        m = re.fullmatch(r"(\d{1,4}):(\d{1,2})", saved)
        if m and int(m.group(2)) < 60:
            mins = int(m.group(1)) * 60 + int(m.group(2))
            if hi and mins > hi:
                mins, note = hi, f"・前回の {saved} は今の上限より長いので上限に"
            elif lo and mins < lo:
                mins, note = lo, f"・前回の {saved} は最小より短いので最小に"
            else:
                note = "・前回の指定"
        elif dflt:
            mins, note = dflt, "・サイトと同じく上限の半分"
        if mins:
            self._aimg_dur_h.setText(str(mins // 60))
            self._aimg_dur_m.setText(f"{mins % 60:02d}")
        return note

    def _edit_aimg_ng_words(self) -> None:
        cur = "\n".join(self._aimg_ng_words)
        txt, ok = QInputDialog.getMultiLineText(
            self, "スレNG（あいもげ）",
            "このスレのレスで拒否する本文を、1行に1つ書いてください（正規表現・20個まで）。\n"
            "例: 宣伝  /  https?://\n"
            "スレを立てた後は変えられません。",
            cur)
        if not ok:
            return
        self._aimg_ng_words = [l.strip() for l in txt.splitlines() if l.strip()]
        self._aimg_btn_ng.setText(f"スレNG({len(self._aimg_ng_words)})")

    # ── アンケート（スレ立て・返信の両方）──────────────────────────────
    def _build_aimg_poll_button(self) -> QPushButton:
        self._aimg_poll = None
        self._aimg_btn_poll = self._aimg_mini_button(
            "アンケート(なし)",
            "アンケートを付けます（選択肢2〜5個・10〜1440分）。\n"
            "選択肢の最後に「!正解」を付けるとクイズになります",
            self._edit_aimg_poll)
        return self._aimg_btn_poll

    def _update_aimg_poll_button(self) -> None:
        p = getattr(self, "_aimg_poll", None)
        try:
            self._aimg_btn_poll.setText(
                f"アンケート({len(p['options'])}択・{p['durationMinutes']}分)" if p else "アンケート(なし)")
        except (RuntimeError, AttributeError):
            pass

    def _edit_aimg_poll(self) -> None:
        import futaba2b_aimg_post as _ap
        cur = getattr(self, "_aimg_poll", None) or {"durationMinutes": 60, "options": ["", ""]}
        dlg = QDialog(self)
        dlg.setWindowTitle("アンケート（あいもげ）")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("選択肢（2〜5個・80字まで）。最後に「!正解」を付けた選択肢があるとクイズになります。"))
        eds = []
        for i in range(5):
            e = QLineEdit(cur["options"][i] if i < len(cur["options"]) else "")
            e.setPlaceholderText(f"選択肢{i + 1}" + ("" if i < 2 else "（なくてもよい）"))
            e.setMaxLength(200)
            lay.addWidget(e)
            eds.append(e)
        row = QHBoxLayout()
        row.addWidget(QLabel("受付"))
        sp = QSpinBox(); sp.setRange(10, 1440); sp.setValue(int(cur.get("durationMinutes") or 60))
        sp.setSuffix(" 分")
        row.addWidget(sp); row.addStretch()
        lay.addLayout(row)
        bb = QDialogButtonBox()
        b_ok = bb.addButton("付ける", QDialogButtonBox.ButtonRole.AcceptRole)
        b_none = bb.addButton("付けない", QDialogButtonBox.ButtonRole.DestructiveRole)
        bb.addButton("やめる", QDialogButtonBox.ButtonRole.RejectRole)
        choice = {}
        b_none.clicked.connect(lambda: (choice.__setitem__("none", True), dlg.accept()))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        while True:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            if choice.get("none"):
                self._aimg_poll = None
                break
            ok, why, p = _ap.check_poll({"durationMinutes": sp.value(),
                                         "options": [e.text() for e in eds]})
            if ok:
                self._aimg_poll = p
                break
            QMessageBox.warning(dlg, "アンケート", why)
        self._update_aimg_poll_button()

    def _aimg_thread_opts(self) -> dict:
        """スレ立ての時に送る選択（あいもげの板のスレ立てでなければ空）"""
        if self._resto or not self._is_aimg_board() or not hasattr(self, "_aimg_chk_img"):
            return {}
        o = {"allowImageReplies": self._aimg_chk_img.isChecked(),
             "enableThreadRelay": self._aimg_chk_relay.isChecked(),
             "threadNgWords": list(self._aimg_ng_words),
             "moderation": {"text": {"sexual": self._aimg_mod_sexual.currentData(),
                                     "exclusion": self._aimg_mod_excl.currentData(),
                                     "abuse": self._aimg_mod_abuse.currentData()},
                            "image": {"nsfw": self._aimg_mod_nsfw.currentData()}}}
        hh, mm = self._aimg_dur_h.text().strip(), self._aimg_dur_m.text().strip()
        if hh or mm:
            o["duration"] = f"{int(hh or 0)}:{int(mm or 0):02d}"
        return o

    def __init__(self, board: BoardInfo, fetcher: FutabaFetcher,
                 settings: AppSettings, resto: int = 0,
                 quote_text: str = "", on_success=None, parent=None):
        super().__init__(parent)
        from futaba2b_models import board_display_name
        is_new_thread = (resto == 0)
        # 二次元裏は may / img 等でサーバーが分かれる。どこへ書き込むのか
        # 分かるようタイトルにはサブドメイン付きの板名を出す。
        self._board_disp = board_display_name(board.name, board.url)
        self.setWindowTitle(f"{'返信' if resto else 'スレッド作成'} ─ {self._board_disp}")
        self.resize(580, 460)
        # 記憶済みサイズ・位置を復元
        _sz = getattr(settings, "post_dialog_size", [])
        if isinstance(_sz, list) and len(_sz) == 2:
            try:
                # 潰れた大きさが記録されていてもそのまま開かない。
                # タイトルバーだけのウインドウで出てきて操作できなくなる
                self.resize(max(320, int(_sz[0])), max(200, int(_sz[1])))
            except Exception:
                pass
        _pos = getattr(settings, "post_dialog_pos", [])
        if isinstance(_pos, list) and len(_pos) == 2:
            try:
                self.move(int(_pos[0]), int(_pos[1]))
            except Exception:
                pass
        # スレ立てウインドウはタイトルバーを赤くする
        if is_new_thread:
            self.setStyleSheet(
                "QDialog { border-top: 3px solid #cc0000; }"
            )
            title_lbl = QLabel(f"🧵 スレッド作成 ─ {self._board_disp}")
            title_lbl.setStyleSheet(
                "background:#cc0000;color:#fff;font-weight:bold;"
                "padding:4px 8px;font-size:10pt;")
        self._board      = board; self._fetcher = fetcher
        self._settings   = settings; self._resto = resto
        self._img_path   = ""
        self._img_is_tmp = False
        self._img_is_tegaki = False  # 手書き由来か（お絵かき送信の対象）
        self._clip_image = None      # クリップボード貼付時の元QImage（品質再適用用）
        self._post_inflight = False  # POST送信スレッドが動作中か（二重投稿防止）
        self._upload_inflight = False  # うｐろだ送信中か（二重アップロード防止）
        self._img_url      = ""      # URLから添付した時の元URL（添付File欄に出す文字列）
        self._url_inflight = False   # URLから取得中か（二重取得・取得中の投稿を防ぐ）
        self._upload_done.connect(self._on_upload_done)
        self._upload_progress.connect(self._on_upload_progress)
        self._url_attach_done.connect(self._on_url_attach_done)
        self._on_success = on_success
        self._result_signal.connect(self._on_result)
        self._typo_done.connect(self._on_typo_done)
        self._post_checking.connect(self._on_post_checking)
        self._check_popup = None     # 「確かめています…」の表示
        self.setAcceptDrops(True)  # D&Dを有効化

        lay = QVBoxLayout(self)

        if is_new_thread:
            lay.addWidget(title_lbl)

        form = QFormLayout()

        # おなまえ + ☑記憶 + 📌ピンボタン（右端）
        name_lay = QHBoxLayout(); name_lay.setSpacing(6)
        self._name = QLineEdit(settings.post_name or "")
        self._name.setFixedWidth(200)
        self._chk_save_name = QCheckBox("記憶")
        self._chk_save_name.setChecked(getattr(settings, 'post_save_name', True))
        name_lay.addWidget(self._name)
        name_lay.addWidget(self._chk_save_name)
        name_lay.addStretch()
        self._pin_btn = QPushButton("📌")
        self._pin_btn.setFixedWidth(30)
        self._pin_btn.setCheckable(True)
        self._pin_btn.setChecked(getattr(settings, 'post_dialog_pin', False))
        self._pin_btn.setToolTip("ON: 投稿後もウィンドウを閉じない\nOFF: 投稿後にウィンドウを閉じる")
        self._pin_btn.setStyleSheet(
            "QPushButton{border:1px solid #555;border-radius:3px;padding:1px 4px;}"
            "QPushButton:checked{background:#664400;border-color:#aa6600;}"
        )
        name_lay.addWidget(self._pin_btn)
        # ◐: ウインドウの透け具合（後ろのスレを見ながら書けるように）
        name_lay.addWidget(self._build_opacity_button(settings))
        self._chk_scroll_bottom = None  # 返信時は削除キー行に配置
        form.addRow("おなまえ", name_lay)

        # E-mail + ☑記憶 + sage
        mail_lay = QHBoxLayout(); mail_lay.setSpacing(6)
        # 記憶がONかつ保存済みのmailを表示（sageも含めてそのまま表示）
        _save_mail = getattr(settings, 'post_save_mail', True)
        _initial_mail = (settings.post_mail or "") if _save_mail else ""
        self._mail = QLineEdit(_initial_mail)
        self._mail.setFixedWidth(200)
        self._chk_save_mail = QCheckBox("記憶")
        self._chk_save_mail.setChecked(_save_mail)
        def _mail_btn(text: str, tip: str, width: int) -> QPushButton:
            """メール欄へ定型文字列を入れるボタン（sageと同じく上書き）"""
            b = QPushButton(text); b.setFixedWidth(width)
            b.setToolTip(tip)
            b.setDefault(False)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=None, t=text: self._mail.setText(t))
            return b
        # メール欄の指定は返信とスレ立てで意味のあるものが違うので出し分ける。
        #   返信    … sage（スレを上げない）
        #   スレ立て … id表示 / ip表示 / ・3・（スレ主のメール欄でのみ効く）
        # スレ立てに sage を入れても意味が無いので出さない。
        if is_new_thread:
            self._mail_btns = [
                _mail_btn("id表示", "メール欄に id表示 を入力\n"
                                    "（スレ内の投稿にIDを表示する）", 52),
                _mail_btn("ip表示", "メール欄に ip表示 を入力\n"
                                    "（スレ内の投稿にIPを表示する）", 52),
                _mail_btn("・3・",  "メール欄に ・3・ を入力\n"
                                    "（スレ主のIPをスレタイに表示する）", 46),
            ]
        else:
            self._mail_btns = [_mail_btn("sage", "メール欄に sage を入力", 44)]
        mail_lay.addWidget(self._mail)
        mail_lay.addWidget(self._chk_save_mail)
        for _b in self._mail_btns:
            mail_lay.addWidget(_b)
        mail_lay.addStretch()
        form.addRow("E-mail", mail_lay)

        # 題名 + 投稿ボタン（返信時は「返信する」、スレ立ては「スレッドを作成」）
        sub_lay = QHBoxLayout(); sub_lay.setSpacing(6)
        self._sub = QLineEdit()
        self._sub.setFixedWidth(240)
        sub_lay.addWidget(self._sub)
        _post_label = "スレッドを作成" if is_new_thread else "返信する(SHIFT+ENTER)"
        self._post_label = _post_label   # 確かめている間に書き換えるので控える
        self._btn_post = QPushButton(_post_label)
        self._btn_post.setFixedWidth(160)
        self._btn_post.setDefault(False)
        self._btn_post.setAutoDefault(False)
        self._btn_post.clicked.connect(self._post)
        sub_lay.addWidget(self._btn_post)
        # AI の誤字チェック（設定［AI］で使う時だけ出す。本文だけを Gemini に送る）。
        # 入れておくと、投稿する時にまず調べ、直す所があれば投稿を止めて結果を見せる
        self._chk_typo = QCheckBox("誤字チェック(AI)")
        self._chk_typo.setToolTip("入れておくと、投稿する前にコメントの誤字・脱字を Gemini に調べてもらいます。\n"
                                  "直す所が無ければそのまま投稿し、あれば投稿を止めて結果を見せます\n"
                                  "（本文だけを送ります。直すかどうかは結果を見て決められます）。")
        self._chk_typo.setChecked(bool(getattr(settings, "post_typo_check", False)))
        self._chk_typo.toggled.connect(self._on_typo_toggled)
        self._chk_typo.setVisible(bool(getattr(settings, "ai_summary_enabled", False)))
        sub_lay.addWidget(self._chk_typo)
        sub_lay.addStretch()
        form.addRow("題名", sub_lay)
        self._aimg_adjust_fields(is_new_thread, form)
        lay.addLayout(form)

        # ── コメント / 手書き エリア（左サイドバー + QStackedWidget）──────
        from PySide6.QtWidgets import QStackedWidget
        comment_area = QWidget()
        ca_lay = QHBoxLayout(comment_area)
        ca_lay.setContentsMargins(0, 0, 0, 0)
        ca_lay.setSpacing(0)

        self._side_bar = _VertSideBar(["コメント", "手書き"])
        self._side_bar.currentChanged.connect(self._on_comment_tab_changed)

        self._content_stack = QStackedWidget()

        # コメントページ
        self._comment = _CommentEdit(self)
        self._comment.setStyleSheet("font-size: 16px;")
        self._comment.setPlaceholderText("コメントを入力…")
        if quote_text:
            self._comment.setPlainText(quote_text)
            cur = self._comment.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            self._comment.setTextCursor(cur)
        self._content_stack.addWidget(self._comment)

        # 手書きページ
        self._tegaki_view = self._build_tegaki_tab()
        self._content_stack.addWidget(self._tegaki_view)

        ca_lay.addWidget(self._side_bar)
        ca_lay.addWidget(self._content_stack, 1)
        lay.addWidget(comment_area, 1)

        # 初期フォーカスはコメント欄
        QTimer.singleShot(0, self._comment.setFocus)

        # ── 添付File行（コメントとプレビューの間）────────────────────────
        img_w = QWidget()
        img_lay = QHBoxLayout(img_w)
        img_lay.setContentsMargins(0, 2, 0, 2)
        self._img_label = QLabel("添付File")
        img_lay.addWidget(self._img_label)
        self._img_edit = QLineEdit()
        self._img_edit.setPlaceholderText("画像ファイルのパス / 画像のURL (任意・直接入力可)")
        self._img_edit.setToolTip(
            "ファイルのパス、または画像のURLを直接入力できます。\n"
            "Enter またはフォーカスを外すと、存在するファイルをプレビューに表示します。\n"
            "http(s) のURLなら、その画像を取ってきて添付します"
            "（画像のドラッグ＆ドロップでも同じです）。")
        # レスに画像を添付できない板（img板など）は、描いてから弾かれると
        # 分かりにくいので最初から知らせておく。うｐろだ経由なら貼れる。
        if self._resto and not getattr(board, "can_upload_res", True):
            self._img_label.setText("添付File（ファイル不可）")
            self._img_label.setStyleSheet("color:#a00;")
            self._img_edit.setPlaceholderText(
                "この板はファイルを添付できません（手書きは可・「うｐする」でも貼れます）")
            _nt = ("この板の返信フォームには画像の添付欄がありません。\n"
                   "ファイルは添付しても捨てられるため、投稿時に止めます。\n"
                   "手書きはお絵かき機能として送るのでそのまま貼れます。\n"
                   "ファイルは「うｐする」でうｐろだへ上げれば本文に貼れます。")
            self._img_label.setToolTip(_nt)
            self._img_edit.setToolTip(_nt)
        # 直接入力対応: 入力確定（Enter / フォーカスアウト）でパスを反映
        self._img_edit.editingFinished.connect(self._on_img_edit_finished)
        img_lay.addWidget(self._img_edit, 1)
        browse_btn = QPushButton("参照…"); browse_btn.setFixedWidth(60)
        browse_btn.clicked.connect(self._browse_image); img_lay.addWidget(browse_btn)
        self._paste_btn = QPushButton("📋貼付"); self._paste_btn.setFixedWidth(60)
        self._paste_btn.setToolTip("クリップボードから画像を貼り付け")
        self._paste_btn.clicked.connect(self._paste_from_clipboard_btn)
        img_lay.addWidget(self._paste_btn)
        self._clear_btn = QPushButton("×解除"); self._clear_btn.setFixedWidth(52)
        self._clear_btn.clicked.connect(self._clear_image)
        self._clear_btn.hide()   # 添付なし時は非表示
        img_lay.addWidget(self._clear_btn)
        # うｐろだ（あぷ小→入らなければあぷ）へアップロードして本文へ貼る
        self._up_btn = QToolButton()
        self._up_btn.setText("うｐする")
        self._up_btn.setToolTip(
            "添付ファイルをふたばのうｐろだへアップロードします。\n"
            "あぷ小(3MB)に収まればあぷ小、超えていればあぷ(10MB)を自動で選びます。\n"
            "成功するとファイル名を本文に貼り付けます。")
        self._up_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        _up_menu = QMenu(self._up_btn)
        _up_menu.addAction("添付をアップロード（自動選択）",
                           lambda: self._upload_to_uploader("auto"))
        _up_menu.addAction("あぷ小に上げる", lambda: self._upload_to_uploader("up2"))
        _up_menu.addAction("あぷに上げる",   lambda: self._upload_to_uploader("up"))
        _up_menu.addSeparator()
        _up_menu.addAction("ファイルを選んで上げる…（複数可）",
                           lambda: self._upload_to_uploader("auto", browse=True))
        _up_menu.addAction("あぷ小に複数上げる…",
                           lambda: self._upload_to_uploader("up2", browse=True))
        _up_menu.addAction("あぷに複数上げる…",
                           lambda: self._upload_to_uploader("up", browse=True))
        _up_menu.addSeparator()
        _up_menu.addAction("アップロード履歴／削除…", self._open_upload_history)
        # QMenu は項目名ぴったりの幅になり窮屈なので、一番長い項目を基準にゆとりを持たせる。
        # 固定pxにするとフォントサイズ・DPIで足りなくなるため実測から出す。
        from PySide6.QtGui import QFontMetrics as _QFM
        _fm = _QFM(_up_menu.font())
        _w = max((_fm.horizontalAdvance(a.text()) for a in _up_menu.actions()
                  if a.text()), default=0)
        _up_menu.setMinimumWidth(_w + 110)
        self._up_btn.setMenu(_up_menu)
        self._up_btn.clicked.connect(lambda: self._upload_to_uploader("auto"))
        img_lay.addWidget(self._up_btn)
        # 添付サイズ / 板の上限表示（超過時は赤字＋⚠）
        self._size_lbl = QLabel()
        self._size_lbl.setToolTip("添付ファイルのサイズと板の上限。上限を超えると投稿できません。")
        img_lay.addWidget(self._size_lbl)
        self._update_size_label()
        # 貼付け形式・品質を同じ行に配置（クリップボード貼付け時のみ表示＝①）
        self._lbl_clip_fmt = QLabel("  貼付け形式:")
        img_lay.addWidget(self._lbl_clip_fmt)
        self._clip_fmt = QComboBox()
        self._clip_fmt.addItems(["jpg", "png"])
        # ② リストの文字色: jpg=赤 / png=緑
        self._clip_fmt.setItemData(0, QColor(_CLIP_FMT_COLOR["jpg"]),
                                   Qt.ItemDataRole.ForegroundRole)
        self._clip_fmt.setItemData(1, QColor(_CLIP_FMT_COLOR["png"]),
                                   Qt.ItemDataRole.ForegroundRole)
        # 表示部の色をスタイルシートで付けている（_update_clip_ui）と、Fusion では
        # 一覧の項目までその色で描かれ、jpg/png の色分けが消えてしまう。
        # 項目ごとの色を見て描く QStyledItemDelegate に戻して色分けを保つ。
        self._clip_fmt.setItemDelegate(QStyledItemDelegate(self._clip_fmt))
        self._clip_fmt.setCurrentText(getattr(settings, "post_img_format", "jpg"))
        self._clip_fmt.setFixedWidth(60)
        self._clip_fmt.currentTextChanged.connect(self._on_fmt_changed)
        img_lay.addWidget(self._clip_fmt)
        self._lbl_quality = QLabel("  品質:")
        self._spin_quality = QSpinBox()
        self._spin_quality.setRange(1, 100)
        self._spin_quality.setValue(getattr(settings, "post_img_quality", 80))
        self._spin_quality.setSuffix(" %")
        self._spin_quality.setFixedWidth(68)
        img_lay.addWidget(self._lbl_quality)
        img_lay.addWidget(self._spin_quality)
        # ③ 添付JPEGにEXIF埋め込みサムネがある時だけ表示（既定OFF・状態を記憶）
        self._has_embedded_thumb = False
        self._chk_strip_thumb = QCheckBox("埋め込みサムネを削除")
        self._chk_strip_thumb.setToolTip(
            "JPEGのEXIF埋め込みサムネイルを投稿前に削除します。\n"
            "編集前の画像がサムネとして残るのを防ぎます（本画像・向き情報は保持）。")
        self._chk_strip_thumb.setChecked(getattr(settings, "post_strip_jpeg_thumbnail", False))
        self._chk_strip_thumb.setVisible(False)
        self._chk_strip_thumb.toggled.connect(self._on_strip_thumb_toggled)
        img_lay.addWidget(self._chk_strip_thumb)
        img_lay.addStretch()
        self._spin_quality.valueChanged.connect(self._regenerate_clip_image)
        self._clip_fmt.currentTextChanged.connect(self._regenerate_clip_image)
        self._update_clip_ui()   # 初期はクリップボード画像なし → 形式/品質を隠す

        # ── プレビュー ────────────────────────────────────────────────────
        from PySide6.QtWidgets import QSplitter
        self._preview_lbl = _ScaledPreviewLabel()
        self._preview_lbl.setText("Ctrl+V でクリップボード画像を貼付けするとここにプレビューが表示されます")
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_lbl.setStyleSheet(
            f"background:{_TM.ui('panel_bg2','#2a2a2a')};color:{_TM.ui('text_muted','#888')};border:1px solid {_TM.ui('panel_border','#444')};"
            "border-radius:4px;font-size:9pt;padding:8px;")
        self._preview_lbl.setMinimumHeight(40)
        self._preview_lbl.clicked.connect(self._open_sample_window)

        # ── フォルダビューアパネル（プレビュー右側）────────────────────────
        self._folder_panel = _FolderViewerPanel(settings, self)
        self._folder_panel.setMinimumWidth(80)

        # プレビュー + フォルダパネルを横並び Splitter で包む
        self._preview_folder_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._preview_folder_splitter.addWidget(self._preview_lbl)
        self._preview_folder_splitter.addWidget(self._folder_panel)
        self._preview_folder_splitter.setStretchFactor(0, 3)
        self._preview_folder_splitter.setStretchFactor(1, 1)
        self._preview_folder_splitter.setSizes([300, 150])
        # splitter サイズ変更時にフォルダボタン幅を動的更新
        self._preview_folder_splitter.splitterMoved.connect(
            lambda pos, idx: self._folder_panel._update_btn_width())
        # 保存済み位置を復元
        _sp2_hex = getattr(settings, "post_dialog_splitter2", "")
        if _sp2_hex:
            from PySide6.QtCore import QByteArray
            self._preview_folder_splitter.restoreState(
                QByteArray.fromHex(_sp2_hex.encode()))

        preview_row = self._preview_folder_splitter

        # コメント + 添付File行 + プレビューを縦3段の Splitter で包む
        # コメントエリアと添付Fileをまとめた上段ウィジェットを作る
        upper_w = QWidget()
        upper_lay = QVBoxLayout(upper_w)
        upper_lay.setContentsMargins(0, 0, 0, 0)
        upper_lay.setSpacing(0)
        upper_lay.addWidget(comment_area, 1)
        upper_lay.addWidget(img_w)

        _splitter = QSplitter(Qt.Orientation.Vertical)
        _splitter.addWidget(upper_w)
        _splitter.addWidget(preview_row)
        _splitter.setStretchFactor(0, 3)
        _splitter.setStretchFactor(1, 1)
        _splitter.setSizes([260, 100])
        # lay から comment_area を取り出して splitter に差し替え
        idx = lay.indexOf(comment_area)
        lay.removeWidget(comment_area)
        lay.insertWidget(idx, _splitter, 1)
        self._preview_splitter = _splitter
        # 保存済み分割位置を復元
        _sp_hex = getattr(settings, "post_dialog_splitter", "")
        if _sp_hex:
            from PySide6.QtCore import QByteArray
            _splitter.restoreState(QByteArray.fromHex(_sp_hex.encode()))



        # 書き込みルール（スレッドを一度開いた後は板情報に格納済み）
        rules_html = getattr(board, 'board_rules_html', '')
        rules_txt  = getattr(board, 'board_rules_text', '')
        if rules_html or rules_txt:
            from PySide6.QtWidgets import QTextBrowser
            from PySide6.QtGui import QDesktopServices
            import re as _re

            # 保存された開閉状態を読み込む（デフォルトは閉じ）
            _rules_key   = getattr(board, 'url', '') or ''
            _rules_open  = settings.post_rules_open.get(_rules_key, False)

            # ── トグルボタン ──────────────────────────────────────────────
            toggle_btn = QPushButton("▶ 板の注意事項" if not _rules_open else "▼ 板の注意事項")
            toggle_btn.setCheckable(True)
            toggle_btn.setChecked(_rules_open)
            self._rules_toggle_btn = toggle_btn
            toggle_btn.setStyleSheet(
                "QPushButton{background:#222;color:#aaa;border:none;"
                "text-align:left;padding:2px 6px;font-size:8pt;}"
                "QPushButton:hover{color:#fff;}")
            toggle_btn.setFlat(True)
            lay.addWidget(toggle_btn)

            # ── ルール本文 ────────────────────────────────────────────────
            rules = QTextBrowser()
            self._rules_widget = rules
            rules.setReadOnly(True)
            rules.setOpenLinks(False)   # anchorClicked で手動処理

            # board.base_url = "https://may.2chan.net/b/"
            # board.url      = "https://may.2chan.net/b/futaba.htm"
            _base = getattr(board, 'base_url', None) or ''
            # origin = "https://may.2chan.net"
            _origin = _base.rstrip('/').rsplit('/', 1)[0] if _base else ''

            def _to_abs(href: str) -> str:
                """相対URLを絶対URLに補完"""
                if href.startswith(('http://', 'https://')):
                    return href
                if href.startswith('//'):
                    return 'https:' + href
                if href.startswith('/'):
                    return _origin + href   # /b/futaba.php?... → https://may.2chan.net/b/futaba.php?...
                return _base + href         # 相対パス → base_url + href

            def _open_link(url):
                s = _to_abs(url.toString())
                from PySide6.QtCore import QUrl
                QDesktopServices.openUrl(QUrl(s))

            rules.anchorClicked.connect(_open_link)

            # HTML優先（リンクを保持）、なければプレーンテキスト
            if rules_html:
                # href の全パターンを絶対URLに補完
                def _fix_href(m):
                    return f'href="{_to_abs(m.group(1))}"'
                fixed_html = _re.sub(r'href="([^"]*)"', _fix_href, rules_html)
                styled = (
                    "<style>"
                    "body{background:#000;color:#fff;font-size:8pt;margin:0;padding:0;}"
                    "a{color:#88ccff;}"
                    "li{margin:1px 0;list-style:none;}"
                    "ul{margin:0;padding:2px 4px;}"
                    "</style>"
                    + fixed_html
                )
                rules.setHtml(styled)
            else:
                rules.setPlainText(rules_txt)

            rules.setStyleSheet(
                "QTextBrowser{background:#000;color:#fff;font-size:8pt;"
                "border:none;padding:4px 6px;}")
            rules.setFixedHeight(90)
            rules.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            # デフォルト状態を反映（閉じ or 開き）
            rules.setVisible(_rules_open)
            lay.addWidget(rules)

            # トグル接続（状態を settings に保存）
            def _on_toggle(checked, _key=_rules_key):
                rules.setVisible(checked)
                toggle_btn.setText("▼ 板の注意事項" if checked else "▶ 板の注意事項")
                settings.post_rules_open[_key] = checked
                settings.save()
            toggle_btn.toggled.connect(_on_toggle)

        # ── 削除キー行 ────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.addWidget(QLabel("削除キー:"))
        self._key = QLineEdit(getattr(settings, "delete_key", ""))
        self._key.setEchoMode(QLineEdit.EchoMode.Password)
        self._key.setFixedWidth(120)
        btn_row.addWidget(self._key)
        btn_row.addWidget(QLabel("（削除用 64字まで）" if self._is_aimg_board()
                                 else "（削除用 英数字で8字以内）"))
        btn_row.addStretch()
        if not is_new_thread:
            self._chk_scroll_bottom = QCheckBox("投稿後に最下部へ")
            self._chk_scroll_bottom.setToolTip("投稿成功後にスレッドの最下部へスクロールする")
            self._chk_scroll_bottom.setChecked(getattr(settings, 'scroll_after_post', True))
            # 切り替えた時点で覚える。投稿が成功した時だけ保存していたため、
            # 変えて閉じたり投稿しなかった場合に元へ戻っていた。
            self._chk_scroll_bottom.toggled.connect(self._on_scroll_bottom_toggled)
            btn_row.addWidget(self._chk_scroll_bottom)
        lay.addLayout(btn_row)

    def _on_scroll_bottom_toggled(self, on: bool):
        """「投稿後に最下部へ」を切り替えたら即保存する"""
        self._settings.scroll_after_post = bool(on)
        try:
            self._settings.save()
        except Exception as e:
            print(f"[PostDialog] 投稿後スクロール設定の保存に失敗: {e}")

    # ── 手書きjsタブ ────────────────────────────────────────────────────────
    def _build_tegaki_tab(self) -> QWidget:
        """手書きjs入力エリア（HTML5 Canvas）"""
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebEngineCore import QWebEngineProfile
        from PySide6.QtWebChannel import QWebChannel
        import json as _json
        _BG = TEGAKI_BG
        # 保存済み状態を復元（無ければ既定値）。ペン/消しゴムは色・太さを個別に保持。
        _st = dict(TEGAKI_DEFAULTS)
        _saved = getattr(self._settings, "tegaki_state", None)
        if isinstance(_saved, dict):
            _st.update({k: v for k, v in _saved.items() if k in TEGAKI_DEFAULTS})
        _W, _H = int(_st["w"]), int(_st["h"])
        # JS 側の初期状態・初期化ボタン用にそのまま埋め込む
        _st_json  = _json.dumps(_st,              ensure_ascii=False)
        _def_json = _json.dumps(TEGAKI_DEFAULTS,  ensure_ascii=False)
        # file://・about:blank から qrc: は読めないため qwebchannel.js をインライン化
        _qwc = ""
        _f = QFile(":/qtwebchannel/qwebchannel.js")
        if _f.open(QIODevice.OpenModeFlag.ReadOnly):
            _qwc = bytes(_f.readAll()).decode("utf-8", errors="replace")
            _f.close()
        else:
            print("[Tegaki] WARNING: qwebchannel.js not found in qrc (状態は保存されません)")
        _html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
  html,body{{margin:0;padding:0;width:100%;height:100%;background:#d0d0d0;
             display:flex;flex-direction:column;overflow:hidden;}}
  #toolbar{{padding:3px 6px;background:#f0f0f0;border-bottom:1px solid #ccc;
            display:flex;gap:4px;align-items:center;flex-wrap:wrap;flex-shrink:0;}}
  #toolbar button{{padding:2px 7px;font-size:11px;cursor:pointer;border:1px solid #aaa;
                   background:#e8e8e8;border-radius:3px;}}
  #toolbar button.active{{background:#b0c8e8;border-color:#5588cc;font-weight:bold;}}
  #toolbar input[type=color]{{width:30px;height:22px;padding:0;border:1px solid #888;cursor:pointer;}}
  #toolbar input[type=range]{{width:64px;vertical-align:middle;}}
  #toolbar select{{font-size:11px;padding:1px 2px;}}
  #toolbar span.lbl{{font-size:11px;}}
  #canvas-wrap{{flex:1;overflow:auto;display:flex;justify-content:center;align-items:center;
                padding:8px;box-sizing:border-box;}}
  #canvas-scaler{{display:inline-flex;justify-content:center;align-items:center;
                  transform-origin:center center;}}
  #canvas{{display:block;border:1px solid #aaa;}}
</style></head><body>
<div id="toolbar">
  <button id="btn_pen"    onclick="setTool('pen')"   class="active">✏️ペン</button>
  <button id="btn_eraser" onclick="setTool('eraser')">🧹消しゴム</button>
  <input type="color" id="color" value="{_st['pen_color']}" title="色（ペン/消しゴムで別々に記憶）">
  <span class="lbl">背景:</span>
  <input type="color" id="bgcolor" value="{_st['bg_color']}"
         title="紙の色。クリアや大きさ変更の後もこの色になり、次に開いた時も残ります">
  <span class="lbl">太さ:</span>
  <input type="range" id="size" min="1" max="30" value="{_st['pen_size']}" oninput="syncSize()">
  <span id="size-label" style="font-size:11px;min-width:18px;text-align:right;">{_st['pen_size']}</span>
  <span class="lbl" style="margin-left:4px;">手ブレ補正:</span>
  <input type="range" id="smooth" min="0" max="12" value="{_st['smooth']}" step="1" title="手ブレ補正（平均点数）">
  <span id="smooth-label" style="font-size:11px;min-width:14px;">{_st['smooth']}</span>
  <span class="lbl" style="margin-left:4px;">ペン先:</span>
  <select id="cursor-sel" onchange="updateCursor();saveState();">
    <option value="cross_thick">十字(太)</option>
    <option value="cross_thin">十字(細)</option>
    <option value="dot">・</option>
    <option value="none">無し</option>
  </select>
  <button onclick="undo()">↩元に戻す</button>
  <button onclick="redo()">↪やり直す</button>
  <button onclick="flipCanvas()">↔反転</button>
  <button onclick="clearCanvas()">🗑クリア</button>
  <span class="lbl" style="margin-left:4px;">W:</span>
  <input type="number" id="cw" value="{_W}" min="1" max="2000" style="width:44px;font-size:11px;">
  <span class="lbl">H:</span>
  <input type="number" id="ch" value="{_H}" min="1" max="2000" style="width:44px;font-size:11px;">
  <button onclick="resizeCanvas()">適用</button>
  <button onclick="zoom(-0.25)">🔍−</button>
  <span id="zoom-label" style="font-size:11px;min-width:34px;text-align:center;">100%</span>
  <button onclick="zoom(+0.25)">🔍＋</button>
  <button onclick="resetAll()" title="色・太さ・手ブレ補正・ペン先・W/H を初期値に戻す（絵は消えません）">⟲初期化</button>
</div>
<div id="canvas-wrap">
  <div id="canvas-scaler">
    <canvas id="canvas" width="{_W}" height="{_H}"></canvas>
  </div>
</div>
<script>{_qwc}</script>
<script>
const canvas  = document.getElementById('canvas');
const scaler  = document.getElementById('canvas-scaler');
const wrap    = document.getElementById('canvas-wrap');
const ctx     = canvas.getContext('2d');
const DEFAULTS = {_def_json};
const INIT     = {_st_json};
let   BG      = INIT.bg_color || '{_BG}';   // 紙の色。背景ピッカーで変わる
let tool='pen', drawing=false;
let history=[], future=[];
let scale=1.0;
let rawBuf=[], smX=0, smY=0;

// ── ペン/消しゴムの色・太さを別々に保持（太さスライダー・色パレットは共用） ──
// 消しゴムは「消す」のではなく背景色を上塗りするペンとして扱うため、
// eraser も色を持つ（既定はキャンバス背景色）。
let S = {{
  pen:    {{ color: INIT.pen_color,    size: INIT.pen_size    }},
  eraser: {{ color: INIT.eraser_color, size: INIT.eraser_size }}
}};

// ── Python への状態保存ブリッジ ──
let bridge=null;
if (typeof QWebChannel !== 'undefined' && typeof qt !== 'undefined' && qt.webChannelTransport) {{
  new QWebChannel(qt.webChannelTransport, function(ch){{ bridge = ch.objects.tegaki; }});
}}
// 現在の色・太さスライダーの値を、いま選択中のツールへ退避する
function stash(){{
  S[tool].color = document.getElementById('color').value;
  S[tool].size  = +document.getElementById('size').value;
}}
// 変更のたびに呼ぶ。ディスク書き込みは Python 側でデバウンスされる。
function saveState(){{
  stash();
  if(!bridge) return;
  bridge.saveState(JSON.stringify({{
    pen_color:    S.pen.color,    pen_size:    S.pen.size,
    eraser_color: S.eraser.color, eraser_size: S.eraser.size,
    bg_color:     BG,
    smooth: +document.getElementById('smooth').value,
    cursor:  document.getElementById('cursor-sel').value,
    w: canvas.width, h: canvas.height
  }}));
}}

function fillBg(){{
  ctx.fillStyle=BG;
  ctx.fillRect(0,0,canvas.width,canvas.height);
}}
fillBg();

// ── 紙の色 ──────────────────────────────────────────────────────────────
// 以前は定数で固定していたため、暗い紙に明るいペンで描きたい時は、開くたび・
// クリアするたびに手で塗り直すしかなかった。消しゴムの色を変えても、紙そのもの
// （起動時・クリア・大きさ変更で塗られる色）は変わらないため代わりにならない。
function hexRgb(h){{
  h=String(h||'').replace('#','');
  if(h.length===3) h=h[0]+h[0]+h[1]+h[1]+h[2]+h[2];
  const n=parseInt(h,16);
  return isNaN(n) ? null : [(n>>16)&255,(n>>8)&255,n&255];
}}
// 今ある絵はそのままに、地の色だけ入れ替える。線の画素には触らないので
// 描いたものは残る（線のふちのぼかしは元の色のまま残る）。
function repaintBg(prev,next){{
  const a=hexRgb(prev), b=hexRgb(next);
  if(!a||!b) return;
  let im;
  try{{ im=ctx.getImageData(0,0,canvas.width,canvas.height); }}catch(e){{ return; }}
  const d=im.data;
  for(let i=0;i<d.length;i+=4){{
    if(d[i]===a[0]&&d[i+1]===a[1]&&d[i+2]===a[2]){{
      d[i]=b[0]; d[i+1]=b[1]; d[i+2]=b[2];
    }}
  }}
  ctx.putImageData(im,0,0);
}}
function setBg(next){{
  next=String(next||'').trim();
  if(!next) return;
  const prev=BG;
  if(next.toLowerCase()===String(prev).toLowerCase()) return;
  // 変えた瞬間に何も起きないと効いたのか分からないので、その場で塗り替える。
  // ↩元に戻す で戻せるよう、先に控えておく。
  saveSnap();
  repaintBg(prev,next);
  // 消しゴムが紙と同じ色だったなら一緒に付いていく。
  // ずれると消したつもりが前の紙の色で塗られて残る。
  if(String(S.eraser.color).toLowerCase()===String(prev).toLowerCase()){{
    S.eraser.color=next;
    if(tool==='eraser') document.getElementById('color').value=next;
  }}
  BG=next;
  document.getElementById('bgcolor').value=next;
  saveState();
}}
document.getElementById('bgcolor').addEventListener('input',function(){{
  setBg(this.value);
}});

function syncSize(){{
  document.getElementById('size-label').textContent=
    document.getElementById('size').value;
  updateCursor();
}}
document.getElementById('size').addEventListener('input',function(){{
  S[tool].size=+this.value; saveState();
}});
document.getElementById('color').addEventListener('input',function(){{
  S[tool].color=this.value; saveState();
}});
document.getElementById('smooth').addEventListener('input',function(){{
  document.getElementById('smooth-label').textContent=this.value;
  saveState();
}});

// ── 全設定を初期値へ戻す（絵は消さない） ──
function resetAll(){{
  // 紙の色を先に戻す（消しゴムが紙に付いていく判定は、戻す前の色で見るため）
  setBg(DEFAULTS.bg_color);
  S.pen    = {{ color: DEFAULTS.pen_color,    size: DEFAULTS.pen_size    }};
  S.eraser = {{ color: DEFAULTS.eraser_color, size: DEFAULTS.eraser_size }};
  document.getElementById('smooth').value = DEFAULTS.smooth;
  document.getElementById('smooth-label').textContent = DEFAULTS.smooth;
  document.getElementById('cursor-sel').value = DEFAULTS.cursor;
  document.getElementById('cw').value = DEFAULTS.w;
  document.getElementById('ch').value = DEFAULTS.h;
  document.getElementById('color').value = S[tool].color;
  document.getElementById('size').value  = S[tool].size;
  syncSize();
  resizeCanvas();   // W/H を実際に適用（描画内容は保持され、saveState も走る）
}}

// ── ペン先カーソル ──
function makeCursorSvg(type, sz){{
  let w,h,svg;
  if(type==='dot'){{
    // ペンの太さに合わせた丸
    const r=Math.max(Math.round(sz/2),2);
    w=r*2+2; h=r*2+2;
    const cx=r+1,cy=r+1;
    svg='<svg xmlns="http://www.w3.org/2000/svg" width="'+w+'" height="'+h+'">'
      +'<circle cx="'+cx+'" cy="'+cy+'" r="'+r+'" fill="none" stroke="#000" stroke-width="1.5"/>'
      +'<circle cx="'+cx+'" cy="'+cy+'" r="'+r+'" fill="none" stroke="#fff" stroke-width="0.6" stroke-dasharray="2,2"/>'
      +'</svg>';
    return 'url("data:image/svg+xml,'+encodeURIComponent(svg)+'") '+cx+' '+cy+', crosshair';
  }} else if(type==='cross_thick'){{
    w=21; h=21; const c=10;
    svg='<svg xmlns="http://www.w3.org/2000/svg" width="21" height="21">'
      +'<line x1="'+c+'" y1="0" x2="'+c+'" y2="21" stroke="#fff" stroke-width="3"/>'
      +'<line x1="0" y1="'+c+'" x2="21" y2="'+c+'" stroke="#fff" stroke-width="3"/>'
      +'<line x1="'+c+'" y1="0" x2="'+c+'" y2="21" stroke="#000" stroke-width="1.5"/>'
      +'<line x1="0" y1="'+c+'" x2="21" y2="'+c+'" stroke="#000" stroke-width="1.5"/>'
      +'</svg>';
    return 'url("data:image/svg+xml,'+encodeURIComponent(svg)+'") '+c+' '+c+', crosshair';
  }} else if(type==='cross_thin'){{
    w=15; h=15; const c=7;
    svg='<svg xmlns="http://www.w3.org/2000/svg" width="15" height="15">'
      +'<line x1="'+c+'" y1="0" x2="'+c+'" y2="15" stroke="#fff" stroke-width="2"/>'
      +'<line x1="0" y1="'+c+'" x2="15" y2="'+c+'" stroke="#fff" stroke-width="2"/>'
      +'<line x1="'+c+'" y1="0" x2="'+c+'" y2="15" stroke="#000" stroke-width="1"/>'
      +'<line x1="0" y1="'+c+'" x2="15" y2="'+c+'" stroke="#000" stroke-width="1"/>'
      +'</svg>';
    return 'url("data:image/svg+xml,'+encodeURIComponent(svg)+'") '+c+' '+c+', crosshair';
  }} else {{
    return 'default';
  }}
}}

function updateCursor(){{
  const type=document.getElementById('cursor-sel').value;
  const sz=+document.getElementById('size').value;
  canvas.style.cursor=makeCursorSvg(type,sz);
}}
// 保存済みのペン先を復元してからカーソルを作る
document.getElementById('cursor-sel').value = INIT.cursor;
updateCursor();

// ── ツール選択（色・太さをツールごとに入れ替える） ──
function setTool(t){{
  if(t!==tool){{
    stash();                                        // 現ツールの値を退避
    tool=t;
    document.getElementById('color').value = S[t].color;   // 新ツールの値をUIへ
    document.getElementById('size').value  = S[t].size;
    syncSize();                                     // ラベル＋カーソル更新
  }}
  document.getElementById('btn_pen').classList.toggle('active', t==='pen');
  document.getElementById('btn_eraser').classList.toggle('active', t==='eraser');
  saveState();
}}

// ── ズーム（常に中央） ──
function zoom(delta){{
  scale=Math.max(0.25,Math.min(4.0, Math.round((scale+delta)*100)/100));
  scaler.style.transform='scale('+scale+')';
  scaler.style.width =(canvas.width *scale)+'px';
  scaler.style.height=(canvas.height*scale)+'px';
  document.getElementById('zoom-label').textContent=Math.round(scale*100)+'%';
}}

// ── キャンバスリサイズ ──
function resizeCanvas(){{
  const nw=parseInt(document.getElementById('cw').value)||{_W};
  const nh=parseInt(document.getElementById('ch').value)||{_H};
  const tmp=document.createElement('canvas');
  tmp.width=canvas.width; tmp.height=canvas.height;
  tmp.getContext('2d').drawImage(canvas,0,0);
  canvas.width=nw; canvas.height=nh;
  fillBg();
  ctx.drawImage(tmp,0,0);
  history=[]; future=[];
  zoom(0);
  saveState();   // 適用したW/Hを永続化
}}

// ── 反転 ──
function flipCanvas(){{
  saveSnap();
  const tmp=document.createElement('canvas');
  tmp.width=canvas.width; tmp.height=canvas.height;
  const tc=tmp.getContext('2d');
  tc.translate(canvas.width,0); tc.scale(-1,1);
  tc.drawImage(canvas,0,0);
  ctx.drawImage(tmp,0,0);
}}

// ── 座標変換 ──
function getPos(e){{
  const r=canvas.getBoundingClientRect();
  return[(e.clientX-r.left)/scale,(e.clientY-r.top)/scale];
}}

// ── ポインタキャプチャで範囲外描画 ──
canvas.addEventListener('pointerdown', start);
window.addEventListener('pointermove', move);
window.addEventListener('pointerup',   end);
canvas.addEventListener('touchstart',  startT, {{passive:false}});
window.addEventListener('touchmove',   moveT,  {{passive:false}});
window.addEventListener('touchend',    end);

function saveSnap(){{
  history.push(ctx.getImageData(0,0,canvas.width,canvas.height));
  future=[];
  if(history.length>50) history.shift();
}}

// 消しゴムも「上に色を塗る」ペンとして扱う（既定色が背景色なので消えたように見える）
function getColor(){{ return document.getElementById('color').value; }}
function getSize() {{ return +document.getElementById('size').value; }}

function start(e){{
  e.preventDefault();
  canvas.setPointerCapture(e.pointerId);
  drawing=true;
  saveSnap();
  const[x,y]=getPos(e);
  rawBuf=[{{x,y}}];
  smX=x; smY=y;
  ctx.beginPath(); ctx.moveTo(x,y);
  ctx.strokeStyle=getColor(); ctx.lineWidth=getSize(); ctx.lineCap='round'; ctx.lineJoin='round';
}}

function move(e){{
  if(!drawing)return;
  const[rx,ry]=getPos(e);
  const smooth=+document.getElementById('smooth').value;
  rawBuf.push({{x:rx,y:ry}});
  let ax=rx,ay=ry;
  if(smooth>0){{
    const n=Math.min(smooth+1,rawBuf.length);
    ax=0; ay=0;
    for(let i=rawBuf.length-n;i<rawBuf.length;i++){{ax+=rawBuf[i].x;ay+=rawBuf[i].y;}}
    ax/=n; ay/=n;
  }}
  ctx.lineTo(ax,ay); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(ax,ay);
  ctx.strokeStyle=getColor(); ctx.lineWidth=getSize(); ctx.lineCap='round'; ctx.lineJoin='round';
  smX=ax; smY=ay;
  if(rawBuf.length>200) rawBuf=rawBuf.slice(-100);
}}

function end(){{
  if(!drawing)return;
  drawing=false;
  rawBuf=[];
}}

function startT(e){{e.preventDefault();start(e.touches[0]);}}
function moveT(e){{e.preventDefault();move(e.touches[0]);}}

function undo(){{
  if(!history.length)return;
  future.push(ctx.getImageData(0,0,canvas.width,canvas.height));
  ctx.putImageData(history.pop(),0,0);
}}
function redo(){{
  if(!future.length)return;
  history.push(ctx.getImageData(0,0,canvas.width,canvas.height));
  ctx.putImageData(future.pop(),0,0);
}}
function clearCanvas(){{saveSnap();fillBg();}}

// ── キーボードショートカット ──
document.addEventListener('keydown',function(e){{
  if(e.ctrlKey||e.metaKey){{
    if(e.key==='z'||e.key==='Z'){{
      if(e.shiftKey){{redo();}} else {{undo();}}
      e.preventDefault();
    }} else if(e.key==='y'||e.key==='Y'){{
      redo(); e.preventDefault();
    }}
  }}
}});
</script></body></html>"""

        self._tegaki_profile = QWebEngineProfile(self)  # off-the-record
        from PySide6.QtWebEngineCore import QWebEnginePage
        self._tegaki_page = QWebEnginePage(self._tegaki_profile, self)
        page = self._tegaki_page
        # 状態保存ブリッジ。setHtml より先に付けないと qt.webChannelTransport が
        # ページ読み込み時に存在せず、JS 側の bridge が null のままになる。
        self._tegaki_bridge  = _TegakiBridge(self._settings, self)
        self._tegaki_channel = QWebChannel(page)
        self._tegaki_channel.registerObject("tegaki", self._tegaki_bridge)
        page.setWebChannel(self._tegaki_channel)
        # 手書きのレンダラーが落ちた時はログにだけ書く（描きかけは戻せないので、
        # 勝手に読み直さない）
        try:
            from futaba2b_app_qt import _RendererWatch
            self._tegaki_renderer_watch = _RendererWatch(self, page, lambda: "手書き")
        except Exception:
            pass
        w = QWebEngineView(page, self)
        w.setHtml(_html)
        return w

    def _on_comment_tab_changed(self, idx: int):
        """サイドバータブ切り替え → コンテンツスタックを切り替え"""
        prev_idx = self._content_stack.currentIndex()
        self._content_stack.setCurrentIndex(idx)
        if idx == 1:
            # コメント→手書きに切り替えた時、手書き由来の_img_pathをクリア（再編集対応）
            if self._img_is_tmp and self._img_path and \
                    self._img_edit.text().startswith("[手書き]"):
                self._cleanup_tmp()
                self._img_path = ""
                self._img_is_tmp = False
                self._img_is_tegaki = False
                self._img_edit.clear()
                self._clear_btn.hide()
                self._preview_lbl.clear_preview()
                self._preview_lbl.setText(
                    "Ctrl+V でクリップボード画像を貼付けするとここにプレビューが表示されます")
                self._preview_lbl.setStyleSheet(
                    f"background:{_TM.ui('panel_bg2','#2a2a2a')};color:{_TM.ui('text_muted','#888')};border:1px solid {_TM.ui('panel_border','#444')};"
                    "border-radius:4px;font-size:9pt;padding:8px;")
        if idx == 0:
            QTimer.singleShot(0, self._comment.setFocus)
            # 手書きタブ→コメントタブ切り替え時にcanvasをPNG化して_img_pathにセット
            if prev_idx == 1:
                self._capture_tegaki_to_img()

    def _capture_tegaki_to_img(self, on_done=None):
        """手書きcanvasの内容をPNG一時ファイルにして_img_pathにセットする。
        on_done: 完了後に呼ぶコールバック（省略可）
        """
        if page := getattr(self, "_tegaki_page", None):
            pass
        else:
            if on_done: on_done()
            return
        def _on_dataurl(data_url):
            if not (data_url and data_url.startswith("data:image/png;base64,")):
                if on_done: on_done()
                return
            import base64 as _b64, tempfile as _tf, re as _re, datetime as _dt, sys as _sys
            try:
                raw = _b64.b64decode(data_url[len("data:image/png;base64,"):])
                tf = _tf.NamedTemporaryFile(suffix=".png", delete=False)
                tf.write(raw); tf.close()
                self._cleanup_tmp()
                self._img_path   = tf.name
                self._img_is_tmp = True
                self._img_is_tegaki = True   # 手書き由来（お絵かき送信の対象）
                img_q = QImage()
                if img_q.loadFromData(raw):
                    sz = img_q.width(), img_q.height()
                    self._img_edit.setText(f"[手書き] {sz[0]}x{sz[1]} .png")
                    self._clear_btn.show()
                    pix = QPixmap.fromImage(img_q)
                    self._preview_lbl.set_preview(pix)
                    self._preview_lbl.setStyleSheet(
                        f"background:{_TM.ui('window_bg','#111')};border:1px solid {_TM.ui('input_border','#555')};"
                        "border-radius:4px;padding:4px;")
                # ── logsへ保存 ────────────────────────────────────────
                try:
                    import os as _os
                    _log_dir = getattr(self._settings, "log_save_dir", "").strip()
                    if not _log_dir:
                        _base = _os.path.dirname(_os.path.abspath(_sys.argv[0]))
                        _log_dir = _os.path.join(_base, "logs")
                    _os.makedirs(_log_dir, exist_ok=True)
                    _tpl = getattr(self._settings, "log_filename_template", "{date}/{date}_No.{no}_{title}")
                    _now = _dt.datetime.now()
                    # {board} はログ保存と同じ「二次元裏(may)」表記に揃える
                    _board_name = _re.sub(r'[\\/:*?"<>|]', '',
                        self._board_disp if self._board else "")
                    # {逆NG}/{逆NG:代替文字} を解決（手書き保存は逆NGマッチ無し）
                    def _rv_hw(m):
                        _d = m.group(1)
                        _v = _d if _d is not None else ""
                        return _v.replace("{", "{{").replace("}", "}}")
                    _tpl = _re.sub(r'\{(?:逆NG|revng)(?::([^}]*))?\}', _rv_hw, _tpl)
                    _fname = _tpl.format(
                        no=self._resto or 0, title="", board=_board_name,
                        date=_now.strftime("%Y%m%d"), time=_now.strftime("%H%M%S"),
                        datetime=_now.strftime("%Y%m%d_%H%M%S"),
                    )
                    _fname = _re.sub(r'[\\/:*?"<>|]', '', _fname).strip("_. ")
                    with open(_os.path.join(_log_dir, f"{_fname}.png"), "wb") as _fp:
                        _fp.write(raw)
                except Exception:
                    pass
            except Exception as e:
                QMessageBox.warning(self, "手書き画像エラー",
                                    f"手書き画像の変換に失敗しました:\n{e}")
                if on_done: on_done()
                return
            if on_done: on_done()
        self._tegaki_view.page().runJavaScript(
            "document.getElementById('canvas').toDataURL('image/png');",
            _on_dataurl)

    # ── 形式切り替え ────────────────────────────────────────────────────────
    def _on_fmt_changed(self, fmt=None):
        self._update_clip_ui()

    def _update_clip_ui(self):
        """① 貼付け形式・品質は「クリップボードから貼付けた画像がある時」だけ表示。
        品質は形式が jpg の時のみ。② 形式コンボの現在表示色を jpg=赤 / png=緑 にする。"""
        has_clip = self._clip_image is not None
        self._lbl_clip_fmt.setVisible(has_clip)
        self._clip_fmt.setVisible(has_clip)
        is_jpg = self._clip_fmt.currentText().lower() == "jpg"
        self._lbl_quality.setVisible(has_clip and is_jpg)
        self._spin_quality.setVisible(has_clip and is_jpg)
        # 現在選択の表示色（リストは setItemData、表示部はスタイルシートで色付け）
        self._clip_fmt.setStyleSheet(
            "QComboBox{color:%s;font-weight:bold;}"
            % _CLIP_FMT_COLOR["jpg" if is_jpg else "png"])

    def _on_strip_thumb_toggled(self, on: bool):
        """③ 埋め込みサムネ削除チェックの状態を記憶する。"""
        self._settings.post_strip_jpeg_thumbnail = bool(on)
        try:
            self._settings.save()
        except Exception:
            pass

    def _refresh_thumb_checkbox(self, path):
        """③ 添付が jpg で EXIF 埋め込みサムネがある時だけチェックを表示する。"""
        self._has_embedded_thumb = False
        show = False
        ext = path.rsplit('.', 1)[-1].lower() if '.' in path else ''
        if ext in ('jpg', 'jpeg'):
            try:
                with open(path, 'rb') as f:
                    data = f.read()
                if jpeg_has_embedded_thumbnail(data):
                    self._has_embedded_thumb = True
                    show = True
            except Exception:
                pass
        self._chk_strip_thumb.setVisible(show)

    def _regenerate_clip_image(self, _=None):
        """品質・形式変更時にクリップボード由来の一時ファイルを再生成する。"""
        if self._clip_image is None:
            return
        import tempfile as _tf, os as _os
        fmt     = self._clip_fmt.currentText().lower()
        quality = self._spin_quality.value() if fmt == "jpg" else -1
        try:
            tf = _tf.NamedTemporaryFile(suffix=f".{fmt}", delete=False)
            tmp = tf.name; tf.close()
            ok = self._clip_image.save(tmp, fmt.upper(), quality)
            if not ok:
                _os.unlink(tmp)
                return
        except Exception:
            return
        # 旧一時ファイル削除 → 差し替え
        self._cleanup_tmp()
        self._img_path   = tmp
        self._img_is_tmp = True
        sz = self._clip_image.width(), self._clip_image.height()
        self._img_edit.setText(f"[クリップボード] {sz[0]}x{sz[1]} .{fmt}")
        self._update_size_label()

    # ── クリップボードから貼り付けボタン ─────────────────────────────────────
    def _paste_from_clipboard_btn(self):
        cb = QApplication.clipboard()
        img = cb.image()
        if not img.isNull():
            self._paste_clipboard_image(img)
        else:
            QMessageBox.information(self, "貼り付け", "クリップボードに画像がありません。")

    # ── うｐろだ（あぷ / あぷ小） ──────────────────────────────────────────

    def _upload_to_uploader(self, which: str = "auto", browse: bool = False):
        """ファイルをふたばのうｐろだへ上げ、成功したら本文にファイル名を貼る。
        複数選択可。うｐろだのフォームは1回に1ファイルなので順番に送る。
        送信はワーカースレッドで行い、失敗しても自動再送はしない。"""
        import os
        paths = []
        if browse or not self._img_path:
            start = (os.path.dirname(self._img_path) if self._img_path else
                     (getattr(self._settings, "last_image_save_dir", "") or ""))
            paths, _ = QFileDialog.getOpenFileNames(
                self, "アップロードするファイルを選択（複数可）", start,
                "すべてのファイル (*.*)")
            if not paths:
                return
            _from_attach = False       # 別途選んだファイル → 添付は触らない
        else:
            paths = [self._img_path]
            _from_attach = True        # 添付そのもの → 成功したら外す
        self._upload_files(paths, which, clear_attachment=_from_attach)

    def _upload_files(self, paths: list, which: str = "auto",
                      clear_attachment: bool = False):
        """複数ファイルを順番にアップロードする。
        clear_attachment=True（添付そのものを上げた時）は、成功したら添付を外す。
        同じ画像が「板の添付」と「あぷのリンク」で二重に出るのを防ぐ。"""
        import os, threading
        self._upload_clears_attach = bool(clear_attachment)
        if getattr(self, "_upload_inflight", False):
            return                      # 二重アップロード防止
        _missing = [p for p in paths if not os.path.isfile(p)]
        paths = [p for p in paths if os.path.isfile(p)]
        if _missing:
            QMessageBox.warning(
                self, "うｐろだ",
                "見つからないファイルは除外しました:\n" + "\n".join(_missing[:5]))
        if not paths:
            return
        # 1件ずつ公開うｐろだへ送るので、多い時は一度確認する
        if len(paths) > 5 and QMessageBox.question(
                self, "うｐろだ",
                f"{len(paths)} 件をうｐろだへアップロードします。よろしいですか？"
                ) != QMessageBox.StandardButton.Yes:
            return
        key = (getattr(self._settings, "uploader_delete_key", "") or "").strip()
        self._upload_inflight = True
        self._up_btn.setEnabled(False)
        self._up_btn.setText(f"送信中 0/{len(paths)}" if len(paths) > 1 else "送信中")
        _total = len(paths)

        def _work():
            results = []
            for i, p in enumerate(paths):
                try:
                    r = self._fetcher.upload_to_uploader(
                        p, comment="", delete_key=key, uploader=which)
                except Exception as e:
                    r = {"ok": False, "message": f"アップロードに失敗しました:\n{e}"}
                r["path"] = p
                results.append(r)
                self._upload_progress.emit(i + 1, _total)
                # 通信エラーで倒れている時は残りを投げ続けない（POSTは再送しない方針）
                if not r.get("ok") and "再送していません" in r.get("message", ""):
                    for rest in paths[i + 1:]:
                        results.append({"ok": False, "path": rest,
                                        "message": "前のファイルで通信エラーが起きたため中止しました"})
                    break
            self._upload_done.emit(results)

        threading.Thread(target=_work, daemon=True).start()

    def _on_upload_progress(self, done: int, total: int):
        try:
            if total > 1:
                self._up_btn.setText(f"送信中 {done}/{total}")
        except RuntimeError:
            pass

    def _on_upload_done(self, results):
        """アップロード結果（メインスレッド）。results は1件ごとのdictのリスト。"""
        import os, time as _t
        if isinstance(results, dict):       # 単発呼び出しにも耐える
            results = [results]
        self._upload_inflight = False
        try:
            self._up_btn.setEnabled(True)
            self._up_btn.setText("うｐする")
        except RuntimeError:
            return
        ok_list = [r for r in results if r.get("ok")]
        ng_list = [r for r in results if not r.get("ok")]
        # 削除できるように履歴へ残す（キーが無い場合も記録は残す）
        if ok_list:
            try:
                ups = list(getattr(self._settings, "uploader_uploads", []) or [])
                _now = _t.strftime("%Y/%m/%d %H:%M:%S")
                _key = (getattr(self._settings, "uploader_delete_key", "") or "")
                for r in reversed(ok_list):     # 新しいものが先頭に来るように
                    ups.insert(0, {
                        "name": r.get("name", ""), "url": r.get("url", ""),
                        "delno": r.get("delno", ""), "uploader": r.get("uploader", ""),
                        "key": _key, "time": _now,
                    })
                self._settings.uploader_uploads = ups[:200]
                self._settings.save()
            except Exception as e:
                print(f"[UP] 履歴の保存に失敗: {e}")
            # 本文へファイル名を貼る（2BPのうｐろだリンク設定でリンク/サムネになる）
            if getattr(self._settings, "uploader_insert_to_comment", True):
                _names = [r.get("name", "") for r in ok_list if r.get("name")]
                if _names:
                    cur = self._comment.toPlainText()
                    sep = "" if (not cur or cur.endswith("\n")) else "\n"
                    self._comment.setPlainText(cur + sep + "\n".join(_names))
                    _c = self._comment.textCursor()
                    _c.movePosition(_c.MoveOperation.End)
                    self._comment.setTextCursor(_c)
        # ── 結果表示 ──
        lines = []
        if ok_list:
            lines.append(f"アップロード成功: {len(ok_list)}件")
            lines += ["  " + r.get("name", "") for r in ok_list]
        if ng_list:
            lines.append(("\n" if ok_list else "") + f"失敗: {len(ng_list)}件")
            for r in ng_list:
                _n = os.path.basename(r.get("path", "")) or "?"
                _m = (r.get("message", "") or "").replace("\n", " ")[:160]
                lines.append(f"  {_n}: {_m}")
        if ok_list and not (getattr(self._settings, "uploader_delete_key", "") or "").strip():
            lines.append("\n※ 削除キーが未設定のため、上げたファイルは削除できません。\n"
                         "　 設定 → うｐろだ で削除キーを決めておくと後から消せます。")
        # 添付そのものを上げた時は添付を外す（同じ画像が「板の添付」と
        # 「あぷのリンク」で二重に出るのを防ぐ）。別途選んだファイルでは外さない。
        if ok_list and getattr(self, "_upload_clears_attach", False):
            self._upload_clears_attach = False
            try:
                self._clear_image()
                lines.append("\n添付は外しました（あぷのリンクだけ残ります）")
            except Exception as e:
                print(f"[UP] 添付の解除に失敗: {e}")
        _txt = "\n".join(lines) or "何も行われませんでした"
        # うｐの途中で閉じられていた時は、メインの窓の上に知らせる
        _closed = getattr(self, "_torn_down", False)
        _pw = (self.parentWidget() or self) if _closed else self
        if ng_list:
            QMessageBox.warning(_pw, "うｐろだ", _txt)
        else:
            QMessageBox.information(_pw, "うｐろだ", _txt)
        # 閉じられていたら、履歴を残して知らせを閉じてから消す
        # （知らせの表示中に消すと、親が先に消えてしまう）
        self._dispose_when_idle()

    def _open_upload_history(self):
        """アップロード履歴を開く（そこから削除できる）"""
        dlg = UploaderHistoryDialog(self._fetcher, self._settings, self)
        dlg.exec()

    # ── 添付サイズ表示 ──────────────────────────────────────────────────────
    def _max_file_bytes(self) -> int:
        b = getattr(self, "_board", None)
        return int(getattr(b, "max_file_bytes", 0) or 0) if b else 0

    def _update_size_label(self):
        """添付ファイルのサイズと板の上限を表示。上限超過時は赤字＋⚠。"""
        lbl = getattr(self, "_size_lbl", None)
        if lbl is None:
            return
        import os as _os
        mx = self._max_file_bytes()
        max_str = f"最大 {mx // 1024:,}KB" if mx else ""
        cur = 0
        p = self._img_path
        if p:
            try:
                if _os.path.isfile(p):
                    cur = _os.path.getsize(p)
            except OSError:
                cur = 0
        if cur <= 0:
            lbl.setText(max_str)
            lbl.setStyleSheet("color:#888;font-size:8pt;")
            return
        cur_str = f"{cur // 1024:,}KB"
        if mx and cur > mx:
            lbl.setText(f"⚠ {cur_str} / {max_str}（超過）")
            lbl.setStyleSheet("color:#ff5555;font-weight:bold;font-size:8pt;")
        else:
            txt = f"{cur_str} / {max_str}" if max_str else cur_str
            lbl.setText(txt)
            lbl.setStyleSheet("color:#8f8;font-size:8pt;")

    # ── 画像クリア ──────────────────────────────────────────────────────────
    def _clear_image(self):
        self._cleanup_tmp()
        self._img_path   = ""
        self._img_is_tmp = False
        self._img_is_tegaki = False
        self._img_url    = ""
        self._clip_image = None
        self._has_embedded_thumb = False
        self._chk_strip_thumb.setVisible(False)      # ③ 添付なし → 非表示
        self._update_clip_ui()                       # ① 形式/品質を隠す
        self._img_edit.clear()
        self._clear_btn.hide()   # 添付なし → ×解除を非表示
        self._preview_lbl.clear_preview()
        self._preview_lbl.setText("📋 クリップボードから貼り付け または 参照でファイルを選択")
        self._preview_lbl.setStyleSheet(
            f"background:{_TM.ui('panel_bg2','#2a2a2a')};color:{_TM.ui('text_muted','#888')};border:1px solid {_TM.ui('panel_border','#444')};"
            "border-radius:4px;font-size:9pt;padding:8px;")
        self._update_size_label()

    def _cleanup_tmp(self):
        if self._img_is_tmp and self._img_path:
            try:
                import os as _os; _os.unlink(self._img_path)
            except Exception:
                pass

    # ── Ctrl+V クリップボード貼付け ─────────────────────────────────────────
    def keyPressEvent(self, event):
        if (event.key() == Qt.Key.Key_V and
                event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            clipboard = QApplication.clipboard()
            img = clipboard.image()
            if not img.isNull():
                self._paste_clipboard_image(img)
                return
        super().keyPressEvent(event)

    def _paste_clipboard_image(self, img):
        import tempfile as _tf
        fmt     = self._clip_fmt.currentText().lower()
        quality = self._spin_quality.value() if fmt == "jpg" else -1
        try:
            tf = _tf.NamedTemporaryFile(suffix=f".{fmt}", delete=False)
            tmp = tf.name; tf.close()
            ok = img.save(tmp, fmt.upper(), quality)
            if not ok:
                raise RuntimeError("save failed")
        except Exception as e:
            QMessageBox.warning(self, "貼付けエラー",
                                f"クリップボードの画像を保存できませんでした:\n{e}")
            return
        # 前の一時ファイルを削除してから差し替え
        self._cleanup_tmp()
        self._img_path   = tmp
        self._img_is_tmp = True
        self._clip_image = img   # 品質/形式変更時に再生成するため元画像を保持
        sz = img.width(), img.height()
        self._img_edit.setText(f"[クリップボード] {sz[0]}x{sz[1]} .{fmt}")
        self._clear_btn.show()   # 添付あり → ×解除を表示
        # プレビュー表示（大きめに表示、アスペクト比を維持）
        pix = QPixmap.fromImage(img)
        self._preview_lbl.set_preview(pix)
        self._preview_lbl.setStyleSheet(
            f"background:{_TM.ui('window_bg','#111')};border:1px solid {_TM.ui('input_border','#555')};border-radius:4px;padding:4px;")
        # 形式・品質を記憶
        self._settings.post_img_format  = fmt
        if fmt == "jpg":
            self._settings.post_img_quality = quality
        self._settings.save()
        # クリップボード貼付け → 形式/品質を表示（①）。再エンコード画像なので
        # EXIF埋め込みサムネは無い → サムネ削除チェックは隠す（③）。
        self._has_embedded_thumb = False
        self._chk_strip_thumb.setVisible(False)
        self._update_clip_ui()
        self._update_size_label()

    def _browse_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "画像を選択", "",
            "画像/動画 (*.jpg *.jpeg *.png *.gif *.webp *.webm *.mp4);;全て (*)")
        if path:
            self._set_file_path(path)

    def _set_file_path(self, path: str):
        """ファイルパスを添付ファイルに設定する共通処理（参照ボタン・D&D共用）"""
        self._cleanup_tmp()
        self._img_path   = path
        self._img_is_tmp = False
        self._img_is_tegaki = False
        self._img_url    = ""
        self._clip_image = None
        self._update_clip_ui()               # ① ファイル添付は形式/品質を隠す
        self._refresh_thumb_checkbox(path)   # ③ jpg+埋め込みサムネならチェック表示
        self._img_edit.setText(path)
        self._clear_btn.show()
        self._update_size_label()
        # 画像なら簡易プレビュー表示
        ext = path.rsplit('.', 1)[-1].lower() if '.' in path else ''
        if ext in ('jpg', 'jpeg', 'png', 'gif', 'webp'):
            pix = QPixmap(path)
            if not pix.isNull():
                self._preview_lbl.set_preview(pix)
                self._preview_lbl.setStyleSheet(
                    f"background:{_TM.ui('window_bg','#111')};border:1px solid {_TM.ui('input_border','#555')};border-radius:4px;padding:4px;")
                return
        # 動画や画像以外はテキスト表示
        import os as _os
        size_kb = _os.path.getsize(path) // 1024 if _os.path.exists(path) else 0
        self._preview_lbl.clear()
        self._preview_lbl.setText(f"📎 {_os.path.basename(path)}  ({size_kb} KB)")
        self._preview_lbl.setStyleSheet(
            "background:#1a2a1a;color:#8f8;border:1px solid #555;"
            "border-radius:4px;font-size:9pt;padding:8px;")

    def _on_img_edit_finished(self):
        """添付File欄に直接入力されたパス／URLを反映する。
        実在するファイルなら _set_file_path で添付＋プレビュー表示。
        http(s) のURLなら取ってきて添付する（_attach_from_url）。
        空なら添付解除。存在しない／クリップボード表示文字列は無視。"""
        import os as _os
        text = self._img_edit.text().strip()
        # クリップボード貼付け由来の表示文字列（[クリップボード] ...）はパスではない
        if text.startswith("[クリップボード]"):
            return
        # 入力なし → 添付があれば解除
        if not text:
            if self._img_path:
                self._clear_image()
            return
        # エクスプローラ等からのコピーで前後に付く引用符を除去
        if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            text = text[1:-1].strip()
        # すでに同じパス／同じURLが反映済みなら何もしない（editingFinished二重発火対策）
        if text == self._img_path or text == self._img_url:
            return
        if self._is_http_url(text):
            self._attach_from_url(text)
            return
        if _os.path.isfile(text):
            self._set_file_path(text)
        # 存在しないパスはプレビューを変えず放置（投稿時に別途チェックされる）

    # ── URLから添付 ─────────────────────────────────────────────────────────
    # 添付できる種類（ふたばに送れるもの）。D&Dの判定と同じ
    _URL_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'webm', 'mp4'}
    # URLに拡張子が無い（?id=… 等）時に、中身の先頭を見て種類を決める
    _URL_MAGIC = (
        (b"\xff\xd8\xff",          "jpg"),
        (b"\x89PNG\r\n\x1a\n",     "png"),
        (b"GIF87a",                "gif"),
        (b"GIF89a",                "gif"),
        (b"\x1a\x45\xdf\xa3",      "webm"),
    )
    _URL_MAX_BYTES = 64 * 1024 * 1024   # 念のための上限（板の上限は別に表示する）

    @staticmethod
    def _is_http_url(text: str) -> bool:
        t = (text or "").strip().lower()
        return t.startswith("http://") or t.startswith("https://")

    @classmethod
    def _ext_of_url(cls, url: str) -> str:
        """URLの末尾から種類を決める（? 以降は見ない）"""
        import urllib.parse as _up
        name = _up.urlparse(url).path.rsplit("/", 1)[-1]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        return ext if ext in cls._URL_EXTS else ""

    @classmethod
    def _ext_of_bytes(cls, data: bytes) -> str:
        """中身の先頭を見て種類を決める"""
        for sig, ext in cls._URL_MAGIC:
            if data.startswith(sig):
                return ext
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "webp"
        if data[4:8] == b"ftyp":
            # AVIF / HEIC も ftyp で始まる。mp4 と取り違えない
            if data[8:12] in (b"avif", b"avis", b"heic", b"heix", b"mif1", b"msf1"):
                return "avif"
            return "mp4"
        return ""

    def _attach_from_url(self, url: str):
        """URLの画像を取ってきて添付する。取りに行くのは裏で、終わったら知らせる。

        取ってくるだけ（GET）なので、失敗しても投稿には影響しない。
        取っている間は投稿ボタンを止める（添付が無いまま送られないように）。"""
        url = (url or "").strip()
        if self._url_inflight or not self._is_http_url(url):
            return
        self._url_inflight = True
        self._img_url = url
        _btn = getattr(self, "_btn_post", None)
        if _btn is not None:
            _btn.setEnabled(False)
        self._preview_lbl.clear_preview()
        self._preview_lbl.setText("🌐 URLから取得中…")
        self._preview_lbl.setStyleSheet(
            f"background:{_TM.ui('panel_bg2','#2a2a2a')};color:{_TM.ui('text_muted','#888')};"
            f"border:1px solid {_TM.ui('panel_border','#444')};"
            "border-radius:4px;font-size:9pt;padding:8px;")

        def _work():
            import tempfile as _tf
            path = err = ""
            try:
                # 画像の配信元（Cloudflare 等）は、Accept に image/webp や
                # image/avif があると、URL が .jpg でも中身を WebP 等に変えて返す。
                # 名指しせずに取って、元の形式（.jpg なら JPEG）をもらう
                data = self._fetcher.fetch_image_bytes(
                    url, accept="image/*,video/*;q=0.9,*/*;q=0.8")
                if not data:
                    err = "取ってこられませんでした（見つからない・取得できない）"
                elif len(data) > self._URL_MAX_BYTES:
                    err = f"大きすぎます（{len(data) // (1024 * 1024)}MB）"
                else:
                    # 拡張子は中身で決める（URL の末尾と中身が違う事がある。
                    # 中身と合わない名前で送ると、うｐろだに断られる）
                    ext = self._ext_of_bytes(data) or self._ext_of_url(url)
                    if ext == "avif":
                        err = "AVIF / HEIC の画像は添付できません"
                    elif not ext:
                        err = "画像や動画ではないようです"
                    else:
                        tf = _tf.NamedTemporaryFile(prefix="bp2url_",
                                                    suffix=f".{ext}", delete=False)
                        tf.write(data); tf.close()
                        path = tf.name
            except Exception as e:
                err = str(e)
            self._url_attach_done.emit(url, path, err)

        threading.Thread(target=_work, daemon=True).start()

    def _on_url_attach_done(self, url: str, path: str, err: str):
        """URLから取ってきた結果（メインスレッド）"""
        self._url_inflight = False
        if getattr(self, "_torn_down", False):
            # 取り込みの途中で閉じられていた。取ってきた一時ファイルを消して窓も消す
            if path:
                try:
                    import os as _os; _os.unlink(path)
                except OSError:
                    pass
            self._dispose_when_idle()
            return
        try:
            _btn = getattr(self, "_btn_post", None)
            if _btn is not None:
                _btn.setEnabled(True)
        except RuntimeError:
            return
        if err or not path:
            self._img_url = ""
            self._preview_lbl.clear_preview()
            self._preview_lbl.setText("URLから添付できませんでした")
            self._preview_lbl.setStyleSheet(
                "background:#2a1a1a;color:#f88;border:1px solid #855;"
                "border-radius:4px;font-size:9pt;padding:8px;")
            QMessageBox.warning(self, "URLから添付",
                                f"URLの画像を添付できませんでした:\n{url}\n\n{err}")
            return
        # プレビューもサイズ表示も、ファイルを選んだ時と同じ道を通す
        self._set_file_path(path)
        self._img_is_tmp = True       # 取ってきた一時ファイル → 閉じる時に消す
        self._img_url    = url
        self._img_edit.setText(url)   # 欄には元のURLを出しておく

    # ── ドラッグ&ドロップ ───────────────────────────────────────────────────
    _DD_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'webm', 'mp4'}

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if md.hasUrls():
            for u in md.urls():
                p = u.toLocalFile() or u.toString()
                ext = p.rsplit('.', 1)[-1].lower().split('?')[0] if '.' in p else ''
                if ext in self._DD_EXTS:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dragMoveEvent(self, event):
        md = event.mimeData()
        if md.hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls:
            u    = urls[0]
            path = u.toLocalFile()
            if path:
                ext = path.rsplit('.', 1)[-1].lower() if '.' in path else ''
                if ext in self._DD_EXTS:
                    self._set_file_path(path)
                    event.acceptProposedAction()
                    return
            else:
                # ローカルのファイルではない＝スレ内やブラウザからの画像URL。
                # 取ってきて添付する（添付File欄にURLを入れた時と同じ道）
                _u = u.toString()
                if self._is_http_url(_u):
                    self._attach_from_url(_u)
                    event.acceptProposedAction()
                    return
        event.ignore()

    # ── AI の誤字チェック（futaba2b_ai.typo_check。本文だけを送る・直すかは利用者が決める） ──
    # ［誤字チェック(AI)］を入れておくと、投稿の時（_post）にまずここで調べる。
    #   直す所が無い → そのまま投稿する
    #   直す所がある → 投稿を止めて結果を見せる（直して投稿・直さずに投稿・直して書き直す・やめる）
    #   調べられない → このまま投稿するか聞く
    # 一度確かめて「投稿する」と決めた文は _typo_ok_text に控え、_post をもう一度呼ぶ。
    def _on_typo_toggled(self, on: bool):
        self._settings.post_typo_check = bool(on)
        try:
            self._settings.save()
        except Exception as e:
            print(f"[AI] 誤字チェックの入切を保存できません: {e}")

    def _typo_wanted(self, text: str) -> bool:
        """投稿の前に誤字チェックをするか"""
        chk = getattr(self, "_chk_typo", None)
        if chk is None or not chk.isChecked():
            return False
        if not bool(getattr(self._settings, "ai_summary_enabled", False)):
            return False
        if not text.strip():
            return False                    # 手書き・画像だけの投稿
        return text != getattr(self, "_typo_ok_text", None)

    def _typo_check(self):
        """投稿の前に調べる（結果は _on_typo_done）。調べ始めたら True"""
        import futaba2b_ai as _ai
        if getattr(self, "_typo_busy", False):
            return False
        src = self._comment.toPlainText()
        if not src.strip():
            return False
        key = _ai.load_key()
        if not key:
            r = QMessageBox.question(
                self, "誤字チェック",
                "Gemini の API キーがまだないので、誤字チェックができません。\n"
                "（設定 →［AI］タブで、Google AI Studio で作った API キーを入れてください）\n\n"
                "誤字チェックをせずに投稿しますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if r == QMessageBox.StandardButton.Yes:
                self._typo_post_now(src)
            return False
        model = (getattr(self._settings, "ai_gemini_model", "") or _ai.DEFAULT_MODEL).strip()
        self._typo_busy = True
        self._typo_src = src
        self._btn_post.setEnabled(False)
        self._btn_post.setText("誤字チェック中…")
        import weakref as _wr
        ref = _wr.ref(self)
        print(f"[AI] 誤字チェック: {len(src)}字 model={model}")

        def _run():
            try:
                res = dict(_ai.typo_check(src, key, model), ok=True)
                print(f"[AI] 誤字チェック: {res['sec']}秒 直す所 {len(res['points'])}件")
            except _ai.AiError as e:
                res = {"ok": False, "error": str(e)}
                print(f"[AI] 誤字チェックできません: {e}")
            except Exception as e:
                res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                print(f"[AI] 誤字チェックできません: {type(e).__name__}: {e}")
            d = ref()
            if d is not None:
                try:
                    d._typo_done.emit(res)
                except RuntimeError:
                    pass                    # 窓はもう閉じられた
        threading.Thread(target=_run, daemon=True).start()
        return True

    def _typo_post_now(self, text: str):
        """確かめ終わった（または確かめずに送ると決めた）文で投稿する"""
        self._typo_ok_text = text
        try:
            self._btn_post.setEnabled(True)
        except RuntimeError:
            return
        self._post()

    def _typo_apply(self, corrected: str):
        """直した文を入れる。元に戻せるよう、全体を選んで差し替える（Ctrl+Z で戻る）"""
        cur = self._comment.textCursor()
        cur.beginEditBlock()
        cur.select(cur.SelectionType.Document)
        cur.insertText(corrected)
        cur.endEditBlock()
        self._comment.setTextCursor(cur)

    def _on_typo_done(self, res):
        self._typo_busy = False
        try:
            self._btn_post.setText(self._post_label)
            self._btn_post.setEnabled(True)
        except RuntimeError:
            return
        src = getattr(self, "_typo_src", "")
        if self._comment.toPlainText() != src:
            QMessageBox.information(self, "誤字チェック",
                                    "調べている間にコメントが書き換えられたので、投稿を止めました。\n"
                                    "もう一度投稿すると、今の文で調べ直します。")
            return
        if not res.get("ok"):
            r = QMessageBox.question(
                self, "誤字チェック",
                "誤字チェックができませんでした。\n"
                f"{res.get('error') or '調べられませんでした'}\n\n"
                "誤字チェックをせずに投稿しますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if r == QMessageBox.StandardButton.Yes:
                self._typo_post_now(src)
            return
        if not res.get("changed"):
            self._typo_post_now(src)        # 直す所が無い → そのまま投稿
            return
        act = self._typo_result_dialog(src, res)
        if act in ("fix_post", "fix_edit"):
            self._typo_apply(res["corrected"])
        if act == "fix_post":
            self._typo_post_now(self._comment.toPlainText())
        elif act == "post":
            self._typo_post_now(src)
        else:
            self._comment.setFocus()

    def _typo_result_dialog(self, src: str, res: dict) -> str:
        """直した所を見せて、どうするか聞く。
        "fix_post"（直して投稿）・"post"（直さずに投稿）・"fix_edit"（直して書き直す）・""（やめる）"""
        import futaba2b_ai as _ai
        from PySide6.QtWidgets import QTextBrowser
        dlg = QDialog(self)
        dlg.setWindowTitle("誤字チェックの結果")
        dlg.resize(560, 460)
        lay = QVBoxLayout(dlg)
        _np = len(res.get("points") or [])
        _hd = QLabel((f"直す所が {_np} か所見つかったので、投稿を止めています。" if _np
                      else "直す所が見つかったので、投稿を止めています。")
                     + "\n（赤の取り消し線が元の字、緑が直した字。↵ は改行、␣ は空白）")
        _hd.setWordWrap(True)
        lay.addWidget(_hd)
        tb = QTextBrowser()
        pts = "".join(f"<li>{_ai._esc(p)}</li>" for p in res["points"])
        tb.setHtml(('<div style="font-size:15px">' + _ai.diff_html(src, res["corrected"]) + '</div>'
                    + (f'<hr><ul style="color:#555">{pts}</ul>' if pts else "")))
        lay.addWidget(tb, 1)
        _n = QLabel("※ AI の直しは間違えることがあります。確かめてから使ってください（当てはめた後も Ctrl+Z で戻せます）。")
        _n.setWordWrap(True)
        _n.setStyleSheet("color: gray; font-size: 8pt;")
        lay.addWidget(_n)
        row = QHBoxLayout()
        choice = {"act": ""}
        self._typo_btns = {}                # 試験から押せるように
        for act, label, tip in (
                ("fix_post", "直して投稿", "緑の直した文にして、そのまま投稿します"),
                ("post", "直さずに投稿", "元の文のまま投稿します"),
                ("fix_edit", "直して書き直す", "緑の直した文を入れて、投稿せずに書き込みの窓へ戻ります"),
                ("", "やめる", "直さず、投稿もせずに書き込みの窓へ戻ります")):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.setDefault(False)
            b.clicked.connect(lambda _=False, a=act: (choice.__setitem__("act", a), dlg.done(1)))
            self._typo_btns[act] = b
            row.addWidget(b)
        row.insertStretch(2)
        lay.addLayout(row)
        self._typo_dlg = dlg               # 試験から触れるように
        dlg.exec()
        return choice["act"]

    def _post(self):
        # 送信中の再実行を弾く（二重投稿防止）。
        # 投稿ボタンは送信中 setEnabled(False) になるが、Shift+Enter は
        # _CommentEdit.keyPressEvent から直接ここへ来るためボタンの無効化を
        # 経由しない。連打すると POST が2回飛んでいた。
        if not self._btn_post.isEnabled():
            return
        # URLから取得中は送らない（添付が付く前に飛ばさないため）。
        # 投稿ボタンは止めてあるが、Shift+Enter はここへ直接来る
        if getattr(self, "_url_inflight", False):
            return
        # ［誤字チェック(AI)］が入っていれば、送る前に調べる（結果を見てから _post をもう一度呼ぶ）
        if self._typo_wanted(self._comment.toPlainText()):
            self._typo_check()
            return
        text = self._comment.toPlainText().strip()
        # 記憶チェックの状態を保存（チェックONの時のみ値も保存）
        self._settings.post_save_name = self._chk_save_name.isChecked()
        self._settings.post_save_mail = self._chk_save_mail.isChecked()
        if self._chk_save_name.isChecked():
            self._settings.post_name = self._name.text()
        if self._chk_save_mail.isChecked():
            self._settings.post_mail = self._mail.text()
        self._settings.post_img_format  = self._clip_fmt.currentText()
        if self._clip_fmt.currentText() == "jpg":
            self._settings.post_img_quality = self._spin_quality.value()
        self._settings.post_dialog_pin = self._pin_btn.isChecked()
        self._settings.save()

        # 手書きタブ選択中 かつ _img_path 未設定 → Canvas内容をPNGに変換してから投稿
        _tegaki_page = getattr(self, "_tegaki_page", None)
        if self._content_stack.currentIndex() == 1 and not self._img_path and _tegaki_page:
            # キャプチャはJS経由の非同期。完了までの間もボタンを無効にしないと
            # Shift+Enter 連打でキャプチャと投稿が二重に走る。
            self._btn_post.setEnabled(False)
            # runJavaScript のコールバックが返らなかった時に押せないままに
            # ならないよう、送信が始まっていなければ復帰させる保険。
            QTimer.singleShot(20000, self._release_post_button_if_idle)
            # キャプチャ完了後に投稿を実行するコールバックを渡す
            self._capture_tegaki_to_img(on_done=lambda: self._do_submit(text))
        else:
            self._do_submit(text)

    def _release_post_button_if_idle(self):
        """手書きキャプチャの応答が返らなかった場合に投稿ボタンを復帰させる。
        送信スレッドが動いている間は触らない（応答時に _on_result が戻す）。"""
        if self._post_inflight:
            return
        try:
            self._btn_post.setEnabled(True)
        except RuntimeError:
            pass

    def _do_submit(self, text: str):
        """投稿スレッドを起動する（_postから分離）"""
        name, mail, sub, key, img = (
            self._name.text(), self._mail.text(),
            self._sub.text(), self._key.text(), self._img_path)
        # あいもげは、書き込む前にブラウザでの許可が要る（初めての時と21日ごと）
        try:
            import futaba2b_aimg as _ag, futaba2b_aimg_post as _ap
            _slug = _ag.slug_of(getattr(self._board, "base_url", "") or "")
            if _ag.is_aimg_board(self._board) and not _ap.is_authorized(_slug):
                if not run_aimg_authorize(self, self._fetcher, slug=_slug):
                    self._btn_post.setEnabled(True)
                    return
        except ImportError:
            pass
        # ③ jpg の EXIF 埋め込みサムネイルを削除して投稿（チェックON時のみ）。
        # 元画像は書き換えず、削除済みの一時ファイルを作ってそれを投稿する。
        _strip_tmp = None
        if img and self._has_embedded_thumb and self._chk_strip_thumb.isChecked():
            try:
                with open(img, "rb") as _f:
                    _stripped = jpeg_strip_thumbnail(_f.read())
                if _stripped:
                    import tempfile as _tf
                    _t = _tf.NamedTemporaryFile(suffix=".jpg", delete=False)
                    _t.write(_stripped); _t.close()
                    _strip_tmp = _t.name
                    img = _strip_tmp
            except Exception as _e:
                print(f"[POST] 埋め込みサムネ削除に失敗（元画像で投稿）: {_e}")
        # ── レスに添付欄が無い板（img板など）の扱い ──────────────────────
        # 手書きは upfile ではなく baseform（ふたばのお絵かき）で送れば貼れる。
        # 外部ブラウザが手書きを貼れるのはこの経路のため。
        # 手書き以外のファイルはこの板では貼れないので、送る前に止める。
        _oekaki = ""
        if (img and self._resto
                and not getattr(self._board, "can_upload_res", True)):
            if getattr(self, "_img_is_tegaki", False):
                import base64 as _b64
                try:
                    with open(img, "rb") as _f:
                        _oekaki = _b64.b64encode(_f.read()).decode("ascii")
                    img = ""            # upfile では送らない
                except OSError as _e:
                    self._btn_post.setEnabled(True)
                    QMessageBox.warning(self, "手書きの読み込みに失敗",
                                        f"手書き画像を読み込めませんでした:\n{_e}")
                    return
            else:
                if _strip_tmp:
                    try:
                        import os as _os3; _os3.unlink(_strip_tmp)
                    except Exception:
                        pass
                self._btn_post.setEnabled(True)   # 手書き経路で無効化済みのため戻す
                QMessageBox.warning(
                    self, "この板はレスにファイルを添付できません",
                    "この板の返信フォームには画像の添付欄がありません。\n"
                    "そのまま送っても画像は捨てられ、本文が空だと\n"
                    "「何か書いてください」で弾かれます。\n\n"
                    "手書きならそのまま投稿できます。\n"
                    "ファイルを貼りたい場合は「うｐする」でうｐろだに上げると、\n"
                    "ファイル名が本文に貼られるので、そのまま投稿できます。")
                return
        # ── 添付サイズ上限チェック（超過ならふたばに弾かれるので事前に中止）──
        _mx = self._max_file_bytes()
        if img and _mx:
            import os as _os
            try:
                _sz = _os.path.getsize(img) if _os.path.isfile(img) else 0
            except OSError:
                _sz = 0
            if _sz > _mx:
                if _strip_tmp:
                    try:
                        _os.unlink(_strip_tmp)
                    except Exception:
                        pass
                self._btn_post.setEnabled(True)   # 手書き経路で無効化済みのため戻す
                QMessageBox.warning(
                    self, "ファイルサイズ超過",
                    f"添付ファイルが板の上限（{_mx // 1024:,}KB）を超えています。\n"
                    f"現在のサイズ: {_sz // 1024:,}KB\n\n"
                    "画像・動画のサイズを小さくするか、別のファイルを選んでください。")
                return
        self._btn_post.setEnabled(False)
        self._post_inflight = True
        _info: dict = {}     # 通信が切れた時に載ったかを確かめる材料（post_res が入れる）
        _aopts = self._aimg_thread_opts()
        if _aopts:
            _info["aimg_thread_opts"] = _aopts   # あいもげのスレ立ての選択
            # 保持期間を手で変えた時は、次のスレ立てでもその値を使う（空にしたら既定に戻す）
            if getattr(self, "_aimg_dur_edited", False):
                _nd = str(_aopts.get("duration") or "")
                if _nd != self._settings.aimg_thread_duration:
                    self._settings.aimg_thread_duration = _nd
                    self._settings.save()
        _ropts = self._aimg_reply_opts()
        if _ropts:
            _info["aimg_reply_opts"] = _ropts    # あいもげの返信の選択
        if self._is_aimg_board() and getattr(self, "_aimg_poll", None):
            _info["aimg_poll"] = dict(self._aimg_poll)   # あいもげのアンケート
        def _do():
            try:
                ok, msg, new_no = self._fetcher.post_res(
                    self._board, self._resto,
                    name=name, email=mail, subject=sub,
                    comment=text, image_path=img, delete_key=key,
                    oekaki_b64=_oekaki, info=_info)
            except Exception as _e:
                ok, msg, new_no = False, str(_e), 0
            finally:
                if _strip_tmp:
                    try:
                        import os as _os2; _os2.unlink(_strip_tmp)
                    except Exception:
                        pass
            if not ok and _info.get("disconnected"):
                ok, msg, new_no = self._check_cut_post(_info, text, mail, msg)
            self._result_signal.emit(ok, msg, new_no)
        threading.Thread(target=_do, daemon=True).start()

    def _check_cut_post(self, info: dict, text: str, mail: str, msg: str):
        """通信が切れた返信が載ったかを、スレを1回読み直して確かめる（送信スレッドで動く）。

        載っていれば投稿成功と同じ扱いにする（自分のレスとして控え・履歴・スレの
        読み直しも普段の成功と同じ）。載っていなければ、再投稿してよいと知らせる。
        自動で送り直すことはしない（二重投稿の恐れ）。
        確かめられない時（スレ立て・手書き・読み直しの失敗）は今まで通りの文言。"""
        after = int(info.get("max_no") or 0)
        if not self._resto or not after or info.get("oekaki"):
            return False, msg, 0
        try:
            self._post_checking.emit()
        except RuntimeError:
            return False, msg, 0         # ウインドウがもう無い
        import time as _t
        _t.sleep(self._CUT_CHECK_WAIT)
        status, no, err = self._fetcher.check_post_reflected(
            self._board, self._resto, after, text, mail,
            bool(info.get("has_image")), int(info.get("image_bytes") or 0))
        if status == "found":
            return True, f"通信は切れましたが、投稿は載っていました（No.{no}）。", no
        if status == "similar":
            return False, (f"通信が切れました。スレを読み直したところ、似たレス（No.{no}）が"
                           "あります。自分の投稿か確かめてから、必要なら再投稿してください。"), 0
        if status == "absent":
            return False, ("通信が切れました。スレを読み直しましたが、この投稿は"
                           "載っていません。再投稿して大丈夫です。"), 0
        return False, (msg + "\n（スレを読み直せなかったので、載ったかは"
                       f"確かめられませんでした: {err}）"), 0

    def _on_post_checking(self):
        """通信が切れた → 載ったか確かめている間の表示。終わるまで投稿ボタンは押せない
        （Shift+Enter も、ボタンが押せない間は _post が弾く）"""
        self._btn_post.setText("確かめています…")
        self._check_popup = self._show_post_error(
            "通信が切れました。スレを読み直して、投稿が載ったか確かめています…")

    # これ以下の高さは「タイトルバーだけ（＝畳んだ状態）」とみなす
    _ROLLED_H = 8

    def _is_collapsed_h(self) -> bool:
        return self.height() <= self._ROLLED_H

    def _restore_roll_size(self):
        """畳む前の大きさに戻す。高さの上下限も外す"""
        self.setMaximumHeight(16777215); self.setMinimumHeight(0)
        sz = getattr(self, "_rolled_size", None)
        if sz is not None and sz.height() > self._ROLLED_H:
            self.resize(sz)
        else:
            self.resize(580, 460)

    def _schedule_unroll_fix(self, tries: int = 5):
        """タイトルバーだけのまま残っていたら少し後に戻し直す。

        タイトルバーをドラッグしている最中はウィンドウの移動ループが
        大きさを握っていて、こちらの resize が握り潰される。ドラッグが
        終わってから戻し直さないと、タイトルバーだけの状態で残ってしまう。"""
        if getattr(self, "_unroll_fix_pending", False) or tries <= 0:
            return
        self._unroll_fix_pending = True

        def _fix():
            self._unroll_fix_pending = False
            if getattr(self, "_rolled_up", False) or not self._is_collapsed_h():
                return
            self._restore_roll_size()
            if self._is_collapsed_h():
                self._schedule_unroll_fix(tries - 1)
        QTimer.singleShot(120, _fix)

    def moveEvent(self, event):
        super().moveEvent(event)
        # ドラッグ中に元へ戻すと resize が効かない。動かし終わりに拾い直す
        if not getattr(self, "_rolled_up", False) and self._is_collapsed_h():
            self._schedule_unroll_fix()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 畳んでいないのに潰されたら拾い直す。ウィンドウの移動ループは
        # こちらの resize を後から巻き戻すので、戻した直後の高さを見るだけ
        # では取りこぼす（巻き戻しはこの後の resize イベントで届く）
        if not getattr(self, "_rolled_up", False) and self._is_collapsed_h():
            self._schedule_unroll_fix()

    def roll_up(self, title_hint: str = ""):
        """タブ切替時：コンテンツを隠してタイトルバーだけにする"""
        if getattr(self, "_rolled_up", False):
            return
        self._rolled_up   = True
        # 潰れた高さを「畳む前の大きさ」として覚えない。覚えてしまうと、
        # 次に戻す時もその高さに戻すので、以後ずっとタイトルバーだけになる
        _sz = self.size()
        if _sz.height() > self._ROLLED_H:
            self._rolled_size = _sz
        elif getattr(self, "_rolled_size", None) is None:
            self._rolled_size = QSize(580, 460)
        # このダイアログが返信しているスレのタイトルを表示
        thread_title = getattr(self, "_thread_title", "").strip()
        if thread_title:
            self.setWindowTitle(f"[返信] {thread_title}")
        else:
            base = f"{'返信' if self._resto else 'スレッド作成'} ─ {self._board_disp}"
            self.setWindowTitle(f"[縮小] {base}")
        _lay = self.layout()
        for i in range(_lay.count()):
            item = _lay.itemAt(i)
            if item and item.widget():
                item.widget().hide()
        self.setFixedHeight(1)
        # roll_up中はchangeEventでウィンドウアクティブ化を検知してタブに通知
        self._roll_active = True
        # 注意事項が開いていれば閉じる（復元時に再度開かないよう状態も保存）
        if getattr(self, "_rules_widget", None) and getattr(self, "_rules_toggle_btn", None):
            if self._rules_toggle_btn.isChecked():
                self._rules_toggle_btn.setChecked(False)

    def roll_restore(self):
        """タブを戻したとき：コンテンツを復元する"""
        if not getattr(self, "_rolled_up", False):
            # 畳んでいない筈なのに潰れたまま（ドラッグ中に戻した後など）なら
            # 大きさだけ戻す
            if self._is_collapsed_h():
                self._restore_roll_size()
                self._schedule_unroll_fix()
            return
        self._rolled_up = False
        base = f"{'返信' if self._resto else 'スレッド作成'} ─ {self._board_disp}"
        self.setWindowTitle(base)
        _lay = self.layout()
        _rules_w = getattr(self, "_rules_widget", None)
        for i in range(_lay.count()):
            item = _lay.itemAt(i)
            if item and item.widget():
                w = item.widget()
                # 注意事項本文は toggle_btn の状態に従う（強制showしない）
                if w is _rules_w:
                    continue
                w.show()
        self._restore_roll_size()
        # ドラッグ中だと resize が握り潰されるので、効いたか後で見に行く
        if self._is_collapsed_h():
            self._schedule_unroll_fix()
        self._roll_active = False

    def _on_result(self, ok: bool, msg: str, new_thread_no: int = 0):
        self._post_inflight = False
        if ok and getattr(self, "_aimg_poll", None):
            self._aimg_poll = None
            self._update_aimg_poll_button()
        self._btn_post.setEnabled(True)
        # 通信が切れて確かめていた時の表示を戻す
        self._btn_post.setText(self._post_label)
        _cp, self._check_popup = self._check_popup, None
        if _cp is not None:
            try:
                _cp.close()
            except RuntimeError:
                pass
        if ok:
            # プレビュー（サンプル）ウインドウが開いていれば一緒に閉じる
            _sw = getattr(self, "_sample_win", None)
            if _sw is not None:
                try:
                    _sw.close()
                except Exception:
                    pass
                self._sample_win = None
            if self._pin_btn.isChecked():
                # ピンON: 閉じずにコメント・画像をクリアして次の書き込みを待機
                self._comment.clear()
                self._clear_image()
            else:
                # ピンOFF: サイズを保存してからダイアログを閉じる
                self._save_geometry()
                self.accept()
            if self._on_success:
                _no = new_thread_no
                QTimer.singleShot(100, lambda _n=_no: self._on_success(_n))
            if getattr(self._settings, "pin_after_post", False):
                # スレ立ては resto=0 なので、留める先は新しく立ったスレ。
                # そのタブが開くのは _on_success（上の100ms後）なので、
                # 受け側で開かれるのを待ってから留める。
                self.pin_after_post.emit(int(self._resto or new_thread_no or 0))
            # 投稿後スクロール設定を保存してシグナル発火
            if self._chk_scroll_bottom is not None:
                _scroll = self._chk_scroll_bottom.isChecked()
                self._settings.scroll_after_post = _scroll
                self._settings.save()
                if _scroll:
                    self.scroll_after_post.emit()
            if msg:
                # 通信は切れたが、読み直したら載っていた
                print(f"[PostDialog] {msg}")
                self._show_post_error(msg, notice=True)
        else:
            print(f"[PostDialog] 投稿失敗: {msg}")
            self._show_post_error(msg)
        self._dispose_when_idle()       # 送信中に閉じられていた時

    @staticmethod
    def _parse_post_error_popup_css(settings, board=None) -> dict:
        """ユーザーCSSから .post-error-popup ブロックを読み取り色辞書を返す。
        キー: background, border-color, color（blink-background, blink-border-color も任意）
        見つからないキーはデフォルト値を返す。
        CSSは書き込む板の設定［スタイル］のファイルを読む（スレ・カタログと同じ）。"""
        defaults = {
            "background":       "#EFDFD6",
            "border-color":     "#7B0004",
            "color":            "#7B0004",
            "blink-background": "#FFAAAA",
            "blink-border-color": "#7B0004",
        }
        try:
            from futaba2b_app_qt import _load_board_user_css
            css = _load_board_user_css(board, settings)
            if not css:
                return defaults
            # .post-error-popup { ... } ブロックを抽出
            m = re.search(r'\.post-error-popup\s*\{([^}]*)\}', css, re.DOTALL)
            if not m:
                return defaults
            block = m.group(1)
            result = dict(defaults)
            for prop, val in re.findall(r'([\w-]+)\s*:\s*([^;]+)', block):
                key = prop.strip().lower()
                if key in result:
                    result[key] = val.strip()
            return result
        except Exception:
            return defaults

    def _show_post_error(self, msg: str, notice: bool = False):
        """投稿エラーを赤く2回点滅するポップアップで表示する。
        色はユーザーCSSの .post-error-popup セレクタから読み取る。
        notice=True は失敗ではない知らせ（通信は切れたが載っていた）。点滅させず
        落ち着いた色で出す。投稿できた後は返信ウインドウが閉じることがあるので、
        本体の窓に付けて出す。出したポップアップを返す。"""
        if notice:
            c = {"background": "#E6F2E6", "border-color": "#2E6B2E", "color": "#1E4D1E"}
        else:
            c = self._parse_post_error_popup_css(self._settings, getattr(self, "_board", None))

        def _make_style(bg: str, border: str, fg: str) -> str:
            return (
                f"QDialog {{ background: {bg}; border: 2px solid {border}; border-radius: 6px; }}"
                f"QLabel  {{ color: {fg}; font-size: 13px; font-weight: bold; }}"
            )

        _NORMAL_STYLE = _make_style(c["background"], c["border-color"], c["color"])
        _BLINK_STYLE  = (_NORMAL_STYLE if notice else
                         _make_style(c["blink-background"], c["blink-border-color"], c["color"]))

        dlg = QDialog((self.parentWidget() or self)
                      if (notice or not self.isVisible()) else self,
                      Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        dlg.setModal(False)

        lbl = QLabel(msg, dlg)
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setContentsMargins(16, 12, 16, 12)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(lbl)

        dlg.setStyleSheet(_NORMAL_STYLE)
        dlg.adjustSize()

        # PostDialog の中央上部に配置
        parent_rect = self.geometry()
        x = parent_rect.x() + (parent_rect.width()  - dlg.width())  // 2
        y = parent_rect.y() + 60
        dlg.move(x, y)
        dlg.show()

        # 2回点滅: ON→OFF→ON→OFF → 通常色で確定
        _blink_state = [0]
        def _blink():
            _blink_state[0] += 1
            n = _blink_state[0]
            dlg.setStyleSheet(_BLINK_STYLE if n % 2 == 1 else _NORMAL_STYLE)
            if n < 4:
                QTimer.singleShot(300, _blink)

        if not notice:
            QTimer.singleShot(200, _blink)

        # クリックで閉じる
        dlg.mousePressEvent = lambda _e: dlg.close()
        # 5秒後に自動クローズ（知らせは読む間を少し長めに）
        QTimer.singleShot(7000 if notice else 5000, dlg.close)
        return dlg

    def append_quote(self, quote_text: str):
        """外部から引用テキストを追記する（ピンON中に別レスを引用した場合）"""
        if not quote_text:
            return
        cur_text = self._comment.toPlainText()
        if cur_text and not cur_text.endswith("\n"):
            quote_text = "\n" + quote_text
        self._comment.setPlainText(cur_text + quote_text)
        cur = self._comment.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        self._comment.setTextCursor(cur)
        self._comment.setFocus()
        self.raise_()
        self.activateWindow()

    # ── 透け具合 ────────────────────────────────────────────────────────────
    _OPACITY_MIN = 20   # これより薄いと、どこにあるか分からなくなる（設定の読み込みも同じ下限）

    def _build_opacity_button(self, settings):
        """◐ボタン。押すと透け具合のスライダーと「使っている間は透けさせない」を出す。"""
        from PySide6.QtWidgets import QWidgetAction
        btn = QToolButton()
        btn.setText("◐")
        btn.setFixedWidth(30)
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._opacity_btn = btn
        self._opacity_btn_on = None
        menu = QMenu(btn)
        box = QWidget(menu)
        bl = QVBoxLayout(box); bl.setContentsMargins(10, 6, 10, 6); bl.setSpacing(4)
        self._opacity_lbl = QLabel()
        self._opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self._opacity_slider.setRange(self._OPACITY_MIN, 100)
        self._opacity_slider.setSingleStep(5)
        self._opacity_slider.setPageStep(10)
        self._opacity_slider.setMinimumWidth(180)
        self._opacity_slider.setValue(self._opacity_value(settings))
        self._chk_opaque_active = QCheckBox("使っている間は透けさせない")
        self._chk_opaque_active.setToolTip(
            "ONにすると、このウインドウで書いている間は透けさせず、\n"
            "スレなど他のウインドウを触っている間だけ透けます")
        self._chk_opaque_active.setChecked(
            bool(getattr(settings, "post_dialog_opaque_active", False)))
        bl.addWidget(self._opacity_lbl)
        bl.addWidget(self._opacity_slider)
        bl.addWidget(self._chk_opaque_active)
        act = QWidgetAction(menu)
        act.setDefaultWidget(box)
        menu.addAction(act)
        btn.setMenu(menu)
        # 設定ファイルへの書き出しは少し待ってまとめる（スライダーを動かすたびに書かない）
        self._opacity_save_timer = QTimer(self)
        self._opacity_save_timer.setSingleShot(True)
        self._opacity_save_timer.setInterval(600)
        self._opacity_save_timer.timeout.connect(lambda: self._settings.save())
        self._opacity_slider.valueChanged.connect(self._on_opacity_changed)
        self._chk_opaque_active.toggled.connect(self._on_opacity_changed)
        # スライダーを出している間は、使っている最中でも今の値で見せる
        # （「使っている間は透けさせない」だと、動かしても何も変わらず分からない）
        self._opacity_preview = False
        menu.aboutToShow.connect(lambda: self._set_opacity_preview(True))
        menu.aboutToHide.connect(lambda: self._set_opacity_preview(False))
        self._update_opacity_label()
        self._apply_opacity()
        return btn

    @classmethod
    def _opacity_value(cls, settings) -> int:
        """設定の不透明度（%）。壊れた値・範囲外は丸める"""
        try:
            v = int(getattr(settings, "post_dialog_opacity", 100))
        except (TypeError, ValueError):
            v = 100
        return min(100, max(cls._OPACITY_MIN, v))

    def _update_opacity_label(self):
        v = self._opacity_slider.value()
        self._opacity_lbl.setText("透けない（100%）" if v >= 100 else f"不透明度 {v}%")
        self._opacity_btn.setToolTip(
            "返信ウインドウの透け具合" + ("" if v >= 100 else f"（今は {v}%）"))

    def _on_opacity_changed(self, *_):
        self._settings.post_dialog_opacity = self._opacity_slider.value()
        self._settings.post_dialog_opaque_active = self._chk_opaque_active.isChecked()
        self._update_opacity_label()
        self._apply_opacity()
        self._opacity_save_timer.start()

    def _set_opacity_preview(self, on: bool):
        self._opacity_preview = bool(on)
        self._apply_opacity()

    def _apply_opacity(self):
        """設定と今の状態から、ウインドウの不透明度を決めて当てる。

        「使っている間は透けさせない」がONで、このウインドウがアクティブな時は不透明。
        ただしスライダーを出している間は、今の値で見せる。"""
        v = self._opacity_value(self._settings)
        if (v < 100 and not getattr(self, "_opacity_preview", False)
                and bool(getattr(self._settings, "post_dialog_opaque_active", False))
                and self.isActiveWindow()):
            v = 100
        try:
            self.setWindowOpacity(v / 100.0)
        except RuntimeError:
            return
        # 透けさせている時はボタンの色を変えて、そうなっていると分かるようにする
        on = self._opacity_value(self._settings) < 100
        btn = getattr(self, "_opacity_btn", None)
        if btn is not None and on != self._opacity_btn_on:
            self._opacity_btn_on = on
            btn.setStyleSheet(
                "QToolButton{border:1px solid #555;border-radius:3px;padding:1px 4px;"
                + ("background:#224466;border-color:#4488cc;" if on else "") + "}"
                "QToolButton::menu-indicator{image:none;width:0;}")

    def changeEvent(self, event):
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.Type.ActivationChange:
            # 「使っている間は透けさせない」なら、アクティブかどうかで当て直す
            if getattr(self, "_opacity_slider", None) is not None:
                self._apply_opacity()
            if self.isActiveWindow() and getattr(self, "_roll_active", False):
                self.activate_tab.emit(self._resto)

    def _open_sample_window(self):
        """プレビュー（サンプル）クリック → 別ウインドウで画像を表示"""
        pix = getattr(self._preview_lbl, "_orig_pix", None)
        if not pix or pix.isNull():
            return
        _path = getattr(self, "_img_path", "") or ""
        w = getattr(self, "_sample_win", None)
        if w is not None and w.isVisible():
            w.set_image(pix, _path)
            w.raise_(); w.activateWindow()
            return
        self._sample_win = _SampleImageWindow(pix, self._settings, self, _path)
        self._sample_win.show()

    def _save_geometry(self):
        """サイズ・位置を設定に保存（roll_up中は縮小前サイズを使う）。

        潰れた高さは覚えない。覚えると次に開くレスウインドウまで
        タイトルバーだけで出てくる。"""
        self._settings.post_dialog_pos = [self.x(), self.y()]
        if getattr(self, "_rolled_up", False) or self._is_collapsed_h():
            sz = getattr(self, "_rolled_size", None)
            if sz is not None and sz.height() > self._ROLLED_H:
                self._settings.post_dialog_size = [sz.width(), sz.height()]
        else:
            self._settings.post_dialog_size = [self.width(), self.height()]

    def done(self, r):
        """投稿成功の accept()・Esc の reject() でも、×で閉じた時と同じ後片付けをする。
        accept()/reject() では closeEvent が来ないので、今までは投稿して閉じるたびに
        手書きのページ（QtWebEngineProcess を1つ抱える）・一時ファイルが残り、
        閉じた窓そのものもメインの窓の子として残り続けていた（要望4038）。"""
        super().done(r)
        self._teardown()
        self._dispose_when_idle()

    def closeEvent(self, event):
        self._teardown()
        super().closeEvent(event)
        self._dispose_when_idle()

    def _dispose_when_idle(self):
        """閉じた窓を消す。送信・うｐ・URLからの取り込みの途中なら、その結果を
        受け取ってから消す（投稿の控え・うｐの履歴と削除キーを落とさないため）。
        結果を受け取る所（_on_result / _on_upload_done / _on_url_attach_done）が
        終わりにもう一度呼ぶ。"""
        try:
            if self.isVisible():
                return
            if (getattr(self, "_post_inflight", False)
                    or getattr(self, "_upload_inflight", False)
                    or getattr(self, "_url_inflight", False)):
                return
            if getattr(self, "_disposed", False):
                return
            self._disposed = True
            self._cleanup_tmp()         # 閉じた後に届いた URL の画像などの一時ファイル
            self.deleteLater()
        except RuntimeError:
            pass

    def _teardown(self):
        if getattr(self, "_torn_down", False):
            return
        self._torn_down = True
        # 手書きの保留中デバウンス保存を確定させる（settings.tegaki_state は
        # 変更のたびにブリッジが更新済み。ここではタイマーを止めて即書き出す）
        if getattr(self, "_tegaki_bridge", None) is not None:
            try:
                self._tegaki_bridge.flush_now()
            except Exception:
                pass
        # サイズ・位置・分割位置を記憶
        self._save_geometry()
        # ピン状態を保存（投稿せずバツボタンで閉じても現在のON/OFFを反映する）
        if hasattr(self, "_pin_btn"):
            self._settings.post_dialog_pin = self._pin_btn.isChecked()
        if hasattr(self, "_preview_splitter"):
            self._settings.post_dialog_splitter = \
                self._preview_splitter.saveState().toHex().data().decode()
        if hasattr(self, "_preview_folder_splitter"):
            self._settings.post_dialog_splitter2 = \
                self._preview_folder_splitter.saveState().toHex().data().decode()
        self._settings.save()
        # キャンセル時に一時ファイルを削除
        self._cleanup_tmp()
        # WebEngineProfile より先に Page・View を破棄しないと警告が出るため明示的に削除
        if hasattr(self, '_tegaki_page') and self._tegaki_page is not None:
            # 破棄中のJS→Python呼び出しは、ブリッジを登録から外して断つ。
            # page.setWebChannel(None) で外すと、読み込み途中のページが繋ぎを
            # 取りに来た時に Qt(6.11) の中で落ちる（2BP ごと）。
            # channel は page の子なので、page と一緒に消える
            _ch = getattr(self, '_tegaki_channel', None)
            _br = getattr(self, '_tegaki_bridge', None)
            if _ch is not None and _br is not None:
                try:
                    _ch.deregisterObject(_br)
                except Exception:
                    pass
            self._tegaki_page.deleteLater()
            self._tegaki_page = None
        self._tegaki_channel = None
        if hasattr(self, '_tegaki_profile') and self._tegaki_profile is not None:
            self._tegaki_profile.deleteLater()
            self._tegaki_profile = None


_REVERSE_NG_HELP_TEXT = (
    "カタログを更新した時に NG の設定と一致するスレッドを\n"
    "ピップアップしてくれる機能です\n\n"
    "仕様\n"
    "・一度にピップアップ出来るスレッド数は設定値まで（デフォルト99件）\n"
    "  (4つ以上ある場合は次の更新時にピップアップされます)\n"
    "・一度ピップアップされたスレッドは反応しません\n"
    "・一度開いた事のあるスレッドにも反応しません\n"
    "・NGでは無いのでNG処理はされません ご安心を...\n"
    "・カタログのみ適用されます"
)


class _ReverseNgHelpLabel(QLabel):
    """「逆NGって何？」リンクラベル — クリック or 1秒ホバーでポップアップ表示"""
    def __init__(self, parent=None):
        super().__init__('<a href="#">逆NGって何？</a>', parent)
        self.setOpenExternalLinks(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._show_popup)
        self.linkActivated.connect(lambda _: self._show_popup())

    def _show_popup(self):
        from PySide6.QtWidgets import QToolTip
        from PySide6.QtCore import QPoint
        pos = self.mapToGlobal(QPoint(0, self.height()))
        QToolTip.showText(pos, _REVERSE_NG_HELP_TEXT, self, self.rect(), 8000)

    def enterEvent(self, event):
        self._timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._timer.stop()
        super().leaveEvent(event)


# ══════════════════════════════════════════════════════════════════════════════
# NG画像一括修正ダイアログ
# ══════════════════════════════════════════════════════════════════════════════

class NgImageBulkEditDialog(QDialog):
    """複数NG画像の一括修正ダイアログ。
    チェックした項目だけを選択中の全エントリに上書き適用する。"""

    def __init__(self, entries: list[dict], parent=None):
        super().__init__(parent)
        self._entries = entries
        self.setWindowTitle(f"NG画像の一括修正 ({len(entries)} 件)")
        self.resize(380, 280)
        self._result: list[dict] | None = None
        self._build()

    def _build(self):
        lay = QVBoxLayout(self)
        note = QLabel(f"☑ チェックした項目を {len(self._entries)} 件まとめて変更します。\n"
                      "チェックしていない項目は変更されません。")
        note.setStyleSheet("font-size:9pt;color:#555;")
        note.setWordWrap(True)
        lay.addWidget(note)

        # ── NG対象 ──────────────────────────────────────────────────
        self._chk_type = QCheckBox("NG対象を変更する")
        lay.addWidget(self._chk_type)
        type_row = QHBoxLayout(); type_row.addSpacing(20)
        self._rb_ng  = QRadioButton("NG")
        self._rb_rev = QRadioButton("逆NG")
        self._rb_ng.setChecked(True)
        tg = QButtonGroup(self); tg.addButton(self._rb_ng); tg.addButton(self._rb_rev)
        type_row.addWidget(self._rb_ng); type_row.addWidget(self._rb_rev); type_row.addStretch()
        lay.addLayout(type_row)

        # ── 有効/無効 ───────────────────────────────────────────────
        self._chk_enabled = QCheckBox("有効/無効を変更する")
        lay.addWidget(self._chk_enabled)
        en_row = QHBoxLayout(); en_row.addSpacing(20)
        self._rb_enabled  = QRadioButton("有効")
        self._rb_disabled = QRadioButton("無効")
        self._rb_enabled.setChecked(True)
        eg = QButtonGroup(self); eg.addButton(self._rb_enabled); eg.addButton(self._rb_disabled)
        en_row.addWidget(self._rb_enabled); en_row.addWidget(self._rb_disabled); en_row.addStretch()
        lay.addLayout(en_row)

        # ── 有効期限 ────────────────────────────────────────────────
        self._chk_expires = QCheckBox("有効期限を変更する")
        lay.addWidget(self._chk_expires)
        exp_row = QHBoxLayout(); exp_row.addSpacing(20)
        self._cmb_expires = _NoWheelComboBox()
        self._cmb_expires.addItems(["無制限", "1日", "3日", "7日", "14日", "30日"])
        self._cmb_expires.setFixedWidth(100)
        exp_row.addWidget(self._cmb_expires); exp_row.addStretch()
        lay.addLayout(exp_row)

        # ── 表示モード ──────────────────────────────────────────────
        self._chk_hide_mode = QCheckBox("表示モードを変更する")
        lay.addWidget(self._chk_hide_mode)
        hm_row = QHBoxLayout(); hm_row.addSpacing(20)
        self._rb_hide_image = QRadioButton("画像のみ透明")
        self._rb_hide_res   = QRadioButton("レス全体を非表示")
        self._rb_hide_image.setChecked(True)
        hm_grp = QButtonGroup(self)
        hm_grp.addButton(self._rb_hide_image); hm_grp.addButton(self._rb_hide_res)
        hm_row.addWidget(self._rb_hide_image); hm_row.addWidget(self._rb_hide_res); hm_row.addStretch()
        lay.addLayout(hm_row)

        # 連動
        def _sync():
            for w in [self._rb_ng, self._rb_rev]:
                w.setEnabled(self._chk_type.isChecked())
            for w in [self._rb_enabled, self._rb_disabled]:
                w.setEnabled(self._chk_enabled.isChecked())
            self._cmb_expires.setEnabled(self._chk_expires.isChecked())
            for w in [self._rb_hide_image, self._rb_hide_res]:
                w.setEnabled(self._chk_hide_mode.isChecked())
        _sync()
        for chk in [self._chk_type, self._chk_enabled, self._chk_expires, self._chk_hide_mode]:
            chk.toggled.connect(lambda _: _sync())

        lay.addStretch()
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル(C)")
        btns.accepted.connect(self._ok); btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _ok(self):
        import datetime, copy
        _exp_days = {"無制限": 0, "1日": 1, "3日": 3, "7日": 7, "14日": 14, "30日": 30}
        result = []
        for entry in self._entries:
            e = copy.deepcopy(entry)
            if self._chk_type.isChecked():
                e["is_reverse_ng"] = self._rb_rev.isChecked()
            if self._chk_enabled.isChecked():
                e["enabled"] = self._rb_enabled.isChecked()
            if self._chk_expires.isChecked():
                days = _exp_days.get(self._cmb_expires.currentText(), 0)
                e["expires"] = self._cmb_expires.currentText()
                e["expires_at"] = (
                    (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
                    if days > 0 else ""
                )
            if self._chk_hide_mode.isChecked():
                e["hide_mode"] = "res" if self._rb_hide_res.isChecked() else "image"
            result.append(e)
        self._result = result
        self.accept()

    def get_result(self) -> list[dict] | None:
        return self._result


# ══════════════════════════════════════════════════════════════════════════════
# NGワード一括修正ダイアログ
# ══════════════════════════════════════════════════════════════════════════════

class NgWordBulkEditDialog(QDialog):
    """複数NGワードの一括修正ダイアログ。
    チェックした項目だけを選択中の全エントリに上書き適用する。"""

    def __init__(self, entries: list[dict], parent=None):
        super().__init__(parent)
        self._entries = entries
        self.setWindowTitle(f"NGワードの一括修正 ({len(entries)} 件)")
        self.resize(420, 420)
        self._result: list[dict] | None = None
        self._build()

    def _build(self):
        lay = QVBoxLayout(self)
        note = QLabel(f"☑ チェックした項目を {len(self._entries)} 件まとめて変更します。\n"
                      "チェックしていない項目は変更されません。")
        note.setStyleSheet("font-size:9pt;color:#555;")
        note.setWordWrap(True)
        lay.addWidget(note)

        # ── NGタイプ ────────────────────────────────────────────────
        self._chk_type = QCheckBox("NGタイプを変更する")
        lay.addWidget(self._chk_type)
        type_row = QHBoxLayout()
        type_row.addSpacing(20)
        self._type_grp = QButtonGroup(self)
        _types = [("NGワード", "ng"), ("逆NG", "reverse_ng"),
                  ("置換", "replace"), ("芝刈り置換", "mow_replace")]
        for i, (lbl, _) in enumerate(_types):
            rb = QRadioButton(lbl); self._type_grp.addButton(rb, i)
            type_row.addWidget(rb)
        self._type_grp.button(0).setChecked(True)
        lay.addLayout(type_row)

        # ── 有効/無効 ───────────────────────────────────────────────
        self._chk_enabled = QCheckBox("有効/無効を変更する")
        lay.addWidget(self._chk_enabled)
        en_row = QHBoxLayout(); en_row.addSpacing(20)
        self._rb_enabled  = QRadioButton("有効")
        self._rb_disabled = QRadioButton("無効")
        self._rb_enabled.setChecked(True)
        en_grp = QButtonGroup(self); en_grp.addButton(self._rb_enabled); en_grp.addButton(self._rb_disabled)
        en_row.addWidget(self._rb_enabled); en_row.addWidget(self._rb_disabled); en_row.addStretch()
        lay.addLayout(en_row)

        # ── 有効期限 ────────────────────────────────────────────────
        self._chk_expires = QCheckBox("有効期限を変更する")
        lay.addWidget(self._chk_expires)
        exp_row = QHBoxLayout(); exp_row.addSpacing(20)
        self._cmb_expires = _NoWheelComboBox()
        self._cmb_expires.addItems(["無制限", "1日", "3日", "7日", "14日", "30日"])
        self._cmb_expires.setFixedWidth(100)
        exp_row.addWidget(self._cmb_expires); exp_row.addStretch()
        lay.addLayout(exp_row)

        # ── 通知 ────────────────────────────────────────────────────
        self._chk_notify_chg = QCheckBox("通知設定を変更する")
        lay.addWidget(self._chk_notify_chg)
        ntf_row = QHBoxLayout(); ntf_row.addSpacing(20)
        self._rb_notify_on  = QRadioButton("通知する")
        self._rb_notify_off = QRadioButton("通知しない")
        self._rb_notify_off.setChecked(True)
        ntf_grp = QButtonGroup(self)
        ntf_grp.addButton(self._rb_notify_on); ntf_grp.addButton(self._rb_notify_off)
        self._cmb_notify_type = _NoWheelComboBox()
        self._cmb_notify_type.addItems(["効果音", "棒読みちゃん"])
        self._cmb_notify_type.setFixedWidth(110)
        ntf_row.addWidget(self._rb_notify_on); ntf_row.addWidget(self._rb_notify_off)
        ntf_row.addWidget(self._cmb_notify_type); ntf_row.addStretch()
        lay.addLayout(ntf_row)

        # ── 適用範囲 ────────────────────────────────────────────────
        self._chk_scope_chg = QCheckBox("適用範囲を変更する")
        lay.addWidget(self._chk_scope_chg)
        scope_box = QGroupBox(); scope_lay = QHBoxLayout(scope_box)
        scope_lay.setContentsMargins(20, 4, 4, 4)
        self._sc_body    = QCheckBox("レス本文")
        self._sc_name    = QCheckBox("名前")
        self._sc_subject = QCheckBox("題名")
        self._sc_mail    = QCheckBox("メール")
        self._sc_id      = QCheckBox("ID")
        self._sc_ip      = QCheckBox("IP/Host")
        self._sc_catalog = QCheckBox("カタログ")
        for w in [self._sc_body, self._sc_name, self._sc_subject,
                  self._sc_mail, self._sc_id, self._sc_ip, self._sc_catalog]:
            scope_lay.addWidget(w)
        scope_lay.addStretch()
        lay.addWidget(scope_box)

        # 各コントロールの有効/無効をチェックボックスと連動
        def _sync():
            for w in [self._type_grp.button(i) for i in range(4)]:
                w.setEnabled(self._chk_type.isChecked())
            for w in [self._rb_enabled, self._rb_disabled]:
                w.setEnabled(self._chk_enabled.isChecked())
            self._cmb_expires.setEnabled(self._chk_expires.isChecked())
            for w in [self._rb_notify_on, self._rb_notify_off, self._cmb_notify_type]:
                w.setEnabled(self._chk_notify_chg.isChecked())
            scope_box.setEnabled(self._chk_scope_chg.isChecked())
        _sync()
        for chk in [self._chk_type, self._chk_enabled, self._chk_expires,
                    self._chk_notify_chg, self._chk_scope_chg]:
            chk.toggled.connect(lambda _: _sync())

        lay.addStretch()
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル(C)")
        btns.accepted.connect(self._ok); btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _ok(self):
        import datetime, copy
        _type_vals = ["ng", "reverse_ng", "replace", "mow_replace"]
        _exp_days  = {"無制限": 0, "1日": 1, "3日": 3, "7日": 7, "14日": 14, "30日": 30}
        _notify_types = ["sound", "bouyomi"]

        result = []
        for entry in self._entries:
            e = copy.deepcopy(entry)
            if self._chk_type.isChecked():
                e["ng_type"] = _type_vals[self._type_grp.checkedId()]
            if self._chk_enabled.isChecked():
                e["enabled"] = self._rb_enabled.isChecked()
            if self._chk_expires.isChecked():
                days = _exp_days.get(self._cmb_expires.currentText(), 0)
                e["expires_at"] = (
                    (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
                    if days > 0 else ""
                )
            if self._chk_notify_chg.isChecked():
                e["notify"]      = self._rb_notify_on.isChecked()
                e["notify_type"] = _notify_types[self._cmb_notify_type.currentIndex()]
            if self._chk_scope_chg.isChecked():
                e["scope_body"]    = self._sc_body.isChecked()
                e["scope_name"]    = self._sc_name.isChecked()
                e["scope_subject"] = self._sc_subject.isChecked()
                e["scope_mail"]    = self._sc_mail.isChecked()
                e["scope_id"]      = self._sc_id.isChecked()
                e["scope_ip"]      = self._sc_ip.isChecked()
                e["scope_catalog"] = self._sc_catalog.isChecked()
            result.append(e)
        self._result = result
        self.accept()

    def get_result(self) -> list[dict] | None:
        return self._result


# NGワード追加/修正ダイアログ
# ══════════════════════════════════════════════════════════════════════════════

class NgWordPickDialog(QDialog):
    """スレ文を見せて、NGにする語句を切り出させるダイアログ。

    カタログの右クリックから使う。スレ文をそのままNGワードにすると効きすぎる
    ので、本文から選んだ部分だけを次のNGワード追加ダイアログへ渡す。"""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("NGにする語句を選ぶ")
        self.resize(460, 300)
        self._text = text or ""
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("スレ文の中から、NGにしたい部分を選んでください。\n"
                             "選ばずにOKすると、下の入力欄の内容を使います。"))
        self._view = QTextEdit()
        self._view.setPlainText(self._text)
        self._view.setReadOnly(True)
        self._view.selectionChanged.connect(self._on_selection)
        lay.addWidget(self._view, 1)
        _row = QHBoxLayout()
        _row.addWidget(QLabel("NGワード:"))
        self._edit = QLineEdit()
        self._edit.setPlaceholderText("本文をドラッグで選ぶか、直接入力")
        _row.addWidget(self._edit, 1)
        lay.addLayout(_row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル(C)")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        QTimer.singleShot(0, self._edit.setFocus)

    def _on_selection(self):
        _s = self._view.textCursor().selectedText().strip()
        if _s:
            # QTextEdit の選択は改行が U+2029 になるので戻す
            self._edit.setText(_s.replace(" ", "\n"))

    def get_word(self) -> str:
        return self._edit.text().strip()


class NgWordEditDialog(QDialog):
    """NGワードの追加・修正ダイアログ"""
    def __init__(self, ng_entry: dict | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("NGワードの追加" if ng_entry is None else "NGワードの修正")
        self.resize(440, 340)
        self._result: dict | None = None
        self._build(ng_entry or {})

    def _build(self, d: dict):
        lay = QVBoxLayout(self)

        # ── NGタイプ ラジオボタン ──────────────────────────────────
        type_lay = QHBoxLayout()
        self._type_grp = QButtonGroup(self)
        _types = [("NGワード", "ng"), ("逆NG", "reverse_ng"),
                  ("置換", "replace"), ("芝刈り置換", "mow_replace")]
        for i, (lbl, val) in enumerate(_types):
            rb = QRadioButton(lbl)
            self._type_grp.addButton(rb, i)
            type_lay.addWidget(rb)
        type_lay.addStretch()
        cur_type = d.get("ng_type", "ng")
        _type_map = {"ng": 0, "reverse_ng": 1, "replace": 2, "mow_replace": 3}
        btn = self._type_grp.button(_type_map.get(cur_type, 0))
        if btn: btn.setChecked(True)
        lay.addLayout(type_lay)

        # ── 適用範囲 ──────────────────────────────────────────────
        self._scope_box = QGroupBox("適用範囲")
        scope_grid = QHBoxLayout(self._scope_box)
        left_col = QVBoxLayout(); right_col = QVBoxLayout()

        self._chk_body    = QCheckBox("レス本文");    left_col.addWidget(self._chk_body)
        self._chk_mail    = QCheckBox("メール");      left_col.addWidget(self._chk_mail)
        self._chk_catalog = QCheckBox("カタログ");   left_col.addWidget(self._chk_catalog)

        # 右列ヘッダー行に「逆NGって何？」ヘルプラベル
        name_row = QHBoxLayout()
        self._chk_name = QCheckBox("名前/トリップ"); name_row.addWidget(self._chk_name)
        rev_help = _ReverseNgHelpLabel()
        name_row.addStretch(); name_row.addWidget(rev_help)
        right_col.addLayout(name_row)

        self._chk_id      = QCheckBox("ID");          right_col.addWidget(self._chk_id)
        sub_row = QHBoxLayout()
        self._chk_subject = QCheckBox("題名");        sub_row.addWidget(self._chk_subject)
        self._chk_ip      = QCheckBox("IP/Host");     sub_row.addWidget(self._chk_ip)
        right_col.addLayout(sub_row)

        scope_grid.addLayout(left_col); scope_grid.addLayout(right_col)
        lay.addWidget(self._scope_box)

        # デフォルト選択
        self._chk_body.setChecked(d.get("scope_body", True))
        self._chk_name.setChecked(d.get("scope_name", False))
        self._chk_subject.setChecked(d.get("scope_subject", False))
        self._chk_mail.setChecked(d.get("scope_mail", False))
        self._chk_id.setChecked(d.get("scope_id", False))
        self._chk_ip.setChecked(d.get("scope_ip", False))
        self._chk_catalog.setChecked(d.get("scope_catalog", False))

        # ── マッチングパターン ────────────────────────────────────
        form = QFormLayout()
        self._pattern_lbl = QLabel("マッチングパターン (正規表現)")
        self._pattern = QLineEdit(d.get("pattern", ""))
        self._pattern.setPlaceholderText("（正規表現）")
        form.addRow(self._pattern_lbl, self._pattern)

        self._replace_lbl = QLabel("置換文字列")
        self._replace = QLineEdit(d.get("replace_str", ""))
        form.addRow(self._replace_lbl, self._replace)
        lay.addLayout(form)

        # ── 有効期限 ──────────────────────────────────────────────
        exp_lay = QHBoxLayout()
        exp_lay.addWidget(QLabel("有効期限"))
        self._expires = QComboBox()
        self._expires.addItems(["無制限", "1日", "3日", "7日", "14日", "30日"])
        self._expires.setFixedWidth(100)
        cur_exp = d.get("expires", "無制限")
        idx = self._expires.findText(cur_exp)
        self._expires.setCurrentIndex(idx if idx >= 0 else 0)
        exp_lay.addWidget(self._expires); exp_lay.addStretch()
        lay.addLayout(exp_lay)

        # ── 通知 ──────────────────────────────────────────────────
        notify_lay = QHBoxLayout()
        self._chk_notify = QCheckBox("通知する")
        self._chk_notify.setChecked(d.get("notify", False))
        notify_lay.addWidget(self._chk_notify)
        self._cmb_notify_type = QComboBox()
        self._cmb_notify_type.addItems(["効果音", "棒読みちゃん"])
        ntype = d.get("notify_type", "sound")
        self._cmb_notify_type.setCurrentIndex(0 if ntype == "sound" else 1)
        self._cmb_notify_type.setFixedWidth(120)
        notify_lay.addWidget(self._cmb_notify_type)
        notify_lay.addStretch()
        lay.addLayout(notify_lay)

        def _update_notify_enabled():
            self._cmb_notify_type.setEnabled(self._chk_notify.isChecked())
        self._chk_notify.toggled.connect(_update_notify_enabled)
        _update_notify_enabled()

        lay.addStretch()

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル(C)")
        btns.accepted.connect(self._ok); btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        # ── タイプ切り替え時のUI更新 ──────────────────────────────
        self._type_grp.idClicked.connect(lambda _: self._update_type_ui())
        self._update_type_ui()
        # 追加時はパターン欄にフォーカス
        QTimer.singleShot(0, self._pattern.setFocus)

    def _update_type_ui(self):
        idx = self._type_grp.checkedId()
        is_mow = (idx == 3)  # 芝刈り置換
        is_rep = (idx in (2, 3))  # 置換 or 芝刈り
        is_rev = (idx == 1)  # 逆NG

        # 置換文字列: 置換/芝刈りで有効（逆NGは置換しないので無効）
        self._replace.setEnabled(is_rep)
        self._replace_lbl.setEnabled(is_rep)
        if is_mow and not self._replace.text():
            self._replace.setText(".")

        # 適用範囲: 芝刈り置換／逆NG でグレーアウト。
        #   芝刈り置換 → レス本文固定
        #   逆NG       → カタログのタイトルのみで判定するため適用範囲の選択は無意味
        self._scope_box.setEnabled(not is_mow and not is_rev)
        # マッチングパターン: 芝刈り置換のみ不要（逆NGはキーワードとして必須なので有効のまま）
        self._pattern.setEnabled(not is_mow)
        self._pattern_lbl.setEnabled(not is_mow)
        if is_mow:
            self._chk_body.setChecked(True)

    def _ok(self):
        idx = self._type_grp.checkedId()
        is_mow = (idx == 3)
        is_rev = (idx == 1)   # 逆NG（カタログのタイトルのみで判定。適用範囲/置換は持たない）

        pat = self._pattern.text().strip()
        # 芝刈り置換はパターン不要
        if not is_mow and not pat:
            QMessageBox.warning(self, "入力エラー", "マッチングパターンを入力してください")
            return

        _type_vals = ["ng", "reverse_ng", "replace", "mow_replace"]
        exp_text = self._expires.currentText()

        import datetime
        _exp_days = {"無制限": 0, "1日": 1, "3日": 3, "7日": 7, "14日": 14, "30日": 30}
        days = _exp_days.get(exp_text, 0)
        expires_at = ""
        if days > 0:
            expires_at = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()

        # 逆NGは「カタログのタイトルのみで判定」に固定する。適用範囲は
        # scope_catalog のみ True（他は False）、置換文字列は持たない（空）。
        _no_scope = is_mow or is_rev
        _notify_types = ["sound", "bouyomi"]
        self._result = {
            "pattern":       pat,
            "is_regex":      True,
            "enabled":       True,
            "ng_type":       _type_vals[idx] if 0 <= idx < 4 else "ng",
            "scope_body":    True if is_mow else (False if is_rev else self._chk_body.isChecked()),
            "scope_name":    False if _no_scope else self._chk_name.isChecked(),
            "scope_subject": False if _no_scope else self._chk_subject.isChecked(),
            "scope_mail":    False if _no_scope else self._chk_mail.isChecked(),
            "scope_id":      False if _no_scope else self._chk_id.isChecked(),
            "scope_ip":      False if _no_scope else self._chk_ip.isChecked(),
            "scope_catalog": True if is_rev else (False if is_mow else self._chk_catalog.isChecked()),
            "replace_str":   "" if is_rev else self._replace.text(),
            "expires":       exp_text,
            "expires_at":    expires_at,
            "notify":        self._chk_notify.isChecked(),
            "notify_type":   _notify_types[self._cmb_notify_type.currentIndex()],
        }
        self.accept()

    def get_result(self) -> dict | None:
        return self._result


# ══════════════════════════════════════════════════════════════════════════════
# NG画像追加/修正ダイアログ
# ══════════════════════════════════════════════════════════════════════════════

class NgImageEditDialog(QDialog):
    """NG画像の追加・修正ダイアログ"""
    def __init__(self, ng_entry: dict | None = None, parent=None,
                 is_new: bool = False):
        super().__init__(parent)
        # is_new: 右クリック登録のように、初期値を入れた状態で「追加」する場合
        self.setWindowTitle("NG画像の追加"
                            if (ng_entry is None or is_new) else "NG画像の修正")
        self.resize(400, 380)
        self._result: dict | None = None
        self._build(ng_entry or {})

    def _build(self, d: dict):
        import hashlib
        lay = QVBoxLayout(self)

        # ── 一致方法 ──────────────────────────────────────────────
        self._method_grp = QButtonGroup(self)
        self._rb_typesize = QRadioButton("画像の拡張子・幅・高さ・サイズと一致")
        self._rb_file     = QRadioButton("このファイルと一致")
        self._rb_md5      = QRadioButton("MD5ハッシュと一致")
        self._rb_similar  = QRadioButton("似ている画像と一致（縮小・再圧縮された同じ画像）")
        self._rb_similar.setToolTip(
            "見た目を64bitに潰したハッシュで比べます。\n"
            "MD5と違い、縮小されたり貼り直しで再圧縮された同じ画像も拾えます。\n"
            "左右反転や大きく切り抜かれたものは拾えません。")
        self._method_grp.addButton(self._rb_typesize, 0)
        self._method_grp.addButton(self._rb_file,     1)
        self._method_grp.addButton(self._rb_md5,      2)
        self._method_grp.addButton(self._rb_similar,  3)
        lay.addWidget(self._rb_typesize)
        lay.addWidget(self._rb_file)
        lay.addWidget(self._rb_md5)
        lay.addWidget(self._rb_similar)

        # ── タイプ/サイズ設定 ────────────────────────────────────
        self._typesize_w = QWidget()
        tsf = QFormLayout(self._typesize_w)
        self._img_type = QComboBox()
        self._img_type.addItems(["JPG", "PNG", "GIF", "WEBP", "BMP", "ANY"])
        self._img_type.setCurrentText(d.get("image_type", "JPG"))
        tsf.addRow("画像のタイプ", self._img_type)

        self._img_w = QSpinBox(); self._img_w.setRange(0, 99999)
        self._img_w.setSuffix(" px"); self._img_w.setValue(d.get("width", 0))
        tsf.addRow("画像の幅（単位:ピクセル）", self._img_w)

        self._img_h = QSpinBox(); self._img_h.setRange(0, 99999)
        self._img_h.setSuffix(" px"); self._img_h.setValue(d.get("height", 0))
        tsf.addRow("画像の高さ（単位:ピクセル）", self._img_h)

        size_row = QHBoxLayout()
        self._size_min = QSpinBox(); self._size_min.setRange(0, 999999999)
        self._size_min.setValue(d.get("size_min", 0))
        self._size_max = QSpinBox(); self._size_max.setRange(0, 999999999)
        self._size_max.setValue(d.get("size_max", 0))
        size_row.addWidget(self._size_min); size_row.addWidget(QLabel("〜"))
        size_row.addWidget(self._size_max); size_row.addStretch()
        tsf.addRow("画像のサイズ（単位:byte）", size_row)
        lay.addWidget(self._typesize_w)

        # ── ファイル一致 ──────────────────────────────────────────
        self._file_w = QWidget()
        file_lay = QVBoxLayout(self._file_w)
        file_row = QHBoxLayout()
        self._file_path = QLineEdit(d.get("file_path", ""))
        file_row.addWidget(self._file_path)
        browse_btn = QPushButton("…"); browse_btn.setFixedWidth(28)
        def _browse():
            p, _ = QFileDialog.getOpenFileName(self, "ファイルを選択", "", "画像 (*.jpg *.jpeg *.png *.gif *.webp);;全て (*)")
            if p: self._file_path.setText(p)
        browse_btn.clicked.connect(_browse)
        file_row.addWidget(browse_btn); file_lay.addLayout(file_row)

        calc_btn = QPushButton("ファイルバイナリからMD5ハッシュを計算する")
        def _calc_md5():
            path = self._file_path.text().strip()
            if not path:
                QMessageBox.warning(self, "エラー", "ファイルパスを入力してください"); return
            try:
                with open(path, "rb") as f:
                    md5 = hashlib.md5(f.read()).hexdigest()
                self._md5_edit.setText(md5)
                self._rb_md5.setChecked(True)
                self._update_method_ui()
            except Exception as e:
                QMessageBox.warning(self, "エラー", str(e))
        calc_btn.clicked.connect(_calc_md5)
        file_lay.addWidget(calc_btn)
        lay.addWidget(self._file_w)

        # ── MD5 ──────────────────────────────────────────────────
        self._md5_w = QWidget()
        md5_lay = QFormLayout(self._md5_w)
        self._md5_edit = QLineEdit(d.get("md5", ""))
        self._md5_edit.setPlaceholderText("32文字の16進数ハッシュ")
        md5_lay.addRow("MD5ハッシュ値", self._md5_edit)
        lay.addWidget(self._md5_w)

        # ── 似ている画像 ──────────────────────────────────────────
        self._sim_w = QWidget()
        sim_lay = QFormLayout(self._sim_w)
        self._dhash_edit = QLineEdit(d.get("dhash", ""))
        self._dhash_edit.setPlaceholderText("16文字の16進数")
        # 入れ物のウィジェットに載せる。QFormLayout.addRow() へ裸のレイアウトを
        # 渡すと、PySide6が持ち主を見失って終了時に落ちることがある。
        _dh_box = QWidget()
        _dh_row = QHBoxLayout(_dh_box)
        _dh_row.setContentsMargins(0, 0, 0, 0)
        _dh_row.addWidget(self._dhash_edit)
        _dh_btn = QPushButton("画像から計算")
        _dh_btn.setToolTip("画像ファイルを選んで、見た目のハッシュを計算します")

        def _calc_dhash():
            from futaba2b_settings import compute_dhash_file
            p, _ = QFileDialog.getOpenFileName(
                self, "画像を選択", "",
                "画像 (*.jpg *.jpeg *.png *.gif *.webp);;全て (*)")
            if not p:
                return
            h = compute_dhash_file(p)
            if not h:
                QMessageBox.warning(self, "エラー", "画像を読み込めませんでした")
                return
            self._dhash_edit.setText(h)
            if not self._file_path.text().strip():
                self._file_path.setText(p)
        _dh_btn.clicked.connect(_calc_dhash)
        _dh_row.addWidget(_dh_btn)

        # 既存のMD5エントリを「似ている画像」に切り替える時の移行用。
        # 登録時に控えた本画像URLがキャッシュに残っていればそこから計算できる。
        self._sim_known_urls = list(d.get("known_urls", []) or [])
        if self._sim_known_urls:
            _kb = QPushButton("登録済み画像から")
            _kb.setToolTip("このNGを登録した時の画像がキャッシュに残っていれば、\n"
                           "そこから見た目のハッシュを計算します")

            def _calc_from_known():
                from futaba2b_settings import compute_dhash_file, NgFilter
                _nf = NgFilter.__new__(NgFilter)   # パス解決だけ借りる
                for _u in self._sim_known_urls:
                    _p = NgFilter._get_cached_path(_nf, _u)
                    if not _p:
                        continue
                    _h = compute_dhash_file(_p)
                    if _h:
                        self._dhash_edit.setText(_h)
                        return
                QMessageBox.information(
                    self, "見つかりません",
                    "登録時の画像がキャッシュに残っていませんでした。\n"
                    "画像ファイルを選んで計算してください。")
            _kb.clicked.connect(_calc_from_known)
            _dh_row.addWidget(_kb)
        sim_lay.addRow("見た目のハッシュ", _dh_box)
        self._sim_level = QComboBox()
        self._sim_level.addItems([
            "厳しい（ほぼ同じ画像だけ）",
            "普通（少し加工されたものまで）",
            "緩い（切り抜きも拾う・誤爆あり）"])
        _lv = d.get("similar_level", 0)
        self._sim_level.setCurrentIndex(_lv if isinstance(_lv, int) and 0 <= _lv <= 2 else 0)
        sim_lay.addRow("似ている度合い", self._sim_level)
        _sim_note = QLabel(
            "縮小・再圧縮された同じ画像を拾います。左右反転や大きな切り抜きは拾えません。\n"
            "判定にはダウンロード済みの画像が要ります（先読みONだと効きやすい）。")
        _sim_note.setStyleSheet("color:#666;")
        _sim_note.setWordWrap(True)
        sim_lay.addRow(_sim_note)
        lay.addWidget(self._sim_w)

        # ── 有効期限 ──────────────────────────────────────────────
        exp_lay = QHBoxLayout()
        exp_lay.addWidget(QLabel("有効期限"))
        self._expires = QComboBox()
        self._expires.addItems(["無制限", "1日", "3日", "7日", "14日", "30日"])
        self._expires.setFixedWidth(100)
        cur_exp = d.get("expires", "無制限")
        idx = self._expires.findText(cur_exp)
        self._expires.setCurrentIndex(idx if idx >= 0 else 0)
        exp_lay.addWidget(self._expires); exp_lay.addStretch()
        lay.addLayout(exp_lay)

        # ── 逆NG チェック ──────────────────────────────────────────
        rev_row = QHBoxLayout()
        self._chk_reverse = QCheckBox("★ 逆NG ★")
        self._chk_reverse.setChecked(d.get("is_reverse_ng", False))
        rev_row.addWidget(self._chk_reverse)
        rev_link = QLabel('<a href="#">逆NGって何？</a>')
        rev_link.setOpenExternalLinks(False)
        rev_row.addWidget(rev_link); rev_row.addStretch()
        lay.addLayout(rev_row)
        # 逆NG画像は隠さず目立たせる（ピックアップ）。届いた時に音でも知らせられる。
        self._chk_img_notify = QCheckBox("逆NGにマッチした画像が届いたら効果音で知らせる")
        self._chk_img_notify.setChecked(bool(d.get("notify", False)))
        self._chk_img_notify.setToolTip(
            "逆NGの画像を含む新着レスが来た時に theme/ng_se.wav を鳴らします。\n"
            "同じレスで繰り返し鳴らないよう、1レスにつき1回だけです。\n"
            "逆NGのときだけ使います。")
        self._chk_img_notify.setEnabled(self._chk_reverse.isChecked())
        self._chk_reverse.toggled.connect(self._chk_img_notify.setEnabled)
        lay.addWidget(self._chk_img_notify)

        # ── 表示モード ────────────────────────────────────────────
        hide_box = QGroupBox("NGにマッチした場合の表示")
        hide_lay = QVBoxLayout(hide_box)
        self._hide_mode_grp = QButtonGroup(self)
        self._rb_hide_image = QRadioButton("画像のみ透明表示（クリックで展開可）")
        self._rb_hide_res   = QRadioButton("レス全体を非表示")
        self._hide_mode_grp.addButton(self._rb_hide_image, 0)
        self._hide_mode_grp.addButton(self._rb_hide_res,   1)
        hide_lay.addWidget(self._rb_hide_image)
        hide_lay.addWidget(self._rb_hide_res)
        _hide_mode = d.get("hide_mode", "image")
        if _hide_mode == "res":
            self._rb_hide_res.setChecked(True)
        else:
            self._rb_hide_image.setChecked(True)
        lay.addWidget(hide_box)

        # ── 説明 ──────────────────────────────────────────────────
        desc_lay = QFormLayout()
        self._description = QLineEdit(d.get("description", ""))
        desc_lay.addRow("説明", self._description)
        lay.addLayout(desc_lay)

        lay.addStretch()
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル(C)")
        btns.accepted.connect(self._ok); btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        # 初期選択
        _method_map = {"type_size": 0, "file": 1, "md5": 2, "similar": 3}
        btn = self._method_grp.button(_method_map.get(d.get("method", "md5"), 2))
        if btn: btn.setChecked(True)
        self._method_grp.idClicked.connect(lambda _: self._update_method_ui())
        self._update_method_ui()

    def _update_method_ui(self):
        idx = self._method_grp.checkedId()
        self._typesize_w.setVisible(idx == 0)
        self._file_w.setVisible(idx == 1)
        self._md5_w.setVisible(idx == 2)
        self._sim_w.setVisible(idx == 3)

    def _ok(self):
        idx = self._method_grp.checkedId()
        _methods = ["type_size", "file", "md5", "similar"]
        exp_text = self._expires.currentText()

        import datetime
        _exp_days = {"無制限": 0, "1日": 1, "3日": 3, "7日": 7, "14日": 14, "30日": 30}
        days = _exp_days.get(exp_text, 0)
        expires_at = ""
        if days > 0:
            expires_at = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()

        entry = {
            "enabled":       True,
            "method":        _methods[idx] if 0 <= idx < len(_methods) else "md5",
            "image_type":    self._img_type.currentText(),
            "width":         self._img_w.value(),
            "height":        self._img_h.value(),
            "size_min":      self._size_min.value(),
            "size_max":      self._size_max.value(),
            "file_path":     self._file_path.text().strip(),
            "md5":           self._md5_edit.text().strip(),
            "dhash":         self._dhash_edit.text().strip().lower(),
            "similar_level": self._sim_level.currentIndex(),
            # last_hit は入れない。修正のたびに最終ヒット日が消えてしまうため、
            # 呼び出し側で元の値を引き継ぐ（新規なら未設定＝空扱い）。
            "expires":       exp_text,
            "expires_at":    expires_at,
            "is_reverse_ng": self._chk_reverse.isChecked(),
            "notify":        (self._chk_reverse.isChecked()
                              and self._chk_img_notify.isChecked()),
            "hide_mode":     "res" if self._rb_hide_res.isChecked() else "image",
            "description":   self._description.text().strip(),
        }
        if idx == 2 and not entry["md5"]:
            QMessageBox.warning(self, "入力エラー", "MD5ハッシュを入力してください"); return
        if idx == 3:
            # 「似ている画像と一致」: ハッシュが無いと永久に一致しない。
            # 未入力ならファイル欄から計算してみて、それも無理なら止める。
            if not entry["dhash"] and entry["file_path"]:
                from futaba2b_settings import compute_dhash_file
                entry["dhash"] = compute_dhash_file(entry["file_path"])
            if not entry["dhash"]:
                QMessageBox.warning(
                    self, "入力エラー",
                    "見た目のハッシュがありません。\n"
                    "「画像から計算」で元になる画像を選んでください。"); return
            try:
                int(entry["dhash"], 16)
            except ValueError:
                QMessageBox.warning(self, "入力エラー",
                                    "見た目のハッシュは16進数で入力してください"); return
        if idx == 1:
            # 「このファイルと一致」: 照合はMD5で行うので、ここで必ず計算しておく。
            # 以前は計算ボタンを押さない限り空のままで、登録しても永久に
            # 一致しなかった（照合側は md5 が空のエントリを読み飛ばす）。
            if not entry["file_path"]:
                QMessageBox.warning(self, "入力エラー",
                                    "ファイルを選択してください"); return
            import hashlib as _hl
            try:
                with open(entry["file_path"], "rb") as _f:
                    entry["md5"] = _hl.md5(_f.read()).hexdigest()
            except OSError as _e:
                if not entry["md5"]:
                    QMessageBox.warning(self, "入力エラー",
                        f"ファイルを読み込めませんでした:\n{_e}"); return
                # 読めないが以前計算したMD5がある → そのまま残す（説明だけ直した等）
        self._result = entry
        self.accept()

    def get_result(self) -> dict | None:
        return self._result


# ══════════════════════════════════════════════════════════════════════════════
# NG設定ダイアログ
# ══════════════════════════════════════════════════════════════════════════════

# ── 設定ダイアログの項目検索 ────────────────────────────────────────────────

def _layout_has(lay, w) -> bool:
    """レイアウト（入れ子も含む）が w を持っているか"""
    if lay is None:
        return False
    for i in range(lay.count()):
        it = lay.itemAt(i)
        if it is None:
            continue
        if it.widget() is w:
            return True
        if it.layout() is not None and _layout_has(it.layout(), w):
            return True
    return False


class SettingsSearchBar(QWidget):
    """設定ダイアログの一番上に置く「設定項目の検索」。

    設定・NG設定・板の設定はどれもタブとグループが多く、目当ての項目が
    どこにあるか分かりにくい。入力すると当てはまる項目を一覧に出し、
    選ぶとそのタブへ切り替え、その場所まで送って一瞬光らせる。

    項目はダイアログの中身に手を入れずに済むよう、組み立て終わった
    ウィジェットの木を1回だけ歩いて集める（最初に入力した時に1度だけ）。
    探す対象は「フォームの見出し・チェックボックス等の文字・ツールチップ・
    グループ名・タブ名」。ツールチップまで見るのは、2BPの設定は説明を
    ツールチップに書いているものが多く、そこを外すと探せなくなるため。"""

    # 項目として拾うウィジェット。QLabel は見出しなので項目にはしない
    _LEAF = (QCheckBox, QRadioButton, QComboBox, QAbstractSpinBox, QLineEdit,
             QPushButton, QToolButton, QTextEdit, QPlainTextEdit,
             QTableWidget, QListWidget, QSlider)

    def __init__(self, dialog: QDialog, placeholder: str = ""):
        super().__init__(dialog)
        self._dlg   = dialog
        self._items: list | None = None      # 最初の入力で集める
        self._flash_w = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(6)
        _ic = QLabel("🔍")
        lay.addWidget(_ic)
        self._edit = QLineEdit()
        self._edit.setPlaceholderText(
            placeholder or "設定項目を検索（例: タブ, 画像, 更新）")
        self._edit.setClearButtonEnabled(True)
        self._edit.textChanged.connect(self._on_text)
        self._edit.installEventFilter(self)
        lay.addWidget(self._edit, 1)
        self._count = QLabel("")
        self._count.setStyleSheet(
            f"color:{_TM.ui('text_muted', '#888')};font-size:11px;")
        lay.addWidget(self._count)

        # 結果一覧はダイアログの子として浮かせる。レイアウトに入れると
        # 打つたびにタブの高さが伸び縮みして落ち着かないため。
        self._list = QListWidget(dialog)
        self._list.setWindowFlags(Qt.WindowType.Widget)
        self._list.setUniformItemSizes(True)
        self._list.hide()
        self._list.itemClicked.connect(self._on_pick)
        self._list.itemActivated.connect(self._on_pick)

    # ── 収集 ────────────────────────────────────────────────────────────
    def _is_leaf(self, w) -> bool:
        if not isinstance(w, self._LEAF):
            return False
        # コンボやスピンの中の QLineEdit などは項目として数えない
        p = w.parentWidget()
        while p is not None and p is not self._dlg:
            if p is self or p is self._list:
                return False
            if isinstance(p, self._LEAF):
                return False
            p = p.parentWidget()
        return True

    @staticmethod
    def _own_text(w) -> str:
        """そのウィジェット自身が名乗っている文字。入力欄・スピン・コンボの
        「中身」は設定値であって項目名ではないので、見出し文字には使わない
        （代わりにプレースホルダを使う）。"""
        if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit,
                          QAbstractSpinBox, QComboBox)):
            attrs = ("placeholderText",)
        else:
            attrs = ("text", "title")
        for attr in attrs:
            f = getattr(w, attr, None)
            if not callable(f):
                continue
            try:
                t = (f() or "").strip()
            except Exception:
                t = ""
            if t and len(t) <= 80:
                return t
        return ""

    @staticmethod
    def _form_label(w) -> str:
        """QFormLayout の見出しを引く。addRow の第2引数が入れ子の
        レイアウトだと labelForField では取れないので、行を総当りする。"""
        p = w.parentWidget()
        lay = p.layout() if p is not None else None
        if not isinstance(lay, QFormLayout):
            return ""
        lbl = lay.labelForField(w)
        if isinstance(lbl, QLabel):
            return (lbl.text() or "").strip()
        for r in range(lay.rowCount()):
            fi = lay.itemAt(r, QFormLayout.ItemRole.FieldRole)
            if fi is None or fi.layout() is None:
                continue
            if _layout_has(fi.layout(), w):
                li = lay.itemAt(r, QFormLayout.ItemRole.LabelRole)
                if li is not None and isinstance(li.widget(), QLabel):
                    return (li.widget().text() or "").strip()
        return ""

    def _tab_jumps(self, w):
        """w に辿り着くまでに切り替えるタブ [(QTabWidget, index), ...] と、
        表示に使うタブ名（外側から並べる）"""
        anc, cur = [], w
        while cur is not None:
            anc.append(cur)
            if cur is self._dlg:
                break
            cur = cur.parentWidget()
        ids = {id(a) for a in anc}
        jumps, names = [], []
        for a in anc:
            if not isinstance(a, QTabWidget):
                continue
            for i in range(a.count()):
                if id(a.widget(i)) in ids:
                    jumps.append((a, i))
                    names.append((a.tabText(i) or "").replace("&", "").strip())
                    break
        jumps.reverse(); names.reverse()
        return jumps, names

    @staticmethod
    def _group_title(w) -> str:
        p = w.parentWidget()
        while p is not None:
            if isinstance(p, QGroupBox):
                return (p.title() or "").strip()
            p = p.parentWidget()
        return ""

    def _collect(self):
        out, seen = [], set()

        def _add(w, name):
            name = (name or "").strip()
            if not name:
                return
            jumps, tabs = self._tab_jumps(w)
            grp  = self._group_title(w)
            tip  = ""
            try:
                tip = (w.toolTip() or "").replace("\n", " ")
            except Exception:
                pass
            parts = [p for p in (" ".join(tabs), grp, name) if p]
            disp  = "  ›  ".join(parts)
            key = (disp, id(w))
            if key in seen:
                return
            seen.add(key)
            out.append({
                "w": w, "jumps": jumps, "disp": disp,
                "name": name.lower(),
                "outer": (" ".join(tabs) + " " + grp).lower(),
                "hay": (disp + " " + tip).lower(),
                # タブの並び順で出す（findChildren の順は作った順で読みにくい）
                "rank": tuple(i for _, i in jumps) + (len(out),),
            })

        for w in self._dlg.findChildren(QWidget):
            if isinstance(w, QGroupBox):
                # グループそのものも拾う（「キャッシュ」等で塊に飛べる）
                if w.title():
                    _add(w, w.title())
                continue
            if not self._is_leaf(w):
                continue
            if w.parent() is not None and isinstance(w.parentWidget(), QDialogButtonBox):
                continue          # OK/キャンセルは設定項目ではない
            if isinstance(w, (QCheckBox, QRadioButton, QPushButton, QToolButton)):
                name = self._own_text(w) or self._form_label(w)
            else:
                name = self._form_label(w) or self._own_text(w)
            if not name:
                # 見出しもラベルも無いものは、説明の1行目を名前に使う
                tip = (w.toolTip() or "").strip()
                name = tip.splitlines()[0][:60] if tip else ""
            _add(w, name)
        out.sort(key=lambda e: e["rank"])
        return out

    # ── 検索 ────────────────────────────────────────────────────────────
    def _on_text(self, text: str):
        q = (text or "").strip().lower()
        if not q:
            self._list.hide(); self._count.setText("")
            return
        if self._items is None:
            self._items = self._collect()
        terms = [t for t in q.split() if t]
        hits = [e for e in self._items
                if all(t in e["hay"] for t in terms)]
        # 項目名で当たったもの→グループ・タブ名で当たったもの→説明文だけで
        # 当たったもの、の順に出す。同じ強さならタブの並び順。
        def _score(e):
            if all(t in e["name"] for t in terms):
                return 0
            if all(t in e["name"] + " " + e["outer"] for t in terms):
                return 1
            return 2
        hits.sort(key=lambda e: (_score(e), e["rank"]))
        self._list.clear()
        for e in hits[:200]:
            it = QListWidgetItem(e["disp"])
            it.setData(Qt.ItemDataRole.UserRole, e)
            self._list.addItem(it)
        if not hits:
            self._count.setText("見つかりません")
            self._list.hide()
            return
        self._count.setText(f"{len(hits)}件" + ("（先頭200件）" if len(hits) > 200 else ""))
        self._list.setCurrentRow(0)
        self._place_list()
        self._list.show(); self._list.raise_()

    def _place_list(self):
        tl = self.mapTo(self._dlg, QPoint(0, self.height()))
        rows = max(1, min(10, self._list.count()))
        h = rows * max(18, self._list.sizeHintForRow(0)) + 8
        w = max(240, self._edit.width() + 40)
        h = min(h, max(120, self._dlg.height() - tl.y() - 20))
        self._list.setGeometry(QRect(tl.x(), tl.y(), w, h))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._list.isVisible():
            self._place_list()

    # ── 移動 ────────────────────────────────────────────────────────────
    def _on_pick(self, item):
        ent = item.data(Qt.ItemDataRole.UserRole)
        self._list.hide()
        if ent:
            self._goto(ent)

    def _goto(self, ent):
        for tw, i in ent["jumps"]:
            try:
                tw.setCurrentIndex(i)
            except RuntimeError:
                return
        w = ent["w"]
        sa = w.parentWidget()
        while sa is not None and not isinstance(sa, QScrollArea):
            sa = sa.parentWidget()
        def _after():
            try:
                if sa is not None:
                    sa.ensureWidgetVisible(w, 60, 60)
                if w.focusPolicy() != Qt.FocusPolicy.NoFocus:
                    w.setFocus(Qt.FocusReason.OtherFocusReason)
                self._flash(w)
            except RuntimeError:
                pass
        QTimer.singleShot(0, _after)

    def _flash(self, w):
        """見つけた場所を一瞬だけ枠で囲む。ウィジェット自身のスタイルシートを
        書き換えるとテーマの指定を潰すので、上に枠だけの板を重ねる。"""
        try:
            tl = w.mapTo(self._dlg, QPoint(0, 0))
        except Exception:
            return
        f = self._flash_w
        if f is None:
            f = self._flash_w = QFrame(self._dlg)
            f.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        col = (_TM.ui("accent", "") or _TM.ui("link_color", "") or "#4a90d9")
        f.setStyleSheet(f"QFrame{{border:2px solid {col};border-radius:3px;"
                        "background:transparent;}")
        f.setGeometry(QRect(tl.x() - 3, tl.y() - 3, w.width() + 6, w.height() + 6))
        f.show(); f.raise_()
        def _off(_f=f):
            try:
                _f.hide()
            except RuntimeError:
                pass          # ダイアログが先に閉じられた
        QTimer.singleShot(1600, _off)

    # ── キー操作 ────────────────────────────────────────────────────────
    def eventFilter(self, obj, ev):
        if obj is self._edit and ev.type() == QEvent.Type.FocusIn:
            # 一度選んだあとに入力欄へ戻ったら、また一覧から選べるようにする
            if self._edit.text().strip() and not self._list.isVisible():
                QTimer.singleShot(0, lambda: self._on_text(self._edit.text()))
        if obj is self._edit and ev.type() == QEvent.Type.KeyPress:
            k = ev.key()
            vis = self._list.isVisible()
            if k in (Qt.Key.Key_Down, Qt.Key.Key_Up) and vis:
                r = self._list.currentRow()
                r += 1 if k == Qt.Key.Key_Down else -1
                self._list.setCurrentRow(max(0, min(self._list.count() - 1, r)))
                return True
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # 一覧が出ていれば選ぶ。出ていなくても OK ボタンは押さない
                if vis and self._list.currentItem() is not None:
                    self._on_pick(self._list.currentItem())
                return True
            if k == Qt.Key.Key_Escape:
                # 一覧を出したままの Esc はダイアログではなく一覧を閉じる
                if vis:
                    self._list.hide()
                    return True
                if self._edit.text():
                    self._edit.clear()
                    return True
        return super().eventFilter(obj, ev)


def install_settings_search(dialog: QDialog, layout, placeholder: str = ""):
    """ダイアログの一番上に設定項目の検索を差し込む"""
    bar = SettingsSearchBar(dialog, placeholder)
    layout.insertWidget(0, bar)
    dialog._search_bar = bar
    return bar


class NgSettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("NG設定"); self.resize(690, 460)
        self._settings = settings
        self._build()
        self._load()

    # ──────────────────────────────────────────────────────────────────────────
    def _build(self):
        from PySide6.QtGui import QColor
        lay = QVBoxLayout(self)
        nb  = QTabWidget(); lay.addWidget(nb, 1)
        install_settings_search(
            self, lay, "設定項目を検索（例: 画像, スレッド, 逆NG）")

        # ────────────────────────────────────────
        # Tab 0: NGワード
        # ────────────────────────────────────────
        ng_w = QWidget(); nb.addTab(ng_w, "NGワード")
        ng_lay = QVBoxLayout(ng_w)
        self._chk_ng_all = QCheckBox(
            "レス本文・題名・名前・メール・ID・IPが以下と一致する場合は無視する")
        ng_lay.addWidget(self._chk_ng_all)

        # フィルタ入力欄
        self._word_filter = QLineEdit()
        self._word_filter.setPlaceholderText("抽出（入力するとリスト内を絞り込みます）")
        self._word_filter.setClearButtonEnabled(True)
        self._word_filter.textChanged.connect(self._apply_word_filter)
        ng_lay.addWidget(self._word_filter)

        self._word_table = QTableWidget(0, 6)
        self._word_table.setHorizontalHeaderLabels(
            ["", "NGワード（正規表現）", "期限", "NGタイプ", "適用範囲", "通知"])
        hh = self._word_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setSortIndicatorShown(True)
        hh.sectionClicked.connect(self._sort_word_table)
        hh.sectionResized.connect(
            lambda *_: _save_col_widths(self._word_table, self._settings, "table_col_widths_ng_word"))
        self._word_sort_col = -1
        self._word_sort_asc = True
        # デフォルト列幅
        self._word_table.setColumnWidth(0, 24)
        self._word_table.setColumnWidth(1, 220)
        self._word_table.setColumnWidth(2, 60)
        self._word_table.setColumnWidth(3, 70)
        self._word_table.setColumnWidth(4, 120)
        self._word_table.setColumnWidth(5, 30)
        self._word_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._word_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self._word_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        vh = self._word_table.verticalHeader(); vh.setVisible(False); vh.setDefaultSectionSize(17)
        self._word_table.itemDoubleClicked.connect(lambda _: self._word_edit())
        ng_lay.addWidget(self._word_table, 1)

        wbtn = QHBoxLayout()
        for lbl, fn in [("追加(A)…", self._word_add),
                        ("修正(R)…", self._word_edit),
                        ("削除(D)",  self._word_delete)]:
            b = QPushButton(lbl); b.clicked.connect(fn); wbtn.addWidget(b)
        wbtn.addStretch()
        btn_ini_w = QPushButton("旧2B INIインポート…")
        btn_ini_w.clicked.connect(self._import_ini)
        wbtn.addWidget(btn_ini_w)
        ng_lay.addLayout(wbtn)

        # ────────────────────────────────────────
        # Tab 1: NG画像
        # ────────────────────────────────────────
        img_w = QWidget(); nb.addTab(img_w, "NG画像")
        img_lay = QVBoxLayout(img_w)
        self._chk_ng_image = QCheckBox("画像が以下の条件と一致する場合は透明（表示させない）にする")
        img_lay.addWidget(self._chk_ng_image)

        # 抽出入力欄
        self._img_filter = QLineEdit()
        self._img_filter.setPlaceholderText("抽出（入力するとリスト内を絞り込みます）")
        self._img_filter.setClearButtonEnabled(True)
        self._img_filter.textChanged.connect(self._apply_img_filter)
        img_lay.addWidget(self._img_filter)

        self._img_table = QTableWidget(0, 7)
        self._img_table.setHorizontalHeaderLabels(
            ["", "説明", "方法", "最終HIT", "期限", "NG対象", "表示"])
        ih = self._img_table.horizontalHeader()
        ih.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        ih.setSortIndicatorShown(True)
        ih.sectionResized.connect(
            lambda *_: _save_col_widths(self._img_table, self._settings, "table_col_widths_ng_image"))
        ih.sectionClicked.connect(self._sort_img_table)
        self._img_sort_col = -1
        self._img_sort_asc = True
        # デフォルト列幅
        self._img_table.setColumnWidth(0, 24)
        self._img_table.setColumnWidth(1, 190)
        self._img_table.setColumnWidth(2, 80)
        self._img_table.setColumnWidth(3, 70)
        self._img_table.setColumnWidth(4, 60)
        self._img_table.setColumnWidth(5, 50)
        self._img_table.setColumnWidth(6, 70)
        self._img_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._img_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self._img_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        vh2 = self._img_table.verticalHeader(); vh2.setVisible(False); vh2.setDefaultSectionSize(17)
        self._img_table.itemDoubleClicked.connect(lambda _: self._img_edit())
        img_lay.addWidget(self._img_table, 1)

        ibtn = QHBoxLayout()
        for lbl, fn in [("追加(A)…", self._img_add),
                        ("修正(R)…", self._img_edit),
                        ("削除(D)",  self._img_delete)]:
            b = QPushButton(lbl); b.clicked.connect(fn); ibtn.addWidget(b)
        ibtn.addStretch()
        btn_ini_i = QPushButton("旧2B INIインポート…")
        btn_ini_i.clicked.connect(self._import_ini)
        ibtn.addWidget(btn_ini_i)
        img_lay.addLayout(ibtn)

        # ────────────────────────────────────────
        # Tab 2: 設定[掲示板]
        # ────────────────────────────────────────
        brd_w = QWidget(); nb.addTab(brd_w, "設定 [掲示板]")
        brd_lay = QVBoxLayout(brd_w); brd_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._chk_thr_name  = QCheckBox(
            "名前・トリップ・書き込みがNGの場合はレスを透明（表示させない）にする")
        self._chk_thr_image = QCheckBox(
            "画像がNGの場合はレスを透明（表示させない）にする")
        brd_lay.addWidget(self._chk_thr_name)
        brd_lay.addWidget(self._chk_thr_image)
        # 透明にしたレスがそこにあると気づけるように（押せば中身も見られる）
        self._chk_thr_mark = QCheckBox(
            "透明にしたレスの所に「NG」と分かる1行を出す（押すと中身を見られる）")
        self._chk_thr_mark.setToolTip(
            "切: これまでどおり何も出しません。\n"
            "入: 番号の行と「NGワード・名前により非表示」などの理由を出し、\n"
            "    ［見る］を押すとそのレスの中身を出します（描き直すと畳み直します）。\n"
            "返信モードと引用モードに効きます。画像モードではこれまでどおり隠します。")
        brd_lay.addWidget(self._chk_thr_mark)
        brd_lay.addStretch()

        # ────────────────────────────────────────
        # Tab 3: 設定[カタログ]
        # ────────────────────────────────────────
        cat_w = QWidget(); nb.addTab(cat_w, "設定 [カタログ]")
        cat_lay = QVBoxLayout(cat_w); cat_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        # [掲示板]タブから移動: NGワードに一致したスレをカタログから非表示
        self._chk_board_hide = QCheckBox(
            "NGワードに一致したスレをカタログから非表示にする")
        cat_lay.addWidget(self._chk_board_hide)
        self._chk_thr_close = QCheckBox("NGスレッドを開いたら即閉じる")
        cat_lay.addWidget(self._chk_thr_close)
        g_empty = QGroupBox("字スレ"); cat_lay.addWidget(g_empty)
        empty_lay = QVBoxLayout(g_empty)
        self._cat_empty_grp = QButtonGroup(self)
        for i, lbl in enumerate([
                "レス本文が空の場合（何も表示されないスレ）のみNGにする",
                "NGにする", "何もしない"]):
            rb = QRadioButton(lbl)
            self._cat_empty_grp.addButton(rb, i)
            empty_lay.addWidget(rb)
        self._chk_cat_pack = QCheckBox(
            "カタログ・スレッド一覧[ビュー]で無視されたスレッドは詰める")
        cat_lay.addWidget(self._chk_cat_pack)
        cat_lay.addStretch()

        # ────────────────────────────────────────
        # Tab 4: 設定[逆NG]
        # ────────────────────────────────────────
        rev_w = QWidget(); nb.addTab(rev_w, "設定 [逆NG]")
        rev_lay = QVBoxLayout(rev_w)

        # 左右2列レイアウト
        top_row = QHBoxLayout()

        # ── 左: ピップアップ方法 ────────────────────────────────
        left_box = QGroupBox("逆NGに引っかかったスレのピップアップ方法")
        left_lay = QVBoxLayout(left_box)
        self._rev_action_grp = QButtonGroup(self)
        # ラベル順 = ButtonGroup ID 順。処理(_exec_reverse_ng_one)が
        # action 1=非アクティブで開く / 2=アクティブで開く のためラベルもこの順に合わせる
        _rev_actions = ["何もしない", "スレッドを非アクティブで開く",
                        "スレッドを開く", "ポップアップ通知"]
        for i, lbl in enumerate(_rev_actions):
            rb = QRadioButton(lbl)
            self._rev_action_grp.addButton(rb, i)
            left_lay.addWidget(rb)
        top_row.addWidget(left_box)

        # ── 右: 優先順位 ────────────────────────────────────────
        right_box = QGroupBox("優先順位")
        right_lay = QFormLayout(right_box)
        self._pri_word = QComboBox()
        self._pri_word.addItems(["NGワード > 逆NGワード", "NGワード < 逆NGワード"])
        right_lay.addRow("", self._pri_word)
        self._pri_image = QComboBox()
        self._pri_image.addItems(["NG画像 > 逆NG画像", "NG画像 < 逆NG画像"])
        right_lay.addRow("", self._pri_image)
        # 同時に開く件数
        self._rev_max_open = QSpinBox()
        self._rev_max_open.setRange(1, 99)
        self._rev_max_open.setValue(99)
        self._rev_max_open.setSuffix(" 件")
        right_lay.addRow("一度に開く件数:", self._rev_max_open)
        # ── 逆NGワード通知 棒読みちゃん書式（右列・優先順位の下）───────────
        notify_fmt_box = QGroupBox("逆NGワード通知 棒読みちゃん書式")
        notify_fmt_lay = QVBoxLayout(notify_fmt_box)
        self._ng_notify_bouyomi_fmt = QLineEdit()
        self._ng_notify_bouyomi_fmt.setPlaceholderText("{keyword}: {title}")
        self._ng_notify_bouyomi_fmt.setToolTip(
            "{keyword} … マッチした逆NGワードパターン\n"
            "{keyword1} … パターンの最初の|区切り部分\n"
            "{board} … 板名（サブドメインあり）\n"
            "{title} … スレタイ\n{url} … スレURL")
        notify_fmt_lay.addWidget(self._ng_notify_bouyomi_fmt)
        hint = QLabel("{keyword}  {keyword1}  {board}  {title}  {url}  が使用できます")
        hint.setStyleSheet("color:#888;font-size:8pt;")
        notify_fmt_lay.addWidget(hint)

        # 右列: 優先順位 + NGワード通知を縦積み
        right_col = QVBoxLayout()
        right_col.setSpacing(4)
        right_col.addWidget(right_box)
        right_col.addWidget(notify_fmt_box)
        right_col.addStretch()
        top_row.addLayout(right_col)
        rev_lay.addLayout(top_row)


        # ── 通知色 ──────────────────────────────────────────────
        color_row = QHBoxLayout()

        # 読む前
        unread_box = QGroupBox("通知色（読む前）")
        unread_lay = QVBoxLayout(unread_box)
        self._unread_color_swatch = QLabel()
        self._unread_color_swatch.setFixedSize(48, 48)
        self._unread_color_swatch.setStyleSheet(
            "background:#9B59B6;border:1px solid #888;")
        unread_btns = QVBoxLayout()
        btn_ub = QPushButton("枠…");   btn_ub.setFixedWidth(60)
        btn_ubg = QPushButton("背景…"); btn_ubg.setFixedWidth(60)
        btn_ud  = QPushButton("デフォルト"); btn_ud.setFixedWidth(76)
        unread_btns.addWidget(btn_ub); unread_btns.addWidget(btn_ubg)
        unread_btns.addWidget(btn_ud)
        unread_inner = QHBoxLayout()
        unread_inner.addWidget(self._unread_color_swatch)
        unread_inner.addLayout(unread_btns)
        unread_lay.addLayout(unread_inner)
        color_row.addWidget(unread_box)

        # 読んだ後
        read_box = QGroupBox("通知色（読んだ後）")
        read_lay = QVBoxLayout(read_box)
        self._read_color_swatch = QLabel()
        self._read_color_swatch.setFixedSize(48, 48)
        self._read_color_swatch.setStyleSheet(
            "background:#E8E8E8;border:1px solid #888;")
        read_btns = QVBoxLayout()
        self._btn_rb  = QPushButton("枠…");       self._btn_rb.setFixedWidth(60)
        self._btn_rbg = QPushButton("背景…");     self._btn_rbg.setFixedWidth(60)
        self._btn_rd  = QPushButton("デフォルト"); self._btn_rd.setFixedWidth(76)
        read_btns.addWidget(self._btn_rb); read_btns.addWidget(self._btn_rbg)
        read_btns.addWidget(self._btn_rd)
        read_inner = QHBoxLayout()
        read_inner.addWidget(self._read_color_swatch)
        read_inner.addLayout(read_btns)
        read_lay.addLayout(read_inner)
        color_row.addWidget(read_box)
        rev_lay.addLayout(color_row)

        self._chk_default_color = QCheckBox("デフォルト色を使用する")
        rev_lay.addWidget(self._chk_default_color)

        # デフォルト色チェックで読んだ後を無効化
        def _update_read_color_enabled():
            en = not self._chk_default_color.isChecked()
            for w in [self._btn_rb, self._btn_rbg, self._btn_rd,
                      self._read_color_swatch]:
                w.setEnabled(en)
        self._chk_default_color.toggled.connect(_update_read_color_enabled)

        # 色ボタン処理
        self._unread_border_color = ""
        self._unread_bg_color     = "#9B59B6"
        self._read_border_color   = ""
        self._read_bg_color       = "#E8E8E8"

        def _pick_color(attr: str, swatch: QLabel | None = None):
            from PySide6.QtWidgets import QColorDialog
            cur = getattr(self, attr, "") or "#ffffff"
            c = QColorDialog.getColor(QColor(cur), self, "色を選択")
            if c.isValid():
                setattr(self, attr, c.name())
                if swatch:
                    swatch.setStyleSheet(
                        f"background:{c.name()};border:1px solid #888;")

        btn_ub.clicked.connect(
            lambda: _pick_color("_unread_border_color", self._unread_color_swatch))
        btn_ubg.clicked.connect(
            lambda: _pick_color("_unread_bg_color", self._unread_color_swatch))
        btn_ud.clicked.connect(lambda: (
            setattr(self, "_unread_bg_color", "#9B59B6"),
            setattr(self, "_unread_border_color", ""),
            self._unread_color_swatch.setStyleSheet(
                "background:#9B59B6;border:1px solid #888;")))
        self._btn_rbg.clicked.connect(
            lambda: _pick_color("_read_bg_color", self._read_color_swatch))
        self._btn_rb.clicked.connect(
            lambda: _pick_color("_read_border_color", self._read_color_swatch))
        self._btn_rd.clicked.connect(lambda: (
            setattr(self, "_read_bg_color", "#E8E8E8"),
            setattr(self, "_read_border_color", ""),
            self._read_color_swatch.setStyleSheet(
                "background:#E8E8E8;border:1px solid #888;")))

        # 逆NGって何？リンク
        rev_link = _ReverseNgHelpLabel()
        rev_lay.addWidget(rev_link)

        rev_lay.addStretch()

        # ────────────────────────────────────────
        # 下部: NGスレッドリストクリア + 逆NG記録リセット + OK/Cancel
        # ────────────────────────────────────────
        bottom = QHBoxLayout()
        self._clear_ng_btn = QPushButton("NGスレッドリストをクリアする(0件)…")
        self._clear_ng_btn.clicked.connect(self._clear_ng_threads)
        bottom.addWidget(self._clear_ng_btn)
        self._clear_delhide_btn = QPushButton("delで隠したスレをクリアする(0件)…")
        self._clear_delhide_btn.setToolTip(
            "カタログで削除依頼を出して非表示にしたスレの記録。\n"
            "クリアするとカタログ・履歴表示にまた出るようになります。")
        self._clear_delhide_btn.clicked.connect(self._clear_del_hidden)
        bottom.addWidget(self._clear_delhide_btn)
        self._reset_reverse_btn = QPushButton("開いた記録をリセット（0件）")
        self._reset_reverse_btn.clicked.connect(self._reset_reverse_ng_opened)
        bottom.addWidget(self._reset_reverse_btn)
        bottom.addStretch()
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._ok); btns.rejected.connect(self.reject)
        bottom.addWidget(btns)
        lay.addLayout(bottom)

    # ──────────────────────────────────────────────────────────────────────────
    def _load(self):
        s = self._settings

        # NGワードテーブル
        self._chk_ng_all.setChecked(True)   # 互換
        self._refresh_word_table()

        # NG画像テーブル
        self._chk_ng_image.setChecked(True)
        self._refresh_img_table()
        _restore_col_widths(self._img_table, self._settings, "table_col_widths_ng_image")

        # 掲示板タブ
        self._chk_board_hide.setChecked(getattr(s, "ng_board_hide_ng_thread", True))

        # スレッドタブ
        self._chk_thr_name.setChecked(getattr(s, "ng_thread_hide_name",  True))
        self._chk_thr_image.setChecked(getattr(s, "ng_thread_hide_image", True))
        self._chk_thr_mark.setChecked(bool(getattr(s, "ng_thread_mark", False)))
        self._chk_thr_close.setChecked(getattr(s, "ng_thread_close_ng",  False))

        # カタログタブ
        empty_idx = getattr(s, "ng_catalog_empty", 2)
        btn = self._cat_empty_grp.button(empty_idx)
        if btn: btn.setChecked(True)
        self._chk_cat_pack.setChecked(getattr(s, "ng_catalog_pack", True))

        # 逆NGタブ
        action_idx = min(getattr(s, "ng_reverse_action", 1), 3)
        btn = self._rev_action_grp.button(action_idx)
        if btn: btn.setChecked(True)
        self._ng_notify_bouyomi_fmt.setText(
            getattr(s, "ng_reverse_bouyomi_format", "{keyword1}"))

        self._pri_word.setCurrentIndex(getattr(s, "ng_priority_word_idx",  0))
        self._pri_image.setCurrentIndex(getattr(s, "ng_priority_image_idx", 0))
        self._rev_max_open.setValue(getattr(s, "ng_reverse_max_open", 3))

        self._unread_border_color = getattr(s, "ng_reverse_unread_border", "")
        self._unread_bg_color     = getattr(s, "ng_reverse_unread_bg", "#9B59B6")
        self._read_border_color   = getattr(s, "ng_reverse_read_border", "")
        self._read_bg_color       = getattr(s, "ng_reverse_read_bg",   "#E8E8E8")

        use_def = getattr(s, "ng_reverse_use_default_color", True)
        self._chk_default_color.setChecked(use_def)

        bg = self._unread_bg_color or "#9B59B6"
        self._unread_color_swatch.setStyleSheet(f"background:{bg};border:1px solid #888;")
        bg2 = self._read_bg_color or "#E8E8E8"
        self._read_color_swatch.setStyleSheet(f"background:{bg2};border:1px solid #888;")

        # 読んだ後の色ボタン有効状態
        for w in [self._btn_rb, self._btn_rbg, self._btn_rd, self._read_color_swatch]:
            w.setEnabled(not use_def)

        # クリアボタン件数表示
        self._update_clear_btn()
        # リセットボタン件数表示
        _rev_count = len(getattr(self._settings, "ng_reverse_opened_urls", set()))
        self._reset_reverse_btn.setText(
            f"開いた記録をリセット（{_rev_count}件）")

    # ──────────────────────────────────────────────────────────────────────────
    def _refresh_word_table(self):
        from PySide6.QtGui import QColor
        self._word_table.blockSignals(True)
        self._word_table.setRowCount(0)
        for ng in self._settings.ng_words:
            row = self._word_table.rowCount()
            self._word_table.insertRow(row)

            # チェックボックス列
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(
                Qt.CheckState.Checked if ng.get("enabled", True)
                else Qt.CheckState.Unchecked)
            self._word_table.setItem(row, 0, chk)

            # NGワード列
            self._word_table.setItem(row, 1, QTableWidgetItem(ng.get("pattern", "")))

            # 期限列
            self._word_table.setItem(row, 2, QTableWidgetItem(ng.get("expires", "無制限")))

            # NGタイプ列
            ng_type = ng.get("ng_type", "ng")
            if ng_type == "reverse_ng":
                item = QTableWidgetItem("[逆NG]")
                item.setForeground(QColor("#cc0000"))
            elif ng_type == "replace":
                item = QTableWidgetItem("[置換]")
            elif ng_type == "mow_replace":
                item = QTableWidgetItem("[芝刈り]")
            else:
                item = QTableWidgetItem("NG")
            self._word_table.setItem(row, 3, item)

            # 適用範囲列
            scope_parts = []
            for key, label in [("scope_body", "本文"), ("scope_name", "名前"),
                                ("scope_mail", "メール"), ("scope_subject", "件名"),
                                ("scope_id", "ID"), ("scope_ip", "IP"),
                                ("scope_catalog", "カタログ")]:
                if ng.get(key, False):
                    scope_parts.append(label)
            scope_item = QTableWidgetItem(", ".join(scope_parts) or "-")
            self._word_table.setItem(row, 4, scope_item)

            # 通知列
            if ng.get("notify", False):
                ntype = ng.get("notify_type", "sound")
                notify_label = "棒" if ntype == "bouyomi" else "効"
            else:
                notify_label = ""
            self._word_table.setItem(row, 5, QTableWidgetItem(notify_label))

        # チェック状態変更をデータに同期（二重connect防止）
        self._word_table.blockSignals(False)
        if not getattr(self, '_word_table_connected', False):
            self._word_table.itemChanged.connect(self._on_word_check_changed)
            self._word_table_connected = True
        # 列幅を復元（再描画後に適用）
        _restore_col_widths(self._word_table, self._settings, "table_col_widths_ng_word")

    def _on_word_check_changed(self, item: QTableWidgetItem):
        if item.column() == 0:
            row = item.row()
            if 0 <= row < len(self._settings.ng_words):
                self._settings.ng_words[row]["enabled"] = (
                    item.checkState() == Qt.CheckState.Checked)
                self._settings.invalidate_ng_cache()

    def _apply_word_filter(self, text: str):
        """フィルタテキストでNGワードテーブルの行を絞り込む"""
        q = text.strip().lower()
        for row in range(self._word_table.rowCount()):
            item = self._word_table.item(row, 1)
            if not q or (item and q in item.text().lower()):
                self._word_table.setRowHidden(row, False)
            else:
                self._word_table.setRowHidden(row, True)

    def _sort_word_table(self, col: int):
        """NGワードテーブルをヘッダクリックでソート（データも並び替え）"""
        if self._word_sort_col == col:
            self._word_sort_asc = not self._word_sort_asc
        else:
            self._word_sort_col = col
            self._word_sort_asc = True
        # データ側もソート
        _SCOPE_KEYS = ["scope_body", "scope_name", "scope_mail",
                       "scope_subject", "scope_id", "scope_ip", "scope_catalog"]
        _SCOPE_LABELS = ["本文", "名前", "メール", "件名", "ID", "IP", "カタログ"]
        def _sort_key(ng):
            if col == 0:   # 有効/無効
                return 0 if ng.get("enabled", True) else 1
            if col == 1:   # NGワード
                return str(ng.get("pattern", "")).lower()
            if col == 2:   # 期限
                v = ng.get("expires", "無制限")
                return str(v).lower() if v else ""
            if col == 3:   # NGタイプ
                return str(ng.get("ng_type", "")).lower()
            if col == 4:   # 適用範囲: 有効なラベルを "," 結合してソートキーに
                parts = [lbl for k, lbl in zip(_SCOPE_KEYS, _SCOPE_LABELS)
                         if ng.get(k, False)]
                return ", ".join(parts).lower()
            if col == 5:   # 通知: 有無 → "棒"/"効"/"" の順
                if not ng.get("notify", False):
                    return "zzz"  # 末尾に
                ntype = ng.get("notify_type", "sound")
                return "棒" if ntype == "bouyomi" else "効"
            return ""
        self._settings.ng_words.sort(key=_sort_key, reverse=not self._word_sort_asc)
        self._refresh_word_table()
        self._apply_word_filter(self._word_filter.text())
        hh = self._word_table.horizontalHeader()
        hh.setSortIndicator(col,
            Qt.SortOrder.AscendingOrder if self._word_sort_asc
            else Qt.SortOrder.DescendingOrder)

    def _sort_img_table(self, col: int):
        """NG画像テーブルをヘッダクリックでソート（データも並び替え）"""
        if self._img_sort_col == col:
            self._img_sort_asc = not self._img_sort_asc
        else:
            self._img_sort_col = col
            self._img_sort_asc = True
        _METHOD_ORDER = {"type_size": 0, "file": 1, "md5": 2, "similar": 3}
        def _sort_key(img):
            if col == 0:   # 有効/無効
                return 0 if img.get("enabled", True) else 1
            if col == 1:   # 説明
                v = img.get("description", "") or img.get("md5", "")
                return str(v).lower()
            if col == 2:   # 方法
                return _METHOD_ORDER.get(img.get("method", "md5"), 99)
            if col == 3:   # 最終HIT
                return str(img.get("last_hit", "")).lower()
            if col == 4:   # 期限
                v = img.get("expires", "無制限")
                # "無制限" を末尾にするため先頭に "zzz" を付けてソート
                return "zzz" if v == "無制限" else str(v)
            if col == 5:   # NG対象（逆NG / NG）
                return 0 if img.get("is_reverse_ng") else 1
            if col == 6:   # 表示（レス非表示 / 透明）
                return img.get("hide_mode", "image")
            return ""
        self._settings.ng_images.sort(key=_sort_key, reverse=not self._img_sort_asc)
        self._refresh_img_table()
        if hasattr(self, '_img_filter'):
            self._apply_img_filter(self._img_filter.text())
        # ソートインジケーターを更新
        ih = self._img_table.horizontalHeader()
        ih.setSortIndicator(col,
            Qt.SortOrder.AscendingOrder if self._img_sort_asc
            else Qt.SortOrder.DescendingOrder)

    def _refresh_img_table(self):
        from PySide6.QtGui import QColor
        self._img_table.setRowCount(0)
        _method_labels = {"type_size": "タイプ/サイズ", "file": "ファイル",
                          "md5": "MD5", "similar": "似ている画像"}
        for img in self._settings.ng_images:
            row = self._img_table.rowCount()
            self._img_table.insertRow(row)

            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(
                Qt.CheckState.Checked if img.get("enabled", True)
                else Qt.CheckState.Unchecked)
            self._img_table.setItem(row, 0, chk)

            desc = (img.get("description", "") or img.get("md5", "")[:20]
                    or img.get("dhash", "")[:20])
            self._img_table.setItem(row, 1, QTableWidgetItem(desc))
            method = _method_labels.get(img.get("method", "md5"), "MD5")
            self._img_table.setItem(row, 2, QTableWidgetItem(method))
            self._img_table.setItem(row, 3, QTableWidgetItem(img.get("last_hit", "")))
            self._img_table.setItem(row, 4, QTableWidgetItem(img.get("expires", "無制限")))

            ng_target = "逆NG" if img.get("is_reverse_ng") else "NG"
            titem = QTableWidgetItem(ng_target)
            if img.get("is_reverse_ng"):
                titem.setForeground(QColor("#cc0000"))
            self._img_table.setItem(row, 5, titem)

            hide_mode = img.get("hide_mode", "image")
            hide_lbl = "レス非表示" if hide_mode == "res" else "透明"
            hitem = QTableWidgetItem(hide_lbl)
            if hide_mode == "res":
                hitem.setForeground(QColor("#884400"))
            self._img_table.setItem(row, 6, hitem)

        self._img_table.itemChanged.connect(self._on_img_check_changed)
        # フィルタが入力済みなら再適用
        if hasattr(self, '_img_filter'):
            self._apply_img_filter(self._img_filter.text())

    def _on_img_check_changed(self, item: QTableWidgetItem):
        if item.column() == 0:
            row = item.row()
            if 0 <= row < len(self._settings.ng_images):
                self._settings.ng_images[row]["enabled"] = (
                    item.checkState() == Qt.CheckState.Checked)
                self._settings.invalidate_ng_cache()

    def _apply_img_filter(self, text: str):
        """フィルタテキストでNG画像テーブルの行を絞り込む"""
        q = text.strip().lower()
        for row in range(self._img_table.rowCount()):
            item = self._img_table.item(row, 1)
            if not q or (item and q in item.text().lower()):
                self._img_table.setRowHidden(row, False)
            else:
                self._img_table.setRowHidden(row, True)

    # ──────────────────────────────────────────────────────────────────────────
    # 旧2B INIインポート
    # ──────────────────────────────────────────────────────────────────────────
    def _import_ini(self):
        dlg = ImportIniDialog(self._settings, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try: self._word_table.itemChanged.disconnect()
            except RuntimeError: pass
            try: self._img_table.itemChanged.disconnect()
            except RuntimeError: pass
            self._refresh_word_table()
            self._refresh_img_table()

    # ──────────────────────────────────────────────────────────────────────────
    # NGワード CRUD
    # ──────────────────────────────────────────────────────────────────────────
    def _word_add(self):
        dlg = NgWordEditDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            result = dlg.get_result()
            if result:
                self._settings.ng_words.append(result)
                self._settings.invalidate_ng_cache()
                try: self._word_table.itemChanged.disconnect()
                except RuntimeError: pass
                self._refresh_word_table()

    def _word_edit(self):
        rows = sorted(set(
            idx.row() for idx in self._word_table.selectedIndexes()
        ))
        if not rows:
            return
        if len(rows) == 1:
            # 1件: 従来の個別編集ダイアログ
            row = rows[0]
            if 0 <= row < len(self._settings.ng_words):
                dlg = NgWordEditDialog(self._settings.ng_words[row], parent=self)
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    result = dlg.get_result()
                    if result:
                        self._settings.ng_words[row] = result
                        self._settings.invalidate_ng_cache()
                        try: self._word_table.itemChanged.disconnect()
                        except RuntimeError: pass
                        self._refresh_word_table()
        else:
            # 複数件: 一括修正ダイアログ
            valid_rows = [r for r in rows if 0 <= r < len(self._settings.ng_words)]
            if not valid_rows:
                return
            entries = [self._settings.ng_words[r] for r in valid_rows]
            dlg = NgWordBulkEditDialog(entries, parent=self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                results = dlg.get_result()
                if results:
                    for r, updated in zip(valid_rows, results):
                        self._settings.ng_words[r] = updated
                    self._settings.invalidate_ng_cache()
                    try: self._word_table.itemChanged.disconnect()
                    except RuntimeError: pass
                    self._refresh_word_table()

    def _word_delete(self):
        rows = sorted(set(
            idx.row() for idx in self._word_table.selectedIndexes()
        ), reverse=True)
        if not rows:
            return
        # 削除対象ワード一覧を作成して確認ダイアログを表示
        targets = [self._settings.ng_words[r].get("pattern", "") for r in rows
                   if 0 <= r < len(self._settings.ng_words)]
        _MAX_SHOW = 10
        if len(targets) <= _MAX_SHOW:
            msg = "以下のNGワードを削除しますか？\n\n" + "\n".join(f"・{p}" for p in targets)
        else:
            shown = "\n".join(f"・{p}" for p in targets[:_MAX_SHOW])
            msg = (f"以下のNGワードを削除しますか？\n\n{shown}\n"
                   f"　…他 {len(targets) - _MAX_SHOW} 件\n\n計 {len(targets)} 件")
        reply = QMessageBox.question(self, "削除確認", msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        for r in rows:
            if 0 <= r < len(self._settings.ng_words):
                del self._settings.ng_words[r]
        self._settings.invalidate_ng_cache()
        try: self._word_table.itemChanged.disconnect()
        except RuntimeError: pass
        self._refresh_word_table()

    # ──────────────────────────────────────────────────────────────────────────
    # NG画像 CRUD
    # ──────────────────────────────────────────────────────────────────────────
    def _img_add(self):
        dlg = NgImageEditDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            result = dlg.get_result()
            if result:
                self._settings.ng_images.append(result)
                self._settings.invalidate_ng_cache()
                try: self._img_table.itemChanged.disconnect()
                except RuntimeError: pass
                self._refresh_img_table()

    @staticmethod
    def _merge_img_entry(old: dict, result: dict) -> dict:
        """NG画像の修正結果を元のエントリに重ねる。

        ダイアログはフォームの項目しか作らないため、そのまま差し替えると
        登録時に控えた本画像URL(known_urls)・ファイルサイズ・最終ヒット日が
        消え、以後キャッシュ頼みの照合しかできなくなる。
        ただし一致条件そのもの（方法/MD5/ファイル）を変えた場合は、前の画像で
        覚えた内容は当てにならないので捨てる（別の画像を誤って隠さないため）。"""
        merged = {**old, **result}
        if (result.get("method") != old.get("method")
                or result.get("md5", "") != old.get("md5", "")
                or result.get("file_path", "") != old.get("file_path", "")
                or result.get("dhash", "") != old.get("dhash", "")
                or result.get("similar_level", 0) != old.get("similar_level", 0)):
            merged.pop("known_urls", None)
            merged.pop("size", None)
            merged["last_hit"] = ""
        return merged

    def _img_edit(self):
        rows = sorted(set(
            idx.row() for idx in self._img_table.selectedIndexes()
        ))
        if not rows:
            return
        if len(rows) == 1:
            row = rows[0]
            if 0 <= row < len(self._settings.ng_images):
                old = self._settings.ng_images[row]
                dlg = NgImageEditDialog(old, parent=self)
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    result = dlg.get_result()
                    if result:
                        self._settings.ng_images[row] = self._merge_img_entry(
                            old, result)
                        self._settings.invalidate_ng_cache()
                        try: self._img_table.itemChanged.disconnect()
                        except RuntimeError: pass
                        self._refresh_img_table()
        else:
            # 複数件: 一括修正ダイアログ
            valid_rows = [r for r in rows if 0 <= r < len(self._settings.ng_images)]
            if not valid_rows:
                return
            entries = [self._settings.ng_images[r] for r in valid_rows]
            dlg = NgImageBulkEditDialog(entries, parent=self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                results = dlg.get_result()
                if results:
                    for r, updated in zip(valid_rows, results):
                        self._settings.ng_images[r] = updated
                    self._settings.invalidate_ng_cache()
                    try: self._img_table.itemChanged.disconnect()
                    except RuntimeError: pass
                    self._refresh_img_table()

    def _img_delete(self):
        rows = sorted(set(
            idx.row() for idx in self._img_table.selectedIndexes()
        ), reverse=True)
        if not rows:
            return
        targets = [self._settings.ng_images[r].get("description", "")
                   or self._settings.ng_images[r].get("md5", "")[:16]
                   for r in rows if 0 <= r < len(self._settings.ng_images)]
        _MAX_SHOW = 10
        if len(targets) <= _MAX_SHOW:
            msg = "以下のNG画像を削除しますか？\n\n" + "\n".join(f"・{p}" for p in targets)
        else:
            shown = "\n".join(f"・{p}" for p in targets[:_MAX_SHOW])
            msg = (f"以下のNG画像を削除しますか？\n\n{shown}\n"
                   f"　…他 {len(targets) - _MAX_SHOW} 件\n\n計 {len(targets)} 件")
        reply = QMessageBox.question(self, "削除確認", msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        for r in rows:
            if 0 <= r < len(self._settings.ng_images):
                del self._settings.ng_images[r]
        self._settings.invalidate_ng_cache()
        try: self._img_table.itemChanged.disconnect()
        except RuntimeError: pass
        self._refresh_img_table()

    # ──────────────────────────────────────────────────────────────────────────
    def _update_clear_btn(self):
        count = len(self._settings.ng_thread_urls)
        self._clear_ng_btn.setText(f"NGスレッドリストをクリアする({count}件)…")
        _dc = len(getattr(self._settings, "del_hidden_thread_urls", []) or [])
        self._clear_delhide_btn.setText(f"delで隠したスレをクリアする({_dc}件)…")

    def _clear_del_hidden(self):
        """削除依頼(del)で隠したスレの記録を消す（また表示されるようになる）"""
        _l = getattr(self._settings, "del_hidden_thread_urls", None) or []
        if not _l:
            QMessageBox.information(self, "delで隠したスレ",
                                    "記録されているスレはありません。")
            return
        if QMessageBox.question(
                self, "delで隠したスレのクリア",
                f"削除依頼を出して隠したスレの記録（{len(_l)}件）を消します。\n"
                "カタログ・履歴表示にまた出るようになります。よろしいですか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                ) == QMessageBox.StandardButton.Yes:
            self._settings.del_hidden_thread_urls = []
            self._update_clear_btn()

    def _clear_ng_threads(self):
        count = len(self._settings.ng_thread_urls)
        if count == 0:
            QMessageBox.information(self, "NGスレッドリスト", "登録されているNGスレッドはありません。")
            return
        reply = QMessageBox.question(
            self, "NGスレッドリストのクリア",
            f"NGスレッドURLリスト（{count}件）をクリアします。よろしいですか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self._settings.ng_thread_urls.clear()
            self._update_clear_btn()

    def _reset_reverse_ng_opened(self):
        """逆NGで開いたURL記録をクリアし、もう一度開けるようにする"""
        count = len(getattr(self._settings, "ng_reverse_opened_urls", set()))
        if count == 0:
            QMessageBox.information(self, "逆NG開いた記録", "記録されているURLはありません。")
            return
        reply = QMessageBox.question(
            self, "逆NG開いた記録のリセット",
            f"逆NGで開いたURL記録（{count}件）をリセットします。\n"
            "次回カタログ更新時にもう一度開けるようになります。よろしいですか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self._settings.ng_reverse_opened_urls.clear()
            self._settings._ng_reverse_opened_list.clear()
            self._settings.save()
            self._reset_reverse_btn.setText("開いた記録をリセット（0件）")

    # ──────────────────────────────────────────────────────────────────────────
    def _ok(self):
        s = self._settings

        # 掲示板タブ
        s.ng_board_hide_ng_thread = self._chk_board_hide.isChecked()

        # スレッドタブ
        s.ng_thread_hide_name  = self._chk_thr_name.isChecked()
        s.ng_thread_hide_image = self._chk_thr_image.isChecked()
        s.ng_thread_mark       = self._chk_thr_mark.isChecked()
        s.ng_thread_close_ng   = self._chk_thr_close.isChecked()

        # カタログタブ
        s.ng_catalog_empty = self._cat_empty_grp.checkedId()
        s.ng_catalog_pack  = self._chk_cat_pack.isChecked()

        # 逆NGタブ
        s.ng_reverse_action          = self._rev_action_grp.checkedId()
        s.ng_reverse_bouyomi_format = self._ng_notify_bouyomi_fmt.text().strip() or "{keyword1}"
        s.ng_priority_word_idx     = self._pri_word.currentIndex()
        s.ng_priority_image_idx    = self._pri_image.currentIndex()
        s.ng_reverse_max_open      = self._rev_max_open.value()
        s.ng_reverse_unread_border = self._unread_border_color
        s.ng_reverse_unread_bg     = self._unread_bg_color
        s.ng_reverse_read_border   = self._read_border_color
        s.ng_reverse_read_bg       = self._read_bg_color
        s.ng_reverse_use_default_color = self._chk_default_color.isChecked()

        s.save()
        self.accept()


# ══════════════════════════════════════════════════════════════════════════════
# 全体設定ダイアログ (板・スレッド / レス / カタログ・一覧)
# ══════════════════════════════════════════════════════════════════════════════

class AppSettingsDialog(QDialog):
    """全板共通設定ダイアログ
    タブ: スレッド / カタログ・レス・投稿 / ログ保存 / アップローダー / 画像保存 / 棒読みちゃん
    """
    def __init__(self, settings: AppSettings, on_apply=None, parent=None, aimg=None):
        """aimg: 「あいもげ」タブのボタンから呼ぶ所（MainWindow が渡す。無ければボタンは出さない）
          authorize(slug), revoke(), announce(), auth_text(slug) → (文字, 許可済みか), slug"""
        super().__init__(parent)
        self.setWindowTitle("2BPの設定"); self.resize(780, 680)
        self._settings = settings; self._on_apply = on_apply
        self._aimg = aimg
        self._build(); self._load()

    # ──────────────────────────────────────────────────────────────────────
    def _build(self):
        lay = QVBoxLayout(self)
        nb  = QTabWidget(); lay.addWidget(nb, 1)
        install_settings_search(
            self, lay, "設定項目を検索（例: タブ, 画像, キャッシュ, 更新）")

        def _scroll(widget):
            sa = QScrollArea(); sa.setWidgetResizable(True); sa.setWidget(widget)
            return sa

        def _spin(lo, hi, suffix="", tip="", width=None, step=0):
            w = _NoWheelSpinBox(); w.setRange(lo, hi)
            if suffix: w.setSuffix(suffix)
            if tip:    w.setToolTip(tip)
            if width:  w.setFixedWidth(width)
            if step:   w.setSingleStep(step)
            return w

        def _combo(items, tip=""):
            w = _NoWheelComboBox(); w.addItems(items)
            if tip: w.setToolTip(tip)
            return w

        # ══════════════════════════════════════════════════════════════════
        # Tab0: 全般
        # ══════════════════════════════════════════════════════════════════
        w0 = QWidget(); f0 = QVBoxLayout(w0)

        # カタログ
        g_cat_hover = QGroupBox("カタログ"); f0.addWidget(g_cat_hover)
        cat_hover_lay = QVBoxLayout(g_cat_hover)
        self._cat_hover_zoom    = QCheckBox("オンマウスでサムネイル画像を拡大表示する")
        self._cat_hover_comment = QCheckBox("オンマウスでスレ本文を表示する")
        self._cat_hover_zoom.setToolTip(
            "スレ画のサムネイルを大きくして表示します。\n"
            "スレ画が動く GIF のスレは、元の画像を読んで動かします（ふたばは mode=json で GIF と分かったスレ、\n"
            "あいもげは動く画像のスレ）。")
        self._cat_hover_comment.setToolTip(
            "スレ本文（OP）を表示します。板設定の「文字数」に関係なく本文全体を表示します。\n"
            "非常に長いスレは末尾を省略します。")
        self._cat_mail_badge    = QCheckBox("メール欄/IDをサムネ右上にバッジ表示する")
        self._cat_quarantine    = QCheckBox("隔離スレを最下部に表示する")
        self._cat_common_id_bottom = QCheckBox("IDが出たスレを最下部に表示する")
        self._cat_rev_top = QCheckBox("ピックアップ（逆NG）を最上部にまとめる")
        self._cat_ng_section = QCheckBox("NGで隠したスレを最下部にまとめて見せる")
        self._cat_ng_section.setToolTip(
            "NGで消えたスレを最下部にまとめ、NGになった理由も添えて表示します。\n"
            "誤ってNGにしていないか確認するための表示です。")
        self._cat_rev_top.setToolTip(
            "逆NGに当たったスレを、カタログの一番上にまとめて表示します。\n"
            "OFFにすると今までどおり、元の位置で色だけ変えて表示します。")
        self._cat_common_id_bottom.setToolTip(
            "IDが出ているスレ（mode=json id）を最下部にまとめて表示します（隔離まとめの上）。\n"
            "OFFにするとカタログに表示しません。")
        cat_hover_lay.addWidget(self._cat_hover_zoom)
        cat_hover_lay.addWidget(self._cat_hover_comment)
        # オンマウス表示までの待ち時間
        _hd_lay = QHBoxLayout(); _hd_lay.setContentsMargins(20, 0, 0, 0)
        self._cat_hover_delay = _spin(0, 3000, " ms", width=90, step=50,
            tip="カタログのオンマウス表示（拡大・本文）が出るまでの待ち時間。\n"
                "0 = 即時（従来の動作）。カーソルが通り過ぎただけで出るのを防げます。")
        _hd_lay.addWidget(QLabel("表示までの待ち時間:"))
        _hd_lay.addWidget(self._cat_hover_delay)
        _hd_lay.addWidget(QLabel("（0=即時）"))
        _hd_lay.addStretch()
        cat_hover_lay.addLayout(_hd_lay)
        cat_hover_lay.addWidget(self._cat_mail_badge)
        # 動く GIF（ふたば。既定は止めたまま。あいもげの分は［あいもげ］タブ）
        self._cat_gif_anim = QCheckBox("カタログの動く GIF を動かす（ふたば）")
        self._cat_gif_anim.setToolTip(
            "スレ画が GIF のスレは、カタログのセルに元の画像を出して動かします。\n"
            "サムネより大きい元の画像を読むので、そのぶん通信が増え、カタログが重くなることがあります。\n"
            "（見えているセルの分だけ読みます。あいもげの分は［あいもげ］タブで切り替えます）")
        cat_hover_lay.addWidget(self._cat_gif_anim)
        cat_hover_lay.addWidget(self._cat_common_id_bottom)
        cat_hover_lay.addWidget(self._cat_rev_top)
        cat_hover_lay.addWidget(self._cat_ng_section)
        # そのまとめの中の並び順（NGワード／NG画像のどちらを上に出すか）
        _ngo_lay = QHBoxLayout(); _ngo_lay.setContentsMargins(20, 0, 0, 0)
        self._cat_ng_order = _NoWheelComboBox()
        for _t in ("そのまま（カタログの並び順）", "NGワードを上", "NG画像を上"):
            self._cat_ng_order.addItem(_t)
        self._cat_ng_order.setToolTip(
            "「NGで隠したスレ」の中の並び。\n"
            "  そのまま     … カタログの並び順のまま（従来の動作）\n"
            "  NGワードを上 … NGワードで隠したスレを先、NG画像で隠したスレを後\n"
            "  NG画像を上   … その逆\n"
            "同じ組の中はカタログの並び順のままです。\n"
            "手動NG・本文が空で隠れたスレは、どちらを選んでも最後に出ます。")
        _ngo_label = QLabel("まとめの中の並び:")
        _ngo_lay.addWidget(_ngo_label)
        _ngo_lay.addWidget(self._cat_ng_order)
        _ngo_lay.addStretch()
        cat_hover_lay.addLayout(_ngo_lay)
        def _toggle_ng_order(on):
            _ngo_label.setEnabled(on); self._cat_ng_order.setEnabled(on)
        self._cat_ng_section.toggled.connect(_toggle_ng_order)
        _toggle_ng_order(self._cat_ng_section.isChecked())
        cat_hover_lay.addWidget(self._cat_quarantine)
        self._cat_scroll_top = QCheckBox("更新したら先頭に戻る")
        self._cat_scroll_top.setToolTip(
            "カタログを更新した時にページの先頭へ戻します。\n"
            "OFF（既定）だと、更新前に見ていた位置のままになります。\n"
            "スレが増減した分は多少ずれます。")
        cat_hover_lay.addWidget(self._cat_scroll_top)
        # 並び替え=履歴 のときの「自書」スレの扱い
        _hs_lay = QHBoxLayout(); _hs_lay.setContentsMargins(0, 0, 0, 0)
        self._hist_self_mode = _NoWheelComboBox()
        for _t in ("そのまま", "上部にまとめる", "自書のみ表示"):
            self._hist_self_mode.addItem(_t)
        self._hist_self_mode.setToolTip(
            "並び替えを「履歴」にした時、自分が書き込んだスレ（自書バッジ）の出し方。\n"
            "  そのまま     … 従来どおり履歴の並び順\n"
            "  上部にまとめる … 自書スレを見出し付きで先頭にまとめる\n"
            "  自書のみ表示 … 自書スレ以外を出さない\n"
            "履歴表示以外には影響しません。")
        _hs_lay.addWidget(QLabel("履歴表示の「自書」スレ:"))
        _hs_lay.addWidget(self._hist_self_mode)
        _hs_lay.addStretch()
        cat_hover_lay.addLayout(_hs_lay)
        # 並び替え=履歴 のときの並び基準
        _ho_lay = QHBoxLayout(); _ho_lay.setContentsMargins(0, 0, 0, 0)
        self._hist_sort_mode = _NoWheelComboBox()
        for _t in ("最後に開いた順", "履歴に登録した順", "スレ立て順"):
            self._hist_sort_mode.addItem(_t)
        self._hist_sort_mode.setToolTip(
            "並び替えを「履歴」にした時の並び基準。\n"
            "  最後に開いた順   … 従来どおり。古いスレを開くたびに最上部へ来る\n"
            "  履歴に登録した順 … 最初に履歴へ入った順。開き直しても動かない\n"
            "  スレ立て順       … スレ番号順（＝スレが立った順）\n"
            "「履歴に登録した順」は、この設定より前から履歴にあるスレは\n"
            "最後に開いた日時で代用します。履歴表示以外には影響しません。")
        _ho_lay.addWidget(QLabel("履歴表示の並び基準:"))
        _ho_lay.addWidget(self._hist_sort_mode)
        _ho_lay.addStretch()
        cat_hover_lay.addLayout(_ho_lay)

        # スレ落ち時のタブ自動クローズ
        g_close = QGroupBox("スレ落ち時のタブ自動クローズ"); f0.addWidget(g_close); clf2 = QVBoxLayout(g_close)
        self._auto_close = QCheckBox("スレ落ちを検知したらタブを自動で閉じる"); clf2.addWidget(self._auto_close)
        self._auto_close_full = QCheckBox("1000レス到達時もタブを自動で閉じる"); clf2.addWidget(self._auto_close_full)
        self._auto_close_skip_pinned = QCheckBox("ピン留めしているタブは閉じない"); clf2.addWidget(self._auto_close_skip_pinned)
        self._auto_close_rev_ng = QCheckBox(
            "逆NG(ピックアップ)で自動オープンしたスレは、上の設定に関わらず閉じる")
        self._auto_close_rev_ng.setToolTip(
            "逆NGで自動的に開いたスレが落ちた時、上のチェックがOFFでもタブを閉じます。\n"
            "多数の逆NGスレが開きっぱなしでメモリを圧迫するのを防ぐための動作です。\n"
            "（自動保存されるので内容は残ります）\n"
            "OFFにすると、上の設定だけに従います。")
        clf2.addWidget(self._auto_close_rev_ng)
        self._recent_closed_split_auto = QCheckBox(
            "自動で閉じたスレを「最近閉じたタブ」の中の別メニューに分ける")
        self._recent_closed_split_auto.setToolTip(
            "[ファイル]-[最近閉じたタブ] での出し方です。\n"
            "OFF（既定）… 自分で閉じたタブと一緒に閉じた順に並べ、\n"
            "　自動で閉じたスレには（自動閉）と付けます。\n"
            "　残すのは合わせて保持件数まで。\n"
            "　「閉じたタブを開き直す」は（自動閉）も開きます（一覧の一番上）。\n"
            "ON … 自動で閉じたスレを、先頭の「自動で閉じたスレ」にまとめます。\n"
            "　残すのは自分で閉じたタブ・自動で閉じたスレ、それぞれ保持件数まで。\n"
            "　「閉じたタブを開き直す」は自分で閉じたタブだけ開きます。")
        clf2.addWidget(self._recent_closed_split_auto)
        def _toggle_close(checked): self._auto_close_skip_pinned.setEnabled(checked or self._auto_close_full.isChecked())
        def _toggle_close_full(checked): self._auto_close_skip_pinned.setEnabled(checked or self._auto_close.isChecked())
        self._auto_close.toggled.connect(_toggle_close); _toggle_close(False)
        self._auto_close_full.toggled.connect(_toggle_close_full)

        # タブ表示設定
        g_tab = QGroupBox("タブ"); f0.addWidget(g_tab); taf = QFormLayout(g_tab)
        self._tab_max_width = _spin(0, 1000, " px",
            tip="タブの最大幅を指定します（0=無制限・テキスト長に合わせて自動調整）\n"
                "1px から指定できます。極端に細くするとタブ名も×も見えなくなります。",
            width=80)
        taf.addRow("タブ最大幅:", self._tab_max_width)
        _tab_hint = QLabel("0=無制限（テキスト幅に自動調整）　数値を指定すると長いタブ名が切れます")
        _tab_hint.setStyleSheet("color: gray; font-size: 11px;")
        taf.addRow("", _tab_hint)
        self._tab_active_row_bottom = QCheckBox("選んだタブの行を最下段へ移動する（多段タブ）")
        self._tab_active_row_bottom.setToolTip(
            "タブが2列以上になった時、選んだタブのある行を一番下（本文のすぐ上）へ\n"
            "移動します。旧2Bと同じ挙動です。\n"
            "OFFにするとタブの並びが固定され、選んでも行が入れ替わりません。")
        taf.addRow(self._tab_active_row_bottom)
        self._tab_flicker_fix = QCheckBox("タブ切り替えのちらつきを抑える")
        self._tab_flicker_fix.setToolTip(
            "タブを切り替えた瞬間に地の色が見える（白/黒くちらつく）のを、\n"
            "前の絵を一瞬だけ被せて隠します。\n"
            "スレやカタログが真っ黒になる・モザイクのように乱れる時は\n"
            "OFFにしてください（この対策が入る前と同じ動きになります）。")
        taf.addRow(self._tab_flicker_fix)
        self._tab_pink_op_no_id = QCheckBox("IDが出ちゃったスレのタブをピンク色にする")
        self._tab_pink_op_no_id.setToolTip(
            "メール欄にID表示の指定が無いのにIDが出ているスレのタブ文字をピンクにします")
        taf.addRow(self._tab_pink_op_no_id)
        self._tab_orange_quarantine = QCheckBox("隔離されたスレのタブをオレンジ色にする")
        self._tab_orange_quarantine.setToolTip(
            "カタログから消えて隔離されたスレ(json∖cat)のタブ文字をオレンジにします。"
            "IDと隔離が同時の場合は #FF0099。\n"
            "※判定にはカタログのmode=json取得（メール欄/IDバッジ か 隔離まとめ表示）が必要です")
        taf.addRow(self._tab_orange_quarantine)
        self._tab_reload_catalog_new = QCheckBox("カタログで新着が分かったスレのタブを選んだ時に更新する")
        self._tab_reload_catalog_new.setToolTip(
            "カタログの更新で新着が分かったのに、まだ読み込んでいないスレのタブ（水色）を\n"
            "選んだ時に、そのスレを更新して新着を読み込みます（更新ボタンと同じ）。\n"
            "新着の無いタブや、もう読み込んだタブを選んだ時は更新しません。")
        taf.addRow(self._tab_reload_catalog_new)

        # 削除依頼(del)
        g_del = QGroupBox("削除依頼(del)"); f0.addWidget(g_del)
        _delf = QVBoxLayout(g_del)
        self._del_hide_after = QCheckBox("受理されたらそのスレをカタログと履歴から隠す")
        self._del_hide_after.setToolTip(
            "タブの右クリックから削除依頼を出したとき、ふたばに受理されたら\n"
            "そのスレをカタログ・履歴に出さなくします。\n"
            "受け付けてもらえなかった時は隠しません。\n"
            "隠した記録はNG設定の「delで隠したスレをクリアする」で消せます。")
        _delf.addWidget(self._del_hide_after)
        _del_hint = QLabel("タブの右クリック →「このスレの削除依頼(del)…」で使います")
        _del_hint.setStyleSheet("color: gray; font-size: 11px;")
        _delf.addWidget(_del_hint)

        # 保持件数
        g_keep = QGroupBox("保持件数"); f0.addWidget(g_keep); kpf = QFormLayout(g_keep)
        self._recent_closed_max = _spin(1, 100, " 件", width=80,
            tip="「最近閉じたタブ」メニューの保持件数。\n"
                "1つにまとめて並べる時（既定）は、自分で閉じたタブと、\n"
                "スレ落ちなどで自動で閉じたスレを、合わせてこの件数まで残します。\n"
                "自動で閉じたスレを別メニューに分ける時は、それぞれこの件数まで残します")
        kpf.addRow("最近閉じたタブ:", self._recent_closed_max)
        self._recent_images_max = _spin(1, 100, " 件", width=80,
            tip="「最近開いた画像」メニューの保持件数")
        kpf.addRow("最近開いた画像:", self._recent_images_max)
        self._thread_history_max = _spin(100, 5000, " 件", width=80, step=100,
            tip="下部「スレッド履歴」パネルの保持件数（全板の合計）。\n"
                "並び替え「履歴」のカタログ表示もこの履歴を使います。\n"
                "減らすと古い順に削除されます（適用時に即反映）")
        kpf.addRow("スレッド履歴:", self._thread_history_max)

        # スクロール更新
        g_scroll = QGroupBox("スクロール更新"); f0.addWidget(g_scroll); scf = QFormLayout(g_scroll)
        self._scroll_top_count = _spin(0, 99, " 回",
            tip="先頭付近で何回ホイールスクロールしたら更新するか（0=無効）", width=80)
        scf.addRow("先頭スクロールで更新（回数）:", self._scroll_top_count)
        self._scroll_bottom_count = _spin(0, 99, " 回",
            tip="末尾付近で何回ホイールスクロールしたら更新するか（0=無効）", width=80)
        scf.addRow("末尾スクロールで更新（回数）:", self._scroll_bottom_count)
        _scroll_hint = QLabel("0=無効（その方向のスクロール更新を行わない）")
        _scroll_hint.setStyleSheet("color: gray; font-size: 11px;")
        scf.addRow("", _scroll_hint)

        f0.addStretch(); nb.addTab(_scroll(w0), "全般")

        # ══════════════════════════════════════════════════════════════════
        # Tab1: スレッド
        # ══════════════════════════════════════════════════════════════════
        w1 = QWidget(); f1 = QVBoxLayout(w1)

        g_th = QGroupBox("スレッド表示"); f1.addWidget(g_th); tf = QFormLayout(g_th)
        self._pin_after_post = QCheckBox("レスしたスレを自動的にピン留めする")
        tf.addRow(self._pin_after_post)
        self._near_limit_chk = QCheckBox("最大保存数1/10以下のスレを仮赤字（薄ピンク）として扱う")
        tf.addRow(self._near_limit_chk)
        self._id_warn_count = _spin(1, 9999, " 件", width=90,
            tip="同一IDの書き込み数がこの件数以上のレスはIDを赤く表示します（基本5）")
        tf.addRow("ID件数で赤字にする閾値:", self._id_warn_count)
        self._show_deleted_default = QCheckBox("削除されたレスを最初から表示する")
        self._show_deleted_default.setToolTip(
            "スレを開いた時から、削除されたレスを表示します（ツールバーの［削除:隠す］の状態で始まります）。\n"
            "ボタンで隠すこともできます。開いているタブは、開き直すか再起動すると効きます。\n"
            "「delしたレスを非表示にする」などで自分で隠したレスは、これとは別です（隠れたまま）。")
        tf.addRow(self._show_deleted_default)
        # スレの画像のオンマウス拡大（カタログの「オンマウスでサムネイル画像を拡大表示する」のスレ版）
        self._th_hover_zoom = QCheckBox("オンマウスで画像を拡大表示する")
        self._th_hover_zoom.setToolTip(
            "スレの画像にカーソルを合わせると、元の画像を 2BP の窓に収まる大きさで表示します。\n"
            "返信・画像・引用モードとレスのポップアップの画像で使えます。\n"
            "本文中のうｐろだの直リン画像（あぷ・あぷ小など）も拡大します。\n"
            "動く GIF・APNG・動く WebP は動かして表示します。\n"
            "動画、ぼかし中の画像、NGで透明にした画像は拡大しません。\n"
            "画像モードで「サムネイルをオンマウスでレスの内容を表示する」がONの時は、\n"
            "画像モードのセルではレスの内容の方を出します。\n"
            "画像は先読みしたものを使い、無ければその時に読み込みます。")
        tf.addRow(self._th_hover_zoom)
        _thz_lay = QHBoxLayout(); _thz_lay.setContentsMargins(20, 0, 0, 0)
        self._th_hover_zoom_delay = _spin(0, 3000, " ms", width=90, step=50,
            tip="スレの画像のオンマウス拡大が出るまでの待ち時間。\n"
                "0 = 即時。カーソルが通り過ぎただけで出るのを防げます。")
        _thz_lay.addWidget(QLabel("表示までの待ち時間:"))
        _thz_lay.addWidget(self._th_hover_zoom_delay)
        _thz_lay.addWidget(QLabel("（0=即時）"))
        _thz_lay.addStretch()
        tf.addRow(_thz_lay)
        # スレの動く GIF・APNG（カタログの「動く GIF を動かす」のスレ版。あいもげは［あいもげ］タブ）
        self._th_gif_anim = QCheckBox("スレの動く GIF・APNG を動かす（ふたば）")
        self._th_gif_anim.setToolTip(
            "画像が GIF・APNG のレスは、サムネの代わりに元の画像を同じ大きさで出して動かします。\n"
            "返信・画像・引用モードとレスのポップアップで使えます（見えているレスの分だけ読みます）。\n"
            "PNG は動くかどうかを確かめるため、元の画像の先頭だけ先に読みます。\n"
            "サムネより大きい元の画像を読むので、そのぶん通信が増えます。\n"
            "あいもげのスレは［あいもげ］タブで切り替えます。")
        tf.addRow(self._th_gif_anim)

        # スレオープン時の表示モード
        _open_mode_items = ["返信", "画像", "引用"]
        g_open = QGroupBox("スレを開く時の表示モード"); f1.addWidget(g_open); of = QFormLayout(g_open)
        _mode_hint = QLabel("スレを開いた時にツールバーの表示モードを自動で切り替えます")
        _mode_hint.setStyleSheet("color: gray; font-size: 11px;")
        of.addRow("", _mode_hint)
        self._thread_open_mode = _combo(_open_mode_items,
            tip="スレをアクティブで開いた時に自動で切り替える表示モード\n通常=そのまま、返信=返信モード、画像=画像モード、引用=引用モード")
        of.addRow("スレを開く:", self._thread_open_mode)
        self._thread_open_bg_mode = _combo(_open_mode_items,
            tip="スレをバックグラウンドで開いた時に自動で切り替える表示モード")
        of.addRow("バックグラウンドで開く:", self._thread_open_bg_mode)

        # 画像モード（折り返し列数＋サムネホバー）: 全般タブから移動
        g_imgmode = QGroupBox("画像モード"); f1.addWidget(g_imgmode)
        imf = QFormLayout(g_imgmode)
        self._image_mode_cols = _spin(1, 30, " 列",
            tip="画像モードで画像を何列で折り返すか", width=80)
        imf.addRow("折り返し列数:", self._image_mode_cols)
        self._image_mode_hover_popup = QCheckBox("画像モードのサムネイルをオンマウスでレスの内容を表示する")
        self._image_mode_hover_popup.setToolTip(
            "ONにするとサムネ画像のオンマウスでもレス内容をポップアップ表示します。\n"
            "OFFでも左上の連番（OP/番号）のオンマウスでは常に表示されます")
        imf.addRow(self._image_mode_hover_popup)
        self._image_mode_include_ul = QCheckBox("うｐろだに貼られた画像も並べる")
        self._image_mode_include_ul.setToolTip(
            "本文中のうｐろだ直リン画像（「うｐろだ」タブに登録したパターン）を\n"
            "画像モードのグリッドに一緒に並べます。\n\n"
            "うｐろだの画像にはサムネイルが無いため原寸を読み込みます。\n"
            "画面に入ったぶんだけ読む（遅延読み込み）ようにしていますが、\n"
            "スクロールすると通信量が増える点にご注意ください。")
        imf.addRow(self._image_mode_include_ul)

        # 画像表示方法（タブ / ウインドウ / 外部ブラウザ / 隣タブ）
        g_imgview = QGroupBox("画像表示方法"); f1.addWidget(g_imgview)
        ivf = QFormLayout(g_imgview)
        self._image_display_mode = _combo(["タブ", "ウインドウ", "外部ブラウザ", "隣タブ"],
            tip="タブ=画像タブで開く（従来）\nウインドウ=専用の画像ウインドウで開く（1つのみ）\n"
                "外部ブラウザ=画像を常に外部ブラウザで開く（http系URLのみ／ログ内画像はタブ）\n"
                "隣タブ=画像タブを現在のタブの隣に開く")
        ivf.addRow("画像表示方法:", self._image_display_mode)
        self._image_open_actual = QCheckBox("画像を原寸大（100%）で開く")
        self._image_open_actual.setToolTip(
            "OFF: 画面に合わせて表示（従来）\n"
            "ON : 開いた時点で原寸大（100%）にする。\n"
            "どちらの場合も拡大率は後から変更でき、前へ/次へでは引き継がれます。")
        ivf.addRow(self._image_open_actual)

        # ── 動画の窓（要望4022）──
        g_vid = QGroupBox("動画の窓"); f1.addWidget(g_vid)
        vdf = QFormLayout(g_vid)
        self._video_size_mode = _combo(
            ["決まったサイズ", "元の動画のサイズ", "前回閉じた時のサイズ"],
            tip="動画の窓を開く時の大きさ\n"
                "決まったサイズ = 下の幅×高さで開く（今までは 720×460）\n"
                "元の動画のサイズ = 映像がそのままの大きさで映るように合わせる\n"
                "　　　　　　　　　 （最大より大きい動画は縦横の比を保って縮める）\n"
                "前回閉じた時のサイズ = 最後に閉じた時の大きさで開く")
        vdf.addRow("開く時の大きさ:", self._video_size_mode)
        _vsz = QHBoxLayout()
        self._video_w = _spin(320, 7680, " px", width=90, step=10)
        self._video_h = _spin(200, 4320, " px", width=90, step=10)
        _vsz.addWidget(self._video_w); _vsz.addWidget(QLabel("×")); _vsz.addWidget(self._video_h)
        _vsz.addStretch()
        _vsz_w = QWidget(); _vsz_w.setLayout(_vsz); _vsz.setContentsMargins(0, 0, 0, 0)
        _vsz_w.setToolTip("「決まったサイズ」の時の窓の幅×高さ（下の操作バーも含む）")
        vdf.addRow("決まったサイズ:", _vsz_w)
        _vmx = QHBoxLayout()
        self._video_max_w = _spin(0, 7680, " px", width=90, step=10)
        self._video_max_h = _spin(0, 4320, " px", width=90, step=10)
        for _sp in (self._video_max_w, self._video_max_h):
            _sp.setSpecialValueText("画面まで")
        _vmx.addWidget(self._video_max_w); _vmx.addWidget(QLabel("×")); _vmx.addWidget(self._video_max_h)
        _vmx.addStretch()
        _vmx_w = QWidget(); _vmx_w.setLayout(_vmx); _vmx.setContentsMargins(0, 0, 0, 0)
        _vmx_w.setToolTip("動画の窓の最大の幅×高さ（どの開き方でもこれより大きくしない）\n"
                          "0（画面まで）= 画面に収まる大きさまで")
        vdf.addRow("最大サイズ:", _vmx_w)
        self._video_size_mode.currentIndexChanged.connect(
            lambda i: _vsz_w.setEnabled(i == 0))
        self._video_pos_mode = _combo(
            ["Windows に任せる", "画面の中央", "前回閉じた時の位置"],
            tip="動画の窓を開く位置\n"
                "Windows に任せる = 今までと同じ（開くたびに少しずつずれた所に出る）\n"
                "画面の中央 = 今の 2BP の窓がある画面の真ん中に出す\n"
                "前回閉じた時の位置 = 最後に閉じた時の所に出す\n"
                "どれでも、元の動画のサイズに合わせて大きくする時は、窓の真ん中を動かさずに広げます")
        vdf.addRow("開く位置:", self._video_pos_mode)
        self._video_drag_move = QCheckBox("映像を左ドラッグして窓を動かす")
        vdf.addRow(self._video_drag_move)
        self._video_close_middle = QCheckBox("映像をホイールクリックすると閉じる")
        self._video_close_esc = QCheckBox("Esc キーで閉じる")
        vdf.addRow(self._video_close_middle)
        vdf.addRow(self._video_close_esc)

        # ── 自分のレス ──
        g_self = QGroupBox("自分のレス"); f1.addWidget(g_self); sf = QFormLayout(g_self)
        self._self_res_highlight   = QCheckBox("自分のレスを青帯でハイライト表示する（新着赤より優先）")
        sf.addRow(self._self_res_highlight)
        self._self_res_sodane_notify = QCheckBox("自分のレスのそうだねが増えたときにポップアップ通知する")
        sf.addRow(self._self_res_sodane_notify)
        self._self_res_sodane_dur = _spin(500, 30000, " ms", width=120,
            tip="そうだね通知の表示時間（ms）")
        sf.addRow("　表示時間:", self._self_res_sodane_dur)
        self._self_res_reply_notify  = QCheckBox("自分のレスへの返信があった時にポップアップ通知する")
        sf.addRow(self._self_res_reply_notify)
        self._self_res_reply_dur  = _spin(500, 30000, " ms", width=120,
            tip="返信通知の表示時間（ms）")
        sf.addRow("　表示時間:", self._self_res_reply_dur)
        css_hint = QLabel(
            "ユーザーCSSで .my-sodane-popup / .my-reply-popup の"
            "background, border-color, color を指定してデザインを変更できます")
        css_hint.setStyleSheet("color:#888;font-size:8pt;")
        css_hint.setWordWrap(True)
        sf.addRow(css_hint)
        def _update_self_dur():
            self._self_res_sodane_dur.setEnabled(self._self_res_sodane_notify.isChecked())
            self._self_res_reply_dur.setEnabled(self._self_res_reply_notify.isChecked())
        self._self_res_sodane_notify.toggled.connect(lambda _: _update_self_dur())
        self._self_res_reply_notify.toggled.connect(lambda _:  _update_self_dur())

        g_post = QGroupBox("投稿設定"); f1.addWidget(g_post); pf = QFormLayout(g_post)
        key_row = QHBoxLayout()
        self._del_key = QLineEdit()
        self._del_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._del_key.setPlaceholderText("未設定の場合はランダム生成")
        key_row.addWidget(self._del_key, 1)
        self._btn_show_key = QPushButton("👁"); self._btn_show_key.setFixedWidth(30)
        self._btn_show_key.setCheckable(True)
        self._btn_show_key.toggled.connect(
            lambda on: self._del_key.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        key_row.addWidget(self._btn_show_key)
        pf.addRow("削除キー:", key_row)

        f1.addStretch(); nb.addTab(_scroll(w1), "スレッド")

        # ══════════════════════════════════════════════════════════════════
        # Tab: 外観 (テーマ)  ← ウィジェット定義だけ先に作る
        # ══════════════════════════════════════════════════════════════════
        w_ap = QWidget(); f_ap = QVBoxLayout(w_ap)

        g_theme = QGroupBox("テーマ"); f_ap.addWidget(g_theme)
        tf2 = QFormLayout(g_theme)
        _theme_list = _TM.list_themes()
        self._theme_combo = _combo(_theme_list, tip="ダークモード／ライトモードを切り替えます")
        self._theme_combo.setFixedWidth(150)
        tf2.addRow("カラーテーマ:", self._theme_combo)
        _theme_hint = QLabel("テーマは theme/{テーマ名}/theme.json で定義されます。\n"
                             "フォルダを追加すると自動でリストに表示されます。")
        _theme_hint.setStyleSheet("color: gray; font-size: 11px;")
        tf2.addRow("", _theme_hint)
        self._toolbar_show_labels = QCheckBox("ツールバーボタンに文字を表示する")
        self._toolbar_show_labels.setToolTip(
            "OFFにするとアイコンのみになり、ツールバーが縦に短くなります。\n"
            "（文字を消してもマウスを乗せるとボタン名が出ます）")
        tf2.addRow("", self._toolbar_show_labels)

        # ── 操作・見た目 ──────────────────────────────────────────────
        g_ope = QGroupBox("操作・見た目"); f_ap.addWidget(g_ope)
        opf = QFormLayout(g_ope)
        self._tab_dblclick = _combo(["閉じる", "更新", "何もしない"],
            tip="スレ/カタログのタブをダブルクリックした時の動作\n"
                "「閉じる」ではピン留め中のタブはピンを外します")
        self._tab_dblclick.setFixedWidth(150)
        opf.addRow("タブのダブルクリック:", self._tab_dblclick)

        self._wheel_scroll_mul = _spin(50, 500, " %",
            tip="マウスホイール1回で動く量。100%＝ブラウザの既定\n"
                "大きくすると一度に多くスクロールします（例: 200%で2倍）",
            width=120)
        self._wheel_scroll_mul.setSingleStep(25)
        opf.addRow("ホイールのスクロール量:", self._wheel_scroll_mul)

        self._new_res_mark = _combo(["通常", "控えめ", "表示しない"],
            tip="更新で増えたレスの目印（「新着ここから」の帯と、レス左の色帯）\n"
                "控えめ: 薄い色で細く出す\n"
                "表示しない: どちらも出さない")
        self._new_res_mark.setFixedWidth(150)
        opf.addRow("新着レスの目印:", self._new_res_mark)

        def _apply_theme_now(name: str):
            _TM.load(name)
            QApplication.instance().setStyleSheet(_TM.qt_stylesheet())
        self._theme_combo.currentTextChanged.connect(_apply_theme_now)

        # パフォーマンス設定
        g_perf = QGroupBox("パフォーマンス"); f_ap.addWidget(g_perf); prf = QFormLayout(g_perf)
        self._parse_sem_kb = _spin(10, 500, " KB",
            tip="この値以上のHTMLはメモリ節約のため同時に1スレッドしかパースしません\n"
                "小さいほどメモリ安定・大きいほど更新速度向上\n"
                "目安: 低スペック=50、普通=100〜150、ハイスペック=200以上",
            width=120)
        prf.addRow("並行パース制限閾値:", self._parse_sem_kb)
        _sem_hint = QLabel("目安: 低スペック=50KB、普通=100〜150KB、ハイスペック=200KB以上\n"
                           "値を大きくすると更新速度が上がりますが、大きくしすぎるとメモリ不足で強制終了することがあります")
        _sem_hint.setStyleSheet("color: gray; font-size: 11px;")
        prf.addRow("", _sem_hint)

        # ログ設定（ウインドウとテキストファイルは別々に ON/OFF）
        g_log = QGroupBox("ログ"); f_ap.addWidget(g_log); lgf = QVBoxLayout(g_log)
        self._log_window_chk = QCheckBox("ログウインドウを表示する")
        self._log_window_chk.setToolTip(
            "2BP の動作ログを、2BP とは別のウインドウに出します\n"
            "（以前の黒いコンソールウィンドウの代わりです）。\n"
            "ONにすると起動時に開きます。閉じても 2BP は終了しません。\n"
            "OFFでも［ヘルプ］→［ログウインドウ］からいつでも開けます。")
        lgf.addWidget(self._log_window_chk)
        self._log_file_chk = QCheckBox("ログをテキストファイルに保存する（logs\\console フォルダ）")
        self._log_file_chk.setToolTip(
            "動作ログをテキストファイルに書き出します（不具合の報告用）。\n"
            "2BP が落ちた時の記録（落ちた瞬間に何をしていたか）もここに残ります。\n"
            "新しいものから20個まで残し、古いものは自動で消します。")
        lgf.addWidget(self._log_file_chk)
        _log_hint = QLabel("ウインドウとテキストファイルは別々に ON/OFF できます。"
                           "どちらもすぐに反映されます（再起動は要りません）。\n"
                           "黒いコンソールウィンドウは出なくなりました。")
        _log_hint.setStyleSheet("color: gray; font-size: 11px;")
        _log_hint.setWordWrap(True)
        lgf.addWidget(_log_hint)

        # アップデート
        g_upd = QGroupBox("アップデート"); f_ap.addWidget(g_upd)
        udf = QVBoxLayout(g_upd)
        self._update_skip_css = QCheckBox("CSS（theme/user.css）は更新しない")
        self._update_skip_css.setToolTip(
            "自分で編集した user.css をそのまま残してバージョンアップします。\n"
            "アップデート確認ダイアログのチェックと同じ設定です。\n"
            "（チェックを外しても、更新前のCSSは old/ に退避されます）")
        udf.addWidget(self._update_skip_css)
        self._update_skip_theme = QCheckBox("自分で書き換えたテーマ（theme.json）は更新しない")
        self._update_skip_theme.setToolTip(
            "書き換えた theme.json をそのまま残してバージョンアップします。\n"
            "書き換えていないテーマは、いつも通り新しいものになります。\n"
            "新しい版で増えた色は、配られたままの写し（同じフォルダの\n"
            "theme_original.json）から補います。\n"
            "（チェックを外しても、更新前の theme.json は old/ に退避されます）")
        udf.addWidget(self._update_skip_theme)
        _upd_hint = QLabel(
            "本体の表示が変わった版では、古い user.css が新しい既定値を上書きして\n"
            "見た目が崩れることがあります。おかしいと感じたら一度外して更新してください。")
        _upd_hint.setStyleSheet("color: gray; font-size: 11px;")
        _upd_hint.setWordWrap(True)
        udf.addWidget(_upd_hint)

        f_ap.addStretch()
        _w_ap = _scroll(w_ap)   # 棒読みちゃんタブの後で addTab する

        # ══════════════════════════════════════════════════════════════════
        # Tab2: カタログ
        # ══════════════════════════════════════════════════════════════════
        # Tab3: ログ保存
        # ══════════════════════════════════════════════════════════════════
        w6 = QWidget(); f6 = QVBoxLayout(w6)

        g_auto = QGroupBox("スレ落ち時の自動保存"); f6.addWidget(g_auto); af = QVBoxLayout(g_auto)
        self._log_auto = QCheckBox("スレ落ちを検知したら自動保存する"); af.addWidget(self._log_auto)
        fmt_row = QHBoxLayout(); fmt_row.setContentsMargins(20, 0, 0, 0)
        self._log_auto_html = QCheckBox("HTML")
        self._log_auto_mht  = QCheckBox("MHT")
        self._log_auto_zip  = QCheckBox("ZIP")
        fmt_row.addWidget(self._log_auto_html); fmt_row.addWidget(self._log_auto_mht)
        fmt_row.addWidget(self._log_auto_zip);  fmt_row.addStretch()
        af.addLayout(fmt_row)
        self._log_auto_full = QCheckBox("1000レス到達時も自動保存する（スレ落ち・1000レス到達のどちらか先で1回）")
        af.addWidget(self._log_auto_full)
        self._prefetch_images = QCheckBox(
            "開いているスレの本画像を先読みする（スレ落ち保存時の画像欠落を防止／通信量増）")
        af.addWidget(self._prefetch_images)
        def _toggle_auto(checked):
            for w in (self._log_auto_html, self._log_auto_mht, self._log_auto_zip):
                w.setEnabled(checked)
        self._log_auto.toggled.connect(_toggle_auto); _toggle_auto(False)

        g_log = QGroupBox("保存先・形式"); f6.addWidget(g_log); lf = QFormLayout(g_log)
        dir_row = QHBoxLayout()
        self._log_dir = QLineEdit()
        self._log_dir.setPlaceholderText("空欄 = プログラムと同じ場所の logs/ フォルダ")
        dir_row.addWidget(self._log_dir, 1)
        log_browse = QPushButton("参照…"); log_browse.setFixedWidth(70)
        def _browse_log_dir():
            p = QFileDialog.getExistingDirectory(self, "保存先フォルダを選択",
                                                 self._log_dir.text() or "")
            if p: self._log_dir.setText(p)
        log_browse.clicked.connect(_browse_log_dir)
        dir_row.addWidget(log_browse); lf.addRow("保存先:", dir_row)
        self._log_images = QCheckBox("画像を含める")
        self._log_videos = QCheckBox("動画を含める（mp4/webm）")
        self._log_uploader = QCheckBox("うｐろだも含める")
        self._log_uploader.setToolTip(
            "本文に書かれたうｐろだのファイル（f123456.zip・fu123456.jpg など）を取って、\n"
            "HTML・ZIP のログの uploader フォルダに入れます（種類は問いません。MHT には入りません）。\n"
            "うｐろだから消えていた物は飛ばします。")
        self._log_no_thumb = QCheckBox("サムネイルを保存しない（本画像URLに差し替え）")
        lf.addRow("", self._log_images); lf.addRow("", self._log_videos)
        lf.addRow("", self._log_uploader)
        lf.addRow("", self._log_no_thumb)

        g_name = QGroupBox("ファイル命名テンプレート"); f6.addWidget(g_name); nf = QFormLayout(g_name)
        self._log_tpl = QLineEdit(); self._log_tpl.setPlaceholderText("No.{no}_{title}")
        nf.addRow("テンプレート:", self._log_tpl)
        nf.addRow(QLabel(
            "<span style='font-size:9pt;'>"
            "{no}=スレ番号　{title}=OP1行目(40文字)　{board}=板名<br>"
            "{date}=YYYYMMDD　{time}=HHMMSS　{datetime}=YYYYMMDD_HHMMSS<br>"
            "{逆NG}=マッチした逆NGワード（未マッチは空。{逆NG:文字}で未マッチ時の文字指定）"
            "</span>"))

        # ダウンロード
        g_dl = QGroupBox("ダウンロード"); f6.addWidget(g_dl); dlf = QFormLayout(g_dl)
        self._download_workers = _spin(1, 16, " 並列",
            tip="ログ保存時の画像・動画並列ダウンロード数", width=120)
        dlf.addRow("並列ダウンロード数:", self._download_workers)

        f6.addStretch(); nb.addTab(_scroll(w6), "ログ保存")

        # ══════════════════════════════════════════════════════════════════
        # Tab: キャッシュ
        # ══════════════════════════════════════════════════════════════════
        w_ca = QWidget(); f_ca = QVBoxLayout(w_ca)

        def _cache_group(title: str, note: str = ""):
            g = QGroupBox(title); f_ca.addWidget(g)
            gl = QVBoxLayout(g)
            if note:
                lbl = QLabel(note); lbl.setStyleSheet("font-size:8pt;color:#888;")
                lbl.setWordWrap(True); gl.addWidget(lbl)
            return gl

        # ── 画像キャッシュ ──
        gl_i = _cache_group("画像キャッシュ (data/img)")
        row = QHBoxLayout()
        self._cache_img_days_chk = QCheckBox("日数で削除:")
        self._cache_max_days = _spin(1, 365, " 日", width=80,
            tip="起動時に指定日数より古いファイルを自動削除")
        row.addWidget(self._cache_img_days_chk); row.addWidget(self._cache_max_days)
        row.addStretch(); gl_i.addLayout(row)
        row = QHBoxLayout()
        self._cache_img_size_chk = QCheckBox("サイズ上限:")
        self._cache_img_size_mb = _spin(1, 99999, " MB", width=100,
            tip="合計サイズが上限を超えたら古いファイルから削除")
        row.addWidget(self._cache_img_size_chk); row.addWidget(self._cache_img_size_mb)
        row.addStretch(); gl_i.addLayout(row)

        # ── 動画キャッシュ ──
        gl_v = _cache_group("動画キャッシュ (AppData/Local/2BP/video_cache)")
        row = QHBoxLayout()
        self._cache_video_days_chk = QCheckBox("日数で削除:")
        self._cache_video_days = _spin(1, 365, " 日", width=80)
        row.addWidget(self._cache_video_days_chk); row.addWidget(self._cache_video_days)
        row.addStretch(); gl_v.addLayout(row)
        row = QHBoxLayout()
        self._cache_video_size_chk = QCheckBox("サイズ上限:")
        self._cache_video_size_mb = _spin(1, 99999, " MB", width=100)
        row.addWidget(self._cache_video_size_chk); row.addWidget(self._cache_video_size_mb)
        row.addStretch(); gl_v.addLayout(row)

        # ── スレHTMLキャッシュ ──
        gl_t = _cache_group("スレHTMLキャッシュ (data/log)",
            "※ 過去ログ表示に使用します。削除すると落ちたスレのログが開けなくなります。")
        row = QHBoxLayout()
        self._cache_thread_days_chk = QCheckBox("日数で削除:")
        self._cache_thread_days = _spin(1, 365, " 日", width=80)
        row.addWidget(self._cache_thread_days_chk); row.addWidget(self._cache_thread_days)
        row.addStretch(); gl_t.addLayout(row)
        row = QHBoxLayout()
        self._cache_thread_size_chk = QCheckBox("サイズ上限:")
        self._cache_thread_size_mb = _spin(1, 99999, " MB", width=100)
        row.addWidget(self._cache_thread_size_chk); row.addWidget(self._cache_thread_size_mb)
        row.addStretch(); gl_t.addLayout(row)

        # チェックOFF時はスピナーを無効化
        for chk, sp in [
            (self._cache_img_days_chk,    self._cache_max_days),
            (self._cache_img_size_chk,    self._cache_img_size_mb),
            (self._cache_video_days_chk,  self._cache_video_days),
            (self._cache_video_size_chk,  self._cache_video_size_mb),
            (self._cache_thread_days_chk, self._cache_thread_days),
            (self._cache_thread_size_chk, self._cache_thread_size_mb),
        ]:
            chk.toggled.connect(sp.setEnabled); sp.setEnabled(False)

        # ── 使用量表示 + 手動削除 ──
        g_info = QGroupBox("使用量"); f_ca.addWidget(g_info)
        gi_lay = QVBoxLayout(g_info)
        self._cache_info_label = QLabel("計測中...")
        self._cache_info_label.setStyleSheet("font-size:9pt;")
        gi_lay.addWidget(self._cache_info_label)
        row = QHBoxLayout()
        btn_cache_recalc = QPushButton("再計測")
        btn_cache_recalc.clicked.connect(self._update_cache_info)
        row.addWidget(btn_cache_recalc)
        btn_clear_cache = QPushButton("今すぐ削除")
        btn_clear_cache.setToolTip("上記の設定に従って今すぐクリーンアップを実行します")
        btn_clear_cache.clicked.connect(self._clear_cache_now)
        row.addWidget(btn_clear_cache)
        row.addStretch(); gi_lay.addLayout(row)
        note = QLabel("※ クリーンアップは起動時にも自動実行されます。チェックが両方OFFの種別は削除されません。")
        note.setStyleSheet("font-size:8pt;color:#888;"); note.setWordWrap(True)
        f_ca.addWidget(note)

        # ── まとめて削除（保持日数の設定はいじらず、今回だけ実行） ──────────
        g_purge = QGroupBox("まとめて削除"); f_ca.addWidget(g_purge)
        gp_lay = QVBoxLayout(g_purge)
        _pn = QLabel("上の保持日数・サイズ上限の設定は変えずに、今この場で消します。")
        _pn.setStyleSheet("font-size:8pt;color:#888;"); _pn.setWordWrap(True)
        gp_lay.addWidget(_pn)
        row = QHBoxLayout()
        row.addWidget(QLabel("対象:"))
        self._purge_img    = QCheckBox("画像")
        self._purge_video  = QCheckBox("動画")
        self._purge_thread = QCheckBox("スレHTML")
        self._purge_hthumb = QCheckBox("履歴のサムネ")
        self._purge_history = QCheckBox("履歴の記録")
        self._purge_thread.setToolTip(
            "過去ログ表示に使います。消すと落ちたスレのログが開けなくなります。")
        self._purge_hthumb.setToolTip(
            "履歴表示のサムネ保管庫 (data/histthumb)。保持日数の対象外で消えません。")
        self._purge_history.setToolTip(
            "スレッド履歴そのもの（どのスレを開いたかの記録）。\n"
            "スレHTMLキャッシュを消しても履歴の一覧には残り続けるので、\n"
            "一覧から消したい時はこちらも一緒に選んでください。")
        for _c in (self._purge_img, self._purge_video, self._purge_thread,
                   self._purge_hthumb, self._purge_history):
            row.addWidget(_c)
        row.addStretch(); gp_lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("範囲:"))
        self._purge_range = _NoWheelComboBox()
        for _t in ("全期間（すべて消す）", "◯日以上前", "指定した日より前"):
            self._purge_range.addItem(_t)
        row.addWidget(self._purge_range)
        self._purge_days = _spin(1, 3650, " 日以上前", width=130)
        self._purge_days.setValue(30)
        row.addWidget(self._purge_days)
        self._purge_range.setCurrentIndex(0)
        from PySide6.QtWidgets import QDateEdit
        from PySide6.QtCore import QDate
        self._purge_date = QDateEdit()
        self._purge_date.setCalendarPopup(True)
        self._purge_date.setDisplayFormat("yyyy/MM/dd")
        self._purge_date.setDate(QDate.currentDate().addDays(-30))
        row.addWidget(self._purge_date)
        row.addStretch(); gp_lay.addLayout(row)

        def _purge_range_changed(idx: int):
            self._purge_days.setVisible(idx == 1)
            self._purge_date.setVisible(idx == 2)
        self._purge_range.currentIndexChanged.connect(_purge_range_changed)
        _purge_range_changed(0)

        row = QHBoxLayout()
        _btn_purge = QPushButton("削除する…")
        _btn_purge.clicked.connect(self._purge_cache_now)
        row.addWidget(_btn_purge)
        self._purge_result = QLabel("")
        self._purge_result.setStyleSheet("font-size:9pt;")
        row.addWidget(self._purge_result, 1)
        gp_lay.addLayout(row)

        f_ca.addStretch(); nb.addTab(_scroll(w_ca), "キャッシュ")

        # ══════════════════════════════════════════════════════════════════
        # Tab4: アップローダー
        # ══════════════════════════════════════════════════════════════════
        w7 = QWidget(); f7 = QVBoxLayout(w7)

        g_ul = QGroupBox("アップローダーリンク一覧"); f7.addWidget(g_ul, 1)
        ulf = QVBoxLayout(g_ul)
        self._ul_list = QListWidget(); ulf.addWidget(self._ul_list)
        ul_btns = QHBoxLayout()
        ul_add = QPushButton("追加"); ul_del = QPushButton("削除")
        ul_up  = QPushButton("↑");   ul_dn  = QPushButton("↓")
        ul_add.setFixedWidth(60); ul_del.setFixedWidth(60)
        ul_up.setFixedWidth(30);  ul_dn.setFixedWidth(30)
        ul_btns.addWidget(ul_add); ul_btns.addWidget(ul_del)
        ul_btns.addWidget(ul_up);  ul_btns.addWidget(ul_dn)
        ul_btns.addStretch(); ulf.addLayout(ul_btns)
        form_ul = QFormLayout()
        self._ul_name    = QLineEdit(); form_ul.addRow("名前:", self._ul_name)
        self._ul_pattern = QLineEdit(); form_ul.addRow("パターン(正規表現):", self._ul_pattern)
        self._ul_url     = QLineEdit(); form_ul.addRow("URL ($MATCHで置換):", self._ul_url)
        ulf.addLayout(form_ul)

        def _ul_sel():
            row = self._ul_list.currentRow()
            uls = getattr(self._settings, "uploader_links", [])
            if 0 <= row < len(uls):
                u = uls[row]
                self._ul_name.setText(u.get("name",""))
                self._ul_pattern.setText(u.get("pattern",""))
                self._ul_url.setText(u.get("url",""))
        self._ul_list.currentRowChanged.connect(_ul_sel)

        def _ul_add():
            name = self._ul_name.text().strip()
            pat  = self._ul_pattern.text().strip()
            url  = self._ul_url.text().strip()
            if not (name and pat and url): return
            self._settings.uploader_links.append(
                {"name": name, "pattern": pat, "url": url, "popup": True, "new_tab": False})
            self._ul_list.addItem(f"{name}  [{pat}]")

        def _ul_del():
            row = self._ul_list.currentRow()
            uls = getattr(self._settings, "uploader_links", [])
            if 0 <= row < len(uls):
                del uls[row]; self._ul_list.takeItem(row)

        def _ul_move(delta):
            row = self._ul_list.currentRow()
            uls = getattr(self._settings, "uploader_links", [])
            nrow = row + delta
            if 0 <= row < len(uls) and 0 <= nrow < len(uls):
                uls[row], uls[nrow] = uls[nrow], uls[row]
                item = self._ul_list.takeItem(row)
                self._ul_list.insertItem(nrow, item)
                self._ul_list.setCurrentRow(nrow)

        ul_add.clicked.connect(_ul_add); ul_del.clicked.connect(_ul_del)
        ul_up.clicked.connect(lambda: _ul_move(-1))
        ul_dn.clicked.connect(lambda: _ul_move(1))

        # ── アップロード（あぷ / あぷ小） ──────────────────────────────
        g_upsend = QGroupBox("アップロード（あぷ / あぷ小）"); f7.addWidget(g_upsend)
        _upf = QFormLayout(g_upsend)
        self._uploader_del_key = QLineEdit()
        self._uploader_del_key.setMaxLength(10)
        self._uploader_del_key.setFixedWidth(140)
        self._uploader_del_key.setToolTip(
            "うｐろだへ上げる時に一緒に送る削除キー（10文字以内）。\n"
            "後から自分で消すために必要です。\n"
            "初回はランダムな英数字8文字が入っています。好きな値に変えても構いません。\n"
            "空にしてOKを押すと、新しいランダムな値を入れ直します。")
        _upf.addRow("削除キー:", self._uploader_del_key)
        self._uploader_insert = QCheckBox("アップロード後、ファイル名を本文に貼り付ける")
        self._uploader_insert.setToolTip(
            "上のうｐろだリンク設定によって、貼り付けたファイル名がリンク/サムネになります。")
        _upf.addRow(self._uploader_insert)
        _up_hint = QLabel(
            "投稿ウインドウの「あぷ」ボタンから添付ファイルを上げられます。\n"
            "あぷ小(3MB)に収まればあぷ小、超えていればあぷ(10MB)を自動で選びます。\n"
            "上げたものは同ボタンの「アップロード履歴／削除…」から消せます。")
        _up_hint.setStyleSheet("color: gray; font-size: 11px;")
        _up_hint.setWordWrap(True)
        _upf.addRow("", _up_hint)

        # ── あぷの動画のサムネ ────────────────────────────────────────
        g_ulv = QGroupBox("うｐろだの動画のサムネ"); f7.addWidget(g_ulv)
        _ulvl = QVBoxLayout(g_ulv)
        self._ul_video_thumb = QCheckBox("mp4 などの動画のサムネを、動画の1コマ目から作る")
        self._ul_video_thumb.setToolTip(
            "スレの表示は mp4（H.264）を読めないので、うｐろだの mp4 は「▶＋拡張子」の絵になります。\n"
            "チェックすると、画面に見えた動画だけを1本ずつ取って1コマ目をサムネにします（20MB まで）。\n"
            "取った動画は控えに入るので、再生する時は取り直しません。webm は前から1コマ目を出しています。\n"
            "既定は切です（動画を取るので通信が増えます）")
        _ulvl.addWidget(self._ul_video_thumb)
        _ulv_warn = QLabel("※ サムネを作るために、動画をダウンロードしてから作ります"
                           "（1本ずつ・20MB まで。そのぶん通信が増えます）")
        _ulv_warn.setWordWrap(True)
        _ulv_warn.setStyleSheet("color: #cc1105;")
        _ulvl.addWidget(_ulv_warn)

        nb.addTab(w7, "うｐろだ")

        # ══════════════════════════════════════════════════════════════════
        # Tab5: 画像保存
        # ══════════════════════════════════════════════════════════════════
        w8 = QWidget(); f8 = QVBoxLayout(w8)

        g_isf = QGroupBox("画像保存パネル"); f8.addWidget(g_isf, 1)
        isf_lay = QVBoxLayout(g_isf)

        # フォルダリスト
        self._isf_list = QListWidget()
        self._isf_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        isf_lay.addWidget(self._isf_list)

        # 追加・削除ボタン行
        isf_btn_row = QHBoxLayout()
        isf_add_btn = QPushButton("追加..."); isf_add_btn.setFixedWidth(80)
        isf_del_btn = QPushButton("削除");    isf_del_btn.setFixedWidth(60)
        isf_btn_row.addWidget(isf_add_btn); isf_btn_row.addWidget(isf_del_btn)
        isf_btn_row.addStretch(); isf_lay.addLayout(isf_btn_row)

        # ↑↓ボタン + 「上が表示する▼」ラベル
        isf_ud_row = QHBoxLayout()
        isf_up_btn = QPushButton("↑"); isf_up_btn.setFixedWidth(30)
        isf_dn_btn = QPushButton("↓"); isf_dn_btn.setFixedWidth(30)
        isf_ud_row.addStretch(); isf_ud_row.addWidget(isf_up_btn); isf_ud_row.addWidget(isf_dn_btn)
        isf_lay.addLayout(isf_ud_row)
        isf_lay.addWidget(QLabel("上が先頭（デフォルト保存先）"))

        # 折り返し・表示文字数 + インポートボタン（右寄せ）
        isf_form = QFormLayout()
        self._isf_wrap  = _spin(1, 20, tip="ボタンを何列で折り返すか", width=60)
        self._isf_chars = _spin(0, 80, tip="0=全表示", width=60)
        isf_form.addRow("折り返し列数:", self._isf_wrap)
        _chars_row = QHBoxLayout()
        _chars_row.addWidget(self._isf_chars)
        _chars_row.addStretch()
        isf_ini_btn = QPushButton("旧2B からフォルダ一覧をインポート")
        isf_ini_btn.clicked.connect(self._import_nijivb_ini)
        _chars_row.addWidget(isf_ini_btn)
        isf_form.addRow("表示文字数 (0=全表示):", _chars_row)
        f8.addLayout(isf_form)
        f8.addStretch()

        # イベント接続
        def _isf_add():
            p = QFileDialog.getExistingDirectory(self, "フォルダを追加", "")
            if p:
                # 重複チェック
                for i in range(self._isf_list.count()):
                    if self._isf_list.item(i).text() == p:
                        return
                self._isf_list.addItem(p)
        def _isf_del():
            row = self._isf_list.currentRow()
            if row >= 0:
                self._isf_list.takeItem(row)
        def _isf_move(delta):
            row = self._isf_list.currentRow()
            nrow = row + delta
            if 0 <= row < self._isf_list.count() and 0 <= nrow < self._isf_list.count():
                item = self._isf_list.takeItem(row)
                self._isf_list.insertItem(nrow, item)
                self._isf_list.setCurrentRow(nrow)
        isf_add_btn.clicked.connect(_isf_add)
        isf_del_btn.clicked.connect(_isf_del)
        isf_up_btn.clicked.connect(lambda: _isf_move(-1))
        isf_dn_btn.clicked.connect(lambda: _isf_move(1))

        nb.addTab(_scroll(w8), "画像保存")

        # ══════════════════════════════════════════════════════════════════
        # Tab6: 棒読みちゃん
        # ══════════════════════════════════════════════════════════════════
        w9 = QWidget(); f9 = QVBoxLayout(w9)

        g_by = QGroupBox("棒読みちゃん連携"); f9.addWidget(g_by)
        byf = QFormLayout(g_by)
        self._by_enabled = QCheckBox("棒読みちゃんで読み上げを有効にする")
        byf.addRow(self._by_enabled)
        self._by_host = QLineEdit(); self._by_host.setFixedWidth(160)
        byf.addRow("ホスト:", self._by_host)
        self._by_port = _spin(1, 65535, width=80)
        byf.addRow("ポート:", self._by_port)
        self._by_speed  = _spin(-1, 200, " (-1=既定)", width=130)
        self._by_tone   = _spin(-1, 200, " (-1=既定)", width=130)
        self._by_volume = _spin(-1, 200, " (-1=既定)", width=130)
        byf.addRow("速さ:", self._by_speed)
        byf.addRow("音程:", self._by_tone)
        byf.addRow("音量:", self._by_volume)
        self._by_voice = _spin(0, 20, " (0=デフォルト)", width=155)
        byf.addRow("声質:", self._by_voice)

        g_by_tpl = QGroupBox("新着読み上げテンプレート"); f9.addWidget(g_by_tpl)
        tpl_lay = QVBoxLayout(g_by_tpl)
        self._by_format = QLineEdit()
        self._by_format.setPlaceholderText("{comment}")
        self._by_format.setToolTip(
            "新着レスの読み上げテキストテンプレート\n"
            "{comment} … コメント本文（引用行を除く、先頭100文字）\n"
            "{comment_res} … コメント本文（引用行を含む、先頭100文字）\n"
            "{name} … 名前  {no} … レス番号")
        tpl_lay.addWidget(self._by_format)
        fmt_hint = QLabel(
            "{comment}（引用除く）  {comment_res}（引用含む）  {name}  {no}  が使用できます")
        fmt_hint.setStyleSheet("color:#888;font-size:8pt;")
        fmt_hint.setWordWrap(True)
        tpl_lay.addWidget(fmt_hint)

        g_by_test = QGroupBox("テスト送信"); f9.addWidget(g_by_test)
        test_lay = QHBoxLayout(g_by_test)
        self._by_test_text = QLineEdit("棒読みちゃんのテストです")
        btn_by_test = QPushButton("送信テスト")
        btn_by_test.setFixedWidth(90)
        btn_by_test.clicked.connect(self._bouyomi_test)
        test_lay.addWidget(self._by_test_text, 1)
        test_lay.addWidget(btn_by_test)
        self._by_test_result = QLabel("")
        self._by_test_result.setStyleSheet("font-size:9pt;")
        test_lay.addWidget(self._by_test_result)

        g_by_note = QGroupBox("使い方"); f9.addWidget(g_by_note)
        note_lay = QVBoxLayout(g_by_note)
        note_lbl = QLabel(
            "棒読みちゃん（http://chi.usamimi.info/Program/Application/BouyomiChan/）を\n"
            "起動してから、自動更新ダイアログの「棒読みちゃん」チェックをONにすると\n"
            "新着レスを読み上げます。")
        note_lbl.setWordWrap(True)
        note_lay.addWidget(note_lbl)

        f9.addStretch(); nb.addTab(_scroll(w9), "棒読みちゃん")

        # 外観タブ（棒読みちゃんの右）
        nb.addTab(_w_ap, "その他")

        # ══════════════════════════════════════════════════════════════════
        # Tab: あいもげ（あいもげの全部の板で共通。v0.9.592 で板設定から移した）
        # ══════════════════════════════════════════════════════════════════
        nb.addTab(_scroll(self._build_aimg_tab()), "あいもげ")

        # ══════════════════════════════════════════════════════════════════
        # Tab: AI（Gemini。要約・質問・レスの意味・誤字チェック。既定は使わない）
        # ══════════════════════════════════════════════════════════════════
        nb.addTab(_scroll(self._build_ai_tab()), "AI")

        # ══════════════════════════════════════════════════════════════════
        # Tab: ショートカット
        # ══════════════════════════════════════════════════════════════════
        w_sc = QWidget(); f_sc = QVBoxLayout(w_sc)

        _sc_hint = QLabel(
            "「カスタムキー」の枠をクリックして、割り当てたいキーをそのまま押してください"
            "（例: Ctrl+D, F5, Shift+F2, Ctrl+Enter）。\n"
            "右の×で消すとデフォルトのキーに戻ります。変更は再起動不要で即時反映されます。\n"
            "Enter は本体・テンキーのどちらでも効きます。")
        _sc_hint.setStyleSheet("color: gray; font-size: 11px;")
        _sc_hint.setWordWrap(True)
        f_sc.addWidget(_sc_hint)

        # アクション定義: (action_id, 表示名, デフォルトキー)
        _SC_DEFS = [
            # ── メニュー ──────────────────────────────────────────────────────
            ("catalog",         "カタログ表示",                     "F9"),
            ("refresh_board",   "この板の更新",                     "F6"),
            ("refresh_current", "このビューの更新",                 "F5"),
            ("reply",           "返信ダイアログを開く",             "Ctrl+D"),
            ("close_tab",       "このビューを閉じる",               "Ctrl+W"),
            ("reopen_tab",      "閉じたタブを開き直す",             "Ctrl+Shift+T"),
            ("prev_tab",        "左のタブへ移動",                   "Ctrl+PgUp"),
            ("next_tab",        "右のタブへ移動",                   "Ctrl+PgDown"),
            ("prev_board_tab",  "左の板タブへ移動",                 ""),
            ("next_board_tab",  "右の板タブへ移動",                 ""),
            ("find_in_view",    "ページ内検索",                     "Ctrl+F"),
            ("extract_focus",   "抽出フィールドにフォーカス",       "Ctrl+Shift+F"),
            ("open_log",        "ログを開く",                       "Ctrl+Shift+O"),
            ("toggle_tree",     "板ツリー表示切替",                 "F2"),
            ("toggle_history",  "スレッド履歴表示切替",             "Shift+F2"),
            ("exit",            "終了",                             "Alt+F4"),
            # ── 板ペイン内スクロール ──────────────────────────────────────────
            ("scroll_top",      "ページ先頭へ移動",                 "Alt+Up"),
            ("scroll_bottom",   "ページ末尾へ移動",                 "Alt+Down"),
            ("scroll_new",      "新着の先頭に移動",                 "Alt+G"),
            ("scroll_prev_pos", "前回のレス位置に移動",             "Alt+H"),
            ("scroll_prev_bm",  "前のしおりへ",                     "Alt+B"),
            ("scroll_next_bm",  "次のしおりへ",                     "Alt+V"),
        ]

        from PySide6.QtWidgets import QTableWidget, QTableWidgetItem, QHeaderView
        _sc_table = QTableWidget(len(_SC_DEFS), 3)
        _sc_table.setHorizontalHeaderLabels(["アクション", "デフォルト", "カスタムキー"])
        _sc_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        _sc_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        _sc_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        _sc_table.verticalHeader().setVisible(False)
        _sc_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        _sc_table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked |
                                  QTableWidget.EditTrigger.SelectedClicked)

        self._sc_defs = _SC_DEFS
        self._sc_table = _sc_table
        # カスタムキーは押したキーをそのまま取り込む欄にする。文字で打たせると
        # Enter のように「打てないキー」が指定できないため。
        from PySide6.QtWidgets import QKeySequenceEdit
        self._sc_edits = []
        for row, (aid, label, default) in enumerate(_SC_DEFS):
            lbl_item = QTableWidgetItem(label)
            lbl_item.setFlags(lbl_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            def_item = QTableWidgetItem(default)
            def_item.setFlags(def_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            def_item.setForeground(QColor(_TM.ui("text_muted", "#888")))
            _sc_table.setItem(row, 0, lbl_item)
            _sc_table.setItem(row, 1, def_item)
            _kse = QKeySequenceEdit()
            _kse.setMinimumWidth(150)
            try:
                # 「Ctrl+D, Ctrl+E」のような続き打ちは使わないので1キーに限る
                _kse.setMaximumSequenceLength(1)
                _kse.setClearButtonEnabled(True)
            except (AttributeError, TypeError):
                pass
            _sc_table.setCellWidget(row, 2, _kse)
            self._sc_edits.append(_kse)

        f_sc.addWidget(_sc_table, 1)

        _sc_reset_btn = QPushButton("全てデフォルトに戻す")
        _sc_reset_btn.setFixedWidth(180)
        def _reset_shortcuts():
            for _e in self._sc_edits:
                _e.clear()
        _sc_reset_btn.clicked.connect(_reset_shortcuts)
        _sc_btn_lay = QHBoxLayout()
        _sc_btn_lay.addWidget(_sc_reset_btn)
        _sc_btn_lay.addStretch()
        f_sc.addLayout(_sc_btn_lay)

        # ── マウスジェスチャー ────────────────────────────────────────────
        from futaba2b_models import MOUSE_GESTURE_ACTIONS, MOUSE_GESTURE_DEFAULTS
        g_mg = QGroupBox("マウスジェスチャー"); f_sc.addWidget(g_mg)
        mg_lay = QVBoxLayout(g_mg)
        self._mg_enabled = QCheckBox("マウスジェスチャーを使用する")
        self._mg_enabled.setToolTip(
            "右ボタンを押しながらマウスを動かし、離すと軌跡に対応した動作を実行します。\n"
            "ジェスチャーが成立した時は右クリックメニューを表示しません。")
        mg_lay.addWidget(self._mg_enabled)
        _mg_hint = QLabel("右ドラッグの軌跡（↑↓←→）で動作を実行します。"
                          "「なし」を選ぶとそのジェスチャーは無効になります。")
        _mg_hint.setStyleSheet("color: gray; font-size: 11px;")
        _mg_hint.setWordWrap(True)
        mg_lay.addWidget(_mg_hint)

        self._mg_defs = list(MOUSE_GESTURE_DEFAULTS.items())
        self._mg_actions = list(MOUSE_GESTURE_ACTIONS)
        _mg_table = QTableWidget(0, 2)
        _mg_table.setHorizontalHeaderLabels(["ジェスチャー", "動作"])
        _mg_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        _mg_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        _mg_table.verticalHeader().setVisible(False)
        _mg_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        _mg_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        _mg_table.setMinimumHeight(200)
        mg_lay.addWidget(_mg_table)
        self._mg_table = _mg_table

        _mg_add  = QPushButton("追加…")
        _mg_edit = QPushButton("ジェスチャーを変更…")
        _mg_del  = QPushButton("削除")
        _mg_reset = QPushButton("デフォルトに戻す")
        for _b in (_mg_add, _mg_edit, _mg_del):
            _b.setFixedWidth(150)
        _mg_reset.setFixedWidth(160)
        _mg_add.clicked.connect(self._mg_on_add)
        _mg_edit.clicked.connect(self._mg_on_edit)
        _mg_del.clicked.connect(self._mg_on_delete)
        def _reset_gestures():
            self._mg_fill_table(dict(MOUSE_GESTURE_DEFAULTS))
        _mg_reset.clicked.connect(_reset_gestures)
        _mg_btn_lay = QHBoxLayout()
        for _b in (_mg_add, _mg_edit, _mg_del, _mg_reset):
            _mg_btn_lay.addWidget(_b)
        _mg_btn_lay.addStretch()
        mg_lay.addLayout(_mg_btn_lay)
        self._mg_buttons = (_mg_add, _mg_edit, _mg_del, _mg_reset)

        def _mg_toggle(on: bool):
            _mg_table.setEnabled(on)
            for _b in self._mg_buttons:
                _b.setEnabled(on)
        self._mg_enabled.toggled.connect(_mg_toggle)

        nb.addTab(w_sc, "ショートカット")
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._ok); btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    # ──────────────────────────────────────────────────────────────────────
    # ── マウスジェスチャー: 表の編集 ──────────────────────────────────────
    def _mg_fill_table(self, table: dict):
        """{方向列: action_id} で表を作り直す。"""
        t = self._mg_table
        t.setRowCount(0)
        for seq, aid in table.items():
            self._mg_add_row(seq, aid)

    def _mg_add_row(self, seq: str, aid: str):
        t = self._mg_table
        row = t.rowCount()
        t.insertRow(row)
        it = QTableWidgetItem(seq)
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
        _f = it.font(); _f.setPointSize(_f.pointSize() + 3); it.setFont(_f)
        t.setItem(row, 0, it)
        # ホイールで項目が変わらないコンボ（表をスクロールした時の誤操作を防ぐ）
        cb = _NoWheelComboBox()
        cb.addItem("なし", "")
        for _aid, _label in self._mg_actions:
            cb.addItem(_label, _aid)
        i = cb.findData(aid)
        cb.setCurrentIndex(i if i >= 0 else 0)
        t.setCellWidget(row, 1, cb)

    def _mg_rows(self) -> dict:
        """表の内容を {方向列: action_id} で返す（動作「なし」の行は除く）。"""
        out = {}
        t = self._mg_table
        for row in range(t.rowCount()):
            it = t.item(row, 0)
            cb = t.cellWidget(row, 1)
            if it is None or cb is None:
                continue
            seq = it.text().strip()
            aid = cb.currentData() or ""
            if seq and aid:
                out[seq] = aid
        return out

    def _mg_input_sequence(self, initial: str = "", exclude: str = "") -> str:
        """ジェスチャー入力ダイアログ。方向ボタンで軌跡を組み立てて返す（空=中止）。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("ジェスチャーの入力")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("方向ボタンを押して軌跡を作ります（例: ↓→）"))
        cur = QLabel(initial or "（未入力）")
        _cf = cur.font(); _cf.setPointSize(_cf.pointSize() + 8); _cf.setBold(True)
        cur.setFont(_cf)
        cur.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cur.setMinimumHeight(50)
        cur.setStyleSheet(
            f"border:1px solid {_TM.ui('panel_border','#444')};"
            f"background:{_TM.ui('panel_bg2','#2a2a2a')};letter-spacing:4px;")
        lay.addWidget(cur)
        state = {"seq": initial or ""}
        def _refresh():
            cur.setText(state["seq"] or "（未入力）")
        def _push(d):
            # 同方向の連続は認識側でまとめられるため、ここでも重複を避ける
            if state["seq"][-1:] != d:
                state["seq"] += d
                _refresh()
        row = QHBoxLayout()
        for _d in ("↑", "↓", "←", "→"):
            b = QPushButton(_d); b.setFixedSize(52, 40)
            _bf = b.font(); _bf.setPointSize(_bf.pointSize() + 6); b.setFont(_bf)
            b.clicked.connect(lambda _=False, d=_d: _push(d))
            row.addWidget(b)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        b_back = QPushButton("1つ戻す"); b_clear = QPushButton("クリア")
        def _back():
            state["seq"] = state["seq"][:-1]; _refresh()
        def _clear():
            state["seq"] = ""; _refresh()
        b_back.clicked.connect(_back); b_clear.clicked.connect(_clear)
        row2.addWidget(b_back); row2.addWidget(b_clear); row2.addStretch()
        lay.addLayout(row2)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
        lay.addWidget(bb)
        def _accept():
            seq = state["seq"]
            if not seq:
                QMessageBox.information(dlg, "ジェスチャー", "方向を1つ以上入力してください。")
                return
            existing = self._mg_rows()
            if seq in existing and seq != exclude:
                QMessageBox.information(
                    dlg, "ジェスチャー",
                    f"「{seq}」は既に登録されています。別の軌跡を入力してください。")
                return
            dlg.accept()
        bb.accepted.connect(_accept); bb.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return ""
        return state["seq"]

    def _mg_on_add(self):
        seq = self._mg_input_sequence()
        if not seq:
            return
        # 追加直後に動作を選べるよう、既定は「なし」で行を足して選択状態にする
        self._mg_add_row(seq, "")
        self._mg_table.selectRow(self._mg_table.rowCount() - 1)

    def _mg_on_edit(self):
        row = self._mg_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "ジェスチャー", "変更する行を選んでください。")
            return
        it = self._mg_table.item(row, 0)
        old = it.text() if it else ""
        seq = self._mg_input_sequence(old, exclude=old)
        if not seq:
            return
        it.setText(seq)

    def _mg_on_delete(self):
        row = self._mg_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "ジェスチャー", "削除する行を選んでください。")
            return
        it = self._mg_table.item(row, 0)
        seq = it.text() if it else ""
        if QMessageBox.question(
                self, "削除確認", f"ジェスチャー「{seq}」を削除しますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        self._mg_table.removeRow(row)

    def _build_aimg_tab(self) -> QWidget:
        """あいもげのタブ（あいもげの全部の板で共通）: スレ本文の下に出す物・支援バナー・許可と告知"""
        a = self._aimg
        w = QWidget(); f = QVBoxLayout(w)
        g_ai = QGroupBox("スレの本文の下に出す物"); f.addWidget(g_ai)
        al = QVBoxLayout(g_ai)
        self._aimg_show_tags = QCheckBox("【タグ】（スレに付いたタグ）")
        self._aimg_show_ai_title = QCheckBox("【AIのタイトル】")
        self._aimg_show_ai_summary = QCheckBox("【AIの要約】")
        for c in (self._aimg_show_tags, self._aimg_show_ai_title, self._aimg_show_ai_summary):
            al.addWidget(c)
        _n = QLabel("※ スレ本文の下に薄い色で出します。変えると、開いているあいもげのスレを読み直します。\n"
                    "　出さない物は、NGワード・スレ内の検索の対象にもなりません")
        _n.setWordWrap(True); _n.setStyleSheet("color: gray; font-size: 8pt;")
        al.addWidget(_n)

        g_th = QGroupBox("スレ"); f.addWidget(g_th)
        thl = QVBoxLayout(g_th)
        self._aimg_th_gif_anim = QCheckBox("スレの動く画像（GIF・APNG・動く WebP）を動かす")
        self._aimg_th_gif_anim.setToolTip(
            "画像が動く画像のレスは、サムネの代わりに元の画像を同じ大きさで出して動かします\n"
            "（返信・画像・引用モードとレスのポップアップ。見えているレスの分だけ読みます）。\n"
            "サムネより大きい元の画像を読むので、そのぶん通信が増えます。")
        thl.addWidget(self._aimg_th_gif_anim)

        g_cat = QGroupBox("カタログ"); f.addWidget(g_cat)
        cl = QVBoxLayout(g_cat)
        self._aimg_cat_gif_anim = QCheckBox("カタログの動く GIF を動かす（あいもげのサイトと同じ）")
        self._aimg_cat_gif_anim.setToolTip(
            "動く GIF のスレは、カタログのセルに元の画像を出して動かします（あいもげのサイトと同じ見え方）。\n"
            "サムネより大きい元の画像を読むので、そのぶん通信が増えます（見えているセルの分だけ読みます）。")
        cl.addWidget(self._aimg_cat_gif_anim)
        self._aimg_cat_tags = QCheckBox("カタログでスレのタグを出す（レス数の下に）")
        self._aimg_cat_tags.setToolTip("あいもげのサイトのカタログと同じく、スレに付いたタグ（［ゲーム］［R18］など）を\n"
                                       "セルのレス数の下に小さく出します（カタログの文字位置が「右」の時は出しません）。")
        cl.addWidget(self._aimg_cat_tags)
        self._aimg_cat_board_icon = QCheckBox("総合（全板）のカタログで板のアイコンを出す（レス数の右に）")
        self._aimg_cat_board_icon.setToolTip("総合（全板）のカタログで、どの板のスレかが分かるアイコンを\n"
                                             "セルのレス数の右に出します（あいもげのサイトと同じ）。")
        cl.addWidget(self._aimg_cat_board_icon)

        g_ban = QGroupBox("支援バナー"); f.addWidget(g_ban)
        bl = QVBoxLayout(g_ban)
        self._aimg_banner_hidden = QCheckBox("カタログの支援バナーを隠す")
        self._aimg_thread_banner_hidden = QCheckBox("スレの支援バナーを隠す")
        self._aimg_banner_bottom = QCheckBox("支援バナーを下に出す（カタログとスレの一番下に）")
        for c in (self._aimg_banner_hidden, self._aimg_thread_banner_hidden, self._aimg_banner_bottom):
            bl.addWidget(c)

        if a is not None:
            g_auth = QGroupBox("書き込みの許可・告知"); f.addWidget(g_auth)
            gl = QVBoxLayout(g_auth)
            self._aimg_auth_lbl = QLabel("")
            self._aimg_auth_lbl.setWordWrap(True)
            gl.addWidget(self._aimg_auth_lbl)
            row = QHBoxLayout()
            b_auth = QPushButton("書き込みを許可する（ブラウザ）…")
            b_rev = QPushButton("許可を解除する…")
            b_ann = QPushButton("告知を読む…")
            for b in (b_auth, b_rev, b_ann):
                b.setAutoDefault(False)
                row.addWidget(b)
            row.addStretch()
            gl.addLayout(row)
            b_auth.clicked.connect(lambda: (a["authorize"](a.get("slug") or "aimg"), self._aimg_refresh_auth()))
            b_rev.clicked.connect(lambda: (a["revoke"](), QTimer.singleShot(1500, self._aimg_refresh_auth)))
            b_ann.clicked.connect(lambda: a["announce"]())
            self._aimg_btn_revoke = b_rev
        f.addStretch()
        return w

    def _build_ai_tab(self) -> QWidget:
        """AI のタブ: 使う・API キー・AI の種類・長さ（futaba2b_ai）"""
        import futaba2b_ai as _ai
        w = QWidget(); f = QVBoxLayout(w)
        self._ai_enabled = QCheckBox("AI を使う（スレの要約・未読分の要約・スレへの質問・レスの意味・書き込みの誤字チェック）")
        f.addWidget(self._ai_enabled)
        _uses = QLabel(
            "・スレの右クリック: 「このスレをAIで要約する」「未読分をAIで要約する」「AIに質問する」"
            "「No.○ の意味をAIに聞く」\n"
            "・書き込みの窓: ［誤字チェック(AI)］（入れておくと投稿の前に調べ、直す所があれば投稿を止めます）")
        _uses.setWordWrap(True)
        f.addWidget(_uses)
        _warn = QLabel(
            "※ 使うと、頼んだスレの本文（質問・レスの意味では関係するレス）が Google の Gemini に送られます"
            "（NG・削除したレスは送りません。画像・ID・IP も送りません）。"
            "誤字チェックでは、書き込みの本文だけを送ります。\n"
            "※ Gemini の無料枠では、送った内容が Google の製品の改善に使われることがあります。\n"
            "※ どれも、頼んだ時だけ送ります（勝手には送りません）。")
        _warn.setWordWrap(True)
        _warn.setStyleSheet("color: #cc1105;")
        f.addWidget(_warn)

        g_key = QGroupBox("Gemini の API キー"); f.addWidget(g_key)
        kl = QVBoxLayout(g_key)
        self._ai_key_lbl = QLabel("")
        self._ai_key_lbl.setWordWrap(True)
        kl.addWidget(self._ai_key_lbl)
        self._ai_key_edit = QLineEdit()
        self._ai_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._ai_key_edit.setPlaceholderText("新しいキーを入れる時だけ（Google AI Studio で作った API キー）")
        kl.addWidget(self._ai_key_edit)
        krow = QHBoxLayout()
        b_get = QPushButton("キーの作り方（Google AI Studio をブラウザで開く）")
        b_del = QPushButton("保存したキーを消す…")
        for b in (b_get, b_del):
            b.setAutoDefault(False)
            krow.addWidget(b)
        krow.addStretch()
        kl.addLayout(krow)
        _kn = QLabel("※ キーは Windows の保護で暗号化して、この PC のこのユーザーだけが読める形で"
                     "保存します（設定ファイルには入れません）。\n"
                     "※ Google のアカウントでログインして「API キーを作成」を押すと作れます。")
        _kn.setWordWrap(True); _kn.setStyleSheet("color: gray; font-size: 8pt;")
        kl.addWidget(_kn)

        def _open_key_page():
            import webbrowser
            webbrowser.open(_ai.KEY_PAGE_URL)

        def _del_key():
            if not _ai.has_key():
                return
            if QMessageBox.question(self, "AI要約", "保存した API キーを消しますか？",
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            _ai.delete_key()
            self._ai_refresh_key()
        b_get.clicked.connect(_open_key_page)
        b_del.clicked.connect(_del_key)
        self._ai_btn_del = b_del

        g_m = QGroupBox("要約のしかた"); f.addWidget(g_m)
        fm = QFormLayout(g_m)
        mrow = QHBoxLayout()
        self._ai_model = QComboBox()
        self._ai_model.setEditable(True)
        self._ai_model.setMinimumContentsLength(24)
        self._ai_model.addItem(_ai.LITE_MODEL)
        self._ai_model.addItem(_ai.FLASH_MODEL)
        b_list = QPushButton("一覧を取る（つながるか確かめる）")
        b_list.setAutoDefault(False)
        mrow.addWidget(self._ai_model, 1)
        mrow.addWidget(b_list)
        fm.addRow("AI の種類:", mrow)
        self._ai_length = QComboBox()
        for name, chars, _items in _ai.LENGTHS:
            self._ai_length.addItem(f"{name}（{chars}）")
        fm.addRow("要約の長さ:", self._ai_length)
        _mn = QLabel(f"※ 既定の「{_ai.LITE_MODEL}」は軽い Flash-Lite で、速く要約できます。\n"
                     f"※ もっと丁寧な要約が欲しい時は「{_ai.FLASH_MODEL}」（Flash）にできますが、"
                     "無料枠では数十秒かかったり、混み合って断られたりすることがあります。\n"
                     "※ どちらも Google がその時いちばん新しい物に向けている名前です。\n"
                     "※ 2回目からは「前の要約＋新しいレス」だけを送るので、無料枠の消費が少なくて済みます。")
        _mn.setWordWrap(True); _mn.setStyleSheet("color: gray; font-size: 8pt;")
        fm.addRow(_mn)

        def _list_models():
            key = self._ai_key_edit.text().strip() or _ai.load_key()
            if not key:
                QMessageBox.information(self, "AI要約", "先に API キーを入れてください。")
                return
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                names = _ai.list_models(key)
                err = ""
            except _ai.AiError as e:
                names, err = [], str(e)
            except Exception as e:
                names, err = [], f"{type(e).__name__}: {e}"
            finally:
                QApplication.restoreOverrideCursor()
            if err:
                QMessageBox.warning(self, "AI要約", err)
                return
            cur = self._ai_model.currentText().strip()
            self._ai_model.clear()
            for n in [_ai.LITE_MODEL, _ai.FLASH_MODEL] + [
                    n for n in names if n not in (_ai.LITE_MODEL, _ai.FLASH_MODEL)]:
                self._ai_model.addItem(n)
            self._ai_model.setCurrentText(cur or _ai.DEFAULT_MODEL)
            QMessageBox.information(self, "AI要約",
                                    f"つながりました。使える AI の種類は {len(names)} 個です。")
        b_list.clicked.connect(_list_models)
        f.addStretch()
        return w

    def _ai_refresh_key(self):
        import futaba2b_ai as _ai
        try:
            ok = _ai.has_key()
            self._ai_key_lbl.setText("API キーは保存されています。" if ok
                                     else "API キーはまだありません。")
            self._ai_btn_del.setEnabled(ok)
        except RuntimeError:
            pass                    # 窓はもう閉じられた

    def _aimg_refresh_auth(self):
        a = self._aimg
        if a is None:
            return
        try:
            txt, ok = a["auth_text"](a.get("slug") or "aimg")
        except Exception as e:
            txt, ok = f"許可の状態を読めません: {e}", False
        try:
            self._aimg_auth_lbl.setText(txt)
            self._aimg_btn_revoke.setEnabled(bool(ok))
        except RuntimeError:
            pass                    # 窓はもう閉じられた

    def _load(self):
        # あいもげ
        _s0 = self._settings
        self._aimg_show_tags.setChecked(bool(getattr(_s0, "aimg_show_tags", True)))
        self._aimg_show_ai_title.setChecked(bool(getattr(_s0, "aimg_show_ai_title", False)))
        self._aimg_show_ai_summary.setChecked(bool(getattr(_s0, "aimg_show_ai_summary", False)))
        self._aimg_banner_hidden.setChecked(bool(getattr(_s0, "aimg_banner_hidden", False)))
        self._aimg_thread_banner_hidden.setChecked(bool(getattr(_s0, "aimg_thread_banner_hidden", False)))
        self._aimg_banner_bottom.setChecked(bool(getattr(_s0, "aimg_banner_bottom", False)))
        self._aimg_cat_gif_anim.setChecked(bool(getattr(_s0, "aimg_catalog_gif_anim", True)))
        self._aimg_th_gif_anim.setChecked(bool(getattr(_s0, "aimg_thread_gif_anim", True)))
        self._aimg_cat_tags.setChecked(bool(getattr(_s0, "aimg_catalog_tags", True)))
        self._aimg_cat_board_icon.setChecked(bool(getattr(_s0, "aimg_catalog_board_icon", True)))
        self._aimg_refresh_auth()
        # AI要約
        self._ai_enabled.setChecked(bool(getattr(_s0, "ai_summary_enabled", False)))
        _m = (getattr(_s0, "ai_gemini_model", "") or "").strip()
        if _m:
            self._ai_model.setCurrentText(_m)
        try:
            _ln = int(getattr(_s0, "ai_summary_length", 1) or 0)
        except (TypeError, ValueError):
            _ln = 1
        self._ai_length.setCurrentIndex(max(0, min(self._ai_length.count() - 1, _ln)))
        self._ai_refresh_key()
        s = self._settings

        # スレッド
        self._pin_after_post.setChecked(getattr(s, "pin_after_post", False))
        self._near_limit_chk.setChecked(getattr(s, "treat_near_limit_as_expiring", False))
        self._scroll_bottom_count.setValue(getattr(s, "scroll_bottom_count", 30))
        self._scroll_top_count.setValue(getattr(s, "scroll_top_count", 0))
        self._update_skip_css.setChecked(getattr(s, "update_skip_css", True))
        self._update_skip_theme.setChecked(getattr(s, "update_skip_theme", True))
        self._parse_sem_kb.setValue(getattr(s, "parse_sem_kb", 50))
        self._log_window_chk.setChecked(getattr(s, "log_window", False))
        self._log_file_chk.setChecked(getattr(s, "log_to_file", False))
        self._tab_max_width.setValue(getattr(s, "tab_max_width", 0))
        self._tab_active_row_bottom.setChecked(
            getattr(s, "tab_active_row_bottom", True))
        self._tab_flicker_fix.setChecked(
            getattr(s, "tab_switch_flicker_fix", True))
        self._tab_pink_op_no_id.setChecked(getattr(s, "tab_pink_op_no_id", False))
        self._tab_orange_quarantine.setChecked(getattr(s, "tab_orange_quarantine", True))
        self._tab_reload_catalog_new.setChecked(getattr(s, "tab_reload_catalog_new", False))
        self._del_hide_after.setChecked(getattr(s, "del_hide_after_report", True))
        self._image_mode_cols.setValue(getattr(s, "image_mode_cols", 6))
        self._image_mode_include_ul.setChecked(
            getattr(s, "image_mode_include_uploader", False))
        self._uploader_del_key.setText(getattr(s, "uploader_delete_key", "") or "")
        self._uploader_insert.setChecked(
            getattr(s, "uploader_insert_to_comment", True))
        self._ul_video_thumb.setChecked(bool(getattr(s, "ul_video_thumb", False)))
        self._image_open_actual.setChecked(getattr(s, "image_open_actual_size", False))
        _vm = int(getattr(s, "video_window_size_mode", 0) or 0)
        self._video_size_mode.setCurrentIndex(_vm if 0 <= _vm <= 2 else 0)
        self._video_w.setValue(int(getattr(s, "video_window_w", 720) or 720))
        self._video_h.setValue(int(getattr(s, "video_window_h", 460) or 460))
        self._video_w.parentWidget().setEnabled(self._video_size_mode.currentIndex() == 0)
        self._video_max_w.setValue(int(getattr(s, "video_window_max_w", 0) or 0))
        self._video_max_h.setValue(int(getattr(s, "video_window_max_h", 0) or 0))
        _vp = int(getattr(s, "video_window_pos_mode", 0) or 0)
        self._video_pos_mode.setCurrentIndex(_vp if 0 <= _vp <= 2 else 0)
        self._video_drag_move.setChecked(bool(getattr(s, "video_drag_move", True)))
        self._video_close_middle.setChecked(bool(getattr(s, "video_close_middle", True)))
        self._video_close_esc.setChecked(bool(getattr(s, "video_close_esc", True)))
        self._recent_closed_max.setValue(getattr(s, "recent_closed_max", 30))
        self._recent_closed_split_auto.setChecked(
            getattr(s, "recent_closed_split_auto", False))
        self._recent_images_max.setValue(getattr(s, "recent_images_max", 30))
        self._thread_history_max.setValue(getattr(s, "thread_history_max", 500))
        self._id_warn_count.setValue(getattr(s, "id_warn_count", 5))
        # まとめて削除: 前回選んだ対象と範囲を復元する
        from futaba2b_settings import CACHE_PURGE_DEFAULTS as _CPD
        _cp = dict(_CPD); _cp.update(getattr(s, "cache_purge", {}) or {})
        self._purge_img.setChecked(bool(_cp.get("img", True)))
        self._purge_video.setChecked(bool(_cp.get("video", True)))
        self._purge_thread.setChecked(bool(_cp.get("thread", False)))
        self._purge_hthumb.setChecked(bool(_cp.get("hthumb", False)))
        self._purge_history.setChecked(bool(_cp.get("history", False)))
        self._purge_days.setValue(max(1, int(_cp.get("days", 30) or 30)))
        self._purge_range.setCurrentIndex(max(0, min(2, int(_cp.get("range", 0) or 0))))

        self._cache_max_days.setValue(max(1, getattr(s, "cache_max_days", 7)))
        self._cache_img_days_chk.setChecked(
            getattr(s, "cache_img_days_enabled", True) and getattr(s, "cache_max_days", 7) > 0)
        self._cache_img_size_chk.setChecked(getattr(s, "cache_img_size_enabled", False))
        self._cache_img_size_mb.setValue(getattr(s, "cache_img_size_mb", 500))
        self._cache_video_days_chk.setChecked(getattr(s, "cache_video_days_enabled", True))
        self._cache_video_days.setValue(getattr(s, "cache_video_days", 3))
        self._cache_video_size_chk.setChecked(getattr(s, "cache_video_size_enabled", False))
        self._cache_video_size_mb.setValue(getattr(s, "cache_video_size_mb", 1024))
        self._cache_thread_days_chk.setChecked(getattr(s, "cache_thread_days_enabled", False))
        self._cache_thread_days.setValue(getattr(s, "cache_thread_days", 30))
        self._cache_thread_size_chk.setChecked(getattr(s, "cache_thread_size_enabled", False))
        self._cache_thread_size_mb.setValue(getattr(s, "cache_thread_size_mb", 200))
        self._update_cache_info()
        self._self_res_highlight.setChecked(getattr(s, "self_res_highlight",        True))
        self._self_res_sodane_notify.setChecked(getattr(s, "self_res_sodane_notify",True))
        self._self_res_sodane_dur.setValue(getattr(s, "self_res_sodane_duration",   5000))
        self._self_res_reply_notify.setChecked(getattr(s, "self_res_reply_notify",  True))
        self._self_res_reply_dur.setValue(getattr(s, "self_res_reply_duration",     5000))
        self._self_res_sodane_dur.setEnabled(self._self_res_sodane_notify.isChecked())
        self._self_res_reply_dur.setEnabled(self._self_res_reply_notify.isChecked())

        # レス・投稿
        self._del_key.setText(s.delete_key or "")
        self._download_workers.setValue(getattr(s, "download_workers", 4))
        self._thread_open_mode.setCurrentIndex(getattr(s, 'thread_open_mode', 0))
        self._thread_open_bg_mode.setCurrentIndex(getattr(s, 'thread_open_bg_mode', 0))
        self._image_display_mode.setCurrentIndex(getattr(s, 'image_display_mode', 0))
        self._image_mode_hover_popup.setChecked(getattr(s, 'image_mode_hover_popup', True))
        self._th_hover_zoom.setChecked(getattr(s, "thread_hover_zoom", False))
        self._show_deleted_default.setChecked(getattr(s, "show_deleted_default", False))
        self._th_hover_zoom_delay.setValue(getattr(s, "thread_hover_zoom_delay_ms", 300))
        self._cat_hover_zoom.setChecked(getattr(s, "catalog_hover_zoom", False))
        self._cat_hover_delay.setValue(getattr(s, "catalog_hover_delay_ms", 300))
        self._cat_hover_comment.setChecked(getattr(s, "catalog_hover_comment", False))
        self._cat_mail_badge.setChecked(getattr(s, "catalog_show_mail_badge", True))
        self._cat_gif_anim.setChecked(bool(getattr(s, "catalog_gif_anim", False)))
        self._th_gif_anim.setChecked(bool(getattr(s, "thread_gif_anim", False)))
        self._cat_quarantine.setChecked(getattr(s, "catalog_quarantine_bottom", False))
        self._cat_common_id_bottom.setChecked(getattr(s, "catalog_common_id_bottom", False))
        self._cat_rev_top.setChecked(getattr(s, "catalog_reverse_ng_top", True))
        self._cat_ng_section.setChecked(getattr(s, "catalog_ng_section", False))
        self._cat_ng_order.setCurrentIndex(
            {"word": 1, "image": 2}.get(
                getattr(s, "catalog_ng_section_order", "") or "", 0))
        self._cat_scroll_top.setChecked(
            getattr(s, "catalog_scroll_top_on_reload", False))
        self._hist_self_mode.setCurrentIndex(
            max(0, min(2, int(getattr(s, "history_self_mode", 0) or 0))))
        self._hist_sort_mode.setCurrentIndex(
            max(0, min(2, int(getattr(s, "history_sort_mode", 0) or 0))))

        # 外観
        _theme_idx = self._theme_combo.findText(_TM.name())
        if _theme_idx < 0:
            _theme_idx = self._theme_combo.findText(getattr(s, "theme", "dark"))
        # 初期値セットでは _apply_theme_now を発火させない
        # （発火すると設定を開く度に app.setStyleSheet で全体が再ポリッシュされ重くなる）
        self._theme_combo.blockSignals(True)
        self._theme_combo.setCurrentIndex(max(0, _theme_idx))
        self._theme_combo.blockSignals(False)
        self._toolbar_show_labels.setChecked(
            bool(getattr(s, "toolbar_show_labels", True)))
        self._tab_dblclick.setCurrentIndex(
            max(0, min(2, int(getattr(s, "tab_dblclick_action", 0) or 0))))
        self._wheel_scroll_mul.setValue(
            max(50, min(500, int(getattr(s, "wheel_scroll_mul", 100) or 100))))
        self._new_res_mark.setCurrentIndex(
            max(0, min(2, int(getattr(s, "new_res_mark_style", 0) or 0))))

        # ログ保存
        self._log_dir.setText(getattr(s, "log_save_dir", ""))
        self._log_images.setChecked(getattr(s, "log_save_images", True))
        self._log_videos.setChecked(getattr(s, "log_save_videos", True))
        self._log_uploader.setChecked(getattr(s, "log_save_uploader", True))
        self._log_no_thumb.setChecked(getattr(s, "log_save_no_thumb", False))
        self._log_tpl.setText(getattr(s, "log_filename_template", "{date}/{date}_No.{no}_{title}"))
        auto = getattr(s, "log_auto_save", False)
        self._log_auto.setChecked(auto)
        self._log_auto_html.setChecked(getattr(s, "log_auto_save_html", True))
        self._log_auto_mht.setChecked(getattr(s,  "log_auto_save_mht",  True))
        self._log_auto_zip.setChecked(getattr(s,  "log_auto_save_zip",  True))
        self._log_auto_full.setChecked(getattr(s, "log_auto_save_full", False))
        self._prefetch_images.setChecked(getattr(s, "prefetch_open_thread_images", True))
        for w in (self._log_auto_html, self._log_auto_mht, self._log_auto_zip):
            w.setEnabled(auto)
        close_en = getattr(s, "auto_close_dead_tab", False)
        self._auto_close.setChecked(close_en)
        self._auto_close_full.setChecked(getattr(s, "auto_close_full_tab", False))
        self._auto_close_skip_pinned.setChecked(getattr(s, "auto_close_skip_pinned", False))
        self._auto_close_rev_ng.setChecked(
            getattr(s, "auto_close_dead_reverse_ng", True))
        self._auto_close_skip_pinned.setEnabled(close_en or self._auto_close_full.isChecked())

        # アップローダー
        self._ul_list.clear()
        for ul in getattr(s, "uploader_links", []):
            self._ul_list.addItem(f"{ul.get('name','')}  [{ul.get('pattern','')}]")

        # 画像保存
        self._isf_list.clear()
        for f in getattr(s, "image_save_folders", []):
            self._isf_list.addItem(f)
        self._isf_wrap.setValue(getattr(s, "image_save_btn_wrap", 3))
        self._isf_chars.setValue(getattr(s, "image_save_label_len", 0))

        # 棒読みちゃん
        self._by_enabled.setChecked(getattr(s, "bouyomi_enabled", False))
        self._by_host.setText(getattr(s, "bouyomi_host", "localhost"))
        self._by_port.setValue(getattr(s, "bouyomi_port", 50080))
        self._by_speed.setValue(getattr(s, "bouyomi_speed", -1))
        self._by_tone.setValue(getattr(s, "bouyomi_tone", -1))
        self._by_volume.setValue(getattr(s, "bouyomi_volume", -1))
        self._by_voice.setValue(getattr(s, "bouyomi_voice", 0))
        self._by_format.setText(getattr(s, "bouyomi_format", "{comment}"))

        # ショートカット
        _saved_sc = getattr(s, "shortcuts", {})
        for row, (aid, label, default) in enumerate(self._sc_defs):
            custom = _saved_sc.get(aid, "")
            self._sc_edits[row].setKeySequence(QKeySequence(custom))

        # マウスジェスチャー（未設定なら既定を表示）
        _mg_on = bool(getattr(s, "mouse_gesture_enabled", False))
        self._mg_enabled.setChecked(_mg_on)
        _saved_mg = dict(getattr(s, "mouse_gestures", {}) or {})
        self._mg_fill_table(_saved_mg if _saved_mg else dict(self._mg_defs))
        self._mg_table.setEnabled(_mg_on)
        for _b in self._mg_buttons:
            _b.setEnabled(_mg_on)

    # ──────────────────────────────────────────────────────────────────────
    def _import_nijivb_ini(self):
        """NijiVb32.ini を選択して画像保存フォルダをインポートする"""
        path, _ = QFileDialog.getOpenFileName(
            self, "NijiVb32.ini を選択", "",
            "INI ファイル (NijiVb32.ini);;すべてのファイル (*)")
        if not path:
            return
        try:
            folders = _parse_imagesave_ini(path)
        except Exception as e:
            QMessageBox.critical(self, "読み込みエラー",
                                 f"NijiVb32.ini の解析に失敗しました。\n{e}")
            return
        if not folders:
            QMessageBox.information(self, "インポート",
                                    "[IMAGESAVE] セクションにフォルダが見つかりませんでした。")
            return
        existing = {self._isf_list.item(i).text()
                    for i in range(self._isf_list.count())}
        added = 0
        for folder in folders:
            if folder not in existing:
                self._isf_list.addItem(folder)
                existing.add(folder)
                added += 1
        skipped = len(folders) - added
        msg = f"画像保存フォルダ {added} 件をインポートしました。"
        if skipped:
            msg += f"（重複 {skipped} 件スキップ）"
        QMessageBox.information(self, "インポート完了", msg)

    # ──────────────────────────────────────────────────────────────────────
    def _ok(self):
        s = self._settings

        # あいもげ（あいもげの全部の板で共通。描き直し・読み直しは MainWindow._open_settings が行う）
        s.aimg_show_tags          = self._aimg_show_tags.isChecked()
        s.aimg_show_ai_title      = self._aimg_show_ai_title.isChecked()
        s.aimg_show_ai_summary    = self._aimg_show_ai_summary.isChecked()
        s.aimg_banner_hidden      = self._aimg_banner_hidden.isChecked()
        s.aimg_thread_banner_hidden = self._aimg_thread_banner_hidden.isChecked()
        s.aimg_banner_bottom      = self._aimg_banner_bottom.isChecked()
        s.aimg_catalog_gif_anim   = self._aimg_cat_gif_anim.isChecked()
        s.aimg_thread_gif_anim    = self._aimg_th_gif_anim.isChecked()
        s.aimg_catalog_tags       = self._aimg_cat_tags.isChecked()
        s.aimg_catalog_board_icon = self._aimg_cat_board_icon.isChecked()

        # AI要約（キーは設定ファイルに入れず、暗号化して別に置く）
        import futaba2b_ai as _ai
        s.ai_summary_enabled      = self._ai_enabled.isChecked()
        s.ai_gemini_model         = self._ai_model.currentText().strip() or _ai.DEFAULT_MODEL
        s.ai_summary_length       = self._ai_length.currentIndex()
        _k = self._ai_key_edit.text().strip()
        if _k:
            if not _ai.save_key(_k):
                QMessageBox.warning(self, "AI要約",
                                    "API キーを暗号化して保存できませんでした。\n"
                                    "2BP を閉じるまでは使えますが、次に起動した時にもう一度入れてください。")
            self._ai_key_edit.clear()

        # スレッド
        s.pin_after_post          = self._pin_after_post.isChecked()
        s.treat_near_limit_as_expiring = self._near_limit_chk.isChecked()
        s.scroll_bottom_count     = self._scroll_bottom_count.value()
        s.scroll_top_count        = self._scroll_top_count.value()
        s.update_skip_css         = self._update_skip_css.isChecked()
        s.update_skip_theme       = self._update_skip_theme.isChecked()
        s.parse_sem_kb            = self._parse_sem_kb.value()
        s.log_window              = self._log_window_chk.isChecked()
        s.log_to_file             = self._log_file_chk.isChecked()
        # 0=無制限。1未満は下限へ丸める（丸めた値は次に開いた時に表示される）
        _tw = self._tab_max_width.value()
        s.tab_max_width           = 0 if _tw <= 0 else max(_TAB_MIN_WIDTH(), _tw)
        s.tab_active_row_bottom   = self._tab_active_row_bottom.isChecked()
        s.tab_switch_flicker_fix  = self._tab_flicker_fix.isChecked()
        s.tab_pink_op_no_id       = self._tab_pink_op_no_id.isChecked()
        s.tab_orange_quarantine   = self._tab_orange_quarantine.isChecked()
        s.tab_reload_catalog_new  = self._tab_reload_catalog_new.isChecked()
        s.del_hide_after_report   = self._del_hide_after.isChecked()
        s.image_mode_cols         = self._image_mode_cols.value()
        s.image_mode_include_uploader = self._image_mode_include_ul.isChecked()
        # 空にされたら削除できなくなるので、その時は新しくランダム生成する
        _uk = self._uploader_del_key.text().strip()[:10]
        if not _uk:
            import random as _rnd, string as _str
            _uk = "".join(_rnd.choices(_str.ascii_lowercase + _str.digits, k=8))
            self._uploader_del_key.setText(_uk)
        s.uploader_delete_key     = _uk
        s.uploader_insert_to_comment = self._uploader_insert.isChecked()
        s.ul_video_thumb          = self._ul_video_thumb.isChecked()
        s.image_open_actual_size  = self._image_open_actual.isChecked()
        s.video_window_size_mode  = self._video_size_mode.currentIndex()
        s.video_window_w          = self._video_w.value()
        s.video_window_h          = self._video_h.value()
        s.video_window_max_w      = self._video_max_w.value()
        s.video_window_max_h      = self._video_max_h.value()
        s.video_window_pos_mode   = self._video_pos_mode.currentIndex()
        s.video_drag_move         = self._video_drag_move.isChecked()
        s.video_close_middle      = self._video_close_middle.isChecked()
        s.video_close_esc         = self._video_close_esc.isChecked()
        s.recent_closed_max       = self._recent_closed_max.value()
        s.recent_closed_split_auto = self._recent_closed_split_auto.isChecked()
        s.recent_images_max       = self._recent_images_max.value()
        s.thread_history_max      = self._thread_history_max.value()
        s.id_warn_count           = self._id_warn_count.value()
        s.cache_max_days          = self._cache_max_days.value()
        self._store_purge_choice()
        s.cache_img_days_enabled    = self._cache_img_days_chk.isChecked()
        s.cache_img_size_enabled    = self._cache_img_size_chk.isChecked()
        s.cache_img_size_mb         = self._cache_img_size_mb.value()
        s.cache_video_days_enabled  = self._cache_video_days_chk.isChecked()
        s.cache_video_days          = self._cache_video_days.value()
        s.cache_video_size_enabled  = self._cache_video_size_chk.isChecked()
        s.cache_video_size_mb       = self._cache_video_size_mb.value()
        s.cache_thread_days_enabled = self._cache_thread_days_chk.isChecked()
        s.cache_thread_days         = self._cache_thread_days.value()
        s.cache_thread_size_enabled = self._cache_thread_size_chk.isChecked()
        s.cache_thread_size_mb      = self._cache_thread_size_mb.value()
        s.self_res_highlight        = self._self_res_highlight.isChecked()
        s.self_res_sodane_notify    = self._self_res_sodane_notify.isChecked()
        s.self_res_sodane_duration  = self._self_res_sodane_dur.value()
        s.self_res_reply_notify     = self._self_res_reply_notify.isChecked()
        s.self_res_reply_duration   = self._self_res_reply_dur.value()

        # レス・投稿
        s.delete_key              = self._del_key.text()
        s.download_workers        = self._download_workers.value()
        s.thread_open_mode        = self._thread_open_mode.currentIndex()
        s.thread_open_bg_mode     = self._thread_open_bg_mode.currentIndex()
        s.image_display_mode      = self._image_display_mode.currentIndex()
        s.image_mode_hover_popup  = self._image_mode_hover_popup.isChecked()
        s.thread_hover_zoom       = self._th_hover_zoom.isChecked()
        s.show_deleted_default    = self._show_deleted_default.isChecked()
        s.thread_hover_zoom_delay_ms = self._th_hover_zoom_delay.value()
        s.catalog_hover_zoom      = self._cat_hover_zoom.isChecked()
        s.catalog_hover_delay_ms  = self._cat_hover_delay.value()
        s.catalog_hover_comment   = self._cat_hover_comment.isChecked()
        s.catalog_show_mail_badge  = self._cat_mail_badge.isChecked()
        s.catalog_gif_anim         = self._cat_gif_anim.isChecked()
        s.thread_gif_anim          = self._th_gif_anim.isChecked()
        s.catalog_quarantine_bottom = self._cat_quarantine.isChecked()
        s.catalog_common_id_bottom = self._cat_common_id_bottom.isChecked()
        s.catalog_reverse_ng_top = self._cat_rev_top.isChecked()
        s.catalog_ng_section = self._cat_ng_section.isChecked()
        s.catalog_ng_section_order = ("", "word", "image")[
            max(0, min(2, self._cat_ng_order.currentIndex()))]
        s.catalog_scroll_top_on_reload = self._cat_scroll_top.isChecked()
        s.history_self_mode        = self._hist_self_mode.currentIndex()
        s.history_sort_mode        = self._hist_sort_mode.currentIndex()
        s.catalog_show_email      = False  # メール欄バッジは常にOFF

        # 外観
        s.theme                   = self._theme_combo.currentText()
        s.toolbar_show_labels     = self._toolbar_show_labels.isChecked()
        s.tab_dblclick_action     = self._tab_dblclick.currentIndex()
        s.wheel_scroll_mul        = self._wheel_scroll_mul.value()
        s.new_res_mark_style      = self._new_res_mark.currentIndex()

        # ログ保存
        s.log_save_dir            = self._log_dir.text().strip()
        s.log_save_images         = self._log_images.isChecked()
        s.log_save_videos         = self._log_videos.isChecked()
        s.log_save_uploader       = self._log_uploader.isChecked()
        s.log_save_no_thumb       = self._log_no_thumb.isChecked()
        tpl = self._log_tpl.text().strip()
        s.log_filename_template   = tpl if tpl else "{date}/{date}_No.{no}_{title}"
        s.log_auto_save           = self._log_auto.isChecked()
        s.log_auto_save_html      = self._log_auto_html.isChecked()
        s.log_auto_save_mht       = self._log_auto_mht.isChecked()
        s.log_auto_save_zip       = self._log_auto_zip.isChecked()
        s.log_auto_save_full      = self._log_auto_full.isChecked()
        s.prefetch_open_thread_images = self._prefetch_images.isChecked()
        s.auto_close_dead_tab     = self._auto_close.isChecked()
        s.auto_close_full_tab     = self._auto_close_full.isChecked()
        s.auto_close_skip_pinned  = self._auto_close_skip_pinned.isChecked()
        s.auto_close_dead_reverse_ng = self._auto_close_rev_ng.isChecked()

        # 画像保存
        s.image_save_folders  = [self._isf_list.item(i).text()
                                  for i in range(self._isf_list.count())]
        s.image_save_btn_wrap  = self._isf_wrap.value()
        s.image_save_label_len = self._isf_chars.value()

        # 棒読みちゃん
        s.bouyomi_enabled = self._by_enabled.isChecked()
        s.bouyomi_host    = self._by_host.text().strip() or "localhost"
        s.bouyomi_port    = self._by_port.value()
        s.bouyomi_speed   = self._by_speed.value()
        s.bouyomi_tone    = self._by_tone.value()
        s.bouyomi_volume  = self._by_volume.value()
        s.bouyomi_voice   = self._by_voice.value()
        s.bouyomi_format  = self._by_format.text().strip() or "{comment}"

        # ショートカット
        sc_map = {}
        for row, (aid, label, default) in enumerate(self._sc_defs):
            val = self._sc_edits[row].keySequence().toString().strip()
            if val:
                sc_map[aid] = val
        s.shortcuts = sc_map

        # マウスジェスチャー（表の内容をそのまま保存＝追加・削除を反映）
        s.mouse_gesture_enabled = self._mg_enabled.isChecked()
        s.mouse_gestures = self._mg_rows()
        s.mouse_gestures_configured = True   # 以後は全削除(空)もそのまま尊重する

        s.save()
        if self._on_apply: self._on_apply()
        self.accept()

    def _bouyomi_test(self):
        """棒読みちゃんにテスト送信"""
        host = self._by_host.text().strip() or "localhost"
        port = self._by_port.value()
        text = self._by_test_text.text()
        speed  = self._by_speed.value()
        tone   = self._by_tone.value()
        volume = self._by_volume.value()
        voice  = self._by_voice.value()
        try:
            import urllib.request, urllib.parse
            params = urllib.parse.urlencode({
                "text": text, "speed": speed, "tone": tone,
                "volume": volume, "voice": voice,
            })
            url = f"http://{host}:{port}/Talk?{params}"
            with urllib.request.urlopen(url, timeout=3) as r:
                _ = r.read()
            self._by_test_result.setText("✓ 送信成功")
            self._by_test_result.setStyleSheet("font-size:9pt;color:green;")
        except Exception as e:
            self._by_test_result.setText(f"✗ {e}")
            self._by_test_result.setStyleSheet("font-size:9pt;color:red;")

    @staticmethod
    def _fmt_size(sz: int) -> str:
        if sz >= 1073741824:
            return f"{sz/1073741824:.1f} GB"
        if sz >= 1048576:
            return f"{sz/1048576:.0f} MB"
        return f"{sz/1024:.0f} KB"

    def _update_cache_info(self):
        """画像・動画・スレHTMLキャッシュの現在サイズをBGスレッドで計測して表示"""
        import threading
        self._cache_info_label.setText("計測中...")
        def _calc():
            from futaba2b_network import (get_dir_size, IMAGE_CACHE_DIR,
                                          VIDEO_CACHE_DIR, THREAD_CACHE_DIR)
            parts = []
            for label, d in [("画像", IMAGE_CACHE_DIR),
                             ("動画", VIDEO_CACHE_DIR),
                             ("スレHTML", THREAD_CACHE_DIR)]:
                cnt, sz = get_dir_size(d)
                parts.append(f"{label}: {cnt}件 / {self._fmt_size(sz)}")
            txt = "　".join(parts)
            from PySide6.QtCore import QMetaObject, Qt as _Qt, Q_ARG
            QMetaObject.invokeMethod(
                self._cache_info_label, "setText", _Qt.ConnectionType.QueuedConnection,
                Q_ARG(str, txt))
        threading.Thread(target=_calc, daemon=True).start()

    def _clear_cache_now(self):
        """「今すぐ削除」ボタン：UI上の設定に従って3種別をクリーンアップ"""
        from futaba2b_network import (cleanup_cache_dir, IMAGE_CACHE_DIR,
                                      VIDEO_CACHE_DIR, THREAD_CACHE_DIR)
        jobs = [
            ("画像", IMAGE_CACHE_DIR,
             self._cache_max_days.value()    if self._cache_img_days_chk.isChecked()    else 0,
             self._cache_img_size_mb.value() if self._cache_img_size_chk.isChecked()    else 0),
            ("動画", VIDEO_CACHE_DIR,
             self._cache_video_days.value()    if self._cache_video_days_chk.isChecked() else 0,
             self._cache_video_size_mb.value() if self._cache_video_size_chk.isChecked() else 0),
            ("スレHTML", THREAD_CACHE_DIR,
             self._cache_thread_days.value()    if self._cache_thread_days_chk.isChecked() else 0,
             self._cache_thread_size_mb.value() if self._cache_thread_size_chk.isChecked() else 0),
        ]
        if all(d == 0 and s == 0 for _, _, d, s in jobs):
            self._cache_info_label.setText("削除条件が設定されていません（チェックボックスをONにしてください）")
            return
        parts = []
        for label, cdir, days, size_mb in jobs:
            if days == 0 and size_mb == 0:
                continue
            cnt, sz = cleanup_cache_dir(cdir, max_days=days,
                                        max_bytes=size_mb * 1048576)
            parts.append(f"{label}: {cnt}件 ({self._fmt_size(sz)}) 削除")
        self._cache_info_label.setText("　".join(parts))
        # 2秒後に使用量を再計測して表示を更新
        from PySide6.QtCore import QTimer
        QTimer.singleShot(2000, self._update_cache_info)

    def _purge_targets(self) -> list:
        """「まとめて削除」で選ばれている種別 → [(表示名, ディレクトリ), ...]"""
        from futaba2b_network import (IMAGE_CACHE_DIR, VIDEO_CACHE_DIR,
                                      THREAD_CACHE_DIR, HISTORY_THUMB_DIR)
        out = []
        for chk, label, cdir in (
                (self._purge_img,    "画像",         IMAGE_CACHE_DIR),
                (self._purge_video,  "動画",         VIDEO_CACHE_DIR),
                (self._purge_thread, "スレHTML",     THREAD_CACHE_DIR),
                (self._purge_hthumb, "履歴のサムネ", HISTORY_THUMB_DIR)):
            if chk.isChecked():
                out.append((label, cdir))
        return out

    def _store_purge_choice(self):
        """「まとめて削除」で選んだ対象と範囲を覚える（次回もそのまま出す）"""
        self._settings.cache_purge = {
            "img":     self._purge_img.isChecked(),
            "video":   self._purge_video.isChecked(),
            "thread":  self._purge_thread.isChecked(),
            "hthumb":  self._purge_hthumb.isChecked(),
            "history": self._purge_history.isChecked(),
            "range":   self._purge_range.currentIndex(),
            "days":    self._purge_days.value(),
        }

    def _purge_history_hits(self, before_ts: float) -> list:
        """「履歴の記録」で消える対象の履歴エントリ（before_ts=0 なら全部）"""
        import time as _t
        out = []
        for h in getattr(self._settings, "thread_history", []) or []:
            if before_ts <= 0:
                out.append(h); continue
            _s = str(h.get("time", "") or h.get("added", "") or "").strip()
            try:
                _ts = _t.mktime(_t.strptime(_s, "%Y/%m/%d %H:%M:%S"))
            except (ValueError, TypeError):
                continue          # 日時が読めないものは触らない
            if _ts < before_ts:
                out.append(h)
        return out

    def _purge_before_ts(self) -> float:
        """「まとめて削除」の範囲 → この時刻より古いものが対象（0=全期間）"""
        import time as _t
        idx = self._purge_range.currentIndex()
        if idx == 1:
            return _t.time() - self._purge_days.value() * 86400
        if idx == 2:
            _d = self._purge_date.date()
            return _t.mktime((_d.year(), _d.month(), _d.day(), 0, 0, 0, 0, 0, -1))
        return 0.0

    def _purge_cache_now(self):
        """「まとめて削除」: 保持日数の設定とは別に、選んだ範囲を今すぐ消す。
        戻せない操作なので、件数と容量を出して確認してから実行する。"""
        from futaba2b_network import purge_cache_dir
        self._store_purge_choice()      # 選んだ内容は実行の可否によらず覚える
        targets = self._purge_targets()
        _hist_on = self._purge_history.isChecked()
        if not targets and not _hist_on:
            self._purge_result.setText("対象が選ばれていません")
            return
        before = self._purge_before_ts()
        _hits = []
        _n_all = _b_all = 0
        for label, cdir in targets:
            cnt, sz = purge_cache_dir(cdir, before_ts=before, dry_run=True)
            if cnt:
                _hits.append((label, cdir, cnt, sz))
                _n_all += cnt; _b_all += sz
        _hist_hits = self._purge_history_hits(before) if _hist_on else []
        if not _n_all and not _hist_hits:
            self._purge_result.setText("消すものはありませんでした")
            return
        _range = self._purge_range.currentText()
        _lines = [f"　{l}: {c}件 / {self._fmt_size(s)}" for l, _d, c, s in _hits]
        if _hist_hits:
            _lines.append(f"　履歴の記録: {len(_hist_hits)}件")
        _detail = "\n".join(_lines)
        if QMessageBox.question(
                self, "キャッシュの削除",
                f"{_range} を対象に、次のものを削除します。\n\n{_detail}\n\n"
                f"合計 {_n_all}件 / {self._fmt_size(_b_all)}"
                + (f"（＋履歴 {len(_hist_hits)}件）" if _hist_hits else "") + "\n\n"
                "元に戻せません。よろしいですか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                ) != QMessageBox.StandardButton.Yes:
            self._purge_result.setText("中止しました")
            return
        _n = _b = 0
        for label, cdir, _c, _s in _hits:
            cnt, sz = purge_cache_dir(cdir, before_ts=before)
            _n += cnt; _b += sz
        _hn = 0
        if _hist_hits:
            _drop = {id(h) for h in _hist_hits}
            _before_n = len(self._settings.thread_history)
            self._settings.thread_history = [
                h for h in self._settings.thread_history if id(h) not in _drop]
            _hn = _before_n - len(self._settings.thread_history)
        _msg = f"{_n}件 / {self._fmt_size(_b)} を削除しました"
        if _hn:
            _msg += f"（履歴 {_hn}件も削除）"
        self._purge_result.setText(_msg)
        self._settings.save()
        from PySide6.QtCore import QTimer
        QTimer.singleShot(500, self._update_cache_info)



# ══════════════════════════════════════════════════════════════════════════════
# 旧2B Filter.ini インポートダイアログ
# ══════════════════════════════════════════════════════════════════════════════

def _parse_imagesave_ini(path: str) -> list[str]:
    """NijiVb32.ini の [IMAGESAVE] セクションからフォルダリストを返す。
    数値キー（1=, 2=, ...）の値のみ取得。DISP/POSITION/CLOSE/COL/NAMELEN は無視。
    """
    import os
    for enc in ("cp932", "utf-8"):
        try:
            raw = open(path, encoding=enc).read()
            break
        except (UnicodeDecodeError, FileNotFoundError):
            raw = None
    if not raw:
        return []

    m = re.search(r"\[IMAGESAVE\](.*?)(?=^\[|\Z)", raw, re.DOTALL | re.MULTILINE)
    if not m:
        return []

    folders: list[str] = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, val = line.split("=", 1)
        if not key.strip().isdigit():
            continue  # DISP/COL 等をスキップ
        folder = val.strip()
        if folder:
            folders.append(folder)
    return folders


def _parse_filter_ini(path: str) -> tuple[list[dict], list[dict]]:
    """Filter.ini を解析して (ng_words, ng_images) を返す。
    いずれかのセクションが存在しない場合は空リストを返す。
    """
    try:
        raw = open(path, encoding="cp932").read()
    except UnicodeDecodeError:
        raw = open(path, encoding="utf-8", errors="replace").read()

    # ──── NGワード ────
    # scope ビットフラグ（旧2B実測値から推定）
    # bit0=本文, bit1=名前, bit2=メール, bit3=件名, bit4=ID, bit5=IP, bit6=カタログ
    def _scope_flags(scope_val: str) -> dict:
        try:
            v = int(scope_val)
        except (ValueError, TypeError):
            v = 1  # デフォルト: 本文のみ
        return {
            "scope_body":     bool(v & 0x01),
            "scope_name":     bool(v & 0x02),
            "scope_mail":     bool(v & 0x04),
            "scope_subject":  bool(v & 0x08),
            "scope_id":       bool(v & 0x40),
            "scope_ip":       bool(v & 0x20),
            "scope_catalog":  bool(v & 0x10),
        }

    _type_map = {"0": "ng", "1": "reverse_ng", "2": "replace", "3": "mow_replace"}

    ng_words: list[dict] = []
    m = re.search(r"\[FILTER_RESNGWORD\](.*?)(?=^\[|\Z)", raw,
                  re.DOTALL | re.MULTILINE)
    if m:
        for line in m.group(1).splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            _, v = line.split("=", 1)
            parts = v.split("\x01")
            if len(parts) < 2:
                continue
            pattern = parts[1].strip()
            if not pattern:
                continue
            enabled   = parts[2].strip().lower() == "true" if len(parts) > 2 else True
            scope_str = parts[3].strip()              if len(parts) > 3 else "1"
            ng_type   = _type_map.get(parts[5].strip(), "ng") if len(parts) > 5 else "ng"
            replace   = parts[6].strip()              if len(parts) > 6 else ""
            entry = {
                "pattern":      pattern,
                "is_regex":     True,
                "enabled":      enabled,
                "ng_type":      ng_type,
                "replace_str":  replace,
                "expires":      "無制限",
                "expires_at":   "",
            }
            entry.update(_scope_flags(scope_str))
            ng_words.append(entry)

    # ──── NG画像 ────
    # フォーマット(14フィールド):
    # [0]id [1]? [2]w [3]h [4]size [5]size2 [6]? [7]enabled [8]type [9]?
    # [10]md5 [11]date [12]? [13]is_reverse
    ng_images: list[dict] = []
    m2 = re.search(r"\[FILTER_NGIMAGE\](.*?)(?=^\[|\Z)", raw,
                   re.DOTALL | re.MULTILINE)
    if m2:
        for line in m2.group(1).splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            _, v = line.split("=", 1)
            parts = v.split("\x01")
            if len(parts) < 11:
                continue
            md5 = parts[10].strip()
            if not md5:
                continue
            enabled    = parts[7].strip().lower() == "true" if len(parts) > 7  else True
            date_str   = parts[11].strip()                  if len(parts) > 11 else ""
            is_rev     = parts[13].strip().lower() == "true" if len(parts) > 13 else False
            try: w = int(parts[2]); h = int(parts[3])
            except ValueError: w = h = 0
            try: sz = int(parts[4])
            except ValueError: sz = 0
            ng_images.append({
                "enabled":      enabled,
                "method":       "md5",
                "image_type":   "",
                "width":        w,
                "height":       h,
                "size_min":     sz,
                "size_max":     sz,
                "file_path":    "",
                "md5":          md5,
                "last_hit":     "",
                "expires":      "無制限",
                "expires_at":   "",
                "is_reverse_ng": is_rev,
                "description":  f"旧2Bインポート {date_str}".strip(),
            })

    return ng_words, ng_images


class ImportIniDialog(QDialog):
    """旧2B INI → NGワード・NG画像・画像保存フォルダ インポートダイアログ"""

    def __init__(self, settings: AppSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("旧2B INI インポート")
        self.resize(700, 540)
        self._settings        = settings
        self._ng_words:       list[dict] = []
        self._ng_images:      list[dict] = []
        self._build()

    # ──────────────────────────────────────────────────────────────────────────
    def _build(self):
        lay = QVBoxLayout(self)

        # ── ファイル選択行 ──
        file_row = QHBoxLayout()
        self._path_edit = QLineEdit(); self._path_edit.setReadOnly(True)
        self._path_edit.setPlaceholderText("Filter.ini を選択")
        btn_browse = QPushButton("参照…")
        btn_browse.clicked.connect(self._browse)
        file_row.addWidget(QLabel("Filter.ini:")); file_row.addWidget(self._path_edit, 1)
        file_row.addWidget(btn_browse)
        lay.addLayout(file_row)

        # ── オプション行 ──
        opt_row = QHBoxLayout()
        self._chk_skip_dup = QCheckBox("重複をスキップ（パターン/MD5/パスが一致するものを除外）")
        self._chk_skip_dup.setChecked(True)
        opt_row.addWidget(self._chk_skip_dup); opt_row.addStretch()
        lay.addLayout(opt_row)

        # ── プレビュータブ ──
        self._nb = QTabWidget(); lay.addWidget(self._nb, 1)

        # NGワードプレビュー
        w_page = QWidget(); self._nb.addTab(w_page, "NGワード (0件)")
        w_lay = QVBoxLayout(w_page)
        self._word_table = QTableWidget(0, 4)
        self._word_table.setHorizontalHeaderLabels(["有効", "パターン", "タイプ", "スコープ"])
        hh = self._word_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._word_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        vh = self._word_table.verticalHeader(); vh.setVisible(False); vh.setDefaultSectionSize(17)
        w_lay.addWidget(self._word_table)
        self._word_status = QLabel(""); w_lay.addWidget(self._word_status)

        # NG画像プレビュー
        i_page = QWidget(); self._nb.addTab(i_page, "NG画像 (0件)")
        i_lay = QVBoxLayout(i_page)
        self._img_table = QTableWidget(0, 4)
        self._img_table.setHorizontalHeaderLabels(["有効", "MD5", "サイズ", "登録日"])
        ih = self._img_table.horizontalHeader()
        ih.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ih.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ih.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ih.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._img_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        vh2 = self._img_table.verticalHeader(); vh2.setVisible(False); vh2.setDefaultSectionSize(17)
        i_lay.addWidget(self._img_table)
        self._img_status = QLabel(""); i_lay.addWidget(self._img_status)

        # ── ボタン行 ──
        self._chk_skip_dup.toggled.connect(self._refresh_preview)
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        self._ok_btn.setText("インポート実行")
        self._ok_btn.setEnabled(False)
        btns.accepted.connect(self._do_import)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    # ──────────────────────────────────────────────────────────────────────────
    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Filter.ini を選択", "", "INI ファイル (Filter.ini);;すべてのファイル (*)")
        if not path:
            return
        self._path_edit.setText(path)
        try:
            words, images = _parse_filter_ini(path)
        except Exception as e:
            QMessageBox.critical(self, "読み込みエラー", f"Filter.ini の解析に失敗しました。\n{e}")
            return
        self._ng_words  = words
        self._ng_images = images

        self._refresh_preview()
        self._ok_btn.setEnabled(True)

    # ──────────────────────────────────────────────────────────────────────────
    def _refresh_preview(self):
        skip_dup = self._chk_skip_dup.isChecked()

        existing_pats = {w.get("pattern", "") for w in self._settings.ng_words}
        existing_md5s = {i.get("md5", "")     for i in self._settings.ng_images}

        _type_labels = {
            "ng": "NG", "reverse_ng": "逆NG",
            "replace": "置換", "mow_replace": "芝刈り置換",
        }

        # ── NGワードテーブル ──
        self._word_table.setRowCount(0)
        skipped_w = 0
        shown_w   = 0
        for w in self._ng_words:
            pat = w.get("pattern", "")
            if skip_dup and pat in existing_pats:
                skipped_w += 1; continue
            row = self._word_table.rowCount()
            self._word_table.insertRow(row)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked if w.get("enabled", True)
                              else Qt.CheckState.Unchecked)
            self._word_table.setItem(row, 0, chk)
            self._word_table.setItem(row, 1, QTableWidgetItem(pat))
            self._word_table.setItem(row, 2,
                QTableWidgetItem(_type_labels.get(w.get("ng_type", "ng"), "NG")))
            scope_parts = []
            for key, label in [("scope_body","本文"),("scope_name","名前"),
                                ("scope_mail","メール"),("scope_subject","件名"),
                                ("scope_id","ID"),("scope_ip","IP"),
                                ("scope_catalog","カタログ")]:
                if w.get(key, False): scope_parts.append(label)
            self._word_table.setItem(row, 3, QTableWidgetItem(", ".join(scope_parts) or "-"))
            shown_w += 1

        total_w = len(self._ng_words)
        self._nb.setTabText(0, f"NGワード ({shown_w}件)")
        if skip_dup and skipped_w:
            self._word_status.setText(
                f"合計 {total_w} 件 / 重複スキップ {skipped_w} 件 / インポート対象 {shown_w} 件")
        else:
            self._word_status.setText(f"合計 {total_w} 件")

        # ── NG画像テーブル ──
        self._img_table.setRowCount(0)
        skipped_i = 0
        shown_i   = 0
        for img in self._ng_images:
            md5 = img.get("md5", "")
            if skip_dup and md5 in existing_md5s:
                skipped_i += 1; continue
            row = self._img_table.rowCount()
            self._img_table.insertRow(row)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked if img.get("enabled", True)
                              else Qt.CheckState.Unchecked)
            self._img_table.setItem(row, 0, chk)
            self._img_table.setItem(row, 1, QTableWidgetItem(md5))
            w_val = img.get("width", 0); h_val = img.get("height", 0)
            sz    = img.get("size_min", 0)
            self._img_table.setItem(row, 2,
                QTableWidgetItem(f"{w_val}×{h_val} {sz}bytes" if sz else f"{w_val}×{h_val}"))
            desc = img.get("description", "")
            self._img_table.setItem(row, 3, QTableWidgetItem(desc))
            shown_i += 1

        total_i = len(self._ng_images)
        self._nb.setTabText(1, f"NG画像 ({shown_i}件)")
        if skip_dup and skipped_i:
            self._img_status.setText(
                f"合計 {total_i} 件 / 重複スキップ {skipped_i} 件 / インポート対象 {shown_i} 件")
        else:
            self._img_status.setText(f"合計 {total_i} 件")


    # ──────────────────────────────────────────────────────────────────────────
    def _do_import(self):
        skip_dup = self._chk_skip_dup.isChecked()
        existing_pats = {w.get("pattern", "") for w in self._settings.ng_words}
        existing_md5s = {i.get("md5", "")     for i in self._settings.ng_images}

        added_w = 0
        for row in range(self._word_table.rowCount()):
            # チェックが外れていたらスキップ
            chk = self._word_table.item(row, 0)
            if chk and chk.checkState() != Qt.CheckState.Checked:
                continue
            pat = self._word_table.item(row, 1)
            if pat is None:
                continue
            pat_text = pat.text()
            if skip_dup and pat_text in existing_pats:
                continue
            # 元データから該当エントリを探す
            for w in self._ng_words:
                if w.get("pattern", "") == pat_text:
                    self._settings.ng_words.append(w)
                    existing_pats.add(pat_text)
                    added_w += 1
                    break

        added_i = 0
        for row in range(self._img_table.rowCount()):
            chk = self._img_table.item(row, 0)
            if chk and chk.checkState() != Qt.CheckState.Checked:
                continue
            md5_item = self._img_table.item(row, 1)
            if md5_item is None:
                continue
            md5_text = md5_item.text()
            if skip_dup and md5_text in existing_md5s:
                continue
            for img in self._ng_images:
                if img.get("md5", "") == md5_text:
                    self._settings.ng_images.append(img)
                    existing_md5s.add(md5_text)
                    added_i += 1
                    break

        self._settings.save()
        self._settings.invalidate_ng_cache()
        msg = f"NGワード {added_w} 件、NG画像 {added_i} 件をインポートしました。"
        QMessageBox.information(self, "インポート完了", msg)
        self.accept()


# ══════════════════════════════════════════════════════════════════════════════
# メインウィンドウ
# ══════════════════════════════════════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════════════════════
# 板ごとの設定ダイアログ
# タブ: カタログ / 自動更新 / スタイル
# ══════════════════════════════════════════════════════════════════════════════

class BoardSettingsDialog(QDialog):
    """板ごとの設定ダイアログ（カタログ・自動更新・スタイル）"""

    def __init__(self, board_settings: BoardSettings, display_name: str,
                 on_apply=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{display_name}の設定")
        self.resize(600, 560)
        self._bs = board_settings
        self._on_apply = on_apply
        self._build()
        self._load()

    # ──────────────────────────────────────────────────────────────────────────
    def _build(self):
        lay = QVBoxLayout(self)
        nb  = QTabWidget(); lay.addWidget(nb, 1)
        install_settings_search(
            self, lay, "設定項目を検索（例: カタログ, 自動更新, 文字）")

        def _scroll(widget):
            sa = QScrollArea(); sa.setWidgetResizable(True); sa.setWidget(widget)
            return sa

        def _spin(lo, hi, suffix="", tip="", width=None):
            w = _NoWheelSpinBox(); w.setRange(lo, hi)
            if suffix: w.setSuffix(suffix)
            if tip:    w.setToolTip(tip)
            if width:  w.setFixedWidth(width)
            return w

        def _combo(items, tip=""):
            w = _NoWheelComboBox(); w.addItems(items)
            if tip: w.setToolTip(tip)
            return w

        # ══════════════════════════════════════════════════════════════════
        # Tab1: カタログ
        # ══════════════════════════════════════════════════════════════════
        w1 = QWidget(); f1 = QVBoxLayout(w1)

        g_cat = QGroupBox("カタログ表示"); f1.addWidget(g_cat); cf = QFormLayout(g_cat)

        def _cat_row(label: str, default: int, spin):
            """見出しに初期値と最大値を出す。最大値はスピンの設定から取るので、
            範囲を変えても表示がずれない。"""
            cf.addRow(f"{label} (初期値:{default} / 最大:{spin.maximum()}):", spin)

        self._cat_cols  = _spin(1, 100); _cat_row("横スレ数", 14, self._cat_cols)
        self._cat_rows  = _spin(1, 100); _cat_row("縦スレ数",  6, self._cat_rows)
        self._cat_chars = _spin(0, 150); _cat_row("文字数",    4, self._cat_chars)

        pos_w = QWidget(); pos_lay = QHBoxLayout(pos_w); pos_lay.setContentsMargins(0,0,0,0)
        self._pos_group = QButtonGroup(self)
        for i, lbl in enumerate(["下(0)", "右(1)"]):
            rb = QRadioButton(lbl); self._pos_group.addButton(rb, i); pos_lay.addWidget(rb)
        pos_lay.addStretch()
        cf.addRow("文字位置:", pos_w)

        img_w = QWidget(); img_lay = QHBoxLayout(img_w); img_lay.setContentsMargins(0,0,0,0)
        self._img_group = QButtonGroup(self)
        for i, lbl in enumerate(["小", "1", "2", "3", "4", "5", "大"]):
            rb = QRadioButton(lbl); self._img_group.addButton(rb, i); img_lay.addWidget(rb)
        img_lay.addStretch()
        cf.addRow("画像サイズ:", img_w)

        g_sort = QGroupBox("ソート"); f1.addWidget(g_sort); sf = QFormLayout(g_sort)
        self._cat_sort = _combo(["なし", "URL", "レス数", "既読", "勢い", "50音"])
        sf.addRow("カタログのソート:", self._cat_sort)

        g_few = QGroupBox("過疎スレ非表示"); f1.addWidget(g_few)
        few_lay = QVBoxLayout(g_few)
        few_row = QHBoxLayout()
        self._bs_few_res_hide  = QCheckBox()
        self._bs_few_res_count = _spin(0, 9999, " レス以下のスレを非表示", width=220,
            tip="チェックONのとき、指定レス数以下のスレをカタログに表示しない")
        few_row.addWidget(self._bs_few_res_hide); few_row.addWidget(self._bs_few_res_count)
        few_row.addStretch(); few_lay.addLayout(few_row)
        self._bs_few_res_hide.toggled.connect(self._bs_few_res_count.setEnabled)
        self._bs_few_res_count.setEnabled(False)  # 初期状態（チェックOFF時）は無効

        # ── サムネイルのぼかし（グロ画像対策・板ごと） ──
        g_blur = QGroupBox("スレの画像"); f1.addWidget(g_blur)
        _bl = QVBoxLayout(g_blur)
        _TIP_COMMON = (
            "\n\nクリックするとその1枚だけ出ます。\n"
            "グロ画像対策向けの機能です。手書き投稿かどうかはHTML上で判別\n"
            "できないため、出所で分けずに全部伏せる方式にしています。\n"
            "スレを開き直すとまた伏せた状態に戻ります。")
        _TIP_RES = ("スレに直接貼られた画像をぼかします（手書き投稿もこれ）。\n"
                    "スレ画（スレ主の1枚目）はカタログで既に見えているので"
                    "ぼかしません。")
        _TIP_UL  = ("本文中のうｐろだ直リン画像をぼかします。\n"
                    "スレ主が貼ったものも対象です（外部の任意画像のため）。")
        _TIP_LV = ("ぼかしの強さです。\n"
                   "  弱 … うっすらぼかす（何の画像かは大体分かる）\n"
                   "  中 … 既定。ぱっと見では分からない程度\n"
                   "  強 … 色も形もほぼ分からない\n"
                   "どれも「うっすら見えている」状態は残します"
                   "（クリックする場所が分からなくなるため）。\n"
                   "同じ段階でもモードごとに値が違います"
                   "（サムネが小さいモードは弱めのぼかしで足りるため）。\n"
                   "これで足りない時は user.css で数値を指定できます。")
        _gr = QGridLayout(); _bl.addLayout(_gr)
        _gr.addWidget(QLabel("ぼかす対象"), 0, 1, 1, 2)
        _gr.addWidget(QLabel("ぼかしの強さ"), 0, 3)
        self._bs_blur = {}
        for _row, (_key, _label) in enumerate(
                (("reply", "レス画像:"), ("quote", "引用モード:"),
                 ("image", "画像モード:")), start=1):
            _gr.addWidget(QLabel(_label), _row, 0)
            _res = QCheckBox("スレ内の画像")
            _res.setToolTip(_TIP_RES + _TIP_COMMON)
            _gr.addWidget(_res, _row, 1)
            _ul = QCheckBox("うｐろだの画像")
            _ul.setToolTip(_TIP_UL + _TIP_COMMON)
            _gr.addWidget(_ul, _row, 2)
            _lv = _NoWheelComboBox()
            for _t, _v in (("弱", "weak"), ("中", "mid"), ("強", "strong")):
                _lv.addItem(_t, _v)
            _lv.setCurrentIndex(1)
            _lv.setToolTip(_TIP_LV)
            _gr.addWidget(_lv, _row, 3)
            # 対象が両方OFFなら強さは触れないようにする（効かないので）
            def _sync(_=None, _r=_res, _u=_ul, _c=_lv):
                _c.setEnabled(_r.isChecked() or _u.isChecked())
            _res.toggled.connect(_sync); _ul.toggled.connect(_sync)
            _sync()
            self._bs_blur[_key] = (_res, _ul, _lv)
        # 引用モードにはうｐろだの画像を出す場所が無い（ツリー行には出ず、
        # ▼のポップアップも _respool 由来でうｐろだ画像を描画しない）ため、
        # チェックできないようにしておく。
        _q_ul = self._bs_blur["quote"][1]
        _q_ul.setChecked(False); _q_ul.setEnabled(False)
        _q_ul.setToolTip(
            "引用モードにはうｐろだの画像を表示する場所がないため設定できません。\n"
            "（ツリー行には出ず、▼のポップアップにも描画されません）")
        _gr.setColumnStretch(4, 1)
        _note = QLabel("※ オンマウスで出るレスのポップアップは、表示中のモードに関わらず"
                       "上の「レス画像」の設定でぼかします。")
        _note.setWordWrap(True)
        _note.setStyleSheet("color: gray; font-size: 8pt;")
        _bl.addWidget(_note)
        f1.addStretch(); nb.addTab(_scroll(w1), "カタログ")

        # ══════════════════════════════════════════════════════════════════
        # Tab2: 自動更新
        # ══════════════════════════════════════════════════════════════════
        w2 = QWidget(); f2 = QVBoxLayout(w2)

        g_ar_def = QGroupBox("デフォルト更新間隔"); f2.addWidget(g_ar_def)
        ar_lay = QVBoxLayout(g_ar_def)

        self._ar_use_default_thread = QCheckBox(
            "スレのデフォルト間隔を使う（OFFにすると最後の設定を引き継ぐ）")
        ar_lay.addWidget(self._ar_use_default_thread)
        _thread_rows = QWidget(); _tr_form = QFormLayout(_thread_rows)
        _tr_form.setContentsMargins(16, 0, 0, 0)
        _LABELS_T = [
            "最大保存件数の 100% 以下 (通常):",
            "最大保存件数の  50% 以下:",
            "最大保存件数の  25% 以下:",
            "最大保存件数の  10% 以下:",
            "最大保存件数の   5% 以下:",
            "最大保存件数の   1% 以下:",
        ]
        self._ar_def_thread_spins = []; self._ar_def_thread_chks = []
        for i, lbl in enumerate(_LABELS_T):
            row = QHBoxLayout()
            chk = None
            if i > 0:
                chk = QCheckBox("有効"); self._ar_def_thread_chks.append(chk)
                row.addWidget(chk)
            # 10%以下の行(i=3..5)は秒単位、それ以外は分単位
            # （img は 1% まで行かずに落ちる事が多いので、10%・5% も秒で刻めるように。要望4029）
            if i >= 3:
                sp = _spin(1, 99999, " 秒", width=90)
            else:
                sp = _spin(1, 9999, " 分", width=90)
            self._ar_def_thread_spins.append(sp)
            row.addWidget(sp); row.addStretch()
            _tr_form.addRow(lbl, row)
            # 「有効」チェックOFF時は右側スピンを編集不可にする（i=1..5）
            if chk is not None:
                chk.toggled.connect(sp.setEnabled)
                sp.setEnabled(chk.isChecked())
        ar_lay.addWidget(_thread_rows)

        self._ar_use_default_catalog = QCheckBox(
            "カタログのデフォルト間隔を使う（OFFにすると最後の設定を引き継ぐ）")
        ar_lay.addWidget(self._ar_use_default_catalog)
        _catalog_rows = QWidget(); _tc_form = QFormLayout(_catalog_rows)
        _tc_form.setContentsMargins(16, 0, 0, 0)
        self._ar_def_catalog_spin = _spin(1, 9999, " 分", width=90)
        _tc_form.addRow("更新間隔:", self._ar_def_catalog_spin)
        ar_lay.addWidget(_catalog_rows)

        def _toggle_thread_default(checked):  _thread_rows.setEnabled(checked)
        def _toggle_catalog_default(checked): _catalog_rows.setEnabled(checked)
        self._ar_use_default_thread.toggled.connect(_toggle_thread_default)
        self._ar_use_default_catalog.toggled.connect(_toggle_catalog_default)
        _toggle_thread_default(False); _toggle_catalog_default(False)

        g_auto_add = QGroupBox("自動更新への自動登録"); f2.addWidget(g_auto_add)
        aa_lay = QVBoxLayout(g_auto_add)
        self._bd_auto_add_ar         = QCheckBox("スレを開いたとき自動的に自動更新に追加する")
        self._bd_auto_add_catalog_ar = QCheckBox("カタログを開いたとき自動的に自動更新に追加する")
        aa_lay.addWidget(self._bd_auto_add_ar)
        aa_lay.addWidget(self._bd_auto_add_catalog_ar)

        f2.addStretch(); nb.addTab(_scroll(w2), "自動更新")

        # ══════════════════════════════════════════════════════════════════
        # Tab3: スタイル
        # ══════════════════════════════════════════════════════════════════
        w3 = QWidget(); f3 = QVBoxLayout(w3)

        g_css = QGroupBox("ユーザースタイルシート"); f3.addWidget(g_css)
        cfl = QVBoxLayout(g_css)
        cfl.addWidget(QLabel("CSSファイルパス (theme/user.css を推奨):"))
        css_row = QHBoxLayout()
        self._css_path = QLineEdit(); css_row.addWidget(self._css_path, 1)
        css_browse = QPushButton("参照…"); css_browse.setFixedWidth(70)
        def _browse_css():
            p, _ = QFileDialog.getOpenFileName(
                self, "CSSファイルを選択", "", "CSS Files (*.css);;All Files (*)")
            if p: self._css_path.setText(p)
        css_browse.clicked.connect(_browse_css)
        css_row.addWidget(css_browse); cfl.addLayout(css_row)
        cfl.addWidget(QLabel("※ この板のスレ・カタログ・板内検索・画像表示で使います。\n"
                             "　再読み込みすると反映されます"))

        f3.addStretch(); nb.addTab(_scroll(w3), "スタイル")

        # ── OK / Cancel ────────────────────────────────────────────────────
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._ok); btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    # ──────────────────────────────────────────────────────────────────────────
    def _load(self):
        bs = self._bs

        # カタログ
        self._cat_cols.setValue(bs.cat_cols)
        self._cat_rows.setValue(bs.cat_rows)
        self._cat_chars.setValue(bs.cat_chars)
        _POS_LABELS = ["下", "右"]
        _POS_OLD    = {"0:下": 0, "1:右": 1, "2:左": 0, "3:上": 0}
        pos_idx = _POS_OLD.get(bs.cat_text_pos,
                    (_POS_LABELS.index(bs.cat_text_pos) if bs.cat_text_pos in _POS_LABELS else 0))
        btn = self._pos_group.button(pos_idx)
        if btn: btn.setChecked(True)
        _IMG_LABELS = ["小", "1", "2", "3", "4", "5", "大"]
        _IMG_OLD    = {"0:小": 0, "1:中": 2, "2:大": 6}
        img_idx = _IMG_OLD.get(bs.cat_img_size_str,
                    (_IMG_LABELS.index(bs.cat_img_size_str) if bs.cat_img_size_str in _IMG_LABELS else 0))
        btn = self._img_group.button(img_idx)
        if btn: btn.setChecked(True)
        self._cat_sort.setCurrentIndex(bs.catalog_sort_type)
        # 過疎スレ非表示
        _hide = getattr(bs, "catalog_few_res_hide", False)
        self._bs_few_res_hide.setChecked(_hide)
        self._bs_few_res_count.setValue(getattr(bs, "catalog_few_res_count", 5))
        self._bs_few_res_count.setEnabled(_hide)
        for _k, (_res, _ul, _lv) in self._bs_blur.items():
            _res.setChecked(getattr(bs, f"blur_{_k}_res", False))
            _ul.setChecked(getattr(bs, f"blur_{_k}_ul", False))
            _i = _lv.findData(getattr(bs, f"blur_{_k}_level", "mid"))
            _lv.setCurrentIndex(_i if _i >= 0 else 1)
            _lv.setEnabled(_res.isChecked() or _ul.isChecked())
        # 引用モードのうｐろだ画像は効かせようがないので常にOFF（_build で無効化済み）。
        # 旧バージョンから引き継いだONもここで落として保存時に消える。
        self._bs_blur["quote"][1].setChecked(False)

        # 自動更新
        use_t = bs.ar_use_default_thread
        use_c = bs.ar_use_default_catalog
        self._ar_use_default_thread.setChecked(use_t)
        self._ar_use_default_catalog.setChecked(use_c)
        t_ivals = bs.ar_default_thread_intervals or [3600, 1800, 600, 120, 60, 30]
        t_chks  = bs.ar_default_thread_checks    or [False]*5
        _t_defaults = [3600, 1800, 600, 120, 60, 30]
        for i, sp in enumerate(self._ar_def_thread_spins):
            sec = t_ivals[i] if i < len(t_ivals) else _t_defaults[i]
            # 10%以下の行(i=3..5)は秒表示、それ以外は分表示
            sp.setValue(sec if i >= 3 else max(1, sec // 60))
        for i, chk in enumerate(self._ar_def_thread_chks):
            chk.setChecked(t_chks[i] if i < len(t_chks) else False)
        c_ivals = bs.ar_default_catalog_intervals or [3600]
        self._ar_def_catalog_spin.setValue(max(1, (c_ivals[0] if c_ivals else 3600) // 60))
        self._ar_use_default_thread.toggled.emit(use_t)
        self._ar_use_default_catalog.toggled.emit(use_c)

        # スタイル
        self._css_path.setText(bs.user_css_file or "theme/user.css")
        # 自動登録
        self._bd_auto_add_ar.setChecked(getattr(bs, "auto_add_to_ar", False))
        self._bd_auto_add_catalog_ar.setChecked(getattr(bs, "auto_add_catalog_to_ar", False))

    # ──────────────────────────────────────────────────────────────────────────
    def _ok(self):
        bs = self._bs

        # カタログ
        bs.cat_cols        = self._cat_cols.value()
        bs.cat_rows        = self._cat_rows.value()
        bs.cat_chars       = self._cat_chars.value()
        _POS_LABELS        = ["下", "右"]
        pos_id             = self._pos_group.checkedId()
        bs.cat_text_pos    = _POS_LABELS[pos_id] if 0 <= pos_id < 2 else "下"
        _IMG_LABELS        = ["小", "1", "2", "3", "4", "5", "大"]
        img_id             = self._img_group.checkedId()
        bs.cat_img_size_str = _IMG_LABELS[img_id] if 0 <= img_id < 7 else "小"
        bs.catalog_sort_type = self._cat_sort.currentIndex()
        # 過疎スレ非表示
        bs.use_own_few_res       = True   # 板設定が常に有効
        bs.catalog_few_res_hide  = self._bs_few_res_hide.isChecked()
        bs.catalog_few_res_count = self._bs_few_res_count.value()
        for _k, (_res, _ul, _lv) in self._bs_blur.items():
            setattr(bs, f"blur_{_k}_res",   _res.isChecked())
            setattr(bs, f"blur_{_k}_ul",    _ul.isChecked())
            setattr(bs, f"blur_{_k}_level", _lv.currentData() or "mid")

        # 自動更新
        bs.ar_use_default_thread       = self._ar_use_default_thread.isChecked()
        bs.ar_use_default_catalog      = self._ar_use_default_catalog.isChecked()
        bs.ar_default_thread_intervals = [sp.value() if i >= 3 else sp.value() * 60
                                              for i, sp in enumerate(self._ar_def_thread_spins)]
        bs.ar_default_thread_checks    = [chk.isChecked() for chk in self._ar_def_thread_chks]
        bs.ar_default_catalog_intervals = [self._ar_def_catalog_spin.value() * 60]
        bs.ar_default_catalog_checks    = []

        # スタイル
        bs.user_css_file             = self._css_path.text().strip() or "theme/user.css"
        # 自動登録
        bs.auto_add_to_ar            = self._bd_auto_add_ar.isChecked()
        bs.auto_add_catalog_to_ar    = self._bd_auto_add_catalog_ar.isChecked()

        bs.save()
        if self._on_apply: self._on_apply(bs)
        self.accept()

    def show_tab(self, tab_name: str):
        """指定タブ名をアクティブにする"""
        nb = self.findChild(QTabWidget)
        if not nb:
            return
        for i in range(nb.count()):
            if nb.tabText(i) == tab_name:
                nb.setCurrentIndex(i)
                break


class BookmarkEditDialog(QDialog):
    """ブックマーク編集ウィンドウ。
    ・タイトル/URL を2列のテーブルで管理（ダブルクリックで直接編集）
    ・追加 / ───を追加する / 削除 / ↑ / ↓ ボタンで編集・並べ替え
    ・OK で結果を返す（呼び出し側が AppSettings.bookmarks に保存する）
    """
    _SEP_LABEL = "──────────"

    def __init__(self, bookmarks: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ブックマークの編集")
        self.resize(620, 480)

        v = QVBoxLayout(self)

        self._table = QTableWidget(0, 2, self)
        self._table.setHorizontalHeaderLabels(["タイトル", "URL"])
        _hh = self._table.horizontalHeader()
        _hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        _hh.setStretchLastSection(True)
        self._table.setColumnWidth(0, 220)
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        # ダブルクリック / Enter で直接編集できるようにする
        self._table.setEditTriggers(
            QTableWidget.EditTrigger.DoubleClicked
            | QTableWidget.EditTrigger.EditKeyPressed
            | QTableWidget.EditTrigger.AnyKeyPressed)
        v.addWidget(self._table, 1)

        # 操作ボタン
        row = QHBoxLayout()
        b_add  = QPushButton("追加")
        b_sep  = QPushButton("───を追加する")
        b_del  = QPushButton("削除")
        b_up   = QPushButton("↑")
        b_down = QPushButton("↓")
        b_up.setFixedWidth(36)
        b_down.setFixedWidth(36)
        for b in (b_add, b_sep, b_del):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(b_up)
        row.addWidget(b_down)
        v.addLayout(row)

        b_add.clicked.connect(
            lambda: self._add_row({"title": "新しいブックマーク", "url": "https://"},
                                  select=True, edit=True))
        b_sep.clicked.connect(lambda: self._add_row({"sep": True}, select=True))
        b_del.clicked.connect(self._del_row)
        b_up.clicked.connect(lambda: self._move(-1))
        b_down.clicked.connect(lambda: self._move(1))

        # OK / キャンセル
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

        for bm in (bookmarks or []):
            self._add_row(bm)

    # ── 行操作 ────────────────────────────────────────────────
    def _add_row(self, bm: dict, *, select: bool = False, edit: bool = False):
        is_sep = bool(bm.get("sep"))
        r = self._table.rowCount()
        self._table.insertRow(r)
        if is_sep:
            it0 = QTableWidgetItem(self._SEP_LABEL)
            it0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it0.setFlags(it0.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it0.setData(Qt.ItemDataRole.UserRole, "sep")
            it1 = QTableWidgetItem("")
            it1.setFlags(it1.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it1.setData(Qt.ItemDataRole.UserRole, "sep")
        else:
            it0 = QTableWidgetItem(str(bm.get("title", "")))
            it0.setData(Qt.ItemDataRole.UserRole, "link")
            it1 = QTableWidgetItem(str(bm.get("url", "")))
            it1.setData(Qt.ItemDataRole.UserRole, "link")
        self._table.setItem(r, 0, it0)
        self._table.setItem(r, 1, it1)
        if select:
            self._table.setCurrentCell(r, 0)
        if edit:
            self._table.editItem(it0)

    def _row_dict(self, r: int) -> dict:
        it0 = self._table.item(r, 0)
        kind = it0.data(Qt.ItemDataRole.UserRole) if it0 else "link"
        if kind == "sep":
            return {"sep": True}
        it1 = self._table.item(r, 1)
        return {"title": (it0.text() if it0 else "").strip(),
                "url":   (it1.text() if it1 else "").strip()}

    def _set_row(self, r: int, bm: dict):
        is_sep = bool(bm.get("sep"))
        it0 = self._table.item(r, 0)
        it1 = self._table.item(r, 1)
        if is_sep:
            it0.setText(self._SEP_LABEL)
            it0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it0.setFlags(it0.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it0.setData(Qt.ItemDataRole.UserRole, "sep")
            it1.setText("")
            it1.setFlags(it1.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it1.setData(Qt.ItemDataRole.UserRole, "sep")
        else:
            it0.setText(str(bm.get("title", "")))
            it0.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            it0.setFlags(it0.flags() | Qt.ItemFlag.ItemIsEditable)
            it0.setData(Qt.ItemDataRole.UserRole, "link")
            it1.setText(str(bm.get("url", "")))
            it1.setFlags(it1.flags() | Qt.ItemFlag.ItemIsEditable)
            it1.setData(Qt.ItemDataRole.UserRole, "link")

    def _del_row(self):
        r = self._table.currentRow()
        if r < 0:
            return
        self._table.removeRow(r)

    def _move(self, d: int):
        r = self._table.currentRow()
        if r < 0:
            return
        nr = r + d
        if not (0 <= nr < self._table.rowCount()):
            return
        a = self._row_dict(r)
        b = self._row_dict(nr)
        self._set_row(r, b)
        self._set_row(nr, a)
        self._table.setCurrentCell(nr, 0)

    # ── 結果取得 ──────────────────────────────────────────────
    def bookmarks(self) -> list:
        out = []
        for r in range(self._table.rowCount()):
            bm = self._row_dict(r)
            if bm.get("sep"):
                out.append({"sep": True})
            else:
                if not bm.get("title") and not bm.get("url"):
                    continue   # 空行は捨てる
                out.append({"title": bm.get("title", ""), "url": bm.get("url", "")})
        return out
