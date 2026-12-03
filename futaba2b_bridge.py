"""
futaba2b_bridge.py ─ QWebChannel ブリッジ (JavaScript ↔ Python)
各 WebEngineView に 1 つずつ紐付ける。
"""
from __future__ import annotations
from PySide6.QtCore import QObject, Slot, Signal


class ThreadBridge(QObject):
    """スレッドビューの JS → Python コールバック"""

    # Python 側が受け取るシグナル
    mouse_gesture         = Signal(str)          # マウスジェスチャー（方向列）
    jump_to_res_requested = Signal(int)          # 画像/引用モード→返信モードで該当レスへ
    quote_no_requested    = Signal(int)          # 番号クリック → >>No.NNNN
    quote_comment_requested = Signal(int)        # コメントクリック → >本文
    quote_img_requested   = Signal(int)          # 画像クリック → 画像URLを引用
    quote_idip_requested  = Signal(int)          # フッターID/IPクリック → >ID: / >IP: 引用
    ng_requested          = Signal(int)          # NG クリック
    ctx_res_requested     = Signal(int)          # 右ボタンを押した位置のレスNo（0=レス外）
    sodane_requested      = Signal(int)          # そうだね
    img_open_requested    = Signal(str, int)     # 画像タブを開く (url, idx)
    img_open_bg_requested = Signal(str, int)     # 画像タブをバックグラウンドで開く (url, idx)
    scroll_bottom_reached = Signal()             # スクロール末尾 → 更新トリガー
    scroll_top_reached    = Signal()             # スクロール先頭 → 更新トリガー
    scroll_count_updated  = Signal(int)          # スクロール残回数 (0=リセット)
    url_open_requested    = Signal(str)          # 外部ブラウザ
    futaba_thread_open_requested = Signal(str)  # ふたばスレをタブで開く
    reply_window_needed   = Signal()             # レスウィンドウを開く
    unread_state_changed  = Signal(bool)           # new-res有無通知
    bottom_seen           = Signal()               # 末尾まで表示した（既読数同期用）
    del_requested         = Signal(int)          # del リンク
    report_del_requested  = Signal(int, bool)    # 削除依頼 (no, hide)
    delete_res_requested  = Signal(int, str, bool, bool)  # 記事削除 (no, pwd, onlyimg, hide)
    gallery_img_requested = Signal(int)          # 画像ギャラリー → 画像タブ
    play_video_requested  = Signal(str)          # ネイティブ動画再生
    ul_video_thumb_requested = Signal(str)       # あぷの動画（mp4）のサムネを作ってほしい（見えた時）
    anim_check_requested  = Signal(str)          # この PNG・WebP は動く画像か調べてほしい（見えた時）
    anim_file_requested   = Signal(str)          # 動かす元の画像を手元の控えに置いてほしい（_anPre）
    ai_summary_requested  = Signal(str)          # AI要約の欄のリンク（update/hide/retry/close）
    quote_text_requested  = Signal(str)          # テキスト選択引用
    ng_text_requested     = Signal(str)          # テキスト選択NG
    ng_id_requested       = Signal(str)          # IDを右クリック → そのIDをNGワードへ
    extract_text_requested = Signal(str)         # テキスト選択抽出（ステータスバーへ転送）
    extract_clear_requested = Signal()           # 抽出ポップアップの×で抽出フィールドをクリア
    copy_text_requested   = Signal(str)          # テキスト選択コピー
    ng_image_requested    = Signal(str)          # img_url
    image_refetch_requested = Signal(str, str)   # 取り直し (本画像URL, 今出ているsrc)
    url_open_external_requested = Signal(str)    # 外部ブラウザで直接開く
    save_selected_images_requested = Signal(str, list)  # 画像モード一括保存 (folder, urls)
    browse_save_selected_requested = Signal(str, list)  # 一括保存「…」フォルダ選択 (start_folder, urls)
    subfolder_save_requested       = Signal(str, list)  # 一括保存「▼」サブフォルダメニュー (folder, urls)
    gal_save_close_changed         = Signal(bool)       # 一括保存「保存後に閉じる」チェック変更
    img_hover_enter       = Signal(str)          # スレの画像にカーソルが乗った（本画像URL）
    img_hover_leave       = Signal()             # 画像から離れた・押した・スクロールした

    def __init__(self, parent=None):
        super().__init__(parent)

    # ─ JS から呼ばれるスロット ─────────────────────────────────────────────

    @Slot(str)
    def imgHoverEnter(self, url: str):
        """スレの画像のオンマウス拡大: 画像にカーソルが乗った"""
        self.img_hover_enter.emit(url)

    @Slot()
    def imgHoverLeave(self):
        """スレの画像のオンマウス拡大: 画像から離れた"""
        self.img_hover_leave.emit()

    @Slot(int)
    def quoteNo(self, no: int):
        self.quote_no_requested.emit(no)

    @Slot(int)
    def quoteComment(self, no: int):
        self.quote_comment_requested.emit(no)

    @Slot(str)
    def mouseGesture(self, seq: str):
        """マウスジェスチャー成立（右ドラッグの方向列）"""
        self.mouse_gesture.emit(seq)

    @Slot(int)
    def jumpToRes(self, no: int):
        """画像/引用モードから、その画像のレスへ移動する"""
        self.jump_to_res_requested.emit(int(no))


    @Slot(int)
    def ctxRes(self, no: int):
        """右ボタンを押した位置にあるレス番号（右クリックメニュー用に先出し）"""
        self.ctx_res_requested.emit(int(no or 0))

    @Slot(int)
    def quoteImg(self, no: int):
        """フッター「画像」クリック → そのレスの画像URLを引用"""
        self.quote_img_requested.emit(no)

    @Slot(int)
    def quoteIdIp(self, no: int):
        """フッターのID/IPクリック → そのレスのID(なければIP)を返信ウィンドウに引用"""
        self.quote_idip_requested.emit(no)

    @Slot(int)
    def ngRes(self, no: int):
        self.ng_requested.emit(no)

    @Slot(str)
    def ngId(self, id_str: str):
        """IDの右クリック → そのIDをNGワード(ID欄)へ追加する"""
        self.ng_id_requested.emit(id_str)

    @Slot(int)
    def sodane(self, no: int):
        self.sodane_requested.emit(no)

    @Slot(str, int)
    def openImg(self, url: str, idx: int):
        self.img_open_requested.emit(url, idx)

    @Slot(str, int)
    def openImgBg(self, url: str, idx: int):
        """中クリック → バックグラウンドタブで画像を開く"""
        self.img_open_bg_requested.emit(url, idx)

    @Slot(str)
    def openUrl(self, url: str):
        # ふたば内スレURLはタブで開く、それ以外は外部ブラウザ
        import re as _re
        if _re.search(r'https?://[a-z0-9]+\.2chan\.net/[^/]+/res/\d+\.htm', url):
            self.futaba_thread_open_requested.emit(url)
        elif _re.match(r'https?://(?:www\.)?nijiurachan\.net/b/[A-Za-z0-9_-]+/'
                       r'(?:thread/[0-9a-fA-F-]{36}|res/\d+\.htm)', url):
            # あいもげのスレもタブで開く
            self.futaba_thread_open_requested.emit(url)
        else:
            self.url_open_requested.emit(url)

    @Slot(int)
    def delRes(self, no: int):
        self.del_requested.emit(no)

    @Slot(int, bool)
    def reportDel(self, no: int, hide: bool):
        """JS: reportDel(no, hide) → 削除依頼送信"""
        self.report_del_requested.emit(no, hide)

    @Slot(int, str, bool, bool)
    def deleteRes(self, no: int, pwd: str, onlyimg: bool, hide: bool):
        """JS: deleteRes(no, pwd, img, hide) → 記事削除"""
        self.delete_res_requested.emit(no, pwd, onlyimg, hide)

    @Slot(int)
    def openGalleryImg(self, idx: int):
        self.gallery_img_requested.emit(idx)

    @Slot(str, 'QVariantList')
    def saveSelectedImages(self, folder: str, urls):
        """JS: 画像モードで選択した画像の一括保存 (保存先フォルダ, 画像URL配列)"""
        self.save_selected_images_requested.emit(folder, list(urls or []))

    @Slot(str, 'QVariantList')
    def browseSaveSelected(self, folder: str, urls):
        """JS: 一括保存の「…」→ フォルダ選択ダイアログで保存先を指定"""
        self.browse_save_selected_requested.emit(folder, list(urls or []))

    @Slot(str, 'QVariantList')
    def subfolderSaveMenu(self, folder: str, urls):
        """JS: 一括保存の「▼」→ サブフォルダ選択メニューを表示"""
        self.subfolder_save_requested.emit(folder, list(urls or []))

    @Slot(bool)
    def setGalSaveClose(self, on: bool):
        """JS: 一括保存の「保存後に閉じる」チェック変更"""
        self.gal_save_close_changed.emit(bool(on))

    @Slot(str)
    def playVideo(self, url: str):
        """JS からネイティブ動画再生を要求"""
        self.play_video_requested.emit(url)

    @Slot(str)
    def ulVideoThumb(self, url: str):
        """JS: あぷの動画の「▶」の絵が見えた → サムネを作ってほしい"""
        self.ul_video_thumb_requested.emit(url)

    @Slot(str)
    def animCheck(self, url: str):
        """JS: スレの PNG・WebP のサムネが見えた → 元の画像が動く画像か調べてほしい"""
        if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
            self.anim_check_requested.emit(url)

    @Slot(str)
    def animFile(self, url: str):
        """JS: 動く画像の元の画像を、手元の控え（data/img）から出したい → 無ければ取り込んでほしい"""
        if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
            self.anim_file_requested.emit(url)

    @Slot(str)
    def aiSummary(self, act: str):
        """JS: AI要約の欄のリンク（更新・AIに聞く・隠す・もう一度・閉じる）"""
        if act in ("update", "ask", "hide", "retry", "close"):
            self.ai_summary_requested.emit(act)

    @Slot(str)
    def quoteText(self, text: str):
        """テキスト選択 → 引用として返信ウィンドウに渡す"""
        self.quote_text_requested.emit(text)

    @Slot(str)
    def ngText(self, text: str):
        """テキスト選択 → NGワード追加ダイアログを開く"""
        self.ng_text_requested.emit(text)

    @Slot(str)
    def extractText(self, text: str):
        """テキスト選択 → ステータスバーの抽出テキストボックスに転送"""
        self.extract_text_requested.emit(text)

    @Slot()
    def clearExtract(self):
        """抽出ポップアップの×ボタン → ツールバーの抽出フィールドをクリア"""
        self.extract_clear_requested.emit()

    @Slot(str)
    def copyText(self, text: str):
        """テキスト選択 → クリップボードにコピー"""
        self.copy_text_requested.emit(text)

    @Slot(str)
    def ngImage(self, url: str):
        """画像右クリック → NG画像として登録 (img_url)"""
        self.ng_image_requested.emit(url)

    @Slot(str, str)
    def refetchImage(self, url: str, shown: str = ""):
        """画像右クリック → この画像を取り直す。

        通信が途中で切れて欠けた絵が手元に残ってしまった時のための入口。
        本画像URLと、今そこに出ている src の両方を渡す（サムネが欠けている
        ことも、開いた先の本画像が欠けていることもあるため）。"""
        self.image_refetch_requested.emit(url, shown)

    @Slot(str)
    def openUrlExternal(self, url: str):
        """外部ブラウザで直接開く"""
        self.url_open_external_requested.emit(url)

    @Slot()
    def scrollBottom(self):
        """スクロール末尾5回検知 → 更新トリガー"""
        self.scroll_bottom_reached.emit()

    @Slot()
    def scrollTop(self):
        """スクロール先頭検知 → 更新トリガー"""
        self.scroll_top_reached.emit()

    @Slot(int)
    def scrollCountUpdate(self, remaining: int):
        """末尾スクロールの残り回数通知 (0=リセット)"""
        self.scroll_count_updated.emit(remaining)

    @Slot(bool)
    def notifyUnread(self, has_unread: bool):
        """new-res（赤帯）が1件以上あるかどうかを通知"""
        self.unread_state_changed.emit(has_unread)

    @Slot()
    def bottomSeen(self):
        """スレ末尾まで表示した → 既読数を同期（カタログ+Nのリセット等）"""
        self.bottom_seen.emit()


class CatalogBridge(QObject):
    """カタログビューの JS → Python コールバック"""

    thread_open_requested    = Signal(str)   # スレッド URL
    thread_bg_open_requested = Signal(str)   # バックグラウンドで開く
    thread_open_at_requested    = Signal(str, int)  # スレURL + 見せたいレスNo
    thread_bg_open_at_requested = Signal(str, int)  # 同上（バックグラウンド）
    url_open_requested       = Signal(str)   # 外部ブラウザ
    copy_to_clipboard_requested = Signal(str)  # クリップボードコピー
    add_thread_ng_requested  = Signal(str)   # スレッドURLをNGに追加
    catalog_del_requested    = Signal(str)   # 削除依頼(del) → スレッドURL
    # 削除依頼(del) をレス単位でも出せるようにしたもの。
    # (スレURL, 対象No, "thread" or "res")。ふたばの del.php はどちらも
    # 「番号」を送るだけで、スレ番号を送ればスレごとの依頼になる。
    res_del_requested        = Signal(str, int, str)
    catalog_ng_image_requested = Signal(str, str)  # スレ画NG登録 (スレURL, サムネURL)
    catalog_ng_word_requested  = Signal(str, str)  # スレ文からNGワード登録 (スレURL, 本文)
    scroll_bottom_reached    = Signal()      # スクロール末尾 → 更新トリガー
    scroll_top_reached       = Signal()      # スクロール先頭 → 更新トリガー
    cat_hover_enter          = Signal(str, str, str)  # (url, thumb_url, comment)
    cat_hover_leave          = Signal()
    mouse_gesture            = Signal(str)   # マウスジェスチャー（方向列）
    jump_to_res_requested    = Signal(int)   # 画像/引用モード→返信モードで該当レスへ
    anim_file_requested      = Signal(str)   # 動く GIF の元の画像を手元の控えに置いてほしい（_anPre）

    def __init__(self, parent=None):
        super().__init__(parent)

    @Slot(str)
    def animFile(self, url: str):
        """JS: 動く画像の元の画像を、手元の控え（data/img）から出したい → 無ければ取り込んでほしい"""
        if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
            self.anim_file_requested.emit(url)

    @Slot(str)
    def openThread(self, url: str):
        self.thread_open_requested.emit(url)

    @Slot(str)
    def openThreadBg(self, url: str):
        self.thread_bg_open_requested.emit(url)

    @Slot(str, int)
    def openThreadAt(self, url: str, no: int):
        """スレを開いて、指定のレスまでスクロールして見せる（検索結果から）"""
        self.thread_open_at_requested.emit(url, int(no))

    @Slot(str, int)
    def openThreadAtBg(self, url: str, no: int):
        self.thread_bg_open_at_requested.emit(url, int(no))

    @Slot(str)
    def openUrl(self, url: str):
        self.url_open_requested.emit(url)

    @Slot(str)
    def copyToClipboard(self, text: str):
        self.copy_to_clipboard_requested.emit(text)

    @Slot(str)
    def addThreadNg(self, url: str):
        self.add_thread_ng_requested.emit(url)

    @Slot(str)
    def catalogDel(self, url: str):
        self.catalog_del_requested.emit(url)

    @Slot(str, int, str)
    def delRes(self, url: str, no: int, kind: str):
        """JS: delRes(スレURL, 対象No, kind) → 削除依頼（レス単位／スレ単位）"""
        self.res_del_requested.emit(url, int(no or 0), kind or "res")

    @Slot(str, str)
    def catalogNgImage(self, thread_url: str, thumb_url: str):
        """カタログのスレ画をNG登録する（スレURL・サムネURL）"""
        self.catalog_ng_image_requested.emit(thread_url, thumb_url)

    @Slot(str, str)
    def catalogNgWord(self, thread_url: str, text: str):
        """カタログのスレ文からNGワードを登録する（スレURL・件名/本文）"""
        self.catalog_ng_word_requested.emit(thread_url, text)

    @Slot()
    def scrollBottom(self):
        """スクロール末尾5回検知 → 更新トリガー"""
        self.scroll_bottom_reached.emit()

    @Slot()
    def scrollTop(self):
        """スクロール先頭検知 → 更新トリガー"""
        self.scroll_top_reached.emit()

    @Slot(str)
    def mouseGesture(self, seq: str):
        """マウスジェスチャー成立（右ドラッグの方向列）"""
        self.mouse_gesture.emit(seq)

    @Slot(int)
    def jumpToRes(self, no: int):
        """画像/引用モードから、その画像のレスへ移動する"""
        self.jump_to_res_requested.emit(int(no))


    @Slot(str, str, str)
    def catHoverEnter(self, url: str, thumb_url: str, comment: str):
        """カタログエントリにマウスオーバー"""
        self.cat_hover_enter.emit(url, thumb_url, comment)

    @Slot()
    def catHoverLeave(self):
        """カタログエントリからマウスアウト"""
        self.cat_hover_leave.emit()
