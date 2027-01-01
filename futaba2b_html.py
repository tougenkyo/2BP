"""
futaba2b_html.py ─ スレッド/カタログを HTML 文字列に変換する
PySide6 + QtWebEngine 方式で使用する。
"""
from __future__ import annotations
import html as _html
import re
import urllib.parse
import datetime as _dt
import warnings
from pathlib import Path
from typing import TYPE_CHECKING

# レス本文が ">>1782546435472.jpg" 等のファイル名風だけの場合、BeautifulSoup が
# 「HTMLよりファイル名に見える」と推測して MarkupResemblesLocatorWarning を出す。
# パース自体は正常で実害が無いため抑止する（ログ汚染防止）。
try:
    from bs4 import MarkupResemblesLocatorWarning as _MRLW
    warnings.filterwarnings("ignore", category=_MRLW)
except Exception:
    pass

if TYPE_CHECKING:
    from futaba2b_models import ResData, ThreadData, CatalogEntry

# ══════════════════════════════════════════════════════════════════════════════
# CSS / JS テンプレート
# ══════════════════════════════════════════════════════════════════════════════

THREAD_CSS = """
/* ─ CSS変数 (テーマ差し替え可) ─ */
:root {
  --body-bg:            #FFFFEE;
  --body-fg:            #7B0004;
  --op-bg:              #FFFFEE;
  --reply-bg:           #F0E0D6;
  --new-res-border:     #cc1105;
  --new-res-soft:       #e8a0a8;   /* 新着の目印「控えめ」用の淡い色 */
  --self-res-border:    #1a6fd4;
  --to-self-res-border: #e08a00;
  --divider-fg:         #cc1105;
  --divider-bg:         #fff0f0;
  --link-color:         #0000EE;
  --link-hover:         #DD0000;
  --quote-color:        #789922;
  --name-color:         #117743;
  --subject-color:      #cc1105;
  --date-color:         #800000;
  --no-color:           #800000;
  --no-hover:           #DD0000;
  --sod-color:          #800000;
  --footer-color:       #888888;
  --footer-border:      #dddddd;
  --thumb-border:       #aaaaaa;
  --thumb-hover-border: #800000;
  --expiry-color:       #cc0000;
  --expiry-bg:          #fff8f8;
  --del-reason-color:   #cc1105;
  --del-content-color:  #800000;
  --comment-color:      #7B0004;
  --id-popup-bg:        #FFFFEE;
  --id-popup-border:    #800000;
}

* { box-sizing: border-box; margin: 0; padding: 0; }
body {
    background: var(--body-bg);
    font-family: "MS PGothic", "ＭＳ Ｐゴシック", sans-serif;
    color: var(--body-fg);
    padding: 4px;
}

/* ─ OP ─ */
.res.op {
    background: var(--op-bg);
    position: relative;
    padding: 6px 8px 4px 8px;
    margin: 0 0 4px 16px;
}
/* OP サムネイル: 左フロート → OP div 外に逃がして返信が隣に並ぶ */
.res.op .thumb {
    float: left;
    margin-right: 24px;
    margin-bottom: 12px;
}
/* OP テキスト列: BFC + fit-content → フロートを避け幅をコンテンツに合わせる
   これにより footer の text-align:right がテキスト列の右端に収まる */
.op-text {
    display: flow-root;     /* BFC: フロートを回避して右側に収まる（overflowクリップなし） */
    width: fit-content;     /* テキスト列の幅をコンテンツ幅に制限 */
    min-width: 200px;
}

/* ─ 新着レス ─ */
.res.reply.new-res  { border-left: 3px solid var(--new-res-border); }
/* ─ 自分のレス ─ */
.res.reply.self-res { border-left: 3px solid var(--self-res-border); }
/* 自分のレスへの返信（自分のレス自身の青帯が優先） */
.res.reply.to-self-res:not(.self-res) {
    border-left: 3px solid var(--to-self-res-border);
}
/* ─ 新着仕切り線 ─ */
.new-res-divider {
    clear: both;
    margin: 4px 0 2px 0;
    padding: 2px 0;
    text-align: center;
    font-size: 8pt;
    color: var(--divider-fg);
    border-top: 1px solid var(--divider-fg);
    border-bottom: 1px solid var(--divider-fg);
    background: var(--divider-bg);
    user-select: none;
}
/* op-text内末尾（画像右コンテンツの下）ではclearなし・幅いっぱい */
.op-text .new-res-divider {
    clear: none;
    display: block;
    width: 100%;
    margin: 6px 0 0 0;
}
/* ─ 新着の目印: 控えめ（塗りをやめて細い線と淡い色だけにする）─
   レス左の帯は太さを変えず色だけ淡くする（太さを変えると新着になった
   瞬間に本文の位置がずれる）。 */
/* 自分への返信(to-self-res)は除く。除かないと、新着の間だけ返信の橙帯が消され、
   次の更新で新着でなくなってから出る（要望4043） */
body.nr-plain .res.reply.new-res:not(.to-self-res) { border-left-color: var(--new-res-soft); }
body.nr-plain .new-res-divider {
    border-top: 1px dashed var(--new-res-soft);
    border-bottom: none;
    background: transparent;
    color: var(--new-res-soft);
    font-size: 7.5pt;
    padding: 1px 0;
    margin: 3px 0 1px 0;
}
/* ─ 新着の目印: 表示しない ─ */
body.nr-off .res.reply.new-res:not(.to-self-res) { border-left: none; }
body.nr-off .new-res-divider   { display: none; }

/* ─ 表示モード (一覧/画像/引用) ─ */
[data-mode="image"] .res:not(.has-img) { display: none !important; }
[data-mode="image"] .res.op            { display: block !important; }
[data-mode="quote"] .res:not(.has-qt)  { display: none !important; }
[data-mode="quote"] .res.op            { display: block !important; }

/* ─ 削除レスは初期非表示 ─ */
.res.reply.deleted { display: none; }
body.show-deleted .res.reply.deleted { display: block; }

/* ─ レス: BFC + fit-content でフロートを回避して隣に並ぶ ─ */
.res.reply {
    overflow: hidden;
    background: var(--reply-bg);
    width: fit-content;
    min-width: 260px;
    max-width: 100%;
    padding: 3px 10px 3px 20px;
    margin: 1px 0 3px 0;
}
/* コメントを「無念 Name」の間くらいにインデント */
.res.reply .content { padding-left: 15px; }
/* スレ末尾でフロートをクリア */
.thread-end { clear: both; height: 4px; }

/* ─ ファイル情報 ─ */
.file-info { font-size: 11pt; margin-bottom: 4px; }
.file-info a { color: var(--link-color); text-decoration: none; }
a.fi-inline { font-size: 11pt; color: var(--link-color); text-decoration: none; margin: 0 6px; }
a.fi-inline:hover { text-decoration: underline; color: var(--link-hover); }
.file-info a:hover { text-decoration: underline; color: var(--link-hover); }
/* 返信レスのファイル情報行（ヘッダー下に独立表示） */
.fi-sub { font-size: 11pt; margin: 0 0 0 15px; }
.fi-sub a { color: var(--link-color); text-decoration: none; }
.fi-sub a:hover { text-decoration: underline; color: var(--link-hover); }

/* ─ ヘッダー行 ─ */
.header {
    display: flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 0 2px;
    margin-bottom: -3px;
}
.rsc    { color: var(--no-color); font-size: 11pt; margin-left: 3px; margin-right: 0px; min-width: 18px; text-align: left; }
/* ▼ 被引用インジケータ / … 被引用なし: レス枠の左外側に配置（位置は連番の左側のまま） */
.quote-ind {
    color: var(--no-color);
    font-size: 11pt;
    cursor: pointer;
    margin-right: 0px;
    flex-shrink: 0;
}
.quote-ind:hover { color: var(--no-hover); }
.quote-ind.no-quote { cursor: default; opacity: 0.4; }
.quote-ind.no-quote:hover { color: var(--no-color); }
/* ▼の右に出す被引用件数。色は親(.quote-ind)から継承するのでホバーも一緒に変わる。
   pointer-events:none にして、数字の上でもクリック/ホバーは親の▼が受ける */
.quote-ind-count {
    font-size: 8pt;
    margin-left: 1px;
    vertical-align: 1px;
    pointer-events: none;
}
/* サブジェクト: style4.css .csb と同一 */
.csb    { color: var(--subject-color); font-weight: bold; margin: 0 0px; }
/* "Name" テキスト: body text color に合わせる */
.csb-nm { color: var(--no-color); margin: 0 2px; }
/* 名前: style4.css .cnm と同一 (緑太字) */
.nm     { color: var(--name-color); font-weight: bold; margin: 0 5px; }
a.nm    { color: var(--name-color); font-weight: bold; margin: 0 5px; text-decoration: none; }
a.nm:hover { text-decoration: underline; }
.trip   { color: var(--name-color); }
/* メアドバッジ: [sage] / [email内容] */
.email-badge { color: var(--name-color); font-size: 9pt; margin: 0 2px; }
/* 日時: body text color に合わせる */
.dt     { color: var(--date-color); margin: 0 5px; }
/* No.: body text color + underline (style4.css .cno 準拠) */
.no     { color: var(--no-color); text-decoration: underline; cursor: pointer; margin: 0 5px; }
.no:hover { color: var(--no-hover); }
.del    { color: var(--no-color); text-decoration: underline;
          cursor: pointer; margin: 0 3px; }
.del:hover { color: var(--no-hover); }
.sod    { color: var(--sod-color); background: transparent; border: none;
          font-size: 100%; cursor: pointer; padding: 0 8px; margin: 0 8px; font-family: inherit; white-space: nowrap; }
.sod:hover { text-decoration: underline; }
.expiry { color: var(--expiry-color); font-size: small; margin-left: 4px; }
.expiry-banner {
    color: var(--expiry-color); font-weight: bold; text-align: center;
    padding: 6px 12px; margin: 8px 4px 2px;
    border: 1px solid var(--expiry-color); border-radius: 3px;
    background: var(--expiry-bg); font-size: 9pt;
}

/* ─ コンテンツ ─ */
.content {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    margin: 2px 0 3px 0;
}
/* flexレイアウト(.content)内でコメントに押されてサムネが実寸より
   縮小されないようにする（ふたば本家と同様、サムネは常に実寸表示） */
.thumb { flex-shrink: 0; }
.thumb img {
    cursor: pointer;
    display: block;
    border: 0px solid var(--thumb-border);
    max-width: 100%;
    height: auto;
}
.thumb img:hover { border-color: var(--thumb-hover-border); }
/* ─ 動画サムネイル: インライン再生 ─ */
.thumb video {
    display: block;
    border: 1px solid var(--thumb-border);
    max-width: 300px;
    max-height: 200px;
    background: #000;
}
.thumb video:hover { border-color: var(--thumb-hover-border); }
/* OP サムネのスタイルは thumb img / video で共有 */
.comment {
    font-size: medium;
    margin: 10px 0px 0px 10px;
    white-space: pre-wrap;
    word-break: break-all;
    line-height: 1.1;
    color: var(--comment-color);
}
.comment .qt  { color: var(--quote-color); cursor: pointer; }
.comment .qt a { color: var(--quote-color); text-decoration: none; }
.comment .qt a:hover { color: var(--quote-color); text-decoration: none; }
/* ─ スレ画/スレあき: ホバーでOP(0レス目)ポップアップ ─ */
/* 文字色は本文のまま（色を変えると引用語と紛らわしいため）。下線のみで示す。 */
.comment .op-ref { cursor: pointer;
                   border-bottom: 1px dotted var(--quote-color); }
.comment .del { color: #FF0000; }
/* ─ 削除レスの削除理由ラベル ─ */
.del-reason { color: var(--del-reason-color); font-size: 8pt; font-style: italic; }
.del-content { color: var(--del-content-color); font-size: 8pt; margin-top: 2px; white-space: pre-wrap; }
/* 削除レスの引用行（▼の集計用に span.qt にしてある）。色は削除レスの本文のまま */
.comment .del-content .qt { color: inherit; }
.del-imgnote { color: var(--del-content-color); font-size: 8pt; opacity: 0.8; margin-top: 2px; }
.comment a    { color: var(--link-color); }
.comment a:hover { color: var(--link-hover); text-decoration: underline; }
.yt-thumb {
    max-width: 320px; max-height: 180px; display: block;
    margin: 4px 0; cursor: pointer; border: 1px solid var(--thumb-border);
}
.yt-thumb:hover { border-color: var(--subject-color); }
.ul-link { color: var(--link-color); text-decoration: underline; font-weight: bold; }
.ul-link:hover { color: var(--subject-color); }
/* うｐロダ直リン画像サムネイル */
.ul-img-wrap { display: inline-block; vertical-align: top; margin: 2px 4px; }
.ul-fname    { display: block; font-size: 8pt; color: var(--link-color);
               word-break: break-all; max-width: 200px; margin-bottom: 2px; }
.ul-thumb    { display: block; max-width: 200px; max-height: 160px;
               border: 1px solid #888; cursor: pointer; }
.ul-thumb:hover { opacity: 0.85; }
/* うｐろだ動画のサムネ。画像と同じ枠に▶を重ねる */
.ul-video    { position: relative; display: inline-block; }
.ul-video .play-btn { width: 48px; height: 48px; font-size: 26px; padding-left: 4px; }
.ul-video:hover .play-btn { background: rgba(0, 0, 0, 0.65); }
/* mp4等の「▶＋拡張子」の絵は寸法を持たないので、ここで大きさを決める */
.ul-thumb.gv-ph { width: 120px; height: 108px; }

/* ─ フッター ─ */
.footer {
    text-align: right; font-size: 9pt; color: var(--footer-color);
    margin: 0px 0px 5px 10px;
}
.footer a { color: var(--footer-color); text-decoration: underline; cursor: pointer; }
.footer a:hover { color: var(--link-hover); }
.footer a.ng { color: var(--no-color); }
.footer a.ng:hover { color: var(--no-hover); }

/* ─ ID ホバーポップアップ ─ */
.id-popup {
    display: none;
    position: fixed;
    background: var(--id-popup-bg);
    border: 1px solid var(--id-popup-border);
    padding: 4px 8px;
    max-width: 420px;
    max-height: 320px;
    overflow-y: auto;
    z-index: 9999;
    box-shadow: 2px 2px 6px rgba(0,0,0,0.4);
    font-size: 8pt;
}
.id-popup-hdr {
    font-weight: bold; color: var(--id-popup-border);
    border-bottom: 1px solid #c8a890; margin-bottom: 3px; padding-bottom: 2px;
}
.id-popup-item {
    color: var(--body-fg); padding: 2px 0;
    border-bottom: 1px dashed var(--footer-border);
    white-space: pre-wrap; word-break: break-all;
}
.id-popup-item:last-child { border-bottom: none; }

/* ─ 動画サムネイル: クリックで再生 ─ */
.video-thumb { position: relative; display: inline-block; cursor: pointer; }
.play-btn {
    position: absolute; top: 50%; left: 50%;
    transform: translate(-50%, -50%);
    width: 80px; height: 80px;
    border-radius: 50%;
    background: rgba(0, 0, 0, 0.5);
    display: flex; align-items: center; justify-content: center;
    box-sizing: border-box; padding-left: 6px;
    color: #fff; font-size: 42px; line-height: 1;
    pointer-events: none;
}
.video-thumb:hover img { border-color: var(--thumb-hover-border); }
.video-thumb:hover .play-btn {
    background: rgba(0, 0, 0, 0.65);
    color: var(--reply-bg);
}
/* ─ レス抽出パネル ─ */
.extract-panel {
    display: none;
    position: fixed;
    top: 10px; right: 10px;
    width: 520px;
    max-height: 80vh;
    overflow-y: auto;
    background: var(--id-popup-bg);
    border: 2px solid var(--id-popup-border);
    z-index: 8888;
    box-shadow: 4px 4px 10px rgba(0,0,0,0.5);
}
.extract-header {
    background: #E04000;
    color: white;
    padding: 4px 8px;
    font-weight: bold;
    display: flex;
    justify-content: space-between;
    align-items: center;
    position: sticky; top: 0;
}
.extract-header button {
    background: transparent; border: 1px solid white;
    color: white; cursor: pointer; padding: 0 6px; font-size: 12pt;
}
/* ─ ID ─ */
/* ID表示 ───────────────────────────────────────────────────────────────── */
/* デフォルト: グレー（IDが出るはずのないスレで出ている場合） */
.post-id            { cursor: pointer; margin: 0 3px; }
.post-id:hover      { text-decoration: underline; color: var(--no-hover); }
/* 「id表示」メール欄のスレ: ボディと同じ色（CSS変数で上書き可） */
body.id-board .post-id   { color: var(--id-normal-color, #444); }
/* OP にIDがないのにIDが出ているスレ: 赤太字 */
body.op-no-id .post-id   { color: #cc0000; font-weight: bold; }
/* ID件数バッジ */
.post-id-prefix { }                                   /* "ID:" 部分 */
.post-id-value  { }                                   /* "AABBCCDD" 部分 */
.post-id-count  { color: var(--footer-color); font-size: 8pt; }     /* "[54]" 部分 */
/* ID出現回数が閾値以上のレス: ID全体を赤太字（[N]含む）。既存のIDボードCSSを上書き */
.post-id.post-id-warn,
body.id-board .post-id.post-id-warn,
body.op-no-id .post-id.post-id-warn {
    color: var(--id-warn-color, #ff0000) !important;
    font-weight: bold;
}
.post-id.post-id-warn .post-id-count { color: var(--id-warn-color, #ff0000); }

/* ─ NGレス（非表示） ─ */
.res.ng-hidden {
    display: none !important;
}
/* ─ NGレス（NGと分かる1行だけ出す設定・ng_thread_mark）─ */
.res.ng-mark { opacity: 0.6; }
.res.ng-mark:hover { opacity: 0.9; }
.res.ng-mark .del-reason { font-size: 9pt; }
.res.ng-mark .ng-open { font-size: 9pt; margin-left: 6px; color: var(--link-color, #0000EE); }
/* ─ NGレス（NGワード/NG画像）: 表示された時に左へ緑の帯 ─ */
.res.ng-band {
    border-left: 4px solid #1f9d1f;
    padding-left: 5px;
}
/* ─ del（削除依頼/記事削除）済みレスの目印 ─ */
.del-done {
    color: #cc1105;
    font-weight: bold;
    font-size: 8pt;
    margin-left: 4px;
}
/* ─ NGレス（折りたたみ表示） ─ */
.res.ng-collapsed .content,
.res.ng-collapsed .footer,
.res.ng-collapsed .file-info {
    display: none;
}
.res.ng-collapsed .header::after {
    content: " [NG]";
    color: #aaa;
    font-size: 8pt;
}
.res.ng-collapsed .header {
    cursor: pointer;
    opacity: 0.5;
}
/* ─ NG画像（半透明表示 + クリックで展開） ─ */
.res.ng-image .thumb img {
    opacity: 0.05;
    filter: blur(4px);
    cursor: pointer;
    transition: opacity 0.2s, filter 0.2s;
}
.res.ng-image .thumb img:hover {
    opacity: 0.3;
}
.res.ng-image.ng-image-revealed .thumb img {
    opacity: 1 !important;
    filter: none !important;
}
/* ─ NG画像か調べている間の新着の画像 ─
   調べ終わると外す。取れない・遅い時も4秒で必ず出す（JSに頼らない） */
.res.ng-wait .thumb img {
    visibility: hidden;
    animation: _ngwait 0s linear 4s forwards;
}
@keyframes _ngwait { to { visibility: visible; } }
/* ─ 逆NG画像（ピックアップ）: 隠さず目立たせる ─
   カタログの逆NGエントリ(.entry.reverse-ng)と同じ紫系で揃える。
   ぼかしの対象からも外す（拾いたい画像を伏せないため）。 */
.res.rev-ng-image {
    border-left: 4px solid #9B59B6;
    background: rgba(155, 89, 182, 0.08);
}
.res.rev-ng-image .thumb img {
    outline: 2px solid #9B59B6;
    outline-offset: 1px;
    opacity: 1 !important;
    filter: none !important;
}
/* ─ サムネのぼかし（グロ画像対策・body.blur-res / body.blur-ul で有効） ─
   ふたばの添付画像（手書き投稿もこれ）とうｐろだの直リン画像、画像モードの
   グリッドをまとめて伏せる。手書きかどうかはHTML上で判別できないため、
   出所で分けずに全部伏せてクリックで1枚ずつ出す方式にしている。
   NG画像と違い hover では出さない（クリックしに行くだけで見えてしまうため）。*/
/* ぼかしの強さ（板設定の 弱/中/強）。表示中のモードの分だけ body に付く。
   値を変数にしてあるので、セレクタを並べ直さずに強さだけ差し替えられる。
   濃さ（--blur-o / --blur-oh）はモード共通。 */
body             { --blur-o: 0.4;  --blur-oh: 0.65; --blur-f: blur(5px) grayscale(0.3); }
body.blur-weak   { --blur-o: 0.55; --blur-oh: 0.8;  }
body.blur-mid    { --blur-o: 0.4;  --blur-oh: 0.65; }
body.blur-strong { --blur-o: 0.3;  --blur-oh: 0.5;  }
/* ぼかし具合はモードごとに変える。サムネの大きさが違い、小さいものは弱い
   ぼかしでも中身が分からなくなるため（実際に表示して決めた値）。 */
/* レス（返信モード）: サムネが大きいので強めに */
body.m-reply.blur-weak   { --blur-f: blur(3px)  grayscale(0);   }
body.m-reply.blur-mid    { --blur-f: blur(5px)  grayscale(0.3); }
body.m-reply.blur-strong { --blur-f: blur(12px) grayscale(0.6); }
/* 引用モード: ツリー行のサムネは小さい（高さ60pxまで）ので控えめに */
body.m-quote.blur-weak   { --blur-f: blur(1px)  grayscale(0);   }
body.m-quote.blur-mid    { --blur-f: blur(3px)  grayscale(0);   }
body.m-quote.blur-strong { --blur-f: blur(5px)  grayscale(0.5); }
/* 画像モード: グリッドのセルも小さい（80px）ので引用モードと同じ */
body.m-image.blur-weak   { --blur-f: blur(1px)  grayscale(0);   }
body.m-image.blur-mid    { --blur-f: blur(3px)  grayscale(0);   }
body.m-image.blur-strong { --blur-f: blur(5px)  grayscale(0.5); }
/* ホバーで出るレスのポップアップ(._rp)は、表示中のモードではなく返信モードの
   設定に従う（中身はレスそのものなので、どのモードから開いても同じ見え方に
   なるようにする）。body には返信モードの分も rp-* として付けてある。
   値はレス（返信モード）と同じ。 */
body.rp-weak   ._rp { --blur-o: 0.55; --blur-f: blur(3px)  grayscale(0);   --blur-oh: 0.8;  }
body.rp-mid    ._rp { --blur-o: 0.4;  --blur-f: blur(5px)  grayscale(0.3); --blur-oh: 0.65; }
body.rp-strong ._rp { --blur-o: 0.3;  --blur-f: blur(12px) grayscale(0.6); --blur-oh: 0.5;  }
/* スレ内に貼られた画像（ふたばの添付・手書き投稿もここ）。スレ画(OP)は除く。
   :not(._rp *) でポップアップの中身を外す（そちらは下の rp-* 側で扱う） */
body.blur-res .res:not(.op) .thumb img:not(.thumb-shown):not(._rp *),
body.blur-res .res:not(.op) .video-thumb img:not(.thumb-shown):not(._rp *),
body.blur-res .gi:not(.gi-op):not(.gi-ul) .gt img:not(.thumb-shown),
/* 引用モードのツリー行のサムネ（.res ではなく img.qt-thumb 単独）。スレ画は除く */
body.blur-res img.qt-thumb:not(.qt-thumb-op):not(.thumb-shown),
/* うｐろだの直リン画像（別設定）。動画は <video> の1コマ目なので一緒に伏せる */
body.blur-ul .ul-thumb:not(.thumb-shown):not(._rp *),
body.blur-ul .gi.gi-ul .gt img:not(.thumb-shown),
body.blur-ul .gi.gi-ul .gt video:not(.thumb-shown) {
    /* 消してしまうとクリック先が分からないので「ぼんやり見えている」状態にする。
       中身が読み取れないのは主に blur で担保し、彩度落としは強い段階で足す
       （グロ画像の判別は色＝赤に大きく依るため、強では効かせる）。
       板設定の 弱/中/強 で足りない時は user.css で変数を書き換える。
       上と同じ「モード＋強さ」の2クラスで書けば後勝ちで上書きできる:
         body.m-image.blur-mid { --blur-f: blur(8px) grayscale(1); --blur-o: .2; }
       モードだけ（body.m-image）だと上のモード別指定に負けるので注意。 */
    opacity: var(--blur-o);
    filter: var(--blur-f);
    cursor: pointer;
    transition: opacity 0.15s, filter 0.15s;
}
/* ホバーで少し濃くする。ぼかしと彩度落としは維持するので中身は出ない。
   クリックできる場所だと分かるようにするためだけの変化。 */
body.blur-res .res:not(.op) .thumb img:not(.thumb-shown):not(._rp *):hover,
body.blur-res .res:not(.op) .video-thumb img:not(.thumb-shown):not(._rp *):hover,
body.blur-res .gi:not(.gi-op):not(.gi-ul) .gt img:not(.thumb-shown):hover,
body.blur-res img.qt-thumb:not(.qt-thumb-op):not(.thumb-shown):hover,
body.blur-ul .ul-thumb:not(.thumb-shown):not(._rp *):hover,
body.blur-ul .gi.gi-ul .gt img:not(.thumb-shown):hover,
body.blur-ul .gi.gi-ul .gt video:not(.thumb-shown):hover {
    opacity: var(--blur-oh);
}
/* ポップアップの中身（返信モードの設定で伏せる） */
body.rp-res ._rp .res:not(.op) .thumb img:not(.thumb-shown),
body.rp-res ._rp .res:not(.op) .video-thumb img:not(.thumb-shown),
body.rp-ul  ._rp .ul-thumb:not(.thumb-shown) {
    opacity: var(--blur-o);
    filter: var(--blur-f);
    cursor: pointer;
    transition: opacity 0.15s, filter 0.15s;
}
body.rp-res ._rp .res:not(.op) .thumb img:not(.thumb-shown):hover,
body.rp-res ._rp .res:not(.op) .video-thumb img:not(.thumb-shown):hover,
body.rp-ul  ._rp .ul-thumb:not(.thumb-shown):hover {
    opacity: var(--blur-oh);
}
/* スレ画（OPの添付画像）はぼかさない。カタログで既に見えているものであり、
   グロ貼りは返信で起きるため。OP本文中のうｐろだ直リンは対象のまま
   （外部の任意画像なので中身が読めない点は変わらない）。 */
/* ─ 抽出（スレ内絞り込み）で非表示にするレス ─ */
.res._ext_hide { display: none !important; }
.page-footer {
    font-size: 8pt; color: var(--footer-color); padding: 4px 8px;
    width: 100%; margin-top: 4px;
    text-align: right;
}
"""

CATALOG_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
    background: #FFFFEE;
    font-family: "MS PGothic", "ＭＳ Ｐゴシック", sans-serif;
    font-size: 8pt;
    padding: 4px;
}
#grid {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 3px;
    width: 100%;
}
.entry {
    display: inline-flex; flex-direction: column;
    border: 1px solid #800000; overflow: hidden;
    background: #FFF; cursor: pointer;
    width: var(--cell-w, 84px); vertical-align: top;
    flex-shrink: 0;
}
.entry:hover { border-color: #DD0000; box-shadow: 1px 1px 3px #aaa; }
/* 文字位置=右: 画像を左・文字を右に並べる。サムネの大きさは変えず、
   セルの幅を文字ぶん広げる（--cell-w は画像幅+文字幅で作ってある） */
body.cat-text-right .entry { flex-direction: row; align-items: stretch; }
body.cat-text-right .entry-img {
    flex: 0 0 var(--thumb-w, 84px); width: var(--thumb-w, 84px);
}
body.cat-text-right .entry-img img {
    max-width: calc(var(--thumb-w, 84px) - 4px);
    max-height: calc(var(--thumb-w, 84px) - 4px);
}
body.cat-text-right .entry-title {
    flex: 1 1 auto; min-width: 0; text-align: left;
    padding: 2px 3px; overflow: hidden;
}
/* 削除依頼を送信中（ふたばの応答待ち）。受理されたら消え、断られたら元に戻る */
.entry.del-pending { opacity: 0.35; pointer-events: none; }
.entry-img {
    flex: 1; display: flex; align-items: center; justify-content: center;
    overflow: hidden; min-height: 30px; background: #eeeee0;
    position: relative;
}
/* メール欄/IDバッジ（サムネ右上の小アイコン） */
.cat-badge {
    position: absolute; top: 1px; right: 1px;
    font-size: 7pt; font-weight: bold; line-height: 1;
    color: #fff; padding: 1px 2px; border-radius: 2px;
    pointer-events: none; z-index: 2;
}
.cat-badge-g { background: #2E7D32; }   /* 緑: ID表示/IP表示/・3・/他 */
.cat-badge-r { background: #cc1105; }   /* 赤: 非ID表示でID実在 */
/* 落ちたスレバッジ（サムネ左上・赤）※履歴表示のみ */
.cat-badge-dead {
    position: absolute; top: 1px; left: 1px;
    font-size: 7pt; font-weight: bold; line-height: 1;
    color: #fff; background: #cc1105; padding: 1px 2px; border-radius: 2px;
    pointer-events: none; z-index: 2;
}
/* キャッシュ有りバッジ（サムネ左下・緑）※履歴表示のみ
   左下(キャ有)と右下(自書)は横に並ぶため、最小サムネ(56px)でも重ならないよう
   左右のpaddingを1pxに詰めている（他のバッジは2pxのまま） */
.cat-badge-cache {
    position: absolute; bottom: 1px; left: 1px;
    font-size: 7pt; font-weight: bold; line-height: 1;
    color: #fff; background: #2E7D32; padding: 1px 1px; border-radius: 2px;
    pointer-events: none; z-index: 2;
}
/* 隔離バッジ（サムネ右下・オレンジ） */
.cat-badge-quar {
    position: absolute; bottom: 1px; right: 1px; top: auto;
    font-size: 7pt; font-weight: bold; line-height: 1;
    color: #fff; background: #E08000; padding: 1px 2px; border-radius: 2px;
    pointer-events: none; z-index: 2;
}
/* 自分が書き込んだスレのバッジ（サムネ右下・青）※履歴表示のみ。
   履歴表示では隔離バッジを出さないので右下で衝突しない */
.cat-badge-self {
    position: absolute; bottom: 1px; right: 1px; top: auto;
    font-size: 7pt; font-weight: bold; line-height: 1;
    color: #fff; background: #1a6fd4; padding: 1px 1px; border-radius: 2px;
    pointer-events: none; z-index: 3;
}
.entry img {
    display: block;
    max-width: calc(var(--cell-w, 84px) - 4px);
    max-height: calc(var(--cell-w, 84px) - 4px);
}
/* 文字のみスレ（サムネなし） */
.entry.text-only .entry-img::after {
    content: "文";
    font-size: 16pt; color: #bbb; font-weight: bold;
}
.entry-title {
    font-size: 9pt; color: #7B0004; padding: 1px 3px;
    white-space: nowrap; overflow: hidden;
}
.entry-foot {
    display: flex; justify-content: space-between;
    font-size: 9pt; color: #7B0004; font-weight: normal;
    padding: 0 3px 2px; line-height: 1.1;
}
.res-new { color: #cc1105; font-weight: bold; }
/* あいもげ: 動画のスレの印（サイトと同じくサムネの右上）・総合の板のアイコン・レス数の下のタグ */
.cat-badge-video {
    position: absolute; top: 1px; right: 1px; z-index: 2; pointer-events: none;
    background: rgba(0,0,0,.5); border-radius: 3px; padding: 1px 2px; line-height: 0;
}
.cat-badge-video.below { top: 15px; }
.cat-badge-video svg { width: 11px; height: 11px; fill: #fff; display: block; }
.cat-board-icon { width: 14px; height: 14px; object-fit: contain; margin-left: auto; align-self: center; }
.entry-tags {
    display: flex; flex-wrap: wrap; gap: 2px; padding: 0 3px 3px;
    max-height: 2.7em; overflow: hidden;
}
.entry-tags span {
    font-size: 7pt; line-height: 1.25; padding: 0 3px; border-radius: 2px;
    background: rgba(0,0,0,.07); color: #555; white-space: nowrap;
}
body.cat-text-right .entry-tags { display: none; }   /* 文字位置=右は1行に並ぶので出さない */
.entry.red-thread { border: 2px solid #cc1105; }
.entry.red-thread .entry-title { color: #cc1105; font-weight: bold; }
/* 検索セクション: flex と grid 両対応 */
.sec-hdr {
    flex-basis: 100%; width: 100%;
    grid-column: 1 / -1;
    text-align: center;
    color: #00008B; font-size: 9pt; font-weight: bold;
    padding: 3px 6px; background: #F0F0FF;
    border-bottom: 2px solid #0000CC;
    margin-bottom: 2px;
}
.sec-div {
    flex-basis: 100%; width: 100%;
    grid-column: 1 / -1;
    border-top: 2px solid #0000CC;
    margin: 4px 0;
}
/* 隔離スレ セクション見出し（mode=json に無いスレ） */
.sec-hdr.quar-hdr {
    color: #8a4b00; background: #FFF3E0;
    border-bottom: 2px solid #E08000;
}
/* 共通ID(mode=json id) まとめセクション見出し */
.sec-hdr.cid-hdr {
    color: #8b0000; background: #FFEBEE;
    border-bottom: 2px solid #cc1105;
}
/* 自書スレ（履歴表示）まとめセクション見出し。バッジと同じ青系で揃える */
.sec-hdr.self-hdr {
    color: #10457f; background: #E7F0FB;
    border-bottom: 2px solid #1a6fd4;
}
/* NGで隠したスレ まとめセクション見出し（誤爆の確認用） */
.sec-hdr.ng-hdr {
    color: #4a4a4a; background: #EFEFEF;
    border-bottom: 2px solid #888;
}
.entry.ng-hidden-entry { opacity: .72; border: 2px dashed #999; }
.entry-ngnote {
    font-size: 7pt; color: #7a3b3b; line-height: 1.2;
    padding: 0 2px; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap;
}
/* 逆NG（ピックアップ）まとめセクション見出し。エントリと同じ紫系で揃える */
.sec-hdr.rev-hdr {
    color: #6C3483; background: #F4ECF7;
    border-bottom: 2px solid #9B59B6;
}
/* ─ 逆NGエントリハイライト ─ */
.entry.reverse-ng {
    border: 2px solid #9B59B6;
    background: rgba(155, 89, 182, 0.08);
}
.entry.reverse-ng .entry-title { color: #6C3483; font-weight: bold; }
/* ─ 仮赤字（残り10%以下）─ */
.entry.quasi-red-thread {
    border: 2px dashed #cc1105;
}
.entry.quasi-red-thread .entry-title { color: #cc1105; }
.entry.quasi-red-thread .entry-foot  { color: #cc1105; }
/* ─ 既読スレ（1度でも閲覧済み）─ */
.entry.already-read { background: #ffe8f0; }
.page-footer {
    font-size: 8pt; color: #888; padding: 4px 8px;
    width: 100%; margin-top: 4px; text-align: right;
}
"""

# ══════════════════════════════════════════════════════════════════════════════
# JSで作る右クリックメニュー（カタログのスレ・レス内のID・画像）の見た目。
# 以前は生成時にインラインstyleを書いていたため user.css から色を変えられず、
# ここのメニューだけ他と違う見た目のままだった。クラスに逃がしてある。
# スレ・カタログの両方で使うので、両方のCSSへ足す。
# ══════════════════════════════════════════════════════════════════════════════
CTX_MENU_CSS = """
.ctx-menu {
    position: fixed;
    background: #fff;
    color: #000;
    border: 1px solid #999;
    padding: 2px 0;
    box-shadow: 2px 2px 4px rgba(0,0,0,.3);
    font-size: 9pt;
    /* 文字を選択させない。押した位置と離した位置がずれた時にドラッグ扱いに
       なって、項目が反応しなくなるのを防ぐ */
    -webkit-user-select: none;
    user-select: none;
}
.ctx-menu .ctx-item {
    padding: 4px 16px;
    cursor: pointer;
    white-space: nowrap;
}
.ctx-menu .ctx-item:hover { background: #0078d7; color: #fff; }
.ctx-menu .ctx-item.ctx-danger { color: #a00; }
.ctx-menu .ctx-item.ctx-danger:hover { background: #a00; color: #fff; }
.ctx-menu .ctx-sep { border-top: 1px solid #ddd; margin: 2px 0; }
"""

THREAD_CSS  += CTX_MENU_CSS
CATALOG_CSS += CTX_MENU_CSS

ID_POPUP_JS = """
// ── ID ホバーポップアップ ──────────────────────────────────────────────────
// ID引用ポップアップの実体は _inject_popup_js で後付け注入（未注入時のスタブ）
function showIdPopup(id, x, y, fromEl) { /* injected after load */ }
// スレ画/スレあき ホバー → OP(0レス目)ポップアップ（実体は _inject_popup_js で後付け）
function showOpPopup(x, y, fromEl) { /* injected after load */ }
"""

# ── ▼ 被引用インジケータ（スレ本文と、画像ウインドウのレス表示で共有） ──────────
# 各レスの見出しに ▼（そのレスを引用しているレスの数）を付ける。
# WEBCHANNEL_JS の途中につないで使う（スレ本文のページの中身は変わらない）。
QUOTE_IND_JS = """\
/* NGと分かる1行（.res.ng-mark）のレスは、中身を <template class="ng-orig"> にしまっている。
   <template> の中は querySelector に出ないので、引用・被引用の計算ではしまった中身も見る */
function _resAll(el, sel) {
    var a = Array.from(el.querySelectorAll(sel));
    var t = el.querySelector('template.ng-orig');
    if (t && t.content) a = a.concat(Array.from(t.content.querySelectorAll(sel)));
    return a;
}
function _resOne(el, sel) {
    var x = el.querySelector(sel);
    if (x) return x;
    var t = el.querySelector('template.ng-orig');
    return (t && t.content) ? t.content.querySelector(sel) : null;
}
/* ─ ▼ 被引用インジケータ: 引用されたレスの通し番号左に挿入 ─ */
/* 引用マップ構築を関数化（画像モードのギャラリーセルからも再利用するため）。
   quotedBy[no] = [引用者No のリスト] を返す。 */
function _computeQuotedBy() {
    var quotedBy = {};
    // 事前計算: 各resの引用除去済みプレーンテキストとURL/ファイル名集を1回だけ作る。
    // テキスト引用・画像名引用の探索でO(n^2)のDOM深クローン/再クエリを避ける。
    var _allRes = Array.from(document.querySelectorAll('.res'));
    var _info = _allRes.map(function(el) {
        var im = (el.id || '').match(/^r(\\d+)$/);
        var no = im ? parseInt(im[1]) : -1;
        var plain = '';
        var c0 = _resOne(el, '.comment');
        if (c0) {
            var cl = c0.cloneNode(true);
            cl.querySelectorAll('span.qt').forEach(function(s) { s.remove(); });
            plain = (cl.textContent || '').toLowerCase();
        }
        var urls = '';
        _resAll(el, 'a[href], img[src]').forEach(function(a) {
            urls += (a.getAttribute('href') || a.getAttribute('src') || '').toLowerCase() + ' ';
        });
        _resAll(el, '.ul-fname').forEach(function(s) {
            urls += (s.textContent || '').toLowerCase() + ' ';
        });
        return { no: no, plain: plain, urls: urls };
    });
    var _idxByNo = {};
    _info.forEach(function(o, i) { if (o.no >= 0) _idxByNo[o.no] = i; });
    /* スレ内の通し番号（レスの頭の .rsc）→ No.。あいもげの「>>138」は通し番号で引用するので、
       そのNo.のレスが無い小さい数はこれで引用先を決める */
    var _noBySeq = {};
    _allRes.forEach(function(el) {
        var im2 = (el.id || '').match(/^r(\\d+)$/);
        var rs = el.querySelector('.header .rsc');
        if (im2 && rs) {
            var sq = parseInt((rs.textContent || '').trim());
            if (!isNaN(sq) && !(sq in _noBySeq)) _noBySeq[sq] = parseInt(im2[1]);
        }
    });
    /* OP(0レス目)のレス番号。スレ画/スレあき の被引用集計に使う */
    var _opEl = document.querySelector('.res.op');
    var _opNo = _opEl ? parseInt((_opEl.id || '').slice(1)) : -1;
    if (isNaN(_opNo)) _opNo = -1;
    document.querySelectorAll('.res').forEach(function(el) {
        var m = (el.id || '').match(/^r(\\d+)$/);
        if (!m) return;
        var myNo = parseInt(m[1]);
        /* スレ画/スレあき → OP を引用扱い（OP自身は除く） */
        if (_opNo >= 0 && myNo !== _opNo && _resOne(el, '.comment span[data-op-ref]')) {
            if (!quotedBy[_opNo]) quotedBy[_opNo] = [];
            if (quotedBy[_opNo].indexOf(myNo) < 0) quotedBy[_opNo].push(myNo);
        }
        /* comment 内の #r{no} リンク */
        _resAll(el, '.comment a[href^="#r"]').forEach(function(a) {
            var m2 = (a.getAttribute('href') || '').match(/#r(\\d+)/);
            if (!m2) return;
            var tgt = parseInt(m2[1]);
            if (!(tgt in _idxByNo) && tgt > 0 && tgt < 100000 && (tgt in _noBySeq)) tgt = _noBySeq[tgt];
            if (!quotedBy[tgt]) quotedBy[tgt] = [];
            if (quotedBy[tgt].indexOf(myNo) < 0) quotedBy[tgt].push(myNo);
        });
        /* span.qt で数字引用 + テキスト引用 */
        _resAll(el, '.comment span.qt').forEach(function(sp) {
            if (sp.querySelector('a')) return;
            if (sp.dataset && sp.dataset.idRef) return;
            var t = (sp.textContent || '').trim();
            /* 数字引用: >数字 / >No.数字 */
            var m3 = t.match(/^>+(No\\.)?(\\d+)\\s*$/);
            if (m3) {
                var tgt = parseInt(m3[2]);
                if (!quotedBy[tgt]) quotedBy[tgt] = [];
                if (quotedBy[tgt].indexOf(myNo) < 0) quotedBy[tgt].push(myNo);
                return;
            }
            /* テキスト引用: 自分より前のレスの中で引用文を（引用行以外で）含む最近接1件のみ記録
               （事前計算 _info[].plain を使い、DOM深クローンを排除） */
            var q = t.replace(/^>+/, '').trim();
            if (q.length < 2) return;
            var ql = q.toLowerCase();
            var selfIdx = _idxByNo[myNo];
            if (selfIdx === undefined) selfIdx = _info.length;
            var hit = null;
            for (var ri = 0; ri < selfIdx; ri++) {
                if (_info[ri].no < 0) continue;
                if (_info[ri].plain.indexOf(ql) >= 0) hit = _info[ri].no;
            }
            if (hit !== null) {
                if (!quotedBy[hit]) quotedBy[hit] = [];
                if (quotedBy[hit].indexOf(myNo) < 0) quotedBy[hit].push(myNo);
            }
        });
        /* 画像ファイル名引用: span.qt[data-img-ref] → 同名画像を持つ前方レスに ▼
           （事前計算 _info[].urls を使用） */
        _resAll(el, '.comment span.qt[data-img-ref]').forEach(function(sp) {
            var fname = (sp.getAttribute('data-img-ref') || '').toLowerCase();
            if (!fname) return;
            for (var ri = 0; ri < _info.length; ri++) {
                var o2 = _info[ri];
                if (o2.no < 0 || o2.no >= myNo) continue;
                if (o2.urls.indexOf(fname) >= 0) {
                    if (!quotedBy[o2.no]) quotedBy[o2.no] = [];
                    if (quotedBy[o2.no].indexOf(myNo) < 0) quotedBy[o2.no].push(myNo);
                }
            }
        });
    });
    return quotedBy;
}
/* 自分のレスを引用しているレス（＝自分宛ての返信）に印を付ける。
   自分のレス自身の青帯(self-res)が優先。引用関係は▼と同じ計算を使う。 */
function _markRepliesToSelf(quotedBy) {
    document.querySelectorAll('.res.to-self-res').forEach(function(el) {
        el.classList.remove('to-self-res');
    });
    document.querySelectorAll('.res.self-res').forEach(function(me) {
        var m = (me.id || '').match(/^r(\\d+)$/);
        if (!m) return;
        (quotedBy[parseInt(m[1])] || []).forEach(function(qno) {
            var q = document.getElementById('r' + qno);
            if (q && !q.classList.contains('self-res')) q.classList.add('to-self-res');
        });
    });
}
document.addEventListener('DOMContentLoaded', function() {
    var quotedBy = _computeQuotedBy();
    _markRepliesToSelf(quotedBy);
    /* 全レスの .header 先頭に ▼(被引用あり) / …(被引用なし) を追加 (inject_popup_js でフックを後付け) */
    document.querySelectorAll('.res').forEach(function(el) {
        var m = (el.id || '').match(/^r(\\d+)$/);
        if (!m) return;
        var no = parseInt(m[1]);
        var qs = quotedBy[no];
        var header = el.querySelector('.header');
        if (!header) return;
        var btn = document.createElement('span');
        if (qs && qs.length) {
            btn.className = 'quote-ind';
            btn.textContent = '▼';
            btn.setAttribute('data-quoters', qs.join(','));
            var cnt = document.createElement('span');
            cnt.className = 'quote-ind-count';
            cnt.textContent = qs.length;
            btn.appendChild(cnt);
        } else {
            btn.className = 'quote-ind no-quote';
            btn.textContent = '…';
        }
        header.insertBefore(btn, header.firstChild);
    });
});
"""

WEBCHANNEL_JS = """
<script src="qrc:///qtwebchannel/qwebchannel.js"></script>
<script>

/* ── JSで作る右クリックメニューの共通部品 ─────────────────────────────────
   項目は click ではなく mouseup で拾う。押した位置と離した位置が少しでも
   ずれると、ブラウザは click を「押した要素と離した要素の共通の親」で起こす。
   メニューの余白や項目の隙間から押し始めた場合、click が項目ではなく
   メニュー本体で起きるため項目の onclick が呼ばれず、「メニューを選んでも
   何も起きない」状態になっていた（カタログの削除依頼など）。
   mouseup は離した位置の要素で起きるので、押し始めがずれていても効く。 */
function ctxMakeMenu(id, x, y, z) {
    var m = document.createElement('div');
    m.id = id;
    m.className = 'ctx-menu';
    m.style.left = x + 'px';
    m.style.top  = y + 'px';
    if (z) m.style.zIndex = z;
    return m;
}
function ctxAddItem(menu, label, fn, danger) {
    var it = document.createElement('div');
    it.className = 'ctx-item' + (danger ? ' ctx-danger' : '');
    it.textContent = label;
    it.onmouseup = function(ev) {
        if (ev && ev.button !== 0) return;   /* 左ボタンだけ。右の離しは無視 */
        if (menu._ctxFired) return;          /* 二重に走らせない */
        menu._ctxFired = 1;
        if (menu.parentNode) menu.parentNode.removeChild(menu);
        fn();
    };
    menu.appendChild(it);
    return it;
}
function ctxAddSep(menu) {
    var s = document.createElement('div');
    s.className = 'ctx-sep';
    menu.appendChild(s);
}
/* メニューを閉じる係。次の click 1回だけ拾う（項目を選んだ場合は既に消えている） */
function ctxArmClose(id) {
    setTimeout(function() {
        document.addEventListener('click', function() {
            var m = document.getElementById(id);
            if (m && m.parentNode) m.parentNode.removeChild(m);
        }, {once: true});
    }, 0);
}
/* 画面外にはみ出したら内側へ寄せる */
function ctxFit(menu) {
    var r = menu.getBoundingClientRect();
    if (r.right  > window.innerWidth)  menu.style.left = (window.innerWidth  - r.width  - 4) + 'px';
    if (r.bottom > window.innerHeight) menu.style.top  = (window.innerHeight - r.height - 4) + 'px';
}

let _delNo = null;
function delRes(no, el) {
    _delNo = no;
    _ensureDelPop();
    // 削除キーを8文字ランダム生成（空欄なら自動入力、すでに入力済みなら維持）
    const pwdEl = document.getElementById('del-pwd');
    if (!pwdEl.value) {
        const chars='abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
        let pwd=''; for(let i=0;i<8;i++) pwd+=chars[Math.floor(Math.random()*chars.length)];
        pwdEl.value = pwd;
    }
    document.getElementById('del-img').checked = false;
    document.getElementById('del-hide').checked =
        (typeof window._delHideDefault === 'boolean') ? window._delHideDefault : true;
    // 自分の書き込みか否かでポップアップ内の該当セクションをグレーアウトする（操作は可能）。
    //   自分のレス → 「削除依頼(del)＋非表示」部分をグレー（記事削除がメイン）
    //   他人のレス → 「記事削除」部分をグレー（削除キー不明で使えない。削除依頼がメイン）
    var _resEl = document.getElementById('r' + no);
    var _mine  = !!(_resEl && _resEl.classList.contains('self-res'));
    var _reqsec = document.getElementById('del-reqsec');
    var _dsec   = document.getElementById('del-delsec');
    if (_reqsec) _reqsec.style.background = _mine ? '#d0d0d0' : '';
    if (_dsec)   _dsec.style.background   = _mine ? '' : '#d0d0d0';
    // NGレスなら「どのNGワード/NG画像でNGに入ったか」を最下部に表示
    // （返信モードはレスdiv、引用モードはqt-rowの data-ng-info 属性から取得）
    var _ngsec = document.getElementById('del-ngsec');
    if (_ngsec) {
        var _src  = (el && el.closest) ? el.closest('[data-ng-info]') : null;
        var _info = (_src ? _src.getAttribute('data-ng-info') : '') ||
                    (_resEl ? (_resEl.getAttribute('data-ng-info') || '') : '');
        if (_info) { _ngsec.textContent = _info; _ngsec.style.display = 'block'; }
        else _ngsec.style.display = 'none';
    }
    const pop = document.getElementById('del-pop');
    pop.style.display = 'block';
    const btn = el || event.target;
    const r = btn.getBoundingClientRect();
    // ポップアップが画面右端・下端にはみ出ないよう調整
    const pw = pop.offsetWidth || 220;
    const ph = pop.offsetHeight || 120;
    let left = r.left;
    let top  = r.bottom + 4;
    if (left + pw > window.innerWidth)  left = Math.max(0, window.innerWidth - pw - 4);
    if (top  + ph > window.innerHeight) top  = Math.max(0, r.top - ph - 4);
    pop.style.left = left + 'px';
    pop.style.top  = top  + 'px';
}
function _ensureDelPop() {
    if (document.getElementById('del-pop')) return;
    const pop = document.createElement('div');
    pop.id = 'del-pop';
    // 重なり順は引用ポップアップ・IDポップアップ（9999）より上にする。
    // 同じ値だと後から差し込んだ方が上に描かれ、del のポップアップは最初に1回だけ作るので、
    // 引用ポップアップの中でNo.を押すと、いつも引用ポップアップの下に隠れていた。
    // 右クリックメニュー（19998〜）・選択メニュー（19999）・お知らせ（99999）より下のまま。
    pop.style.cssText = 'display:none;position:fixed;border:2px solid #800000;background:#FFFFEE;padding:8px;z-index:10000;box-shadow:2px 2px 6px rgba(0,0,0,.3);min-width:220px;font-size:9pt;';
    pop.innerHTML =
        '<div id="del-reqsec" style="padding:3px;border-radius:3px;">'
      +   '<div style="margin-bottom:4px;">'
      +     '<span onclick="delReport()" style="color:#800000;text-decoration:underline;cursor:pointer;font-size:9pt;">削除依頼(del)</span>'
      +   '</div>'
      +   '<label style="display:block;margin:3px 0;font-size:8pt;">'
      +     '<input id="del-hide" type="checkbox"> delしたレスを非表示にする'
      +   '</label>'
      + '</div>'
      + '<div id="del-delsec" style="padding:3px;border-radius:3px;">'
      +   '<hr style="border:none;border-top:1px solid #ccc;margin:4px 0">'
      +   '<div style="margin:3px 0;">'
      +     '削除キー&nbsp;<input id="del-pwd" type="password" size="10" style="border:1px inset #aaa;padding:1px">'
      +   '</div>'
      +   '<div style="display:flex;align-items:center;gap:6px;margin-top:4px;">'
      +     '<label style="font-size:8pt;white-space:nowrap;">'
      +       '<input id="del-img" type="checkbox"> 画像だけ'
      +     '</label>'
      +     '<button onclick="delArticle()" style="flex:1;background:#F0E0D6;border:1px solid #800;padding:3px;cursor:pointer;font-size:9pt;">記事削除</button>'
      +     '<button onclick="delClose()" style="padding:3px 8px;cursor:pointer;font-size:9pt;">×</button>'
      +   '</div>'
      + '</div>'
      + '<div id="del-ngsec" style="display:none;margin-top:5px;padding:3px;'
      +   'border-top:1px dashed #b99;color:#1f9d1f;font-size:8pt;'
      +   'max-width:260px;word-break:break-all;"></div>';
    document.body.appendChild(pop);
    document.addEventListener('click', function(e){
        const pop2 = document.getElementById('del-pop');
        if (pop2 && !pop2.contains(e.target)
            && !e.target.classList.contains('no')
            && !e.target.classList.contains('qt-no'))
            pop2.style.display = 'none';
    });
}
function delReport() {
    if (_delNo===null) return;
    const hide = document.getElementById('del-hide').checked;
    _b('reportDel', [_delNo, hide]);
    document.getElementById('del-pop').style.display='none';
}
function delArticle() {
    if (_delNo===null) return;
    const pwd  = document.getElementById('del-pwd').value;
    const img  = document.getElementById('del-img').checked;
    const hide = document.getElementById('del-hide').checked;
    _b('deleteRes', [_delNo, pwd, img, hide]);
    document.getElementById('del-pop').style.display='none';
}
function delClose() { const p=document.getElementById('del-pop'); if(p) p.style.display='none'; }
function showDelMsg(msg) {
    let el=document.getElementById('_delmsg');
    if(!el){ el=document.createElement('div'); el.id='_delmsg';
      el.style.cssText='display:none;position:fixed;bottom:30px;left:50%;transform:translateX(-50%);background:rgba(0,0,0,0.75);color:#fff;padding:6px 16px;border-radius:4px;z-index:99999;font-size:10pt;';
      document.body.appendChild(el); }
    el.textContent=msg; el.style.display='block';
    setTimeout(function(){ el.style.display='none'; }, 2000);
}
var bridge = null;
document.addEventListener('DOMContentLoaded', function() {
    if (typeof QWebChannel !== 'undefined') {
        new QWebChannel(qt.webChannelTransport, function(ch) {
            bridge = ch.objects.bridge;
        });
    }
});
function _b(method, args) {
    if (bridge && bridge[method]) bridge[method].apply(bridge, args);
}
function quoteNo(no)            { _b('quoteNo',       [no]); }
function quoteComment(no)       { _b('quoteComment',  [no]); }
function quoteImg(no)           { _b('quoteImg',       [no]); }
function ngRes(no)              { _b('ngRes',          [no]); }
/* 右ボタンを押した位置のレス番号を先にPython側へ渡す。右クリックメニューは
   これを見て「このレスにレスする / NGにする」を出す。メニューを出す時に
   問い合わせると、返事を待つ間メニューが出なくなるため先出しにする。 */
document.addEventListener('mousedown', function(e) {
    if (e.button !== 2) return;
    var r = (e.target && e.target.closest) ? e.target.closest('.res') : null;
    var m = r ? /^r(\\d+)$/.exec(r.id || '') : null;
    _b('ctxRes', [m ? parseInt(m[1]) : 0]);
}, true);
function ngId(id)               { _b('ngId',           [id]); }
/* IDを右クリック → 小さいメニューを出す（左クリックは従来どおり抽出表示）。
   ポップアップの中のレスでも効くよう document 側で拾う。 */
document.addEventListener('contextmenu', function(e) {
    var el = e.target && e.target.closest && e.target.closest('.post-id');
    if (!el) return;
    var id = el.getAttribute('data-id') || '';
    if (!id) return;
    e.preventDefault(); e.stopPropagation();
    var old = document.getElementById('__id_ctx');
    if (old && old.parentNode) old.parentNode.removeChild(old);
    var menu = ctxMakeMenu('__id_ctx', e.clientX, e.clientY, 100000);
    ctxAddItem(menu, 'ID:' + id + ' のレスを抽出', function(){ showIdExtraction(id); });
    ctxAddItem(menu, 'ID:' + id + ' をNGに追加', function(){ ngId(id); }, true);
    document.body.appendChild(menu);
    ctxFit(menu);
    ctxArmClose('__id_ctx');
});
function quoteIdIp(no)          { _b('quoteIdIp',      [no]); }
function sodane(no)             { _b('sodane',         [no]); }
/* サムネぼかし: 1枚目のクリックで伏せを解除する（画像は開かない）。
   2回目以降のクリックは従来どおり画像を開く。
   キャプチャ段階で拾って、レス側の onclick より先に止める。 */
document.addEventListener('click', function(e) {
    var img = e.target;
    /* うｐろだの動画は <video> の1コマ目をサムネ代わりにしているので同じ扱い */
    if (!img || (img.tagName !== 'IMG' && img.tagName !== 'VIDEO')) return;
    if (img.classList.contains('thumb-shown')) return;
    var cell = img.closest && img.closest('.gi');
    var isUl = img.classList.contains('ul-thumb')
               || !!(cell && cell.classList.contains('gi-ul'));
    var isQt = img.classList.contains('qt-thumb');   /* 引用モードのツリー行 */
    var inThread = (img.closest && (img.closest('.thumb')
                                    || img.closest('.video-thumb'))) || cell || isQt;
    if (!isUl && !inThread) return;
    /* うｐろだ由来とスレ内の画像で設定が別なので、対応する方だけ見る。
       ポップアップの中身は表示中のモードではなく返信モードの設定(rp-*)を見る */
    var inPop = !!(img.closest && img.closest('._rp'));
    if (!document.body.classList.contains(
            inPop ? (isUl ? 'rp-ul' : 'rp-res')
                  : (isUl ? 'blur-ul' : 'blur-res'))) return;
    if (!isUl) {   /* スレ画(OP)はぼかしの対象外 */
        if ((img.closest && img.closest('.res.op'))
            || (cell && cell.classList.contains('gi-op'))
            || img.classList.contains('qt-thumb-op')) return;
    }
    e.preventDefault(); e.stopPropagation();
    img.classList.add('thumb-shown');
    /* 解除したことを window に覚えておく。画像/引用モードは更新のたびに
       中身を作り直すため、覚えていないと解除がそのたびに戻ってしまう
       （返信モードは追記なので元から残る）。ページを読み直せば消える。 */
    try {
        var _k = img.getAttribute('data-full') || img.src || '';
        if (_k) { window._shownImgs = window._shownImgs || {}; window._shownImgs[_k] = 1; }
    } catch (er) {}
}, true);
/* うｐろだ動画の1コマ目が出せなかった時に「▶＋拡張子」の絵へ差し替える。
   組み込みブラウザが持っていない形式（mp4/H.264など）や、取得に失敗した
   場合に呼ばれる。<img> に置き換えるので、ぼかし・右クリックメニューなど
   既存の仕組みはそのまま効く。 */
function _giVidFallback(vd) {
    try {
        if (!vd || !vd.parentNode) return;
        var ext = (vd.getAttribute('data-ext') || '動画').slice(0, 6)
                    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
        var svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 72">'
                + '<rect width="80" height="72" rx="3" fill="#3a3a3a"/>'
                + '<path d="M31 20 L57 36 L31 52 Z" fill="#e8e8e8"/>'
                + '<text x="40" y="67" fill="#bbb" font-size="10" text-anchor="middle" '
                + 'font-family="sans-serif">' + ext + '</text></svg>';
        var img = document.createElement('img');
        /* 返信モードのうｐろだ動画は ul-thumb の見た目を引き継ぐ */
        img.className = 'gv-ph thumb-shown'
                      + (vd.classList.contains('ul-thumb') ? ' ul-thumb' : '');
        img.setAttribute('data-full', vd.getAttribute('data-full') || '');
        img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
        vd.parentNode.replaceChild(img, vd);
    } catch (e) {}
}
/* 作り直した後に、解除済みの画像へ印を戻す */
function restoreShownImgs() {
    var m = window._shownImgs;
    if (!m) return;
    document.querySelectorAll('img,video').forEach(function(img) {
        var k = img.getAttribute('data-full') || img.src || '';
        if (k && m[k]) img.classList.add('thumb-shown');
    });
}
/* 表示モードの目印を body に付ける（m-reply / m-quote / m-image）。
   ぼかしの強さなどを user.css でモードごとに変えるためのフック。 */
function setPageMode(m) {
    var b = document.body;
    if (!b) return;
    b.classList.remove('m-reply', 'm-quote', 'm-image');
    b.classList.add('m-' + m);
}
/* ぼかしの強さ（weak / mid / strong）を再読込なしで切り替える */
function setBlurLevel(lv) {
    var b = document.body;
    if (!b) return;
    b.classList.remove('blur-weak', 'blur-mid', 'blur-strong');
    b.classList.add('blur-' + (lv || 'mid'));
}
/* ポップアップ（ホバーで出るレス）用に、返信モードの設定を body へ持たせる。
   表示中のモードが何であれ、ポップアップの中身はこちらに従う。 */
function setReplyBlur(onRes, onUl, lv) {
    var b = document.body;
    if (!b) return;
    b.classList.toggle('rp-res', !!onRes);
    b.classList.toggle('rp-ul',  !!onUl);
    b.classList.remove('rp-weak', 'rp-mid', 'rp-strong');
    b.classList.add('rp-' + (lv || 'mid'));
}
/* ぼかしの ON/OFF を再読込なしで切り替える（スレ内 / うｐろだ を個別に） */
function setBlurThumbs(onRes, onUl) {
    var b = document.body;
    var wasRes = b.classList.contains('blur-res');
    var wasUl  = b.classList.contains('blur-ul');
    b.classList.toggle('blur-res', !!onRes);
    b.classList.toggle('blur-ul',  !!onUl);
    /* 再度ONにした側は、開いていたものを伏せ直す。
       ポップアップの中身は返信モードの設定で動くので対象外。 */
    document.querySelectorAll('.thumb-shown').forEach(function(el) {
        if (el.closest && el.closest('._rp')) return;
        var cell = el.closest('.gi');
        var isUl = el.classList.contains('ul-thumb')
                   || !!(cell && cell.classList.contains('gi-ul'));
        if (isUl ? (onUl && !wasUl) : (onRes && !wasRes)) {
            el.classList.remove('thumb-shown');
        }
    });
}
/* NG画像をクリックすると reveal クラスを付けて表示 */
document.addEventListener('click', function(e) {
    var img = e.target;
    if (img.tagName !== 'IMG') return;
    var res = img.closest && img.closest('.res.ng-image');
    if (!res) return;
    if (res.classList.contains('ng-image-revealed')) return;
    e.preventDefault(); e.stopPropagation();
    res.classList.add('ng-image-revealed');
});
/* スレッド内画像の右クリック → NG画像登録メニュー */
document.addEventListener('contextmenu', function(e) {
    var img = e.target;
    if (img.tagName !== 'IMG') return;
    var res = img.closest && img.closest('.res');
    if (!res) return;
    e.preventDefault(); e.stopPropagation();
    var old = document.getElementById('__img_ctx');
    if (old) old.parentNode.removeChild(old);
    /* フル画像URLを優先、なければsrc */
    var imgUrl = img.getAttribute('data-full') || img.src || '';
    if (!imgUrl) return;
    var menu = ctxMakeMenu('__img_ctx', e.clientX, e.clientY, 19998);
    ctxAddItem(menu, '外部ブラウザで開く', function(){ _b('openUrlExternal',[imgUrl]); });
    ctxAddItem(menu, 'この画像を取り直す', function(){
        _b('refetchImage', [imgUrl, img.src || '']);
    });
    ctxAddItem(menu, 'この画像をNG登録する', function(){ _b('ngImage',[imgUrl]); });
    ctxAddItem(menu, '画像URLをコピーする',  function(){
        /* navigator.clipboard は QtWebEngine では書き込みが許されておらず、
           黙って失敗していた。Python 側でクリップボードに入れる */
        if (bridge && bridge.copyText) _b('copyText', [imgUrl]);
        else if (bridge && bridge.copyToClipboard) _b('copyToClipboard', [imgUrl]);
    });
    document.body.appendChild(menu);
    ctxFit(menu);
    ctxArmClose('__img_ctx');
});
function openImg(url, idx)      { _b('openImg',        [url, idx]); }
function openImgBg(url, idx)    { _b('openImgBg',      [url, idx]); }
/* 画像モードのギャラリークリック。モード切替をページ再読込せずDOM入替で
   行うため、画像モード以外のページにも定義しておく（未定義だとbody入替後の
   グリッドクリックが失敗する）。 */
function openGalleryImg(i)      { _b('openGalleryImg', [i]); }
function openUrl(url)           { _b('openUrl',        [url]); }
function openThread(url)        { _b('openThread',     [url]); }
function openThreadBg(url)      { _b('openThreadBg',  [url]); }
/* フッターの「動画」リンク: VideoPlayerWindow で再生 */
function playVideoInline_footer(url) { _b('playVideo', [url]); }
function handleCatClick(url, e) {
    if(e.shiftKey){ e.preventDefault(); openThreadBg(url); return; }
    openThread(url);
}
function handleCatMouseDown(url, e) {
    if(e.button===1){ e.preventDefault(); openThreadBg(url); return; }
    if(e.button===0 && e.ctrlKey){ e.preventDefault(); openThreadBg(url); }
}
function addThreadNg(url) { _b('addThreadNg', [url]); }
function catalogDel(url)   { _b('catalogDel',  [url]); }
/* サムネが読めなかった時の差し替え。
   ふたばは過去ログになるとサムネ(/thumb/)だけ先に消すことがあり、
   本画像(/src/)は残っている。手元のキャッシュ → 本画像 の順に試す。
   （キャッシュを先に見るのは、通信せずに済むうえ本画像も消えた後でも
     出せるため）。どれも駄目なら諦めて、繰り返し試さない。 */
/* NGと分かる1行（.res.ng-mark）の［見る］: しまっておいた中身を出す。
   ポップアップの写しの中で押した時は、その写しの中だけ開く */
function ngOpen(a) {
    var r = a && a.closest ? a.closest('.res, .pop-res, [data-rno]') : null;
    if (!r) return;
    var t = r.querySelector('template.ng-orig');
    if (!t) return;
    var c = a.closest('.content');
    var frag = t.content.cloneNode(true);
    if (c && c.parentNode === r) r.replaceChild(frag, c); else r.appendChild(frag);
    t.parentNode.removeChild(t);
    r.classList.remove('ng-mark');
    r.classList.add('ng-opened');
    /* 出した本文の「>>No.」「>文」にもポップアップを付ける（しまっていた間は付いていない） */
    if (typeof window._hookPopupC === 'function') window._hookPopupC(r);
    if (typeof window._hookPopupQuoteInd === 'function') window._hookPopupQuoteInd(r);
}
/* 引用モードの NG の行（.qt-row.ng-mark）の「見る」 */
function ngOpenQ(a) {
    var r = a && a.closest ? a.closest('.qt-row') : null;
    if (!r) return;
    var m = r.querySelector('.qt-ngm'), t = r.querySelector('.qt-ngt');
    if (m) m.parentNode.removeChild(m);
    if (t) t.hidden = false;
    r.classList.remove('ng-mark');
    r.classList.add('ng-opened');
}
function thumbFB(im) {
    var s = +(im.dataset.fbstep || 0);
    var f = im.getAttribute('data-full') || '';
    if (!f) { im.dataset.fbstep = '9'; return; }
    if (s === 0) {
        var m = f.match(/^https?:\\/\\/([^\\/]+)(\\/.*)$/);
        if (window.__imgcache && m) {
            im.dataset.fbstep = '1';
            im.src = window.__imgcache + m[1] + m[2];
            return;
        }
        s = 1;
    }
    if (s <= 1) { im.dataset.fbstep = '2'; im.src = f; return; }
    im.dataset.fbstep = '9';
}
/* 「この画像を取り直す」の結果。取り直せたら、その絵を読み直す。
   ブラウザは同じURLだと手元の控えを出してしまうので、URLの末尾に
   その時の時刻を足して、必ずネットワークから読ませる。 */
function refetchImgDone(url, shown, ok) {
    if (!ok) return;
    var t = '_bp2r=' + Date.now();
    var ims = document.querySelectorAll('img');
    for (var i = 0; i < ims.length; i++) {
        var im = ims[i];
        var f = im.getAttribute('data-full') || '';
        var s = (im.getAttribute('src') || '').split('?')[0];
        if (f !== url && s !== (shown || '').split('?')[0]) continue;
        var base = (im.getAttribute('src') || '').split('?')[0];
        if (!base) continue;
        im.dataset.fbstep = '';        /* 差し替えの段取りもやり直す */
        im.src = base + '?' + t;
    }
}
/* 削除依頼の結果を受けてカタログの見た目を確定する。
   受理された(ok)ならカタログから除く。断られたら元に戻す（消さない）。 */
function catalogDelDone(url, ok) {
    var els = document.querySelectorAll('.entry[data-url="' + url + '"]');
    for (var i = 0; i < els.length; i++) {
        if (ok) {
            if (els[i].parentNode) els[i].parentNode.removeChild(els[i]);
        } else {
            els[i].classList.remove('del-pending');
        }
    }
}
document.addEventListener('contextmenu', function(e) {
    var el = e.target.closest('.entry');
    if (!el) return;
    e.preventDefault();
    // 既存メニューがあれば先に削除（右クリックのたびに増殖するのを防ぐ）
    var old = document.getElementById('__ng_ctx');
    if (old) old.parentNode.removeChild(old);
    var url = null;
    var oc = el.getAttribute('onclick') || '';
    var m = oc.match(/handleCatClick\\('([^']+)'/);
    if (m) url = m[1];
    if (!url) return;
    var menu = ctxMakeMenu('__ng_ctx', e.clientX, e.clientY, 9999);
    ctxAddItem(menu, 'このスレ画をNG登録する', function(){
        var img = el.querySelector('.entry-img img');
        if (typeof _b === 'function')
            _b('catalogNgImage', [url, img ? (img.getAttribute('data-cat-thumb') || img.getAttribute('src') || '') : '']);
    });
    ctxAddItem(menu, '外部ブラウザで開く', function(){ openUrl(url); });
    ctxAddItem(menu, 'URLをコピーする',    function(){
        if(typeof _b==='function') _b('copyToClipboard',[url]);
    });
    /* スレ文（OP本文。無い板は件名）を使うもの */
    var _com = el.getAttribute('data-com') || '';
    if (_com) {
        ctxAddItem(menu, 'スレ文をコピーする', function(){
            if(typeof _b==='function') _b('copyToClipboard',[_com]);
        });
        ctxAddItem(menu, 'スレ文からNGワードを登録する…', function(){
            if(typeof _b==='function') _b('catalogNgWord',[url, _com]);
        });
    }
    ctxAddSep(menu);
    ctxAddItem(menu, 'このスレをNGにする', function(){ addThreadNg(url); });
    ctxAddItem(menu, '削除依頼(del)', function(){
        catalogDel(url);
        /* 送信中は薄く出しておく。ふたばが「操作が早すぎます」等で受け付けない
           ことがあるため、ここでは消さずに結果(catalogDelDone)を待つ。 */
        if (el) el.classList.add('del-pending');
    }, true);
    document.body.appendChild(menu);
    ctxFit(menu);
    ctxArmClose('__ng_ctx');
});
function updateSodane(no, cnt) {
    // ポップアップは元レスの innerHTML を複製するため id="sodNNN" が重複する。
    // getElementById だと本体側1個しか取れずポップアップが更新されないので、
    // querySelectorAll で同id要素（本体＋表示中の全ポップアップ）を一括更新する。
    var txt = cnt > 0 ? 'そうだねx' + cnt : '+';
    var els = document.querySelectorAll('#sod' + no);
    for (var i = 0; i < els.length; i++) els[i].textContent = txt;
}
/* ── 引用ポップアップ: ThreadView._inject_popup_js() で後付け注入 ── */
function showPopup(no, x, y) { /* injected after load */ }
function hidePopup()         { /* injected after load */ }
function toggleDeleted() {
    var body = document.body;
    var link = document.getElementById('del-toggle');
    if (body.classList.contains('show-deleted')) {
        body.classList.remove('show-deleted');
        if (link) link.textContent = '見る';
    } else {
        body.classList.add('show-deleted');
        if (link) link.textContent = '隠す';
    }
}
""" + QUOTE_IND_JS + """\
/* ─ レス抽出 ─ */
function showExtraction(no) {
    var posts = [];
    var target = document.getElementById('r' + no);
    if (target) posts.push('<div style="background:#ffe8e8;border-bottom:1px solid #ddd;">' + target.innerHTML + '</div>');
    document.querySelectorAll('.res.reply').forEach(function(el) {
        if (el.id !== 'r' + no) {
            var links = el.querySelectorAll('a[href="#r' + no + '"]');
            if (links.length > 0) posts.push('<div style="border-bottom:1px solid #ddd;">' + el.innerHTML + '</div>');
        }
    });
    if (posts.length === 0) { alert('No.' + no + ' への引用はありません'); return; }
    var panel = document.getElementById('_extract_panel');
    if (!panel) {
        panel = document.createElement('div');
        panel.id = '_extract_panel';
        panel.className = 'extract-panel';
        document.body.appendChild(panel);
    }
    panel.innerHTML = '<div class="extract-header"><span>No.' + no + ' のレス抽出 (' + posts.length + '件)</span><button onclick="closeExtraction()">×</button></div>' + posts.join('');
    panel.style.display = 'block';
}
function closeExtraction() {
    var p = document.getElementById('_extract_panel');
    if (p) p.style.display = 'none';
    // ツールバーの抽出フィールドもクリアする（×で抽出解除）
    if (typeof _b === 'function') { try { _b('clearExtract', []); } catch(e) {} }
}
/* ─ ID 抽出 ─ */
function showIdExtraction(id) {
    /* ツールバーの抽出フィールドに ID を転送 → extractPostsPopup で一元表示 */
    if (typeof _b === 'function') _b('extractText', [id]);
    else {
        /* ブリッジなし（ログファイル等）: 従来の自前パネル表示 */
        var posts = [];
        document.querySelectorAll('.res').forEach(function(el) {
            var idEl = el.querySelector('[data-id="' + id + '"]');
            if (idEl) posts.push('<div style="border-bottom:1px solid #ddd;">' + el.innerHTML + '</div>');
        });
        if (posts.length === 0) return;
        var panel = document.getElementById('_extract_panel');
        if (!panel) {
            panel = document.createElement('div');
            panel.id = '_extract_panel';
            panel.className = 'extract-panel';
            document.body.appendChild(panel);
        }
        panel.innerHTML = '<div class="extract-header"><span>ID:' + id + ' のレス (' + posts.length + '件)</span><button onclick="closeExtraction()">×</button></div>' + posts.join('');
        panel.style.display = 'block';
    }
}
/* ─ 動画インライン再生 ─ */
function playVideoInline(container) {
    var url  = container.getAttribute('data-video');
    var ext  = (url.split('.').pop().split('?')[0] || '').toLowerCase();

    /* MP4 / MOV は QtWebEngine が H.264 非対応 → 即ネイティブプレーヤーへ */
    if (ext === 'mp4' || ext === 'mov' || ext === 'm4v') {
        _b('playVideo', [url]);
        return;
    }

    /* WebM 等はまず HTML5 で試みる */
    var poster = container.getAttribute('data-poster');
    container.innerHTML = '';
    container.className = 'thumb';
    container.removeAttribute('onclick');
    var v = document.createElement('video');
    v.controls = true;
    if (poster) v.poster = poster;
    v.style.cssText = 'display:block;border:1px solid #aaa;max-width:300px;max-height:200px;background:#000;';
    /* HTML5 で再生不可ならネイティブプレーヤーへ */
    v.addEventListener('error', function() {
        _b('playVideo', [url]);
    });
    container.appendChild(v);
    v.src = url;
    v.play().catch(function(err) {
        console.warn('[video] HTML5 play failed:', err.message || err);
    });
}

// ── レス抽出（スレ内絞り込み） ─────────────────────────────────────────────
// 非表示は _ext_hide クラスで行い、NG非表示等のインラインstyleには触れない。
function extractPosts(query) {
    const op    = document.querySelector('.res.op');
    /* respool（ポップアップ用隠しプール）内のレスは対象外 */
    const all   = Array.prototype.filter.call(
        document.querySelectorAll('.res.reply'),
        function(el) { return !el.closest('#_respool'); });
    let   noMsg = document.getElementById('_extract_no_result');
    if (!query) {
        all.forEach(el => el.classList.remove('_ext_hide'));
        if (op) op.classList.remove('_ext_hide');
        if (noMsg) noMsg.remove();
        return;
    }
    const q = query.toLowerCase();
    let hits = 0;
    all.forEach(el => {
        el.classList.remove('_ext_hide');
        /* NG・削除等で元々非表示のレスは対象外（表示状態を変えない） */
        if (window.getComputedStyle(el).display === 'none') return;
        const txt = el.textContent.toLowerCase();
        if (txt.includes(q)) { hits++; }
        else                  { el.classList.add('_ext_hide'); }
    });
    // OP（0レス目）はヒット数に応じて表示/非表示
    if (op) op.classList.toggle('_ext_hide', hits === 0);
    // ヒット0件のとき赤字メッセージを表示
    if (hits === 0) {
        if (!noMsg) {
            noMsg = document.createElement('div');
            noMsg.id = '_extract_no_result';
            noMsg.style.cssText = 'color:#cc0000;font-weight:bold;padding:12px;font-size:10pt;';
            noMsg.textContent = '一致するスレ文・レスは見つかりません';
            document.body.appendChild(noMsg);
        }
    } else if (noMsg) {
        noMsg.remove();
    }
}

// ── テキスト抽出（ポップアップ表示） ────────────────────────────────────────
function extractPostsPopup(query) {
    var panel = document.getElementById('_extract_panel');
    if (!query) {
        if (panel) panel.style.display = 'none';
        return;
    }
    var q = query.toLowerCase();
    var posts = [];
    var matchedEls = [];
    document.querySelectorAll('.res').forEach(function(el) {
        var txt = el.textContent.toLowerCase();
        if (txt.indexOf(q) >= 0) {
            matchedEls.push(el);
            posts.push('<div style="border-bottom:1px solid #ddd;" data-extract-item="1">' + el.innerHTML + '</div>');
        }
    });
    if (!panel) {
        panel = document.createElement('div');
        panel.id = '_extract_panel';
        panel.className = 'extract-panel';
        document.body.appendChild(panel);
    }
    if (posts.length === 0) {
        panel.innerHTML = '<div class="extract-header"><span>「' + query + '」の抽出 (0件)</span><button onclick="closeExtraction()">×</button></div>'
            + '<div style="color:#cc0000;padding:10px;">一致するレスは見つかりません</div>';
    } else {
        panel.innerHTML = '<div class="extract-header"><span>「' + query + '」の抽出 (' + posts.length + '件)</span><button onclick="closeExtraction()">×</button></div>'
            + posts.join('');
        // 引用ホバーポップアップを有効化。
        // レスの中身を写すと「仕掛け済み」の印(data-hooked)まで写り、下の hookC /
        // hookQuoteInd がそれを飛ばして、パネル内の ▼ と引用（>〜）にカーソルを
        // 合わせてもポップアップが出なかった（本体の ▼ は自動更新で新着を足すと
        // 印が付く）。引用ポップアップ（mkPop）と同じく、印を消してから付け直す
        panel.querySelectorAll('[data-hooked]').forEach(function(n) {
            n.removeAttribute('data-hooked');
        });
        if (typeof window._hookPopupC === 'function') {
            window._hookPopupC(panel);
        }
        if (typeof window._hookPopupQuoteInd === 'function') {
            window._hookPopupQuoteInd(panel);
        }
    }
    panel.style.display = 'block';
}

// ── 差分更新: 新着レスをDOMに追記 ─────────────────────────────────────────
// 残存 .new-res の先頭に仕切り線を更新する（既読化は appendNewReplies で行う）
function _updateNewResDivider() {
    // 既存の仕切り線を全て除去（OP内のものも含む）
    document.querySelectorAll('.new-res-divider').forEach(function(el) {
        el.parentNode.removeChild(el);
    });
    var newReses = document.querySelectorAll('.res.reply.new-res');
    if (!newReses.length) return;
    var cnt = newReses.length;
    var div = document.createElement('div');
    div.className = 'new-res-divider';
    div.textContent = '─────── 新着ここから ' + cnt + '件 ───────';
    var first = newReses[0];
    // OP直後から新着の場合：firstがOPの直後の兄弟要素かチェック
    var opEl = document.querySelector('.res.op');
    if (opEl && first.previousElementSibling === opEl) {
        // OP直後から新着の場合：op-text末尾（画像右コンテンツの下）に挿入
        var opText = opEl.querySelector('.op-text');
        if (opText) {
            opText.appendChild(div);
        } else {
            // 画像なしOPはOP末尾に
            opEl.appendChild(div);
        }
    } else {
        // 通常: firstの直前に挿入
        first.parentNode.insertBefore(div, first);
    }
}

function appendNewReplies(htmlArray) {
    // 更新時点のスクロール位置で画面内（ビューポート内）の .new-res を既読化
    // getBoundingClientRect() はビューポート相対なので innerHeight と直接比較
    document.querySelectorAll('.res.new-res').forEach(function(el) {
        var rect = el.getBoundingClientRect();
        if (rect.bottom <= window.innerHeight) {
            el.classList.remove('new-res');
        }
    });
    // 新着レスがない場合（更新後に差分なし）：仕切り線を更新して終了
    if (!htmlArray || htmlArray.length === 0) {
        _updateNewResDivider();
        return;
    }
    // 新着が届いた → 「末尾を見た（既読）」フラグを解除し、タブ青背景を再表示可能にする
    window._unreadSeen = false;
    // .thread-end の直前に挿入（なければ body 末尾）
    var anchor = document.querySelector('.thread-end');
    var frag = document.createDocumentFragment();
    for (var i = 0; i < htmlArray.length; i++) {
        var tmp = document.createElement('div');
        tmp.innerHTML = htmlArray[i];
        while (tmp.firstChild) frag.appendChild(tmp.firstChild);
    }
    if (anchor) {
        anchor.parentNode.insertBefore(frag, anchor);
    } else {
        document.body.appendChild(frag);
    }
    // 仕切り線を未読最初のレスの直前に更新（画面内の既読化も兼ねる）
    _updateNewResDivider();
    // 引用インジケータ再構築・クリックハンドラ再付与
    _rebuildQuoteIndicators();
    // _inject_popup_js 注入済みならクロージャ内の正しい hookC/hookQuoteInd を使う
    // 未注入なら _rehookQuoteIndicators でフォールバック（showNos が undefined でも無害）
    if (typeof window._hookPopupC === 'function') {
        window._hookPopupC(document);
    }
    if (typeof window._hookPopupQuoteInd === 'function') {
        window._hookPopupQuoteInd(document);
    } else {
        _rehookQuoteIndicators();
    }
}

// 引用インジケータを全体再構築（差分更新後に呼ぶ）
function _rebuildQuoteIndicators() {
    var quotedBy = {};
    // 事前計算: 各resの「引用除去済みプレーンテキスト」とURL/ファイル名集を1回だけ作る。
    // テキスト引用・画像名引用の探索でO(n^2)のDOM深クローン/再クエリが起きるのを防ぐ。
    var _allRes = Array.from(document.querySelectorAll('.res'));
    var _info = _allRes.map(function(el) {
        var im = (el.id || '').match(/^r(\\d+)$/);
        var no = im ? parseInt(im[1]) : -1;
        var plain = '';
        var c0 = _resOne(el, '.comment');
        if (c0) {
            var cl = c0.cloneNode(true);
            cl.querySelectorAll('span.qt').forEach(function(s) { s.remove(); });
            plain = (cl.textContent || '').toLowerCase();
        }
        var urls = '';
        _resAll(el, 'a[href], img[src]').forEach(function(a) {
            urls += (a.getAttribute('href') || a.getAttribute('src') || '').toLowerCase() + ' ';
        });
        _resAll(el, '.ul-fname').forEach(function(s) {
            urls += (s.textContent || '').toLowerCase() + ' ';
        });
        return { no: no, plain: plain, urls: urls };
    });
    var _idxByNo = {};
    _info.forEach(function(o, i) { if (o.no >= 0) _idxByNo[o.no] = i; });
    /* スレ内の通し番号（レスの頭の .rsc）→ No.。あいもげの「>>138」は通し番号で引用するので、
       そのNo.のレスが無い小さい数はこれで引用先を決める */
    var _noBySeq = {};
    _allRes.forEach(function(el) {
        var im2 = (el.id || '').match(/^r(\\d+)$/);
        var rs = el.querySelector('.header .rsc');
        if (im2 && rs) {
            var sq = parseInt((rs.textContent || '').trim());
            if (!isNaN(sq) && !(sq in _noBySeq)) _noBySeq[sq] = parseInt(im2[1]);
        }
    });
    // OP(0レス目)のレス番号。スレ画/スレあき の被引用集計に使う
    var _opEl = document.querySelector('.res.op');
    var _opNo = _opEl ? parseInt((_opEl.id || '').slice(1)) : -1;
    if (isNaN(_opNo)) _opNo = -1;
    document.querySelectorAll('.res').forEach(function(el) {
        var m = (el.id || '').match(/^r(\\d+)$/);
        if (!m) return;
        var myNo = parseInt(m[1]);
        var comEl = el.querySelector('.comment');
        // スレ画/スレあき → OP を引用扱い（OP自身は除く）
        if (_opNo >= 0 && myNo !== _opNo && _resOne(el, '.comment span[data-op-ref]')) {
            if (!quotedBy[_opNo]) quotedBy[_opNo] = [];
            if (quotedBy[_opNo].indexOf(myNo) < 0) quotedBy[_opNo].push(myNo);
        }
        // #r{no} リンク（_comment_html変換済み）
        _resAll(el, '.comment a[href^="#r"]').forEach(function(a) {
            var m2 = (a.getAttribute('href') || '').match(/#r(\\d+)/);
            if (!m2) return;
            var tgt = parseInt(m2[1]);
            if (!(tgt in _idxByNo) && tgt > 0 && tgt < 100000 && (tgt in _noBySeq)) tgt = _noBySeq[tgt];
            if (!quotedBy[tgt]) quotedBy[tgt] = [];
            if (quotedBy[tgt].indexOf(myNo) < 0) quotedBy[tgt].push(myNo);
        });
        // span.qt（_comment_html変換済み・aタグなし）
        _resAll(el, '.comment span.qt').forEach(function(sp) {
            if (sp.querySelector('a')) return;
            if (sp.dataset && sp.dataset.idRef) return;
            var t = (sp.textContent || '').trim();
            var m3 = t.match(/^>+(No\\.)?(\\d+)\\s*$/);
            if (m3) {
                var tgt = parseInt(m3[2]);
                if (!quotedBy[tgt]) quotedBy[tgt] = [];
                if (quotedBy[tgt].indexOf(myNo) < 0) quotedBy[tgt].push(myNo);
                return;
            }
            // テキスト引用: 自分より前のレスで引用文を含む最近接1件を記録
            // （事前計算 _info[].plain を使い、DOM深クローンを排除）
            var q = t.replace(/^>+/, '').trim();
            if (q.length < 2) return;
            var ql = q.toLowerCase();
            var selfIdx = _idxByNo[myNo];
            if (selfIdx === undefined) selfIdx = _info.length;
            var hit = null;
            for (var ri = 0; ri < selfIdx; ri++) {
                if (_info[ri].no < 0) continue;
                if (_info[ri].plain.indexOf(ql) >= 0) hit = _info[ri].no;
            }
            if (hit !== null) {
                if (!quotedBy[hit]) quotedBy[hit] = [];
                if (quotedBy[hit].indexOf(myNo) < 0) quotedBy[hit].push(myNo);
            }
        });
        // JSON差分: font[color="#789922"] の生HTML（>No.XXX 形式）
        _resAll(el, '.comment font').forEach(function(f) {
            var c = (f.getAttribute('color') || '').toLowerCase().replace('#','');
            if (c !== '789922') return;
            var t = (f.textContent || '').trim();
            var m4 = t.match(/^>+(No\\.)?(\\d+)\\s*$/);
            if (m4) {
                var tgt = parseInt(m4[2]);
                if (!quotedBy[tgt]) quotedBy[tgt] = [];
                if (quotedBy[tgt].indexOf(myNo) < 0) quotedBy[tgt].push(myNo);
            }
        });
        // 画像ファイル名引用: span.qt[data-img-ref]（事前計算 _info[].urls を使用）
        _resAll(el, '.comment span.qt[data-img-ref]').forEach(function(sp) {
            var fname = (sp.getAttribute('data-img-ref') || '').toLowerCase();
            if (!fname) return;
            for (var ri = 0; ri < _info.length; ri++) {
                var o2 = _info[ri];
                if (o2.no < 0 || o2.no >= myNo) continue;
                if (o2.urls.indexOf(fname) >= 0) {
                    if (!quotedBy[o2.no]) quotedBy[o2.no] = [];
                    if (quotedBy[o2.no].indexOf(myNo) < 0) quotedBy[o2.no].push(myNo);
                }
            }
        });
        // 最後のレスの .comment innerHTML をダンプ（デバッグ用）
    });
    if (typeof _markRepliesToSelf === 'function') _markRepliesToSelf(quotedBy);
    function _mkInd(qs) {
        var btn = document.createElement('span');
        if (qs && qs.length) {
            btn.className = 'quote-ind';
            btn.textContent = '▼';
            btn.setAttribute('data-quoters', qs.join(','));
            var cnt = document.createElement('span');
            cnt.className = 'quote-ind-count';
            cnt.textContent = qs.length;
            btn.appendChild(cnt);
        } else {
            btn.className = 'quote-ind no-quote';
            btn.textContent = '…';
        }
        return btn;
    }
    // 引用ポップアップ(._rp)・抽出パネル(_extract_panel)の中は、レスの写し（id 無し）。
    // 以前はページ中の ▼ を全部消してから、id のあるレスにだけ付け直していたので、
    // 表示中のポップアップ・抽出パネルの ▼ が更新のたびに消えていた。
    // 写しの ▼ は消さずに、そのレスの番号の新しい値へ差し替える（下）。
    var COPY = '._rp, #_extract_panel';
    // 既存インジケータを一度クリアして再挿入（写しの中のものは除く）
    document.querySelectorAll('.quote-ind').forEach(function(el) {
        if (!el.closest(COPY)) el.remove();
    });
    var inserted = 0;
    document.querySelectorAll('.res').forEach(function(el) {
        var m = (el.id || '').match(/^r(\\d+)$/);
        if (!m) return;
        if (el.closest(COPY)) return;
        var no = parseInt(m[1]);
        var header = el.querySelector('.header');
        if (!header) return;
        header.insertBefore(_mkInd(quotedBy[no]), header.firstChild);
    });
    // 写しの ▼ を差し替える。番号は見出しの「No.」のリンク(#rNNN)から取る。
    // 新しい要素はリスナー無しなので、呼び出し側の _hookPopupQuoteInd(document) で付く
    document.querySelectorAll(COPY).forEach(function(box) {
        box.querySelectorAll('.quote-ind').forEach(function(old) {
            var hd = old.parentNode;
            var a = hd && hd.querySelector ? hd.querySelector('a.no[href^="#r"]') : null;
            var mm = a ? (a.getAttribute('href') || '').match(/#r(\\d+)/) : null;
            if (!mm) return;
            hd.replaceChild(_mkInd(quotedBy[parseInt(mm[1])]), old);
        });
    });
}

// ▼クリックハンドラを未付与のインジケータに再付与（差分更新後に呼ぶ）
function _rehookQuoteIndicators() {
    document.querySelectorAll('span.quote-ind[data-quoters]:not([data-hooked])').forEach(function(btn) {
        btn.setAttribute('data-hooked', '1');
        var nos = btn.getAttribute('data-quoters').split(',')
                     .map(function(s) { return parseInt(s.trim()); });
        btn.addEventListener('mouseover', function(e) {
            if (typeof showNos === 'function') {
                clearTimeout(window._qiTm);
                var cx = e.clientX, cy = e.clientY, tgt = e.currentTarget;
                window._qiTm = setTimeout(function() { showNos(nos, cx, cy, tgt); }, 300);
            }
            e.stopPropagation();
        });
        btn.addEventListener('mouseout', function(e) {
            clearTimeout(window._qiTm);
            if (typeof schedH === 'function') schedH();
        });
    });
    // 画像ファイル名引用 span のポップアップ（_inject_popup_js後に有効）
    document.querySelectorAll('.comment span.qt[data-img-ref]:not([data-hooked])').forEach(function(sp) {
        sp.setAttribute('data-hooked', '1');
        var fname = (sp.getAttribute('data-img-ref') || '').toLowerCase();
        sp.addEventListener('mouseover', function(e) {
            if (typeof showImgRef !== 'function') return;
            clearTimeout(window._qiTm);
            var cx = e.clientX, cy = e.clientY, tgt = e.currentTarget;
            window._qiTm = setTimeout(function() { showImgRef(fname, cx, cy, tgt); }, 300);
            e.stopPropagation();
        });
        sp.addEventListener('mouseout', function(e) {
            clearTimeout(window._qiTm);
            if (typeof schedH === 'function') schedH();
        });
    });
}

// そうだね更新（差分更新でも既存関数をそのまま利用）
function updateSodaneForNew(no, cnt) { updateSodane(no, cnt); }

// オープンモードスクロール: 0=通常, 1=返信, 2=画像, 3=引用
function scrollToMode(mode) {
    if (mode === 0) return;
    var sel = null;
    if (mode === 1) {
        sel = document.querySelector('.res.is_new') ||
              document.querySelector('.res:not(:first-child)');
    } else if (mode === 2) {
        var els = document.querySelectorAll('.res');
        for (var i = 0; i < els.length; i++) {
            if (els[i].querySelector('img.thumb, img.image')) { sel = els[i]; break; }
        }
    } else if (mode === 3) {
        var els = document.querySelectorAll('.res');
        for (var i = 0; i < els.length; i++) {
            if (els[i].querySelector('font[color="#789922"]')) { sel = els[i]; break; }
        }
    }
    if (sel) { sel.scrollIntoView({behavior:'smooth', block:'start'}); }
}
</script>
"""


# ══════════════════════════════════════════════════════════════════════════════
# ユーティリティ
# ══════════════════════════════════════════════════════════════════════════════

def _e(s) -> str:
    return _html.escape(str(s or ""), quote=True)

def _elapsed(datetime_str: str) -> str:
    m = re.search(r"(\d+)/(\d+)/(\d+)[^)]*\)(\d+):(\d+):(\d+)", str(datetime_str))
    if not m:
        return ""
    try:
        y, mo, d, h, mi, s = (int(x) for x in m.groups())
        delta = _dt.datetime.now() - _dt.datetime(2000 + y, mo, d, h, mi, s)
        sec = int(delta.total_seconds())
        if sec < 0:     return ""
        if sec < 60:    return f"{sec}秒経過"
        if sec < 3600:  return f"{sec//60}分{sec%60}秒経過"
        if sec < 86400: return f"{sec//3600}時間{(sec%3600)//60}分経過"
        return f"{sec//86400}日{(sec%86400)//3600}時間経過"
    except Exception:
        return ""


_UL_IMG_EXTS = re.compile(r'\.(jpe?g|png|gif|webp|bmp)$', re.IGNORECASE)

# うｐろだのパターンを当てる時のフラグ。
# Python3 の \w \d は既定で日本語も拾うため、"f355239.mp4前半" のような
# 書き方だと r"f\d+\.\w+" が「前半」まで飲み込んでURLが壊れ、動画も画像も
# 開けなくなっていた。re.ASCII を付けると \w が [A-Za-z0-9_] だけになり、
# 拡張子の直後で止まる。ファイル名は半角なので既存のパターンのまま直る。
_UL_FLAGS = re.IGNORECASE | re.ASCII


def uploader_image_urls(text: str, uploaders: list,
                        include_video: bool = False) -> list:
    """テキストからうｐろだの直リン画像を抽出して [{url, name, is_video}] で返す。

    画像モードで「あぷの画像も読み込む」ために使う。_apply_uploaders と同じ
    パターン・同じ画像判定を使うので、返信モードでサムネが出るものと一致する。
    重複URLは1つにまとめる（同じ画像を複数回貼った場合）。
    include_video=True なら mp4/webm などの動画も拾う。うｐろだの動画は
    サムネが無いので、並べる側で <video> の1コマ目を使う。"""
    if not uploaders or not text or not text.strip():
        return []
    matches = []
    for ul in uploaders:
        try:
            for m in re.finditer(ul["pattern"], text, _UL_FLAGS):
                matches.append((m.start(), m.end(), m.group(0), ul))
        except Exception:
            pass
    if not matches:
        return []
    matches.sort(key=lambda x: x[0])
    out, seen, pos = [], set(), 0
    for start, end, match_str, ul in matches:
        if start < pos:
            continue                      # _apply_uploaders と同じ重なり除去
        pos = end
        url = ul["url"].replace("$MATCH", match_str)
        _vid = include_video and _is_video(url)
        if not _vid and not _UL_IMG_EXTS.search(url.split('?')[0]):
            continue                      # 画像（と動画）以外のリンクは対象外
        if url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "name": match_str, "is_video": _vid})
    return out


def _apply_uploaders(text: str, uploaders: list,
                     img_list: list = None, res_no: int = 0) -> list:
    """テキスト中のアップローダーパターンをリンク（または画像サムネイル）に変換する。
    img_list が渡された場合、画像URLをimg_listに登録してidxをopenImgに渡す。
    戻り値: str (通常テキスト) と str (リンクHTML) の混在リスト"""
    if not uploaders or not text.strip():
        return [text]
    _IMG_EXTS = re.compile(r'\.(jpe?g|png|gif|webp|bmp)$', re.IGNORECASE)
    result = []
    pos = 0
    matches = []
    for ul in uploaders:
        try:
            for m in re.finditer(ul["pattern"], text, _UL_FLAGS):
                matches.append((m.start(), m.end(), m.group(0), ul))
        except Exception:
            pass
    if not matches:
        return [text]
    matches.sort(key=lambda x: x[0])
    for start, end, match_str, ul in matches:
        if start < pos:
            continue
        if start > pos:
            result.append(text[pos:start])
        url = ul["url"].replace("$MATCH", match_str)
        eu  = _e(url)
        em  = _e(match_str)
        en  = _e(ul["name"])
        # 直リン画像の場合はサムネイルを表示
        _is_img = bool(_IMG_EXTS.search(url.split('?')[0]))
        if _is_img:
            if img_list is not None:
                _ul_idx = len(img_list)
                img_list.append({"url": url, "name": match_str, "res_no": res_no})
            else:
                _ul_idx = -1
            link = (
                f'<span class="ul-img-wrap">'
                f'<span class="ul-fname">{em}</span>'
                f'<a href="{eu}" class="ul-link" title="{en}" '
                f'onclick="openImg(\'{eu}\',{_ul_idx});return false;" '
                f'onmousedown="if(event.button===1){{event.preventDefault();openImgBg(\'{eu}\',{_ul_idx});}}">'
                f'<img src="{eu}" class="ul-thumb" loading="lazy" '
                f'onerror="this.parentElement.parentElement.style.display=\'none\'">'
                f'</a>'
                f'</span>'
            )
        elif _is_video(url):
            # うｐろだ動画: 画像と同じようにサムネを出し、クリックで再生する。
            # webm は1コマ目を出せるが、mp4(H.264) は組み込みブラウザが
            # デコードできないので「▶＋拡張子」の絵にする（取りに行かない）。
            # 読み込みに失敗した時も onerror で同じ絵へ差し替える。
            _ext_v = (match_str.rsplit(".", 1)[-1].upper()
                      if "." in match_str else "動画")
            if url.lower().split('?')[0].endswith(".webm"):
                _media = (f'<video class="ul-thumb" src="{eu}#t=0.1"'
                          f' preload="metadata" muted playsinline'
                          f' data-ext="{_e(_ext_v)}" data-full="{eu}"'
                          f' onerror="_giVidFallback(this)"></video>')
            elif ul_video_thumb_uri(url):
                # 1コマ目から作ったサムネがある（作ったのは 2BP。_UlVideoThumbs）
                _media = (f'<img class="ul-thumb ulv-thumb"'
                          f' src="{_e(ul_video_thumb_uri(url))}"'
                          f' data-ext="{_e(_ext_v)}" data-full="{eu}">')
            else:
                # 見えたら 2BP にサムネを頼み、出来たら差し替える（_UL_VTHUMB_JS）
                _media = (f'<img class="ul-thumb gv-ph thumb-shown"'
                          f' src="{video_placeholder_src(_ext_v)}"'
                          f' data-ext="{_e(_ext_v)}" data-full="{eu}">')
            link = (
                f'<span class="ul-img-wrap">'
                f'<span class="ul-fname">{em}</span>'
                f'<a href="{eu}" class="ul-link ul-video" title="{en}" '
                f'onclick="playVideoInline_footer(\'{eu}\');return false;">'
                f'{_media}<span class="play-btn">&#9654;</span>'
                f'</a>'
                f'</span>'
            )
        else:
            link = (
                f'<a href="{eu}" class="ul-link" title="{en}" '
                f'onclick="openUrl(\'{eu}\');return false;">{em}</a>'
            )
        result.append(link)
        pos = end
    if pos < len(text):
        result.append(text[pos:])
    return result if result else [text]

# ── あいもげの2枚目からの添付 ────────────────────────────────────────────────
# あいもげのレスは添付を複数持てるが、2BP のレス（ResData）は画像を1つしか持たないので、
# 2枚目からは本文の後ろに「[添付n] 元の画像の URL」の行で入れている（futaba2b_aimg._extra_lines）。
# 描く時にその行を拾ってサムネにし、1枚目の横に並べる（行は本文には出さない）。
_AIMG_EXTRA_RE = re.compile(r"^\[添付\d+\] (https://storage\.nijiurachan\.net/\S+)\s*$", re.M)
_AIMG_EXTRA_HTML_RE = re.compile(
    r"(?:<br\s*/?>)?[ \t]*\[添付\d+\][ \t]*https://storage\.nijiurachan\.net/[^\s<\"']+", re.I)
_AIMG_SLUG_RE = re.compile(r"nijiurachan\.net/b/([A-Za-z0-9_-]+)/")


def _aimg_extra_attachments(res) -> list:
    """あいもげのレスの2枚目からの添付 → [(元の画像の URL, サムネの URL, 本当の置き場の URL)]。
    どちらの URL も、1枚目と同じく 2BP の中の形（読み込みの差し替えで本物へ回る）にする。
    サムネは置き場の決まり（attachments/…/名前.拡張子 → thumbnails/…/名前.webp）で作り、
    読めなければ元の画像を出す（描く側の onerror）"""
    txt = getattr(res, "comment_text", "") or ""
    if "[添付" not in txt:
        return []
    reals = [m.group(1) for m in _AIMG_EXTRA_RE.finditer(txt)]
    if not reals:
        return []
    m = _AIMG_SLUG_RE.search(getattr(res, "image_url", "") or getattr(res, "thumb_url", "") or "")
    slug = m.group(1) if m else ""
    out = []
    for real in reals:
        th_real = re.sub(r"\.[A-Za-z0-9]+(?=$|\?)", ".webp",
                         real.replace("/attachments/", "/thumbnails/", 1), count=1)
        if slug:
            from futaba2b_aimg import to_virtual_image
            out.append((to_virtual_image(real, slug, "src"), to_virtual_image(th_real, slug, "thumb"), real))
        else:
            out.append((real, th_real, real))
    return out


def _strip_aimg_extra_lines(com_html: str) -> str:
    """本文の HTML から「[添付n] URL」の行を外す（サムネにして横に出すので）"""
    return _AIMG_EXTRA_HTML_RE.sub("", com_html or "")


# 画像/動画ファイル名引用パターン: >1234567890.jpg など
# ── レス毎ホットパス用の事前コンパイル済みパターン ──────────────────────────
_QT_NO_RE     = re.compile(r"^>+(No\.)?(\d+)\s*$")
# ふたばの ID は英数字と「.」「/」（保存済みスレで「.」入りは 16%）。以前は「.」が
# 無く、「.」入りの ID の >ID: 引用はホバーのポップアップもクリックの抽出も効かなかった
_QT_ID_RE     = re.compile(r"^>+ID:([A-Za-z0-9+/.]{4,})\s*$")
_A_NO_RE      = re.compile(r"No\.(\d+)")
_A_GTGT_RE    = re.compile(r">>(\d+)$")
_A_RES_RE     = re.compile(r"RES\s+(\d+)")
_YT_RE        = re.compile(r"(?:youtube\.com/watch\?v=|youtu\.be/)([A-Za-z0-9_\-]{11})")
_URL_SPLIT_RE = re.compile(r"(https?://[^\s\u3000\u3002\uff0c\uff01]+)")
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_ID_STRIP_RE  = re.compile(r"\s*ID:\S+")
# 日時欄に混ざるHTMLの注釈（ふたばはアニメGIFのレスに <!--AnimationGIF--> を入れる）。
# 取り除かないとそのまま文字として出る（読み込み側でも取っているが、念のため）
_DT_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_EMAIL_IDIP_RE = re.compile(r'\s*(?:id|ip)\s*表示\s*', re.IGNORECASE)

_IMG_QUOTE_RE = re.compile(
    r'^>+(\d{10,}\.(jpe?g|png|gif|webp|bmp|mp4|webm))$',
    re.IGNORECASE
)

# レス本文中でOP(0レス目)を指す語。ホバーで番号引用と同じレスカードを出し、
# OPの▼被引用インジケータにも「引用元」として集計させる（data-op-ref を目印にする）。
_OP_REF_WORDS = ("スレ画", "スレあき")


def _wrap_op_refs(escaped: str) -> str:
    """エスケープ済みテキスト中の「スレ画」「スレあき」を op-ref span で包む。
    引数はエスケープ済み前提。対象語はHTML特殊文字を含まないためエスケープ後でも
    そのまま一致する。span.qt にはしない（テキスト引用の▼集計に誤ヒットするため）。"""
    if not escaped:
        return escaped
    for w in _OP_REF_WORDS:
        if w not in escaped:
            continue
        escaped = escaped.replace(
            w,
            f'<span class="op-ref" data-op-ref="1" '
            f'onmouseenter="showOpPopup(event.clientX,event.clientY,this)" '
            f'onmouseleave="hidePopup()">{w}</span>')
    return escaped


def _deleted_body_html(bq) -> str:
    """削除レスの本文（del-content の中身）を返す。改行は文字のまま
    （del-content は pre-wrap で出す）。

    引用行（緑の font）は span.qt にする。以前は本文を全部ただの文字にして
    いたため、引用行が「このレスが自分で書いた文」に見え、後のレスがその
    文を引用すると、元のレスではなくこの削除レスへの引用と取り違えて
    いた（元のレスの ▼ が消える）。"""
    out = []
    for child in getattr(bq, "children", []):
        tag = getattr(child, "name", None)
        if tag == "br":
            out.append("\n")
        elif tag == "font" and "789922" in (child.get("color") or "").lower():
            spans = []
            for line in child.get_text().split("\n"):
                s = line.strip()
                m_img = _IMG_QUOTE_RE.match(s)
                m_id = _QT_ID_RE.match(s)
                if m_img:
                    attr = f' data-img-ref="{_e(m_img.group(1).lower())}"'
                elif m_id:
                    attr = f' data-id-ref="{_e(m_id.group(1))}"'
                else:
                    attr = ""
                spans.append(f'<span class="qt"{attr}>{_e(line)}</span>')
            out.append("\n".join(spans))
        elif hasattr(child, "get_text"):
            out.append(_e(child.get_text()))
        else:
            out.append(_e(str(child)))
    return "".join(out).strip()


def _comment_html(raw_html: str, _uploaders: list = None,
                  _img_list: list = None, _res_no: int = 0) -> str:
    from bs4 import BeautifulSoup
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    bq   = soup.find("blockquote")
    # blockquoteなし（JSON差分APIのcomフィールド等）はsoup直下をパース
    if not bq:
        bq = soup
    parts = []
    for child in bq.children:
        tag = getattr(child, "name", None)
        if tag == "br":
            parts.append("<br>")
        elif tag == "font":
            color = (child.get("color") or "").lower()
            if "ff0000" in color:
                parts.append(f'<span class="del">{_e(child.get_text())}</span>')
            elif "8a8fb0" in color:
                # あいもげの薄い色の文字（スレ本文の下のタグ・AI の行、ふりがな、クイズの成績）
                parts.append(f'<span class="aimg-sub" style="color:#8a8fb0">{_e(child.get_text())}</span>')
            elif "789922" in color:
                for line in child.get_text().splitlines(keepends=True):
                    m_q  = _QT_NO_RE.match(line.strip())
                    m_id = _QT_ID_RE.match(line.strip())
                    if m_q:
                        qno = int(m_q.group(2))
                        parts.append(
                            f'<span class="qt"><a href="#r{qno}" '
                            f'onmouseenter="showPopup({qno},event.clientX,event.clientY)" '
                            f'onmouseleave="hidePopup()" '
                            f'onclick="quoteNo({qno});return false;">'
                            f'{_e(line.rstrip())}</a></span>')
                    elif m_id:
                        # >ID:xxx → ホバーでそのIDのレス一覧をポップアップ表示
                        # （番号引用 >>No. のホバーと同様の挙動）。クリックは従来
                        # どおり抽出（showIdExtraction）を維持する。
                        id_val = _e(m_id.group(1))
                        parts.append(
                            f'<span class="qt" data-id-ref="{id_val}" '
                            f'onmouseenter="showIdPopup(\'{id_val}\',event.clientX,event.clientY,this)" '
                            f'onmouseleave="hidePopup()" '
                            f'onclick="showIdExtraction(\'{id_val}\')">'
                            f'{_e(line.rstrip())}</span>')
                    else:
                        m_img = _IMG_QUOTE_RE.match(line.strip())
                        if m_img:
                            fname = _e(m_img.group(1).lower())
                            parts.append(
                                f'<span class="qt" data-img-ref="{fname}">'
                                f'{_e(line.rstrip())}</span>')
                        else:
                            parts.append(f'<span class="qt">{_e(line)}</span>')
            else:
                parts.append(_e(child.get_text()))
        elif tag == "a" and "ul-local" in (child.get("class") or []):
            # 保存したログに入れたうｐろだのファイル。開いた時に手元の場所へ
            # 向けてあれば（_remap_log_media）、それをうｐろだと同じ形で出す
            # （画像はサムネ・動画は再生・ほかはリンク）。向いていなければ元のうｐろだへ
            href = child.get("href") or ""
            text = child.get_text()
            if href.lower().startswith("file:"):
                _ul = [{"name": "ログに保存したファイル", "pattern": re.escape(text), "url": href}]
            else:
                _ul = _uploaders
            for chunk in _apply_uploaders(text, _ul, img_list=_img_list, res_no=_res_no):
                parts.append(chunk if chunk.startswith("<") else _e(chunk))
        elif tag == "a":
            href = child.get("href") or ""
            # ふたばの外部リンクラッパー「bin/jump.php?実URL」を除去
            if "jump.php?" in href:
                href = href.split("jump.php?", 1)[1]
            href_e = _e(href)
            text = child.get_text()
            m = _A_NO_RE.match(text)
            m2 = _A_GTGT_RE.match(text.strip()) if not m else None
            m3 = _A_RES_RE.match(text.strip()) if not (m or m2) else None
            if m or m2 or m3:
                no = int((m or m2 or m3).group(1))
                parts.append(
                    f'<a href="#r{no}" '
                    f'onmouseenter="showPopup({no},event.clientX,event.clientY)" '
                    f'onmouseleave="hidePopup()" '
                    f'onclick="quoteNo({no});return false;">'
                    f'{_e(text)}</a>')
            elif href:
                parts.append(
                    f'<a href="{href_e}" onclick="openUrl(\'{href_e}\');return false;">'
                    f'{_e(text)}</a>')
                # YouTube サムネイル（<a>タグのURLにも対応）
                yt_m = _YT_RE.search(href)
                if yt_m:
                    vid   = yt_m.group(1)
                    thumb = f"https://img.youtube.com/vi/{vid}/mqdefault.jpg"
                    parts.append(
                        f'<br><img class="yt-thumb" src="{thumb}" '
                        f'onerror="this.style.display=\'none\'" '
                        f'onclick="openUrl(\'{href_e}\');return false;">')
            else:
                parts.append(_e(text))
        elif tag in ("del", "s"):
            parts.append(f'<span class="del">{_e(child.get_text())}</span>')
        elif tag is None:
            raw = str(child)
            for seg in _URL_SPLIT_RE.split(raw):
                if _URL_SPLIT_RE.match(seg):
                    eu = _e(seg)
                    # YouTube サムネイル
                    yt_m = _YT_RE.search(seg)
                    if yt_m:
                        vid = yt_m.group(1)
                        thumb = f"https://img.youtube.com/vi/{vid}/mqdefault.jpg"
                        # YouTube のページは動画の窓（QMediaPlayer）では再生できないので、
                        # <a> のリンクと同じく openUrl（ふだんのブラウザ）で開く
                        parts.append(
                            f'<a href="{eu}" onclick="openUrl(\'{eu}\');return false;">'
                            f'{eu}</a>'
                            f'<br><img class="yt-thumb" src="{thumb}" '
                            f'onerror="this.style.display=\'none\'" '
                            f'onclick="openUrl(\'{eu}\');return false;">')
                    elif _is_video(seg):
                        # 動画のファイル（mp4・webm など）だけ動画の窓で再生する
                        parts.append(
                            f'<a href="{eu}" onclick="playVideoInline_footer(\'{eu}\');return false;">'
                            f'{eu}</a>')
                    else:
                        # それ以外は <a> のリンクと同じく openUrl（ふたば・あいもげのスレはタブで開き、
                        # ほかはふだんのブラウザ）。以前はどの URL も動画の窓に渡していて、
                        # 本文の URL が素の文字のあいもげでは、別スレの URL を押すと動画の窓が開いていた
                        parts.append(
                            f'<a href="{eu}" onclick="openUrl(\'{eu}\');return false;">'
                            f'{eu}</a>')
                else:
                    for chunk in _apply_uploaders(seg, _uploaders,
                                                    img_list=_img_list, res_no=_res_no):
                        if isinstance(chunk, str) and '<a ' not in chunk:
                            for line in chunk.splitlines(keepends=True):
                                if line.startswith(">"):
                                    m_img = _IMG_QUOTE_RE.match(line.strip())
                                    if m_img:
                                        fname = _e(m_img.group(1).lower())
                                        parts.append(
                                            f'<span class="qt" data-img-ref="{fname}">'
                                            f'{_e(line.rstrip())}</span>')
                                    else:
                                        parts.append(f'<span class="qt">{_e(line)}</span>')
                                else:
                                    parts.append(_wrap_op_refs(_e(line)))
                        else:
                            parts.append(chunk)
    return "".join(parts)


# ══════════════════════════════════════════════════════════════════════════════
# スレッド HTML 生成
# ══════════════════════════════════════════════════════════════════════════════

_VIDEO_EXTS = ('.mp4', '.webm', '.mov', '.m4v')

def _is_video(url: str) -> bool:
    """URLが動画ファイルかどうかを判定"""
    lo = url.lower().split('?')[0]
    return any(lo.endswith(ext) for ext in _VIDEO_EXTS)


def video_placeholder_svg(ext: str) -> str:
    """動画のサムネ代わりに出す絵（▶と拡張子）のSVG。

    組み込みブラウザ(QtWebEngine)はH.264を持たないため、mp4は <video> に
    しても1コマ目すら出ない（error code 4）。ファイルを取りに行くだけ無駄
    なので、最初からこの絵を出す。<img> なので、ぼかし・右クリックメニュー
    など既存の仕組みがそのまま効く。画像モードと返信モードで共用する。"""
    _x = (ext or "動画")[:6]
    _x = _x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 72">'
        '<rect width="80" height="72" rx="3" fill="#3a3a3a"/>'
        '<path d="M31 20 L57 36 L31 52 Z" fill="#e8e8e8"/>'
        '<text x="40" y="67" fill="#bbb" font-size="10" text-anchor="middle" '
        'font-family="sans-serif">' + _x + '</text>'
        '</svg>'
    )


UL_VTHUMB_DIR = Path("data") / "img" / "_ulvthumb"   # あぷの mp4 の1コマ目から作ったサムネ


def ul_video_thumb_file(url: str) -> Path:
    """あぷの動画のサムネの置き場（URL ごとに1つ）"""
    import hashlib
    return UL_VTHUMB_DIR / (hashlib.md5((url or "").encode("utf-8")).hexdigest() + ".jpg")


def ul_video_thumb_uri(url: str) -> str:
    """作ってあれば、そのサムネの file:// の URL（無ければ空）"""
    try:
        p = ul_video_thumb_file(url)
        if p.is_file() and p.stat().st_size > 0:
            return p.resolve().as_uri()
    except OSError:
        pass
    return ""


def video_placeholder_src(ext: str) -> str:
    """上のSVGを img src に入れられる data: URI にする"""
    from urllib.parse import quote as _q
    return "data:image/svg+xml;charset=utf-8," + _q(video_placeholder_svg(ext), safe="")


def _media_type_label(image_url: str, image_name: str, thumb_url: str,
                      is_anime_gif: bool = False) -> str:
    """ファイル名右側に表示するメディアタイプラベル（太字赤字）を返す。
    mp4/webm → 'MP4'/'WEBM'、アニメーションGIF → 'GIF'、静止画GIF → ''"""
    lo = (image_url or "").lower().split('?')[0]
    lo_name = (image_name or "").lower()
    if lo.endswith('.mp4') or lo_name.endswith('.mp4'):
        return '<b style="color:#cc0000;margin-left:4px;">MP4</b>'
    if lo.endswith('.webm') or lo_name.endswith('.webm'):
        return '<b style="color:#cc0000;margin-left:4px;">WEBM</b>'
    # GIF: ふたばの印（日時の後ろの <!--AnimationGIF-->）があればアニメーションGIF。
    # 印が無い板・古いキャッシュのために、サムネイルURLが.gifの時もそう見なす。
    # サムネイルがjpgに変換されているアニメGIFは、印でしか分からない（実際に
    # may板のGIFはほぼjpgサムネで、印を見るまで「GIF」が出せていなかった）。
    if lo.endswith('.gif') or lo_name.endswith('.gif'):
        thumb_lo = (thumb_url or "").lower().split('?')[0]
        if is_anime_gif or thumb_lo.endswith('.gif'):
            return '<b style="color:#cc0000;margin-left:4px;">GIF</b>'
        # 静止画GIF → ラベルなし
        return ''
    return ''


def _apply_replace_to_html(html: str, ng_filter) -> str:
    """HTMLのテキストノード部分のみにapply_replaceを適用（タグ内は変更しない）"""
    parts = re.split(r'(<[^>]+>)', html)
    result = []
    for part in parts:
        if part.startswith('<'):
            result.append(part)          # タグはそのまま
        else:
            result.append(ng_filter.apply_replace(part))
    return "".join(result)


def ng_info_text(res, ng_filter, ng_settings, manual_hidden: bool = False) -> str:
    """NGレスが「どのNGワード/NG画像でNGに入ったか」を1行テキストで返す。
    No.クリックポップアップ(del-pop)の最下部表示用。
    NGワードマッチ（適用範囲考慮）→ マッチした全パターンを列挙。
    NGワードが無ければNG画像 → マッチしたエントリの要約。
    どちらも無く手動NGなら「手動NG」。非NGレスは空文字。"""
    parts = []
    if ng_filter is not None and not getattr(res, "is_op", False) \
            and not getattr(res, "is_deleted", False):
        _hide_name  = getattr(ng_settings, "ng_thread_hide_name",  True)
        _hide_image = getattr(ng_settings, "ng_thread_hide_image", True)
        try:
            if _hide_name:
                ws = ng_filter.get_matched_ng_words(res)
                if ws:
                    parts.append("NGワード: " + "、".join(f"「{w}」" for w in ws))
        except Exception:
            pass
        try:
            if not parts and _hide_image and res.image_url \
                    and ng_filter.is_ng_image(res):
                d = ng_filter.get_matched_ng_image_desc(res)
                parts.append(f"NG画像: {d}" if d else "NG画像")
        except Exception:
            pass
    if manual_hidden and not parts:
        parts.append("手動NG（NGボタン/delによる非表示）")
    return " ／ ".join(parts)


def split_deleted_comment(comment_html: str):
    """削除レスの comment_html を (削除理由テキスト, 本文テキスト) に分離する。
    ふたばは <blockquote><font color="#ff0000">理由</font><br>本文</blockquote> の形。
    投稿者削除は本文が無く理由のみ。本文が空なら「本文がサーバから消えた」と判る。"""
    ch = comment_html or ""
    if not ch:
        return "", ""
    try:
        from bs4 import BeautifulSoup as _BS
        soup = _BS(ch, "html.parser")
        bq = soup.find("blockquote") or soup
        font = bq.find("font", color="#ff0000")
        if font:
            reason = font.get_text(strip=True)
            font.extract()
            for br in bq.find_all("br", limit=1):
                br.extract()
                break
            body = bq.get_text(separator="\n").strip()
        else:
            reason = ""
            body = bq.get_text(separator="\n").strip()
        return reason, body
    except Exception:
        return "", ch


def render_res(res, is_op: bool, img_list: list, uploaders: list = None,
               ng_filter=None, ng_settings=None, hidden_nos: set = None,
               id_counts: dict = None, has_name_field: bool = True,
               my_nos: set = None, divider_html: str = "",
               id_warn_count: int = 0, del_nos: set = None,
               ng_reveal: bool = False) -> str:
    no = res.no
    # del（削除依頼/記事削除）したレスか。No.の右に「del済」を赤表示する。
    _is_del_done = bool(del_nos and no in del_nos and not is_op)
    # ── 手動NG（永続非表示）判定 ───────────────────────────────────────────
    # 内容は通常どおり描画しつつ display:none で隠す。空divにすると、この
    # レスを引用しているレスの引用ポップアップ（クローン元）が空になり
    # 「何も表示されない」状態になるため、中身は保持する。
    _manual_hidden = bool(hidden_nos and no in hidden_nos and not is_op)

    # ── NG判定 ──────────────────────────────────────────────────────────────
    ng_class = ""
    ng_style = ""       # 逆NG用インラインスタイル
    _ng_reason = ""     # NGで非表示にされた理由（引用ポップアップ用）。空なら通常描画。
    _is_ng_match = False  # NGワード/NG画像にマッチした（=緑帯対象）か
    if ng_filter is not None and not is_op and not res.is_deleted:
        _hide_name  = getattr(ng_settings, "ng_thread_hide_name",  True)
        _hide_image = getattr(ng_settings, "ng_thread_hide_image", True)

        # 名前/トリップ/書き込みNG
        if _hide_name and ng_filter.is_ng(res):
            ng_class = " ng-hidden"
            _ng_reason = "NGワード・名前により非表示"
            _is_ng_match = True
        # 画像NG（hide_modeによって透明 or レス全体非表示）
        elif _hide_image and res.image_url and ng_filter.is_ng_image(res):
            _hm = ng_filter.get_ng_image_hide_mode(res)
            if _hm == "res":
                ng_class = " ng-hidden"
                _ng_reason = "NG画像により非表示"
            else:
                ng_class = " ng-image"
            _is_ng_match = True
    # 逆NG画像（ピックアップ）: 隠すのではなく目立たせる。
    # NGとの優先度は classify_image 側（ng_priority_image_idx）で決まっているので、
    # ここまで来て reverse_ng ならNGには当たっていない（＝隠されない）。
    _is_rev_ng_image = False
    if (ng_filter is not None and not res.is_deleted and res.image_url
            and not ng_class.strip()):
        try:
            _is_rev_ng_image = (ng_filter.classify_image(res) == "reverse_ng")
        except Exception:
            _is_rev_ng_image = False
        if _is_rev_ng_image:
            ng_class += " rev-ng-image"
    # 緑帯/非表示の対象 = NG[使う/解除]の対象レス:
    #   NGワード/NG画像マッチ or 手動NG登録(ng_hidden_res_nos: フッタNGボタン・del登録)。
    # これらに緑帯(ng-band)を付け、NG解除(ng_reveal)時は隠さず緑帯のみで表示する。
    _is_ng_target = _is_ng_match or _manual_hidden
    if _is_ng_target:
        ng_class += " ng-band"
    # NG理由詳細（No.クリックポップアップの最下部に表示。data-ng-info 属性で埋め込む）
    _ng_info = ng_info_text(res, ng_filter, ng_settings, _manual_hidden) \
               if _is_ng_target else ""
    if ng_reveal:
        # NG解除（表示）状態: NG対象を隠さず緑帯のみ（理由のみ表示/透明化/手動非表示も解除）
        _ng_reason = ""
        ng_style = ""
        _manual_hidden = False
        ng_class = ng_class.replace(" ng-hidden", "").replace(" ng-image", "")
    elif _manual_hidden and not _ng_reason:
        # 手動NG（永続非表示）の理由を記録（フィルタ理由が無いときのみ）
        _ng_reason = "NG設定により非表示"


    # 削除レスは "reply deleted" クラス、新着は "new-res" クラス、自分のレスは "self-res"
    if is_op:
        bg_class = "op self-res" if (my_nos and res.no in my_nos) else "op"
    elif res.is_deleted:
        bg_class = "reply deleted"
    else:
        _is_my   = bool(my_nos and res.no in my_nos)
        new_cls  = " self-res" if _is_my else (" new-res" if res.is_new else "")
        bg_class = f"reply{new_cls}"

    # ── 画像を img_list に事前登録してインデックスを確定 ──
    img_tab_idx = None
    if res.image_url:
        img_tab_idx = len(img_list)
        _cmt_raw = _TAG_STRIP_RE.sub("", res.comment_text or "").strip()[:120]
        img_list.append({"url": res.image_url,
                         "name": res.image_name or res.image_url.split("/")[-1],
                         "res_no": no,
                         "comment": _cmt_raw})

    # ── ファイル情報 (動画はplayVideoInline_footer、画像はopenImg) ──
    fi_html   = ""   # OP用（ヘッダー上）
    fi_inline = ""   # 未使用（互換性のため残す）
    fi_sub    = ""   # 返信用（ヘッダー下段）
    if res.image_url and res.image_name and img_tab_idx is not None:
        eu  = _e(res.image_url)
        sz_str = f"({res.file_size_bytes} B)" if res.file_size_bytes else ""
        _mlabel = _media_type_label(res.image_url, res.image_name, res.thumb_url or "",
                                    getattr(res, "is_anime_gif", False))
        if _is_video(res.image_url):
            _il = (f'<a class="fi-inline" href="{eu}"'
                   f' onclick="playVideoInline_footer(\'{eu}\');return false;">'
                   f'{_e(res.image_name)}</a>')
            if is_op:
                fi_html = (f'<div class="file-info">動画ファイル名: {_il}{_mlabel}-{sz_str}</div>')
            else:
                _lnk = (f'<a href="{eu}"'
                        f' onclick="playVideoInline_footer(\'{eu}\');return false;">'
                        f'{_e(res.image_name)}</a>')
                fi_sub = f'<div class="fi-sub">{_lnk}{_mlabel}-{sz_str}</div>'
        else:
            # 画像検索には外から取れる URL を渡す。あいもげの画像は 2BP の中の仮の住所
            # （サイトでは HTML のページが返る＝Google 等が「画像がありません」になる）なので、本当の置き場へ
            _srch_url = res.image_url
            if "nijiurachan.net/b/" in _srch_url:
                try:
                    from futaba2b_aimg import real_image_url as _real_img
                    _srch_url = _real_img(_srch_url)
                except Exception:
                    pass
            _sq = urllib.parse.quote(_srch_url, safe='')
            gl  = f"https://lens.google.com/uploadbyurl?url={_sq}"
            a2d = f"https://ascii2d.net/search/url/{_sq}"
            _il = (f'<a class="fi-inline" href="{eu}"'
                   f' onclick="openImg(\'{eu}\',{img_tab_idx});return false;"'
                   f' onmousedown="if(event.button===1){{event.preventDefault();openImgBg(\'{eu}\',{img_tab_idx});}}">'
                   f'{_e(res.image_name)}</a>')
            snao = f"https://saucenao.com/search.php?url={_sq}"
            _gl  = f'<a href="{_e(gl)}"  onclick="openUrl(\'{_e(gl)}\');return false;">[google]</a>'
            _a2d = f'<a href="{_e(a2d)}" onclick="openUrl(\'{_e(a2d)}\');return false;">[二次元]</a>'
            _snl = f'<a href="{_e(snao)}" onclick="openUrl(\'{_e(snao)}\');return false;">[NAO]</a>'
            if is_op:
                fi_html = (f'<div class="file-info">画像ファイル名: {_il}{_mlabel}-{sz_str} {_gl} {_a2d} {_snl}'
                           f'</div>')
            else:
                _lnk = (f'<a href="{eu}"'
                        f' onclick="openImg(\'{eu}\',{img_tab_idx});return false;"'
                        f' onmousedown="if(event.button===1){{event.preventDefault();openImgBg(\'{eu}\',{img_tab_idx});}}">'
                        f'{_e(res.image_name)}</a>')
                fi_sub = f'<div class="fi-sub">{_lnk}{_mlabel}-{sz_str} {_gl} {_a2d} {_snl}</div>'

    # ── ヘッダー ──
    rsc_html = '' if is_op else \
               f'<span class="rsc">{res.res_idx}</span>'
    csb_text_raw = res.csb or ("無念" if has_name_field else "")
    csb  = _e(csb_text_raw)
    csb_html = f'<span class="csb">{csb}</span>' if csb_text_raw else ""
    # has_name_field=Falseの板（img板等）は名前欄を非表示だがemailバッジは表示
    if has_name_field:
        nm   = _e(res.name or "としあき")
        trip = f'<span class="trip"> {_e(res.trip)}</span>' if res.trip else ""
        # メアドがある場合は名前を mailto リンクに（sage はリンクなし）
        _email = (res.email or "").strip()
        if _email and _email.lower() != "sage":
            nm_html = (f'<a class="nm" href="mailto:{_e(_email)}"'
                       f' onclick="return false;" title="{_e(_email)}">{nm}</a>')
            email_badge = f'<span class="email-badge">[{_e(_email)}]</span>'
        elif _email.lower() == "sage":
            nm_html = f'<span class="nm">{nm}</span>'
            email_badge = '<span class="email-badge">[sage]</span>'
        else:
            nm_html = f'<span class="nm">{nm}</span>'
            email_badge = ''
        name_block = f'<span class="csb-nm">Name</span>{nm_html}{trip}{email_badge}'
    else:
        # name欄なし板: nameラベル・名前・tripは非表示、emailバッジのみ表示
        _email = (res.email or "").strip()
        if _email and _email.lower() != "sage":
            email_badge = f'<span class="email-badge">[{_e(_email)}]</span>'
        elif _email.lower() == "sage":
            email_badge = '<span class="email-badge">[sage]</span>'
        else:
            email_badge = ''
        name_block = email_badge
    dt   = _e(_DT_COMMENT_RE.sub("", _ID_STRIP_RE.sub("", res.datetime_str)).strip())
    sod  = _e(f"そうだねx{res.sodane}" if res.sodane > 0 else "+")
    exp  = f'<span class="expiry">&nbsp;{_e(res.expiry_str)}</span>' \
           if is_op and res.expiry_str else ""
    _eid = _e(res.id_str)
    if res.id_str:
        _cnt = (id_counts or {}).get(res.id_str, 0)
        _cnt_html = f'<span class="post-id-count">[{_cnt}]</span>' if _cnt > 1 else ''
        # ID出現回数が閾値以上なら赤字クラスを付与
        _warn_cls = ' post-id-warn' if (id_warn_count and _cnt >= id_warn_count) else ''
        id_html = (
            f'<span class="post-id{_warn_cls}" data-id="{_eid}" '
            f'onclick="showIdExtraction(\'{_eid}\')">' 
            f'<span class="post-id-prefix">ID:</span>'
            f'<span class="post-id-value">{_eid}</span>'
            f'{_cnt_html}'
            f'</span>'
        )
    else:
        id_html = ''
    _del_mark = '<span class="del-done">del済</span>' if _is_del_done else ''
    hdr_html = (
        f'<div class="header">'
        f'{rsc_html}'
        f'{csb_html}'
        f'{name_block if has_name_field else ""}'
        f'<span class="dt">{dt}</span>'
        f'{name_block if not has_name_field else ""}'
        f'{id_html}'
        f'<a class="no" href="#r{no}" onclick="delRes({no},this);return false;">No.{no}</a>'
        f'{_del_mark}'
        f'<button class="sod" id="sod{no}" onclick="sodane({no})">{sod}</button>'
        f'{exp}'
        f'</div>'
    )

    # ── サムネイル: 動画はインライン <video>、画像は <img> ──
    img_html = ""
    if (res.thumb_url and res.image_url and img_tab_idx is not None):
        tu = _e(res.thumb_url)
        eu = _e(res.image_url)
        if _is_video(res.image_url):
            # 左クリック・中クリック → VideoPlayerWindow で再生
            img_html = (
                f'<div class="thumb video-thumb" data-video="{eu}" data-poster="{tu}"'
                f' onclick="playVideoInline_footer(\'{eu}\')"'
                f' onmousedown="if(event.button===1){{event.preventDefault();playVideoInline_footer(\'{eu}\');}}">'
                f'<img src="{tu}" loading="lazy">'
                f'<span class="play-btn">&#9654;</span>'
                f'</div>'
            )
        else:
            _tw = getattr(res, "thumb_w", 0) or 0
            _th = getattr(res, "thumb_h", 0) or 0
            # サムネ寸法を明示（futaba原本と同様）。no_thumb保存ログで
            # サムネ=本画像のとき等倍表示になるのを防ぐ
            # aspect-ratio も明示することで、画像読み込み後に本来の縦横比が
            # height:auto に優先適用されて表示が崩れる（潰れた画像が縦長になる等）のを防ぐ
            # 寸法不明（JSON差分API由来の新着レス・旧バージョン保存ログ等で
            # thumb_w/h が無い）の場合は max-width/height で上限を設け、
            # 本画像が等倍（フルサイズ）表示されるのを防ぐ。
            _dim = (f' width="{_tw}" height="{_th}" style="aspect-ratio:{_tw}/{_th}"'
                    if (_tw > 0 and _th > 0)
                    else ' style="max-width:250px;max-height:250px;width:auto;height:auto"')
            img_html = (
                f'<div class="thumb">'
                f'<img src="{tu}"{_dim} loading="lazy" data-full="{eu}" '
                f'onerror="thumbFB(this)" '
                f'onclick="openImg(\'{eu}\',{img_tab_idx})" '
                f'onmousedown="if(event.button===1){{event.preventDefault();openImgBg(\'{eu}\',{img_tab_idx});}}">'
                f'</div>'
            )

    # ── あいもげの2枚目からの添付: サムネを1枚目の横に並べる ──
    # （本文の後ろの「[添付n] URL」の行から作り、その行は本文には出さない。返信は .content の
    #   横並び、スレ本文はサムネの左寄せで、どちらも1枚目の右へ並ぶ）
    _extras = _aimg_extra_attachments(res)
    if _extras:
        _box = 250 if is_op else 125
        for _src_v, _th_v, _real in _extras:
            _xi = len(img_list)
            img_list.append({"url": _src_v, "name": _real.rsplit("/", 1)[-1].split("?", 1)[0],
                             "res_no": no, "comment": ""})
            _es, _et = _e(_src_v), _e(_th_v)
            _lim = f'style="max-width:{_box}px;max-height:{_box}px;width:auto;height:auto"'
            if _is_video(_real):
                img_html += (
                    f'<div class="thumb video-thumb aimg-extra" data-video="{_es}" data-poster="{_et}"'
                    f' onclick="playVideoInline_footer(\'{_es}\')">'
                    f'<img src="{_et}" {_lim} loading="lazy">'
                    f'<span class="play-btn">&#9654;</span></div>')
            else:
                img_html += (
                    f'<div class="thumb aimg-extra">'
                    f'<img src="{_et}" {_lim} loading="lazy" data-full="{_es}" '
                    f'onerror="this.onerror=null;this.src=this.getAttribute(\'data-full\')" '
                    f'onclick="openImg(\'{_es}\',{_xi})" '
                    f'onmousedown="if(event.button===1){{event.preventDefault();openImgBg(\'{_es}\',{_xi});}}">'
                    f'</div>')

    # ── コメント: 削除レスは削除理由とレス内容を分離 ──
    if res.is_deleted and getattr(res, "deleted_preserved", False):
        # 削除で本文がサーバから消えたが、削除前の本文を保持している。
        # 本文をフル整形(引用色・リンク等)で表示し、先頭に削除理由バッジを付す。
        _reason = getattr(res, "deleted_reason", "") or "削除済み"
        _com_html = res.comment_html or ""
        if _extras:
            _com_html = _strip_aimg_extra_lines(_com_html)
        if ng_filter is not None:
            _com_html = _apply_replace_to_html(_com_html, ng_filter)
        _body_com = _comment_html(_com_html, _uploaders=uploaders,
                                  _img_list=img_list, _res_no=no)
        _oin = getattr(res, "deleted_orig_image_name", "")
        _imgnote = f'<div class="del-imgnote">削除された画像: {_e(_oin)}</div>' if _oin else ""
        com = (f'<span class="del-reason">{_e(_reason)}</span>'
               + (f'<br>{_body_com}' if _body_com else "")
               + _imgnote)
    elif res.is_deleted:
        _bq_html = res.comment_html or ""
        # comment_html = <blockquote><font color="#ff0000">理由</font><br>内容</blockquote>
        # BeautifulSoupでパースして分離
        try:
            from bs4 import BeautifulSoup as _BS
            _bq_soup = _BS(_bq_html, "html.parser")
            _bq = _bq_soup.find("blockquote") or _bq_soup
            _font = _bq.find("font", color="#ff0000")
            if _font:
                _reason_txt = _font.get_text(strip=True)
                # fontタグとその直後の<br>を除去してレス内容を取得
                _font.extract()
                for _br in _bq.find_all("br", limit=1):
                    _br.extract()
                    break
            else:
                _reason_txt = ""
            # 引用行は span.qt にする（▼の引用先の取り違えを防ぐ）
            _body_html = _deleted_body_html(_bq)
        except Exception:
            _reason_txt = ""
            _body_html = _e((res.comment_text or "").strip())
        _reason_part = f'<span class="del-reason">{_e(_reason_txt) if _reason_txt else "削除済み"}</span>'
        _body_part   = f'<span class="del-content">{_body_html}</span>' if _body_html else ""
        com = _reason_part + (f'<br>{_body_part}' if _body_part else "")
    else:
        com_html = res.comment_html or ""
        if _extras:
            com_html = _strip_aimg_extra_lines(com_html)   # サムネにしたので本文からは外す
        # 置換/芝刈り置換NGをテキストノードのみに適用
        if ng_filter is not None:
            com_html = _apply_replace_to_html(com_html, ng_filter)
        com = _comment_html(com_html, _uploaders=uploaders,
                              _img_list=img_list, _res_no=no)

    # ── フッター ──
    elapsed      = _elapsed(res.datetime_str)
    elapsed_html = f" / {_e(elapsed)}" if elapsed else ""

    # 画像・動画リンク（画像ありのレスのみ）
    media_html = ""
    if res.image_url and img_tab_idx is not None:
        eu = _e(res.image_url)
        if _is_video(res.image_url):
            # 動画: クリックで VideoPlayerWindow を開く
            media_html = (
                f' - <a href="#" onclick="playVideoInline_footer(\'{eu}\');return false;">動画</a>'
            )
        else:
            # 画像: クリックでそのレスの画像を引用
            media_html = (
                f' - <a href="#" onclick="quoteImg({no});return false;">画像</a>'
            )

    # ID / IP（表示があるレスのみ・クリックで返信ウィンドウに引用）
    idip_html = ""
    _id = getattr(res, 'id_str', '')
    _ip = getattr(res, 'ip_str', '')
    if _id:
        idip_html = f' - <a class="idip" href="#" onclick="quoteIdIp({no});return false;">ID:{_e(_id)}</a>'
    elif _ip:
        idip_html = f' - <a class="idip" href="#" onclick="quoteIdIp({no});return false;">IP:{_e(_ip)}</a>'

    ft_html = (
        f'<div class="footer">'
        f'RES <a href="#" onclick="quoteNo({no});return false;">番号</a>'
        f' - <a href="#" onclick="quoteComment({no});return false;">コメント</a>'
        f'{media_html}'
        f'{idip_html}'
        f' / <a class="ng" href="#" onclick="ngRes({no});return false;">NG</a>'
        f'{elapsed_html}'
        f'</div>'
    )

    # ── 構造組み立て ──
    if is_op:
        if img_html:
            body = (
                f'{img_html}'
                f'<div class="op-text">'
                f'{hdr_html}'
                f'<div class="comment">{com}</div>'
                f'{ft_html}'
                f'</div>'
            )
        else:
            body = (
                f'{hdr_html}'
                f'<div class="comment">{com}</div>'
                f'{ft_html}'
            )
        # 仕切り線はop-text内末尾（画像右のコンテンツ下）に配置
        if img_html:
            body = (
                f'{img_html}'
                f'<div class="op-text">'
                f'{hdr_html}'
                f'<div class="comment">{com}</div>'
                f'{ft_html}'
                f'{divider_html}'
                f'</div>'
            )
        else:
            body = (
                f'{hdr_html}'
                f'<div class="comment">{com}</div>'
                f'{ft_html}'
                f'{divider_html}'
            )
        return f'<div class="res op" id="r{no}">{fi_html}{body}</div>\n'
    else:
        has_cls = ""
        if res.image_url: has_cls += " has-img"
        if res.comment_html and (">>" in res.comment_html or "qt" in res.comment_html): has_cls += " has-qt"
        img_attr = f' data-img="{res.image_name}"' if res.image_name else ""
        # NG非表示レス（手動NG/NGワード/NG画像）は display:none で隠す。
        # スレッドでは見えないが、このレスを引用しているレスの引用ポップアップ
        # （クローン元）として中身が必要。本文は出さず「削除理由（NG理由）」のみ
        # を表示する。
        # NGと分かる1行を出す設定（ng_thread_mark）: 隠す代わりに番号の行と理由を出し、
        # 中身は <template> にしまっておく（［見る］で出す → ngOpen）。<template> の
        # 中は画面にも querySelectorAll にも出ないので、画像も読まれず、画像の一覧や
        # オンマウス拡大などからは今までどおり隠れたままになる
        _ng_mark = bool((_manual_hidden or _ng_reason)
                        and getattr(ng_settings, "ng_thread_mark", False))
        _styles = []
        if ng_style: _styles.append(ng_style)
        if (_manual_hidden or _ng_reason) and not _ng_mark:
            _styles.append("display:none")
        style_attr = f' style="{";".join(_styles)}"' if _styles else ""
        if (_manual_hidden or _ng_reason) and "ng-hidden" not in ng_class:
            ng_class += " ng-hidden"
        if _ng_mark:
            # ng-hidden は付けない（user.css にも「.res.ng-hidden を隠す」があり、
            # 利用者の手元の user.css は直せないため、別の名前にする）
            ng_class = ng_class.replace(" ng-hidden", "") + " ng-mark"
        _ngi_attr = f' data-ng-info="{_e(_ng_info)}"' if _ng_info else ""
        if _ng_reason:
            # 理由のみ表示（本文・画像・フッターは出さない）
            _open = ''
            _orig = ''
            if _ng_mark:
                _open = (' <a class="ng-open" href="#" title="このレスの中身を出す"'
                         ' onclick="ngOpen(this);return false;">［見る］</a>')
                _orig = (f'<template class="ng-orig">{fi_sub}<div class="content">{img_html}'
                         f'<div class="comment">{com}</div></div>{ft_html}</template>')
            ct_html = (f'<div class="content">'
                       f'<span class="del-reason">{_e(_ng_reason)}</span>{_open}</div>')
            return (f'<div class="res {bg_class}{has_cls}{ng_class}" id="r{no}"'
                    f'{img_attr}{style_attr}{_ngi_attr}>{hdr_html}{ct_html}{_orig}</div>\n')
        ct_html = f'<div class="content">{img_html}<div class="comment">{com}</div></div>'
        return f'<div class="res {bg_class}{has_cls}{ng_class}" id="r{no}"{img_attr}{style_attr}{_ngi_attr}>{hdr_html}{fi_sub}{ct_html}{ft_html}</div>\n'


def res_fragment_html(res_list: list, img_list_base: list,
                      uploaders: list = None,
                      ng_filter=None, ng_settings=None,
                      hidden_nos: set = None,
                      id_counts: dict = None,
                      has_name_field: bool = True,
                      my_nos: set = None,
                      id_warn_count: int = 0,
                      del_nos: set = None,
                      ng_reveal: bool = False) -> tuple[list[str], list]:
    """新着レス群を HTML 断片のリストに変換する（差分更新用）。

    Parameters
    ----------
    res_list : 新着 ResData のリスト（OP を含まない）
    img_list_base : 既存の img_list（新着分はここに append される）
    uploaders / ng_filter / ng_settings / hidden_nos / id_counts :
        render_res に渡す各種設定

    Returns
    -------
    (fragments, img_list_base)
        fragments  : 各レスの HTML 断片文字列リスト
        img_list_base : 新着分が追記された img_list
    """
    fragments = []
    new_count = len(res_list)
    for res in res_list:
        frag = render_res(res, is_op=False, img_list=img_list_base,
                          uploaders=uploaders,
                          ng_filter=ng_filter, ng_settings=ng_settings,
                          hidden_nos=hidden_nos, id_counts=id_counts,
                          has_name_field=has_name_field,
                          my_nos=my_nos,
                          id_warn_count=id_warn_count,
                          del_nos=del_nos,
                          ng_reveal=ng_reveal)
        fragments.append(frag)
    return fragments, img_list_base


def thread_to_html(thread, show_deleted: bool = False,
                   user_css: str = "", uploaders: list = None,
                   ng_filter=None, ng_settings=None,
                   hidden_nos: set = None,
                   scroll_bottom_count: int = 5,
                   footer_html: str = "",
                   my_nos: set = None,
                   for_save: bool = False,
                   id_warn_count: int = 0,
                   scroll_top_count: int = 0,
                   del_nos: set = None,
                   ng_reveal: bool = False,
                   blur_res: bool = False,
                   blur_ul: bool = False,
                   blur_level: str = "mid",
                   pseudo_expiring: bool = False,
                   hide_expiry: bool = False,
                   sort_by_sodane: bool = False) -> tuple[str, list]:
    """ThreadData → (HTML文字列, 画像リスト)"""
    img_list: list = []
    rows = []
    # 描画順: そうだね順ONならOP先頭固定＋残りをそうだね降順（同数は投稿順=安定ソート）。
    # 新着「ここから」仕切り線は並びが変わると位置が無意味なので出さない。
    if sort_by_sodane and len(thread.res_list) > 1:
        _draw_list = [thread.res_list[0]] + sorted(
            thread.res_list[1:], key=lambda r: r.sodane, reverse=True)
    else:
        _draw_list = thread.res_list
    deleted_count = sum(1 for r in thread.res_list[1:] if r.is_deleted)
    # ID ごとの投稿件数を事前集計
    id_counts: dict[str, int] = {}
    for r in thread.res_list:
        if r.id_str:
            id_counts[r.id_str] = id_counts.get(r.id_str, 0) + 1
    _has_name = getattr(thread.board, 'has_name_field', True)
    # 新着件数を事前集計（仕切り線の N件 表示用）。ログ保存時は仕切り線を出さない
    _new_count = 0 if (for_save or sort_by_sodane) else sum(
        1 for r in thread.res_list if r.is_new and not r.is_op)
    _divider_inserted = False
    # OP直後から新着が始まる場合、仕切り線をOP内に埋め込む
    _op_divider = ""
    if _new_count > 0 and len(thread.res_list) >= 2 and thread.res_list[1].is_new:
        _op_divider = (
            f'<div class="new-res-divider">'
            f'─────── 新着ここから {_new_count}件 ───────'
            f'</div>'
        )
        _divider_inserted = True
    for i, res in enumerate(_draw_list):
        # 最初の is_new レスの直前に仕切り線を挿入（OP直後以外）
        if _new_count > 0 and not _divider_inserted and res.is_new and not res.is_op:
            rows.append(
                f'<div class="new-res-divider">'
                f'─────── 新着ここから {_new_count}件 ───────'
                f'</div>'
            )
            _divider_inserted = True
        rows.append(render_res(res, is_op=(i == 0), img_list=img_list,
                               uploaders=uploaders,
                               ng_filter=ng_filter, ng_settings=ng_settings,
                               hidden_nos=hidden_nos,
                               id_counts=id_counts,
                               has_name_field=_has_name,
                               my_nos=my_nos,
                               id_warn_count=id_warn_count,
                               del_nos=del_nos,
                               ng_reveal=ng_reveal,
                               divider_html=_op_divider if i == 0 else ""))
        if i == 0 and not for_save:
            rows.append('<!--aisum-->')   # AI要約の欄を入れる所（読み込む時に差し替える）
    rows.append('<div class="thread-end"></div>')
    # 落ちかけ判定: contdispを赤字にするJSが存在する = thread.is_expiring
    # 仮赤字(pseudo_expiring)設定ONで保存残りが少ない場合も同じバナーを出す
    # 既に落ちたスレでは出さない（「もうすぐ消えます」と「落ちました」が並ぶし、
    # 出るか出ないかがモデルの持ち物次第で変わって見えるため）
    is_expiring = (thread.is_expiring or pseudo_expiring) and not hide_expiry
    if is_expiring:
        rows.append(
            f'<div class="expiry-banner">'
            f'このスレは古いので、もうすぐ消えます。'
            f'</div>'
        )
    body = "\n".join(rows)
    # ── body クラス（IDの色分け） ───────────────────────────────────────
    op_email = (thread.res_list[0].email or "").strip() if thread.res_list else ""
    any_id   = any(r.id_str for r in thread.res_list)
    # 「ID表示」「id表示」など大文字小文字混在に対応
    if op_email.lower() == "id表示" and any_id:
        body_class = ' class="id-board"'         # 通常IDあり板
    elif any_id:
        body_class = ' class="op-no-id"'         # OP無IDなのにIDあり
    else:
        body_class = ''
    # 表示モードの目印（user.css からモード別に指定できるようにする）と
    # サムネぼかし（グロ画像対策・板ごとの設定）: どちらも body クラスで効かせる
    # rp-* はポップアップ用（返信モードの設定）。このページ自体が返信モードなので
    # 同じ値になるが、画像/引用モードでも同じクラスが付く（そちらは _page_body_class）。
    _lv = blur_level or "mid"
    # show_deleted: 「削除:見る」の状態。作り直しでも消えないよう最初から付ける
    # （付けないと、NGの使う/解除など全体を描き直すたびに勝手に隠れる）
    # 新着の目印（0=通常 1=控えめ 2=表示しない）は body クラスで切り替える。
    # 目印を消すだけでクラス自体は残すので、「新着の先頭へ移動」や更新時の
    # 仕切り線の張り直しはそのまま動く。
    try:
        _nr = int(getattr(ng_settings, "new_res_mark_style", 0) or 0)
    except (TypeError, ValueError):
        _nr = 0
    _bc = (["m-reply", f"blur-{_lv}", f"rp-{_lv}"]
           + (["show-deleted"] if show_deleted else [])
           + (["blur-res", "rp-res"] if blur_res else [])
           + (["blur-ul", "rp-ul"] if blur_ul else [])
           + (["nr-plain"] if _nr == 1 else (["nr-off"] if _nr == 2 else [])))
    _add = " ".join(_bc)
    body_class = (body_class.replace('class="', f'class="{_add} ')
                  if body_class else f' class="{_add}"')
    _usr = f'<style id="__usercss">{user_css}</style>' if user_css else ''
    _scroll_js = _make_scroll_bottom_js(scroll_bottom_count, scroll_top_count)
    # テーマCSS変数を注入（ThemeManagerが利用可能なら）
    try:
        from futaba2b_const import ThemeManager as _TM
        _theme_vars = f'<style>{_TM.thread_css_vars()}</style>'
    except Exception:
        _theme_vars = ''
    html = (
        f'<!DOCTYPE html><html><head><meta charset="utf-8">'
        f'<style>{THREAD_CSS}</style>'
        f'{_theme_vars}'
        f'{_usr}'
        f'<script>{ID_POPUP_JS}</script>'
        f'{WEBCHANNEL_JS}'
        f'{img_cache_root_js()}'
        f'<script>{_scroll_js}</script>'
        f'</head><body{body_class}>{body}{footer_html}</body></html>'
    )
    return html, img_list


# ══════════════════════════════════════════════════════════════════════════════
# カタログ HTML 生成
# ══════════════════════════════════════════════════════════════════════════════

def _make_scroll_bottom_js(n: int = 5, top_n: int = 0) -> str:
    """スクロール末尾/先頭検知JSを返す（<script>タグなし、中身のみ）
    n=末尾スクロール更新の必要回数（0=無効）, top_n=先頭スクロール更新の必要回数（0=無効）"""
    n = int(n); top_n = int(top_n)
    return (
        f'(function(){{'
        f'  var NEED={n},TOPNEED={top_n},THRESHOLD=80,COOLDOWN=1000;'
        f'  var count=0,topCount=0,cooling=false,_indTimer=null;'
        f'  function _getInd(){{'
        f'    var el=document.getElementById("_scroll_ind");'
        f'    if(!el){{'
        f'      el=document.createElement("div");el.id="_scroll_ind";'
        f'      el.style.cssText="position:fixed;right:18px;background:rgba(0,0,0,.62);'
        f'color:#fff;font-size:11pt;font-weight:bold;padding:5px 13px;border-radius:16px;'
        f'pointer-events:none;opacity:0;transition:opacity 0.18s;z-index:99999;white-space:nowrap;";'
        f'      document.body.appendChild(el);'
        f'    }}'
        f'    return el;'
        f'  }}'
        f'  function _setIndPos(el,atTop){{'
        f'    if(atTop){{el.style.top="18px";el.style.bottom="auto";}}'
        f'    else{{el.style.bottom="18px";el.style.top="auto";}}'
        f'  }}'
        f'  function _showInd(r,need,atTop){{'
        f'    var el=_getInd();_setIndPos(el,atTop);'
        f'    if(r<=0){{el.textContent="\U0001f504 更新";el.style.opacity="1";'
        f'      clearTimeout(_indTimer);_indTimer=setTimeout(function(){{el.style.opacity="0";}},900);'
        f'    }}else{{'
        f'      var done=need-r,dots="\u25cf".repeat(done)+"\u25cb".repeat(r);'
        f'      el.textContent=dots+" 更新";el.style.opacity="1";'
        f'      clearTimeout(_indTimer);_indTimer=setTimeout(function(){{el.style.opacity="0";}},1200);'
        f'    }}'
        f'  }}'
        f'  window._scrollBottomSetCount=function(n){{'
        f'    NEED=Math.max(0,parseInt(n)||0);count=0;'
        f'    var el=document.getElementById("_scroll_ind");if(el)el.style.opacity="0";'
        f'  }};'
        f'  window._scrollTopSetCount=function(n){{'
        f'    TOPNEED=Math.max(0,parseInt(n)||0);topCount=0;'
        f'    var el=document.getElementById("_scroll_ind");if(el)el.style.opacity="0";'
        f'  }};'
        # 数える所は window._sbWheel(下向きの量, カーソルの下の要素) にまとめる。
        # 返信ウインドウが前面の時は、本体がホイールを横取りしてページを動かすので
        # ページに wheel が届かない。その時は本体がこれを直接呼んで数えさせる
        f'  window._sbWheel=function(dy,t){{'
        f'    if(cooling)return;'
        # 引用・ID・del のポップアップや抽出パネルの上のホイールは、その中を
        # 読むためのもの。ページが下端（上端）でも更新の回数に数えない
        f'    if(t&&t.closest&&t.closest("._rp,.id-popup,.extract-panel,#del-pop,.ctx-menu"))return;'
        f'    var fromBottom=document.documentElement.scrollHeight-window.scrollY-window.innerHeight;'
        f'    if(NEED>0&&fromBottom<=THRESHOLD&&dy>0){{'
        f'      topCount=0;count++;'
        f'      if(count>=NEED){{'
        f'        count=0;cooling=true;_showInd(0,NEED,false);'
        f'        setTimeout(function(){{cooling=false;}},COOLDOWN);'
        f'        if(typeof _b==="function")_b("scrollBottom",[]);'
        f'      }}else{{_showInd(NEED-count,NEED,false);}}'
        f'    }}else if(TOPNEED>0&&window.scrollY<=THRESHOLD&&dy<0){{'
        f'      count=0;topCount++;'
        f'      if(topCount>=TOPNEED){{'
        f'        topCount=0;cooling=true;_showInd(0,TOPNEED,true);'
        f'        setTimeout(function(){{cooling=false;}},COOLDOWN);'
        f'        if(typeof _b==="function")_b("scrollTop",[]);'
        f'      }}else{{_showInd(TOPNEED-topCount,TOPNEED,true);}}'
        f'    }}else{{if(count!==0||topCount!==0){{count=0;topCount=0;var el=document.getElementById("_scroll_ind");if(el)el.style.opacity="0";}}}}'
        f'  }};'
        f'  window.addEventListener("wheel",function(e){{window._sbWheel(e.deltaY,e.target);}},{{passive:true}});'
        f'}})();'
    )


def is_ng_catalog_entry(e, ng_filter, ng_settings) -> bool:
    """カタログのスレをNG（隠す）と見なすか。

    catalog_to_html と CatalogView の両方から呼ぶ。判定を1か所にまとめて
    おかないと、表示を絞る側と隠す側で食い違う。"""
    if ng_filter is None:
        return False
    # URLの直接NG登録は ng_catalog_empty モードに関係なく常にNG
    url = getattr(e, "thread_url", "")
    if url and ng_settings and url in getattr(ng_settings, "ng_thread_urls", []):
        return True
    # スレ画がNG画像なら、ng_catalog_empty モードに関わらず常にNG
    # （画像を指定して消したいのに設定次第で出るのは分かりにくいため）
    try:
        if ng_filter.classify_catalog_image(e) == "ng":
            return True
    except Exception:
        pass
    # ng_catalog_empty: 0=空タイトルのみNG, 1=NGワードに一致, 2=何もしない
    _mode = getattr(ng_settings, "ng_catalog_empty", 2) if ng_settings else 2
    if _mode == 0:
        return not (getattr(e, "title", "") or "").strip()
    elif _mode == 1:
        return ng_filter.is_ng_catalog(e)
    return False


# 動く画像の元の画像を、裏で（Image で）読み終えてから渡す係。カタログとスレで使う。
#   window._anPre(url, 読めた時, 読めなかった時)
# 元の画像は大きい（あいもげは数 MB・置き場から毎秒 300KB ほど）ので、同時に取りに行くのは
# 2本まで。後から頼まれた物（いま画面に入った物）を先にする。読めた後に <img> の src を
# 入れ替えるので、読み終わるまではサムネが出ている。同じ URL の頼みは1本にまとめる。
# 読めた物は、ページの中の控えから来るよう、渡した後もしばらく Image を持っておく。
ANIM_PRELOAD_JS = r"""(function(W){
    if (W._anPre) return;
    var Q = W._anPreQ = {run: 0, max: 2, wait: [], cb: {}, bad: {}, hold: {}, ask: {}, got: {}};
    function fin(u, good, s) {
        var cs = Q.cb[u] || []; delete Q.cb[u];
        if (!good) Q.bad[u] = 1;
        else Q.got[u] = s || u;
        cs.forEach(function(c) { var f = good ? c[0] : c[1]; try { if (f) f(s || u); } catch (e) {} });
        setTimeout(function() { delete Q.hold[u]; }, 15000);
        Q.run--; pump();
    }
    /* 画面の近くに、まだ読み込み中のサムネがあるか。元の画像を取りに行くと置き場への
       通り道（同時につなげる数）を長く使うので、サムネを先に出し終える */
    function thumbsBusy() {
        var h = W.innerHeight || 800, ims = document.images;
        for (var i = 0; i < ims.length; i++) {
            var im = ims[i];
            if (im.complete || !im.getAttribute('src')) continue;
            if (im.getAttribute('data-anim') === '1' || im.getAttribute('data-anim-st') === '1') continue;
            var r = im.getBoundingClientRect();
            if (r.bottom > -300 && r.top < h + 300) return true;
        }
        return false;
    }
    function pump() {
        if (Q.run < Q.max && Q.wait.length && !Q.tm) {
            if (!Q.since) Q.since = Date.now();
            if (thumbsBusy() && Date.now() - Q.since < 8000) {   /* 8秒より長くは待たない */
                Q.tm = setTimeout(function() { Q.tm = 0; pump(); }, 300);
                return;
            }
        }
        Q.since = 0;
        while (Q.run < Q.max && Q.wait.length) {
            var u = Q.wait.pop();
            if (!Q.cb[u]) continue;
            Q.run++;
            ask(u, 0);
        }
    }
    /* 読み込み。s が読めたら s を渡す。読めなければ next（無ければ失敗） */
    function img(u, s, next) {
        var o = new Image();
        Q.hold[u] = o;
        o.onload = function() { fin(u, true, s); };
        o.onerror = function() { if (next) next(); else fin(u, false); };
        o.src = s;
    }
    /* まず 2BP に手元の控え（data/img）から出せるか聞く（W._anFile で返事が来る）。
       控えに無ければ 2BP が取り込んでから返すので、再起動の後も取り直さずに済み、
       スレの先読みと同じ画像を2回取りに行くことも無い。
       2BP とつながる前（ページを開いた直後）は少し待ち、つながらなければ自分で読む */
    function ask(u, n) {
        var b = (typeof bridge !== 'undefined') ? bridge : null;
        if (!/^https?:/i.test(u)) { img(u, u, null); return; }
        if (b && b.animFile) {
            Q.ask[u] = setTimeout(function() {    /* 返事が来なければ自分で読む */
                if (Q.ask[u]) { delete Q.ask[u]; img(u, u, null); }
            }, 180000);
            b.animFile(u);
            return;
        }
        if (n < 15) { setTimeout(function() { ask(u, n + 1); }, 200); return; }
        img(u, u, null);
    }
    W._anFile = function(u, f) {
        if (!Q.ask[u]) return;
        clearTimeout(Q.ask[u]); delete Q.ask[u];
        if (f) img(u, f, function() { img(u, u, null); });   /* 控えが読めなければ元の URL */
        else img(u, u, null);
    };
    /* ok には、出す場所（控えの file:// か元の URL）を渡す */
    W._anPre = function(u, ok, ng) {
        if (!u) return;
        if (Q.bad[u]) { if (ng) ng(); return; }
        if (Q.got[u]) { var g = Q.got[u]; setTimeout(function() { if (ok) ok(g); }, 0); return; }
        if (Q.cb[u]) {
            Q.cb[u].push([ok, ng]);
            var i = Q.wait.indexOf(u);
            if (i >= 0) { Q.wait.splice(i, 1); Q.wait.push(u); }   /* 頼み直された物を先に */
            return;
        }
        Q.cb[u] = [[ok, ng]];
        Q.wait.push(u);
        pump();
    };
})(window);"""

# カタログの動く GIF（data-anim-src のセル）。画面に入りそうになったら元の画像を裏で読み、
# 読めたら入れ替える。中身だけ入れ替える描き直しで来たセルも MutationObserver で拾う
_CAT_ANIM_JS = r"""(function(W){
    function go(im) {
        var u = im.getAttribute('data-anim-src');
        if (!u || im.getAttribute('data-anim-st')) return;
        im.setAttribute('data-anim-st', 'w');
        W._anPre(u, function(s) {
            if (!im.isConnected) return;
            var t = im.getAttribute('src') || '';
            im.setAttribute('data-anim-st', '1');
            im.setAttribute('data-cat-thumb', t);   /* NG画像の登録はサムネで */
            im.onerror = function() {        /* 念のため: 出せなければサムネに戻す */
                this.onerror = null; this.classList.remove('cat-anim');
                this.style.maxWidth = this.style.maxHeight = ''; this.src = t;
            };
            im.classList.add('cat-anim');
            im.style.maxWidth = im.style.maxHeight = 'calc(var(--thumb-w,84px) - 4px)';
            im.src = s || u;
        }, function() { im.setAttribute('data-anim-st', 'x'); });
    }
    function start() {
        if (!('IntersectionObserver' in W)) return;
        var obs = new IntersectionObserver(function(ents) {
            ents.forEach(function(en) {
                if (!en.isIntersecting) return;
                obs.unobserve(en.target); go(en.target);
            });
        }, {rootMargin: '200px 0px'});
        function scan(root) {
            if (!root || !root.querySelectorAll) return;
            if (root.matches && root.matches('img[data-anim-src]')) obs.observe(root);
            root.querySelectorAll('img[data-anim-src]').forEach(function(im) { obs.observe(im); });
        }
        scan(document);
        if ('MutationObserver' in W) {
            new MutationObserver(function(ms) {
                ms.forEach(function(m) { m.addedNodes.forEach(function(n) { if (n.nodeType === 1) scan(n); }); });
            }).observe(document.body, {childList: true, subtree: true});
        }
    }
    if (document.body) start(); else document.addEventListener('DOMContentLoaded', start);
})(window);"""


def catalog_to_html(entries: list, char_limit: int = 6, img_size: int = 84,
                     cols: int = 0, read_counts: dict = None,
                     thread_read_counts: dict = None,
                     search_sections=None,
                     user_css: str = "",
                     ng_filter=None, ng_settings=None,
                     nowrap_title: bool = False,
                     scroll_bottom_count: int = 30,
                     scroll_top_count: int = 0,
                     footer_html: str = "",
                     hover_zoom: bool = False,
                     hover_comment: bool = False,
                     show_email: bool = False,
                     show_badge: bool = False,
                     quarantine_section: bool = False,
                     common_id_section: bool = False,
                     reverse_ng_section: bool = False,
                     ng_section: bool = False,
                     history_mode: bool = False,
                     self_post_section: bool = False,
                     text_right: bool = False,
                     anim_gif: bool = False,
                     show_tags: bool = False,
                     show_board_icon: bool = True) -> str:
    """
    show_tags: True なら、あいもげのスレのタグ（e.disp_tags）をレス数の下に出す
    show_board_icon: False なら、総合（全板）の板のアイコン（e.board_icon）を出さない
    anim_gif: True なら、動く GIF のスレ（e.anim_url があるスレ）は元の画像をセルに出して動かす
              （大きさはサムネと同じに抑える。オンマウス拡大などは今までどおり thumb_url）
    search_sections: None | (matched_list, unmatched_list)
    指定された場合、matched を上にセクション表示する
    正規表現は呼び出し元で処理済み
    ng_filter: NgFilter インスタンス（Noneの場合はNG非表示なし）
    ng_settings: AppSettings インスタンス
    """

    # NG設定の取得
    _ng_pack        = getattr(ng_settings, "ng_catalog_pack",  True)  if ng_settings else True
    _ng_empty_mode  = getattr(ng_settings, "ng_catalog_empty", 2)     if ng_settings else 2
    # 逆NG通知色（未読/既読）
    _rev_unread_bg     = getattr(ng_settings, "ng_reverse_unread_bg",     "#9B59B6") if ng_settings else "#9B59B6"
    _rev_unread_border = getattr(ng_settings, "ng_reverse_unread_border", "")        if ng_settings else ""
    _rev_read_bg       = getattr(ng_settings, "ng_reverse_read_bg",       "#E8E8E8") if ng_settings else "#E8E8E8"
    _rev_read_border   = getattr(ng_settings, "ng_reverse_read_border",   "")        if ng_settings else ""
    _use_default       = getattr(ng_settings, "ng_reverse_use_default_color", True)  if ng_settings else True
    # 「NGで隠したスレ」まとめの中の並べ替え（"" / "word" / "image"）
    _ng_order          = getattr(ng_settings, "catalog_ng_section_order", "")        if ng_settings else ""
    if _ng_order not in ("word", "image"):
        _ng_order = ""

    _ng_hidden: list = []   # NGで隠したスレ（最下部にまとめる用）

    def _is_ng_entry(e) -> bool:
        return is_ng_catalog_entry(e, ng_filter, ng_settings)

    _rev_memo: dict = {}

    def _is_reverse_ng(e) -> bool:
        """逆NG（ピックアップ）に当たるスレか。件名と本文、スレ画の両方を見る。
        まとめ表示と色付けの両方から呼ぶので、エントリ単位で覚えておく。"""
        if ng_filter is None:
            return False
        _k = id(e)
        _v = _rev_memo.get(_k)
        if _v is not None:
            return _v
        _v = bool(ng_filter.is_reverse_ng_catalog(e, title_chars=char_limit))
        if not _v:
            # スレ画が逆NG画像でもピックアップする（件名と同じ扱い）
            try:
                _v = (ng_filter.classify_catalog_image(e) == "reverse_ng")
            except Exception:
                _v = False
        _rev_memo[_k] = _v
        return _v

    def _pull_reverse_ng(elist):
        """reverse_ng_section=True のとき逆NGスレを分離して上部送りにする。
        戻り値: (rest, [逆NGentries...])（元の並び順を維持）"""
        if not reverse_ng_section or ng_filter is None:
            return elist, []
        rest, rev = [], []
        for e in elist:
            (rev if _is_reverse_ng(e) else rest).append(e)
        return rest, rev

    def _reverse_ng_section(rev):
        """逆NGスレを最上部にまとめて表示する"""
        if not rev:
            return ""
        parts = [f'<div class="sec-hdr rev-hdr">'
                 f'↓ ピックアップ（逆NG） ({len(rev)}件)</div>']
        parts.extend(_make_entry(e) for e in rev)
        parts.append('<div class="sec-div"></div>')
        return "".join(parts)

    def _make_entry(e, extra_cls: str = "", note: str = "") -> str:
        title    = (e.title or "")[:char_limit]
        tu       = _e(e.thumb_url or "")
        url      = _e(e.thread_url or "")
        _au      = _e(getattr(e, "anim_url", "") or "") if anim_gif else ""
        if tu and _au:
            # 動く GIF: まずサムネを出し、元の画像（大きい）は裏で読み終えてから入れ替える
            # （_CAT_ANIM_JS・ANIM_PRELOAD_JS）。あいもげの元の画像は数 MB あり、置き場から
            # 毎秒 300KB ほどでしか来ないので、いきなり元の画像を出すと出そろうまで何十秒も
            # かかっていた
            img_elem = f'<img src="{tu}" loading="lazy" data-anim-src="{_au}">'
        else:
            img_elem = f'<img src="{tu}" loading="lazy">' if tu else ""
        res_cnt  = e.res_count
        prev_cnt = (read_counts or {}).get(e.thread_url, 0)
        delta    = max(0, res_cnt - prev_cnt) if prev_cnt else 0
        delta_s  = f'<span class="res-new">+{delta}</span>' if delta > 0 else ""
        # 隔離スレはjsonにレス数が無いため件数を非表示
        _rc_disp = '' if getattr(e, 'is_quarantine', False) else res_cnt


        # エントリのクラス決定
        if e.is_red:
            ecls = "entry red-thread"
        elif getattr(e, 'is_quasi_red', False):
            ecls = "entry quasi-red-thread"
        elif not tu:
            ecls = "entry text-only"
        else:
            ecls = "entry"

        # 既読判定（1度でも閲覧済みなら薄ピンク背景）
        if (thread_read_counts or {}).get(e.thread_url, 0) > 0:
            ecls += " already-read"

        # 逆NGチェック（デフォルト色ONならCSSに任せ、OFFなら既読/未読で色を切り替え）
        _extra_style = ""
        if ng_filter is not None:
            is_rev_ng = _is_reverse_ng(e)
            if is_rev_ng:
                ecls += " reverse-ng"
                if not _use_default:
                    is_read = bool((thread_read_counts or {}).get(e.thread_url, 0) > 0)
                    if is_read:
                        _bg, _border = _rev_read_bg, _rev_read_border
                    else:
                        _bg, _border = _rev_unread_bg, _rev_unread_border
                    styles = []
                    if _border: styles.append(f"border-color:{_border}")
                    if _bg:     styles.append(f"background:{_bg}")
                    if styles:  _extra_style = ";".join(styles)

        ecls += extra_cls
        style_attr = f' style="{_extra_style}"' if _extra_style else ""
        _title_style = (
            ' style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis"'
            if nowrap_title else ''
        )
        # メール欄バッジ（show_email=True: 全表示、False: 非表示）
        _em = (getattr(e, 'email', '') or '').strip()
        if show_email and _em:
            _email_badge = f'<span class="email-badge">[{_e(_em)}]</span>'
        else:
            _email_badge = ''

        # サムネ右上バッジ（show_badge=True のとき。緑=メール欄種別/赤=非ID表示でID実在）
        # 優先: ID表示(緑ID) > ID実在のみ(赤ID) > IP表示(緑IP) > ・3・(緑･3･) > 他(緑他)
        _thumb_badge = ''
        if show_badge:
            _embl  = _em.lower()
            _hasid = bool((getattr(e, 'op_id', '') or '').strip())
            _bt = ''; _bc = ''
            if _hasid:
                # 共通ID(mode=json id)が出ている → 赤IDバッジ優先（ID表示要求の有無を問わず）
                _bt, _bc = 'ID', 'cat-badge-r'
            elif _embl == 'id表示':
                _bt, _bc = 'ID', 'cat-badge-g'
            elif _embl == 'ip表示':
                _bt, _bc = 'IP', 'cat-badge-g'
            elif _em == '・3・':
                _bt, _bc = '･3･', 'cat-badge-g'
            elif _em:
                _bt, _bc = '他', 'cat-badge-g'
            elif 'R18' in (getattr(e, 'tags', None) or []):
                _bt, _bc = 'R18', 'cat-badge-r'     # あいもげの R-18 画像を許したスレ
            if _bt:
                _btt = _e(_em) or ("R-18 画像を許したスレ" if _bt == "R18" else "ID")
                _thumb_badge = f'<span class="cat-badge {_bc}" title="{_btt}">{_bt}</span>'

        # あいもげの動画のスレ: サイトと同じくサムネの右上に「動画」の印（メール欄/IDの印があればその下）
        _video_mark = ''
        if getattr(e, 'is_video', False) and tu:
            _video_mark = (
                f'<span class="cat-badge-video{" below" if _thumb_badge else ""}" title="動画">'
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17 10.5V7a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v10'
                'a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3.5l4 4v-11l-4 4z"/></svg></span>')

        # 隔離スレは右下にオレンジの隔離バッジを表示
        # （履歴表示では隔離合成そのものを行わないため出さない。右下は自書バッジが使う）
        _quar_badge = ''
        if getattr(e, 'is_quarantine', False) and not history_mode:
            _quar_badge = '<span class="cat-badge-quar" title="隔離スレ">隔離</span>'
        # 自分が書き込んだことがあるスレは右下に青の自書バッジ（履歴表示用）
        _self_badge = ('<span class="cat-badge-self" '
                       'title="自分が書き込んだことがあるスレ">自書</span>'
                       if getattr(e, 'has_posted', False) else '')
        # 履歴表示用: 落ち（左上・赤）／キャッシュ有り（左下・緑）
        _dead_badge = ('<span class="cat-badge-dead" title="既に落ちたスレ">落</span>'
                       if getattr(e, 'is_dead', False) else '')
        _cache_badge = ('<span class="cat-badge-cache" '
                        'title="スレのキャッシュが残っています">キャ有</span>'
                        if getattr(e, 'has_cache', False) else '')

        # hover用データ属性とイベント
        _hover_attrs = ""
        if hover_zoom or hover_comment:
            # JS文字列としてエスケープした後、HTML属性値としてもエスケープする。
            # 本文に " が含まれると属性が途中で閉じ、JSが切れて
            # 「Uncaught SyntaxError: Invalid or unexpected token」になり、
            # そのページのJS（ポップアップ/スクロール更新等）が全て止まっていた。
            # U+2028/2029 はJS文字列リテラル内で改行扱いになるため除去する。
            # 改行は \n としてJSリテラルに残し、ポップアップで元の行を保つ。
            def _js_str(v: str) -> str:
                return (str(v or '')
                        .replace('\\', '\\\\').replace("'", "\\'")
                        .replace('\r', '').replace('\n', '\\n')
                        .replace(' ', ' ').replace(' ', ' '))
            # ホバー本文は mode=json のOP本文（全文）。未取得の板・スレでは
            # 従来どおりカタログHTML由来の title にフォールバックする。
            _raw_comment = _js_str(getattr(e, 'op_comment', '') or e.title)
            _raw_thumb   = _js_str(e.thumb_url)
            _raw_url     = _js_str(e.thread_url)
            _enter_js = (f"_b('catHoverEnter',"
                         f"['{_raw_url}','{_raw_thumb}','{_raw_comment}'])")
            _leave_js = "_b('catHoverLeave',[])"
            _hover_attrs = (
                f' onmouseenter="{_e(_enter_js)}"'
                f' onmouseleave="{_e(_leave_js)}"'
            )

        # 右クリックの「スレ文をコピー」「スレ文からNGワード」用に本文を持たせる。
        # mode=json のOP本文が無い板・スレでは件名で代用する。
        _com_attr = _e((getattr(e, 'op_comment', '') or e.title or "")[:1000])
        # 総合（全板）の時だけ: レス数の右に、どの板のスレかのアイコン（右寄せ。読めなければ消す）
        _bi = (getattr(e, 'board_icon', '') or '') if show_board_icon else ''
        _board_icon = (f'<img class="cat-board-icon" src="{_e(_bi)}" alt="{_e(e.board_label or "")}" '
                       f'title="{_e(e.board_label or "")}" loading="lazy" '
                       f'onerror="this.style.display=\'none\'">' if _bi else '')
        # あいもげのタグ（レス数の下）。R18 はサムネ右上の印で分かるので並べない
        _tags_html = ''
        _dt = [t for t in (getattr(e, 'disp_tags', None) or [])
               if str(t).strip() and str(t).strip().upper().replace("-", "") != "R18"]
        if show_tags and _dt:
            _tags_html = ('<div class="entry-tags">' + "".join(
                f'<span>{_e(t)}</span>' for t in _dt) + '</div>')
        return (
            f'<div class="{ecls}"{style_attr} data-url="{url}" '
            f'data-com="{_com_attr}" '
            f'onclick="handleCatClick(\'{url}\',event)" '
            f'onmousedown="handleCatMouseDown(\'{url}\',event)"'
            f'{_hover_attrs}>' +
            f'<div class="entry-img">{img_elem}{_thumb_badge}{_video_mark}{_quar_badge}'
            f'{_dead_badge}{_cache_badge}{_self_badge}</div>' +
            f'<div class="entry-title"{_title_style}>{_e(title)}</div>' +
            (f'<div class="entry-ngnote" title="{_e(note)}">{_e(note)}</div>'
             if note else '') +
            f'<div class="entry-foot"><span>{_rc_disp}</span><span>{delta_s}</span>'
            f'{_email_badge}{_board_icon}</div>' +
            _tags_html +
            f'</div>'
        )

    def _filter_entries(elist):
        """NGエントリを詰める（ng_catalog_packがTrueの場合のみ除外）。
        ng_section=True のときは捨てずに集めて、最下部にまとめて出す。"""
        if not _ng_pack or ng_filter is None:
            return elist
        rest = []
        for e in elist:
            if _is_ng_entry(e):
                if ng_section:
                    _ng_hidden.append(e)
            else:
                rest.append(e)
        return rest

    def _ng_reason_of(e) -> str:
        """NGになった理由の短い文（誤爆に気づくための表示。並べ替えにも使う）"""
        try:
            return ng_filter.get_ng_reason_catalog(
                e, title_chars=char_limit, ng_settings=ng_settings) or ""
        except Exception:
            return ""

    def _ng_sort_key(reason: str) -> int:
        """catalog_ng_section_order による並べ替え用。
        0=上に出す組 / 1=下に出す組 / 2=どちらでもない（手動NG・本文が空など）"""
        if reason.startswith("NGワード"):
            return 0 if _ng_order == "word" else 1
        if reason.startswith("NG画像"):
            return 0 if _ng_order == "image" else 1
        return 2

    def _ng_hidden_section(ngs):
        """NGで隠したスレを最下部にまとめて出す。誤爆に気づけるよう理由も添える。"""
        if not ngs:
            return ""
        _pairs = [(e, _ng_reason_of(e)) for e in ngs]
        if _ng_order:
            # 安定ソートなので、同じ組の中の並びはカタログのままになる
            _pairs.sort(key=lambda p: _ng_sort_key(p[1]))
        parts = ['<div class="sec-div"></div>',
                 f'<div class="sec-hdr ng-hdr">'
                 f'↓ NGで隠したスレ ({len(ngs)}件)</div>']
        for e, _reason in _pairs:
            parts.append(_make_entry(e, extra_cls=" ng-hidden-entry",
                                     note=_reason))
        return "".join(parts)

    def _quar_section(quar):
        """隔離スレを最下部セクションとして描画"""
        if not quar:
            return ""
        return (
            f'<div class="sec-div"></div>'
            f'<div class="sec-hdr quar-hdr">↓ 隔離スレ ({len(quar)}件)</div>'
            + "".join(_make_entry(e) for e in quar)
        )

    def _pull_quar(elist):
        """quarantine_section=True のとき隔離スレを分離（(normal, quar) を返す）"""
        if not quarantine_section:
            return elist, []
        normal = [e for e in elist if not getattr(e, 'is_quarantine', False)]
        quar   = [e for e in elist if getattr(e, 'is_quarantine', False)]
        return normal, quar

    def _pull_common_id(elist):
        """common_id_section=True のとき op_id(ID) が出ているスレを分離して最下部送りにする。
        IDはランダム化されID別グルーピングが無意味になったため、ID別に分けず一括でまとめる。
        戻り値: (rest, [id付きentries...])（元の並び順を維持）"""
        if not common_id_section:
            return elist, []
        rest = []
        idres = []
        for e in elist:
            _cid = (getattr(e, 'op_id', '') or '').strip()
            if _cid:
                idres.append(e)
            else:
                rest.append(e)
        return rest, idres

    def _pull_self_post(elist):
        """self_post_section=True のとき「自書」スレを分離して上部送りにする。
        履歴表示では「キャ有」バッジ等に埋もれて見分けにくいため。
        戻り値: (rest, [自書entries...])（元の並び順を維持）"""
        if not self_post_section:
            return elist, []
        rest, mine = [], []
        for e in elist:
            (mine if getattr(e, 'has_posted', False) else rest).append(e)
        return rest, mine

    def _self_post_section(mine):
        """自書スレを最上部にまとめて表示する"""
        if not mine:
            return ""
        parts = [f'<div class="sec-hdr self-hdr">'
                 f'↓ 自分が書き込んだスレ ({len(mine)}件)</div>']
        parts.extend(_make_entry(e) for e in mine)
        parts.append('<div class="sec-div"></div>')
        return "".join(parts)

    def _common_id_section(idres):
        """IDが出たスレを最下部に一括表示（ID別に分けず下にまとめるだけ）"""
        if not idres:
            return ""
        parts = ['<div class="sec-div"></div>',
                 f'<div class="sec-hdr cid-hdr">↓ IDが出たスレ ({len(idres)}件)</div>']
        parts.extend(_make_entry(e) for e in idres)
        return "".join(parts)

    if search_sections:
        matched, unmatched = search_sections
        matched   = _filter_entries(matched)
        unmatched = _filter_entries(unmatched)
        matched,   mq = _pull_quar(matched)
        # 共通IDを隔離より優先で抽出（隔離かつ共通IDのスレは共通ID側へ）
        unmatched, ucid = _pull_common_id(unmatched)
        unmatched, uq = _pull_quar(unmatched)
        # 検索中は「見つけたスレ」を最優先にしたいので、逆NGは残りから抜く
        unmatched, urev = _pull_reverse_ng(unmatched)
        parts = []
        if matched:
            parts.append(
                f'<div class="sec-hdr">'
                f'↓ 検索で見つけたスレ ({len(matched)}件)</div>'
            )
            parts.extend(_make_entry(e) for e in matched)
        parts.append('<div class="sec-div"></div>')
        parts.append(_reverse_ng_section(urev))
        parts.extend(_make_entry(e) for e in unmatched)
        parts.append(_common_id_section(ucid))
        parts.append(_quar_section(mq + uq))
        parts.append(_ng_hidden_section(_ng_hidden))
        inner = "".join(parts)
    else:
        filtered = _filter_entries(entries)
        # 共通IDを隔離より優先で抽出（隔離かつ共通IDのスレは共通ID側へ）
        filtered, cid_groups = _pull_common_id(filtered)
        filtered, quar = _pull_quar(filtered)
        filtered, mine = _pull_self_post(filtered)   # 自書は最上部へ
        filtered, rev  = _pull_reverse_ng(filtered)  # ピックアップも最上部へ
        inner = (_reverse_ng_section(rev)
                 + _self_post_section(mine)
                 + "".join(_make_entry(e) for e in filtered)
                 + _common_id_section(cid_groups)
                 + _quar_section(quar)
                 + _ng_hidden_section(_ng_hidden))

    # 文字位置=右: サムネの大きさは保ったまま、右に文字ぶんの幅を足してセルを広げる
    _text_w  = max(80, min(160, img_size)) if text_right else 0
    _cell_w  = img_size + _text_w
    if cols > 0:
        grid_style = (
            f"display:grid;"
            f"grid-template-columns:repeat({cols},{_cell_w}px);"
            f"gap:3px;padding:4px;width:100%;"
        )
    else:
        grid_style = "display:flex;flex-wrap:wrap;gap:3px;padding:4px;width:100%;"

    _usr_cat = f'<style>{user_css}</style>' if user_css else ''
    _body_cls = ' class="cat-text-right"' if text_right else ''
    html = (
        f'<!DOCTYPE html><html><head><meta charset="utf-8">'
        f'<style>{CATALOG_CSS}</style>'
        f'<style>:root{{--cell-w:{_cell_w}px;--thumb-w:{img_size}px}}</style>'
        f'{_usr_cat}'
        f'{WEBCHANNEL_JS}'
        f'<script>{_make_scroll_bottom_js(scroll_bottom_count, scroll_top_count)}</script>'
        + (f'<script>{ANIM_PRELOAD_JS}{_CAT_ANIM_JS}</script>' if anim_gif else '') +
        f'</head><body{_body_cls}>'
        f'<div id="grid" style="{grid_style}">{inner}</div>'
        f'{footer_html}'
        f'</body></html>'
    )
    return html


# ══════════════════════════════════════════════════════════════════════════════
# 板内検索（ふたばの検索モード）の結果 HTML 生成
# ══════════════════════════════════════════════════════════════════════════════

SEARCH_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
    background: var(--body-bg, #FFFFEE);
    color: var(--body-fg, #7B0004);
    font-family: "MS PGothic", "ＭＳ Ｐゴシック", sans-serif;
    font-size: 9pt;
    padding: 6px;
}
.sr-head {
    border-bottom: 2px solid var(--no-color, #800000);
    padding: 2px 4px 6px 4px; margin-bottom: 8px;
}
.sr-title { font-size: 11pt; font-weight: bold; color: var(--subject-color, #cc1105); }
.sr-title .kw { background: #ffee55; color: #000; padding: 0 3px; }
.sr-range { font-size: 8pt; color: var(--footer-color, #888888); margin-top: 3px; }
.sr-note {
    margin-top: 6px; padding: 5px 8px; font-size: 8.5pt; line-height: 1.5;
    border-left: 4px solid #e0a000; background: rgba(224,160,0,0.13);
}
.sr-note b { color: #cc6600; }
.sr-empty { padding: 20px 8px; font-size: 10pt; }
.sr-thread { margin: 0 0 10px 0; }
.sr-th-head {
    background: var(--reply-bg, #F0E0D6);
    border-left: 4px solid var(--no-color, #800000);
    padding: 3px 7px; font-weight: bold; cursor: pointer;
}
.sr-th-head:hover { color: var(--no-hover, #DD0000); }
.sr-th-sub { color: var(--subject-color, #cc1105); }
.sr-th-cnt { font-weight: normal; font-size: 8pt; color: var(--footer-color, #888888); }
/* IDスレの目印。カタログのサムネ右上バッジと同じ色分けにする
   （緑=メール欄に id表示 / 赤=指定が無いのにIDが出ている） */
.sr-id {
    display: inline-block; margin-left: 6px; padding: 0 4px;
    font-size: 7.5pt; font-weight: bold; color: #fff; border-radius: 3px;
    vertical-align: middle;
}
.sr-id-g { background: #2E7D32; }
.sr-id-r { background: #cc1105; }
.sr-hit {
    padding: 4px 8px 6px 14px; margin-top: 2px; cursor: pointer;
    border-bottom: 1px dotted var(--footer-border, #dddddd);
}
.sr-hit:hover { background: rgba(128,0,0,0.06); }
.sr-hit::after { content: ""; display: block; clear: both; }
/* del ボタン。スレの見出しにも各レスにも置く（押すとすぐ送る） */
.sr-del {
    display: inline-block; margin-left: 6px; padding: 0 5px;
    font-size: 8pt; font-weight: normal; cursor: pointer;
    color: #a00; border: 1px solid #a00; border-radius: 3px;
    background: rgba(170,0,0,0.06); vertical-align: middle;
    -webkit-user-select: none; user-select: none;
}
.sr-del:hover { background: #a00; color: #fff; }
.sr-del.sr-del-busy { opacity: 0.5; pointer-events: none; }
.sr-del.sr-del-ok   { color: #060; border-color: #060; background: rgba(0,102,0,0.08); }
.sr-del.sr-del-ok::after { content: "済"; }
.sr-del.sr-del-ng   { color: #888; border-color: #888; background: none; }

/* NG・削除依頼の結果を、開かなくても見て分かるようにする。
   スレ単位はそのスレのかたまり全体、レス単位はその行だけに印を付ける */
.sr-thread.sr-pending, .sr-hit.sr-pending { opacity: 0.45; }
.sr-thread.sr-nged, .sr-thread.sr-deled { opacity: 0.5; }
.sr-hit.sr-deled { opacity: 0.5; }
.sr-thread.sr-nged .sr-com, .sr-thread.sr-deled .sr-com,
.sr-hit.sr-deled .sr-com { text-decoration: line-through; }
.sr-thread.sr-nged .sr-th-head::after  { content: " ＮＧにした"; color: var(--no-color, #800000); }
.sr-thread.sr-deled .sr-th-head::after { content: " 削除依頼を出した"; color: var(--no-color, #800000); }
/* 両方に当たっているスレ。片方だけ出すと、もう片方をやったか分からない */
.sr-thread.sr-nged.sr-deled .sr-th-head::after {
    content: " ＮＧにした・削除依頼を出した"; color: var(--no-color, #800000);
}
.sr-meta { font-size: 8pt; color: var(--date-color, #800000); }
.sr-meta .sr-no { color: var(--no-color, #800000); margin-left: 6px; }
.sr-meta .sr-op { color: var(--name-color, #117743); font-weight: bold; margin-left: 6px; }
.sr-com { margin-top: 2px; color: var(--comment-color, #7B0004); line-height: 1.4; }
.sr-com a { color: var(--link-color, #0000EE); }
.sr-com mark { background: #ffee55; color: #000; }
.sr-thumb {
    float: left; margin: 2px 8px 2px 0;
    max-width: 90px; max-height: 90px;
    border: 1px solid var(--thumb-border, #aaaaaa);
}
"""

# 検索結果でも右クリックメニューを出すので、その見た目を足す。
# これが無いとメニューがただの箱になり、ページの一番下に出てしまう。
SEARCH_CSS += CTX_MENU_CSS

SEARCH_JS = """
/* no を渡すとそのレスまでスクロールして見せる。0 ならスレの頭から */
function srOpen(url, bg, no) {
    if (!window.bridge) return;
    no = no || 0;
    if (bg) {
        if (no) { bridge.openThreadAtBg(url, no); } else { bridge.openThreadBg(url); }
    } else {
        if (no) { bridge.openThreadAt(url, no); } else { bridge.openThread(url); }
    }
}
/* 本文中のリンクは外部ブラウザへ。スレを開く動作と二重に反応しないよう止める */
document.addEventListener('click', function(ev) {
    var a = ev.target.closest ? ev.target.closest('a[href]') : null;
    if (a && window.bridge) {
        ev.preventDefault(); ev.stopPropagation();
        bridge.openUrl(a.href);
    }
}, true);
/* 中クリックはバックグラウンドで開く */
document.addEventListener('auxclick', function(ev) {
    if (ev.button !== 1) return;
    var el = ev.target.closest ? ev.target.closest('[data-url]') : null;
    if (el) {
        ev.preventDefault();
        srOpen(el.getAttribute('data-url'), 1, Number(el.getAttribute('data-no') || 0));
    }
}, true);
/* 検索結果の右クリックメニュー。荒らしのコピペスレを、開かずにNGにしたり
   削除依頼を出したりするためのもの（カタログの右クリックと同じ並び）。
   ctxAddItem 等の部品は WEBCHANNEL_JS 側にある。 */
/* 検索結果はレス単位で返るので、1つのスレが見出し＋複数行になる。
   NG・削除依頼はスレ単位の操作なので、印はスレのかたまりごとに付ける。 */
function srGroups(url) {
    var out = [], els = document.querySelectorAll('[data-url="' + url + '"]');
    for (var i = 0; i < els.length; i++) {
        var g = els[i].closest ? els[i].closest('.sr-thread') : null;
        if (g && out.indexOf(g) < 0) out.push(g);
    }
    return out;
}
function srMarkDone(url, cls) {
    var g = srGroups(url);
    for (var i = 0; i < g.length; i++) g[i].classList.add(cls);
}
/* delボタン（スレの見出し or レスの行）。押すとすぐ送る。
   結果が返るまでは薄くして、二重に押せないようにする。 */
function srDelClick(ev, btn) {
    ev.preventDefault(); ev.stopPropagation();
    if (btn.classList.contains('sr-del-busy')) return;
    var url  = btn.getAttribute('data-del-url') || '';
    var no   = Number(btn.getAttribute('data-del-no') || 0);
    var kind = btn.getAttribute('data-del-kind') || 'res';
    if (!url || !no) return;
    srDelSetState(no, 'pending');
    _b('delRes', [url, no, kind]);
}
/* del の対象（スレなら塊、レスならその行）と、押したボタンを返す */
function srDelBtn(no) {
    return document.querySelector('.sr-del[data-del-no="' + no + '"]');
}
function srDelTarget(no) {
    var b = srDelBtn(no);
    if (!b || !b.closest) return null;
    return (b.getAttribute('data-del-kind') === 'thread')
        ? b.closest('.sr-thread') : b.closest('.sr-hit');
}
/* state: pending=送信中 / ok=受理 / ng=断られた（押し直せる） */
function srDelSetState(no, state) {
    var b = srDelBtn(no), t = srDelTarget(no);
    if (b) {
        b.classList.remove('sr-del-busy', 'sr-del-ok', 'sr-del-ng');
        if (state === 'pending') b.classList.add('sr-del-busy');
        else if (state === 'ok') b.classList.add('sr-del-ok', 'sr-del-busy');
        else if (state === 'ng') b.classList.add('sr-del-ng');
    }
    if (t) {
        t.classList.remove('sr-pending');
        if (state === 'pending') t.classList.add('sr-pending');
        else if (state === 'ok') t.classList.add('sr-deled');
    }
}
function srDelDone(no, ok) { srDelSetState(no, ok ? 'ok' : 'ng'); }
document.addEventListener('contextmenu', function(e) {
    /* スレの見出しでも、その下の各レスの行でも同じメニューを出す */
    var el = e.target.closest ? e.target.closest('.sr-hit, .sr-th-head') : null;
    if (!el || typeof ctxAddItem !== 'function') return;
    e.preventDefault();
    var old = document.getElementById('__ng_ctx');
    if (old && old.parentNode) old.parentNode.removeChild(old);
    var url = el.getAttribute('data-url') || '';
    var no  = Number(el.getAttribute('data-no') || 0);
    if (!url) return;
    /* カタログと同じ作り方をする。自前で div を作ると見た目の指定（位置も）が
       付かず、ページの一番下にただの箱が出るだけになる。位置は fixed なので
       ページ座標(pageX)ではなく画面座標(clientX)を渡すこと。 */
    var menu = ctxMakeMenu('__ng_ctx', e.clientX, e.clientY, 9999);
    ctxAddItem(menu, 'スレを開く',                 function(){ srOpen(url, 0, no); });
    ctxAddItem(menu, 'バックグラウンドで開く',     function(){ srOpen(url, 1, no); });
    ctxAddItem(menu, 'URLをコピーする',            function(){ _b('copyToClipboard', [url]); });
    ctxAddSep(menu);
    ctxAddItem(menu, 'このスレをNGにする', function(){
        addThreadNg(url);
        srMarkDone(url, 'sr-nged');
    });
    /* レスの行で押した時は、そのレスだけの削除依頼も選べるようにする */
    if (no) {
        var tno = Number((url.match(/res\\/(\\d+)\\.htm/) || [0, 0])[1]);
        if (no !== tno) {
            ctxAddItem(menu, 'このレスの削除依頼(del)', function(){
                srDelSetState(no, 'pending');
                _b('delRes', [url, no, 'res']);
            }, true);
        }
    }
    ctxAddItem(menu, 'このスレの削除依頼(del)', function(){
        var tno = Number((url.match(/res\\/(\\d+)\\.htm/) || [0, 0])[1]);
        if (tno) srDelSetState(tno, 'pending');
        _b('delRes', [url, tno, 'thread']);
    }, true);
    document.body.appendChild(menu);
    ctxFit(menu);
    ctxArmClose('__ng_ctx');
}, true);
"""


def _sr_time(datetime_str: str) -> str:
    """"26/08/16(日)17:15:45" → "17:15:45"（取れなければ元のまま）"""
    m = re.search(r'(\d{1,2}:\d{2}(?::\d{2})?)', datetime_str or "")
    return m.group(1) if m else (datetime_str or "")


def _sr_mark_keyword(com_html: str, keyword: str) -> str:
    """本文HTMLの中の検索語を <mark> で囲む。タグの内側は触らない
    （href やタグ名の中に語が入っていてもHTMLを壊さないため）。"""
    if not keyword:
        return com_html or ""
    # ふたばの com は実体参照込みのHTML。素の語と実体参照に直した語の
    # 両方を候補にする（「>」を含む語でも当たるように）。
    cands = {keyword, _html.escape(keyword, quote=False)}
    pat = re.compile("|".join(re.escape(c) for c in
                              sorted(cands, key=len, reverse=True)),
                     re.IGNORECASE)
    out = []
    for part in re.split(r'(<[^>]*>)', com_html or ""):
        if part.startswith("<"):
            out.append(part)
        else:
            out.append(pat.sub(lambda m: f"<mark>{m.group(0)}</mark>", part))
    return "".join(out)


def _sr_del_btn(url_esc: str, no: int, kind: str, done: bool = False) -> str:
    """検索結果に置く del ボタン。押すとその場で削除依頼を送る。

    kind="thread" はスレごと、"res" はそのレスだけ。ふたばの del.php は
    どちらも「レス番号」を送るだけで、スレ番号を送ればスレ扱いになる。

    done=True は「もう依頼を出した」もの。押した直後と同じ「済」の見た目に
    して押せなくする。検索し直すと押した事が消えてしまい、出したかどうかが
    分からなくなっていた。"""
    _cls = "sr-del sr-del-ok sr-del-busy" if done else "sr-del"
    _tip = ("この{}の削除依頼はもう出しました".format(
                "スレ" if kind == "thread" else "レス")
            if done else
            "{}の削除依頼を出す".format(
                "このスレ" if kind == "thread" else "このレス"))
    return (f'<span class="{_cls}" data-del-url="{url_esc}" data-del-no="{no}"'
            f' data-del-kind="{kind}"'
            f' title="{_tip}"'
            f' onclick="srDelClick(event,this)">del</span>')


def _sr_hit_html(h, keyword: str, thread_url_esc: str,
                 deled: bool = False) -> str:
    meta = [f'<span class="sr-date">{_html.escape(_sr_time(h.datetime_str))}</span>',
            f'<span class="sr-no">No.{h.no}</span>',
            _sr_del_btn(thread_url_esc, h.no, "res", done=deled)]
    if h.is_op:
        meta.append('<span class="sr-op">スレ本文</span>')
    thumb = ""
    if h.thumb_url:
        thumb = (f'<img class="sr-thumb" loading="lazy" '
                 f'src="{_html.escape(h.thumb_url, quote=True)}">')
    # クリックしたレスまでスクロールして見せたいので、レスNoも一緒に渡す
    _cls = "sr-hit sr-deled" if deled else "sr-hit"
    return (f'<div class="{_cls}" data-url="{thread_url_esc}" data-no="{h.no}" '
            f"onclick=\"srOpen('{thread_url_esc}',0,{h.no})\">"
            f'<div class="sr-meta">{"".join(meta)}</div>'
            f'{thumb}<div class="sr-com">'
            f'{_sr_mark_keyword(h.comment_html, keyword)}</div></div>')


def img_cache_root_js() -> str:
    """画像キャッシュ(data/img)を file:// で指す1行を返す。

    サムネがふたばから消えた時の差し替え先に使う（thumbFB）。
    取れなければ空を返し、その場合は本画像への差し替えだけになる。"""
    try:
        from pathlib import Path as _P
        u = _P("data/img").resolve().as_uri().rstrip("/") + "/"
        return f'<script>window.__imgcache="{u}";</script>'
    except Exception:
        return ""


def _sr_page(body: str, user_css: str = "") -> str:
    try:
        from futaba2b_const import ThemeManager as _TM
        theme_vars = f'<style>{_TM.thread_css_vars()}</style>'
    except Exception:
        theme_vars = ''
    usr = f'<style>{user_css}</style>' if user_css else ''
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8">'
            f'<style>{SEARCH_CSS}</style>{theme_vars}{usr}'
            f'{WEBCHANNEL_JS}'
            f'<script>{SEARCH_JS}</script>'
            f'</head><body>{body}</body></html>')


def _sr_id_badge(op_info: dict, th_no: int) -> str:
    """スレの見出しに出す「IDスレ」の目印。

    カタログのサムネ右上バッジと同じ判定・同じ色にする。
      赤ID … メール欄の指定が無いのにIDが出ている
      緑ID … メール欄が id表示（はじめからIDスレ）
    板の mode=json から引けなかったスレ（もう落ちた等）は何も出さない。
    「IDが無いスレ」と「分からないスレ」を同じ見た目にしないため、
    紛らわしい印は付けない。"""
    d = (op_info or {}).get(th_no) or {}
    if (d.get("id") or "").strip():
        return ('<span class="sr-id sr-id-r" '
                'title="メール欄の指定が無いのにIDが出ているスレ">ID</span>')
    if (d.get("email") or "").strip().lower() == "id表示":
        return ('<span class="sr-id sr-id-g" title="ID表示スレ">ID</span>')
    return ""


def _sr_board_nos(urls, base: str) -> set:
    """URLの並びから、この板のスレ番号だけを取り出す。

    番号だけで照合すると別の板の同じ番号まで巻き添えになるので、
    その板のURLで始まるものに限る。"""
    out: set = set()
    if not urls:
        return out
    _bl = (base or "").lower()
    for _u in urls:
        _u = (_u or "").strip()
        if not _u or not _bl or not _u.lower().startswith(_bl):
            continue
        _m = re.search(r'res/(\d+)\.htm', _u)
        if _m:
            out.add(int(_m.group(1)))
    return out


def search_to_html(result, user_css: str = "", board_label: str = "",
                   ng_urls=None, del_urls=None, del_res_nos=None,
                   show_ng: bool = False, show_del: bool = True) -> str:
    """板内検索の結果ページ。

    ふたばの検索は板の全部を走査せず途中で止める。件数だけ出すと
    「少ない＝無い」と誤解するので、どこまで見たのかを必ず添える。

    ng_urls     … NGにしたスレのURL
    del_urls    … 削除依頼(del)が通ったスレのURL
    del_res_nos … スレURL → 削除依頼を出したレスNoの並び
    show_ng     … NGにしたスレも出すか（出す時は印を付ける）
    show_del    … 削除依頼を出したスレも出すか（出す時は印を付ける）

    出す方に倒しても印は必ず付ける。検索し直すと押した事が消えて、
    NGにしたか・削除依頼を出したかが分からなくなっていた。"""
    kw     = getattr(result, "keyword", "") or ""
    kw_esc = _html.escape(kw)
    base   = (getattr(result, "board_url", "") or "").rstrip("/") + "/"
    hits   = list(getattr(result, "hits", []) or [])
    err    = getattr(result, "error", "") or ""
    op_info = getattr(result, "op_info", None) or {}

    # 結果の板。ふつうは検索した板だけだが、あいもげの「総合」では結果ごとに板が違う
    # （NG・削除依頼の記録は本当の板の URL で残っているので、その板ごとに照らす）
    _bases = [base] + sorted({getattr(h, "board_base", "") for h in hits
                              if getattr(h, "board_base", "")} - {base})

    # スレNo → 削除依頼を出したレスNo（そのレスの行にだけ印を付ける）
    _del_res: dict = {}
    for _u, _nos in (del_res_nos or {}).items():
        _us = str(_u or "")
        _m = re.search(r'res/(\d+)\.htm', _us)
        if _m and any(_us.lower().startswith(_b.lower()) for _b in _bases):
            try:
                _del_res[int(_m.group(1))] = {int(n) for n in (_nos or [])}
            except (TypeError, ValueError):
                pass

    # NGにしたスレ／削除依頼を出したスレの番号。
    # スレごとの依頼は「隠すリスト」に入るが、設定でそれを切っている人もいる。
    # その場合もレス側の記録にスレ自身の番号が残るので、そちらも見る。
    _ng_nos: set = set()
    _del_nos: set = set()
    for _b in _bases:
        _ng_nos  |= _sr_board_nos(ng_urls,  _b)
        _del_nos |= _sr_board_nos(del_urls, _b)
    _del_nos |= {_t for _t, _ns in _del_res.items() if _t in _ns}
    # 出さない組。NGが先。両方に当たるスレを二重に数えない
    _hide_ng  = set() if show_ng  else _ng_nos
    _hide_del = (set() if show_del else _del_nos) - _hide_ng
    _hidden   = _hide_ng | _hide_del

    def _cnt(nos):
        _th = {h.thread_no for h in hits if h.thread_no in nos}
        return len(_th), sum(1 for h in hits if h.thread_no in nos)

    _ng_th,  _ng_hits  = _cnt(_hide_ng)
    _del_th, _del_hits = _cnt(_hide_del)

    # あいもげの過去ログ（スレ単位・新しく過去ログへ入った順。語が空なら一覧）
    is_arch = (getattr(result, "source", "futaba") == "aimg_archive")
    if is_arch and not kw:
        head = ['<div class="sr-title">過去ログ（新しい順）']
    else:
        head = [f'<div class="sr-title">「<span class="kw">{kw_esc}</span>」の検索結果']
    if board_label:
        head.append(f' <span class="sr-th-cnt">─ {_html.escape(board_label)}</span>')
    head.append('</div>')

    is_cache = (getattr(result, "source", "futaba") == "cache")
    # あいもげの板は、あいもげの検索（新しい順・途中で打ち切る作りではない）
    is_aimg = (getattr(result, "source", "futaba") in ("aimg", "aimg_archive"))
    head.append('<div class="sr-range">'
                + ('検索先: 手元のキャッシュ（開いたことのあるスレ）'
                   if is_cache else '検索先: あいもげの過去ログ（スレ本文）'
                   if is_arch else '検索先: あいもげの検索'
                   if is_aimg else '検索先: ふたばの検索モード')
                + '</div>')

    notes: list = []
    if err:
        notes.append('<div class="sr-note"><b>検索できませんでした</b><br>'
                     f'{_html.escape(err)}</div>')
    elif hits:
        _t_lo = _sr_time(min(hits, key=lambda h: h.no).datetime_str)
        _t_hi = _sr_time(max(hits, key=lambda h: h.no).datetime_str)
        _scan = (f'　{result.scanned}スレを走査' if is_cache
                 else f'　{_html.escape(_t_lo)} 〜 {_html.escape(_t_hi)}' if is_aimg
                 else f'　走査できた範囲: {_html.escape(_t_lo)} 〜 '
                      f'{_html.escape(_t_hi)}'
                      f'（No.{result.first_no} 〜 No.{result.last_no}）')
        if is_arch:
            _pg = int(getattr(result, "page", 1) or 1)
            _tp = int(getattr(result, "total_pages", 1) or 1)
            if _pg <= 1:
                head.append(f'<div class="sr-range">全{result.scanned:,}スレのうち、'
                            f'新しい{result.count}スレ（{_pg}/{_tp:,}ページ）</div>')
            else:
                head.append(f'<div class="sr-range">全{result.scanned:,}スレのうち、'
                            f'新しい方から{_pg}ページ目の{result.count}スレ（{_pg}/{_tp:,}ページ）</div>')
        else:
            head.append(f'<div class="sr-range">{result.count}件 / '
                        f'{result.thread_count}スレ{_scan}</div>')
        if _ng_th:
            head.append(f'<div class="sr-range">NGにしたスレ {_ng_th}スレ'
                        f'（{_ng_hits}件）は出していません</div>')
        if _del_th:
            head.append(f'<div class="sr-range">削除依頼を出したスレ {_del_th}スレ'
                        f'（{_del_hits}件）は出していません</div>')
        if is_cache:
            if getattr(result, "capped", False):
                notes.append(
                    f'<div class="sr-note"><b>{result.count}件で打ち切りました</b><br>'
                    '新しいスレから順に探しているので、古いスレのぶんが'
                    '残っています。もっと絞り込める語で検索し直してください。</div>')
        elif not is_aimg:
            stale = result.stale_minutes()
            if stale >= 10:
                notes.append(
                    '<div class="sr-note">'
                    '<b>これより新しいレスは検索されていない可能性があります</b><br>'
                    f'一番新しいヒットが{stale}分前で止まっています。ふたばの検索は、'
                    'よくある語や短い語だと板の全部を見ずに途中で打ち切ります。'
                    '語を長く・具体的にするか、検索先を「手元のキャッシュ」に'
                    '変えてください（開いたことのあるスレだけが対象になる'
                    'かわりに、打ち切られません）。</div>')
    else:
        head.append('<div class="sr-range">0件</div>')

    if not err and not is_cache and not is_aimg and 0 < len(kw) <= 2:
        notes.append(
            '<div class="sr-note">検索語が短いと、ふたば側が板の古いところだけを見て'
            '打ち切ってしまい、ヒット数が実際よりずっと少なくなります。'
            '3文字以上の具体的な語にするか、検索先を「手元のキャッシュ」に'
            '変えてください（開いたことのあるスレだけが対象になるかわりに、'
            '短い語でも打ち切られません）。</div>')

    body = [f'<div class="sr-head">{"".join(head)}{"".join(notes)}</div>']
    if not hits:
        if not err:
            body.append('<div class="sr-empty">該当する過去ログはありませんでした。</div>'
                        if is_arch else
                        '<div class="sr-empty">該当するレスはありませんでした。</div>')
        return _sr_page("".join(body), user_css)

    # スレごとにまとめる（最初にヒットした順＝古い順）。出さない組は外す。
    groups: dict = {}
    for h in hits:
        if h.thread_no in _hidden:
            continue
        groups.setdefault(h.thread_no, []).append(h)
    if not groups:
        _why = "NGにしたスレ" if _ng_th and not _del_th else (
               "削除依頼を出したスレ" if _del_th and not _ng_th else
               "NGにしたスレか、削除依頼を出したスレ")
        body.append('<div class="sr-empty">'
                    f'該当したスレは、すべて{_why}でした。</div>')
        return _sr_page("".join(body), user_css)
    for th_no, ghits in groups.items():
        # 結果ごとに板が違う時（あいもげの総合）は、その結果の板へ
        _hb = next((getattr(x, "board_base", "") for x in ghits if getattr(x, "board_base", "")), "") or base
        _u = _html.escape(f"{_hb}res/{th_no}.htm", quote=True)
        # スレの見出し。板の検索モードは件名(sub)、キャッシュ検索は
        # <title> から取ったスレ名が subject に入っている。
        _sub = next((h.subject for h in ghits
                     if (h.subject or "").strip() and h.subject != "無念"), "")
        _sub_html = (f' <span class="sr-th-sub">{_html.escape(_sub)}</span>'
                     if _sub else "")
        # 出す方に倒したNG・削除依頼済みは、印を付けたうえで出す
        _th_ng  = th_no in _ng_nos
        _th_del = th_no in _del_nos
        _th_cls = ("sr-thread" + (" sr-nged" if _th_ng else "")
                                + (" sr-deled" if _th_del else ""))
        _rnos = _del_res.get(th_no, set())
        body.append(
            f'<div class="{_th_cls}">'
            f'<div class="sr-th-head" data-url="{_u}" '
            f"onclick=\"srOpen('{_u}',0)\">スレ No.{th_no} "
            + _sr_id_badge(op_info, th_no)
            + _sr_del_btn(_u, th_no, "thread", done=_th_del)
            + f'{_sub_html}'
            f' <span class="sr-th-cnt">（{len(ghits)}件）</span></div>')
        for h in ghits:
            body.append(_sr_hit_html(h, kw, _u, deled=(h.no in _rnos)))
        body.append('</div>')
    return _sr_page("".join(body), user_css)
