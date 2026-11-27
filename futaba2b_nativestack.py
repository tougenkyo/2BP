# -*- coding: utf-8 -*-
"""futaba2b_nativestack.py ─ 画面のスレッドが Qt の中で止まっている時に、その場所を調べる。

固まりの記録（futaba2b_freeze.py）は Python の処理場所しか書けない。画面のスレッドが
Qt・Chromium の中（app.exec の先）で止まっていると「app.exec()」としか出ず、どの部品で
止まっているのか分からなかった（サブ機で 1 日に数回、3〜10 秒）。

ここでは Windows（64 ビット）で、画面のスレッドを一瞬だけ止め（SuspendThread）、
その時のレジスタ（GetThreadContext）からスタックを辿って（ntdll の RtlLookupFunctionEntry /
RtlVirtualUnwind。部品の中の巻き戻し表を読むだけ）戻り先の番地を集め、すぐ再開させる。
番地を「部品名+位置（近い公開名）」にするのは再開させた後に行う。

止めている間に気を付けること:
  ・止めた側がメモリの確保などのロックを持っていると、こちらが同じロックを待って
    双方とも止まる。止めている間は、前もって用意した入れ物だけを使い、Windows の
    呼び出しも巻き戻しと読み取りだけにする
  ・万一こちらが戻れなくなっても、Windows のタイマー（CreateTimerQueueTimer）が
    Python を通らずに ResumeThread を直接呼び、0.8 秒後に必ず再開させる
  ・読むのは止めたスレッドのスタックの範囲（TEB の StackLimit〜StackBase）だけ
ほかの OS・32 ビットでは何もしない（available() が False）。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading

MAX_FRAMES = 64
SAFETY_RESUME_MS = 800

_ok = sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8
_lock = threading.Lock()
_ready = False
_sym_ready = False


def available() -> bool:
    return _ok


if _ok:
    from ctypes import wintypes as _wt

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")
    # 止める・巻き戻す呼び出しは GIL を放さない形（PyDLL）で呼ぶ。放すと、その隙に画面の
    # スレッドが GIL を取ってから止められ、こちらが GIL を待って動けなくなる
    _k32p = ctypes.PyDLL("kernel32", use_last_error=True)
    _ntp = ctypes.PyDLL("ntdll")
    _u64 = ctypes.c_uint64

    class _M128(ctypes.Structure):
        _fields_ = [("Low", _u64), ("High", ctypes.c_int64)]

    class _CONTEXT(ctypes.Structure):
        """x64 の CONTEXT（1232 バイト。16 バイト境界に置く）"""
        _fields_ = ([(n, _u64) for n in ("P1Home", "P2Home", "P3Home", "P4Home", "P5Home", "P6Home")]
                    + [("ContextFlags", ctypes.c_uint32), ("MxCsr", ctypes.c_uint32)]
                    + [(n, ctypes.c_uint16) for n in ("SegCs", "SegDs", "SegEs", "SegFs", "SegGs", "SegSs")]
                    + [("EFlags", ctypes.c_uint32)]
                    + [(n, _u64) for n in ("Dr0", "Dr1", "Dr2", "Dr3", "Dr6", "Dr7",
                                           "Rax", "Rcx", "Rdx", "Rbx", "Rsp", "Rbp", "Rsi", "Rdi",
                                           "R8", "R9", "R10", "R11", "R12", "R13", "R14", "R15", "Rip")]
                    + [("FltSave", ctypes.c_ubyte * 512), ("VectorRegister", _M128 * 26)]
                    + [(n, _u64) for n in ("VectorControl", "DebugControl", "LastBranchToRip",
                                           "LastBranchFromRip", "LastExceptionToRip", "LastExceptionFromRip")])

    class _TBI(ctypes.Structure):
        """THREAD_BASIC_INFORMATION"""
        _fields_ = [("ExitStatus", ctypes.c_long), ("TebBaseAddress", ctypes.c_void_p),
                    ("UniqueProcess", ctypes.c_void_p), ("UniqueThread", ctypes.c_void_p),
                    ("AffinityMask", ctypes.c_size_t), ("Priority", ctypes.c_long),
                    ("BasePriority", ctypes.c_long)]

    class _SYMBOL_INFOW(ctypes.Structure):
        _fields_ = [("SizeOfStruct", ctypes.c_uint32), ("TypeIndex", ctypes.c_uint32),
                    ("Reserved", _u64 * 2), ("Index", ctypes.c_uint32), ("Size", ctypes.c_uint32),
                    ("ModBase", _u64), ("Flags", ctypes.c_uint32), ("Value", _u64),
                    ("Address", _u64), ("Register", ctypes.c_uint32), ("Scope", ctypes.c_uint32),
                    ("Tag", ctypes.c_uint32), ("NameLen", ctypes.c_uint32),
                    ("MaxNameLen", ctypes.c_uint32), ("Name", ctypes.c_wchar * 1)]

    assert ctypes.sizeof(_CONTEXT) == 1232

    _k32.OpenThread.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _k32.OpenThread.restype = _wt.HANDLE
    _k32.SuspendThread.argtypes = [_wt.HANDLE]
    _k32.SuspendThread.restype = _wt.DWORD
    _k32.ResumeThread.argtypes = [_wt.HANDLE]
    _k32.ResumeThread.restype = _wt.DWORD
    _k32.GetThreadContext.argtypes = [_wt.HANDLE, ctypes.c_void_p]
    _k32.GetThreadContext.restype = _wt.BOOL
    _k32.CreateTimerQueueTimer.argtypes = [ctypes.POINTER(_wt.HANDLE), _wt.HANDLE, ctypes.c_void_p,
                                           ctypes.c_void_p, _wt.DWORD, _wt.DWORD, ctypes.c_ulong]
    _k32.CreateTimerQueueTimer.restype = _wt.BOOL
    _k32.DeleteTimerQueueTimer.argtypes = [_wt.HANDLE, _wt.HANDLE, _wt.HANDLE]
    _k32.DeleteTimerQueueTimer.restype = _wt.BOOL
    _k32.GetModuleHandleExW.argtypes = [_wt.DWORD, ctypes.c_void_p, ctypes.POINTER(_wt.HMODULE)]
    _k32.GetModuleHandleExW.restype = _wt.BOOL
    _k32.GetModuleFileNameW.argtypes = [_wt.HMODULE, _wt.LPWSTR, _wt.DWORD]
    _k32.GetModuleFileNameW.restype = _wt.DWORD
    _k32.GetCurrentProcess.restype = _wt.HANDLE
    _ntdll.NtQueryInformationThread.argtypes = [_wt.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                _wt.ULONG, ctypes.POINTER(_wt.ULONG)]
    _ntdll.NtQueryInformationThread.restype = ctypes.c_long
    _k32p.SuspendThread.argtypes = [_wt.HANDLE]
    _k32p.SuspendThread.restype = _wt.DWORD
    _k32p.ResumeThread.argtypes = [_wt.HANDLE]
    _k32p.ResumeThread.restype = _wt.DWORD
    _k32p.GetThreadContext.argtypes = [_wt.HANDLE, ctypes.c_void_p]
    _k32p.GetThreadContext.restype = _wt.BOOL
    _ntp.RtlLookupFunctionEntry.argtypes = [_u64, ctypes.POINTER(_u64), ctypes.c_void_p]
    _ntp.RtlLookupFunctionEntry.restype = ctypes.c_void_p
    _ntp.RtlVirtualUnwind.argtypes = [_wt.DWORD, _u64, _u64, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(_u64),
                                      ctypes.c_void_p]
    _ntp.RtlVirtualUnwind.restype = ctypes.c_void_p

    _THREAD_ACCESS = 0x0002 | 0x0008 | 0x0040      # SUSPEND_RESUME | GET_CONTEXT | QUERY_INFORMATION
    _CONTEXT_FULL = 0x0010000B                       # AMD64 | CONTROL | INTEGER | FLOATING_POINT

    # 止めている間に使う入れ物（前もって作っておく）
    _ctx_buf = None
    _ctx = None
    _frames = None
    _img = None
    _handler = None
    _estab = None
    _timer = None
    _hthread = None
    _main_tid = 0
    _resume_ptr = None


def _prepare() -> bool:
    """入れ物と画面のスレッドの取っ手を用意する（最初の 1 回だけ）"""
    global _ready, _ctx_buf, _ctx, _frames, _img, _handler, _estab, _timer, _hthread
    global _main_tid, _resume_ptr
    if _ready:
        return True
    if not _ok:
        return False
    _main_tid = int(threading.main_thread().native_id or 0)
    if not _main_tid or _main_tid == threading.get_native_id():
        return False
    _hthread = _k32.OpenThread(_THREAD_ACCESS, False, _main_tid)
    if not _hthread:
        return False
    _ctx_buf = ctypes.create_string_buffer(ctypes.sizeof(_CONTEXT) + 16)
    _addr = (ctypes.addressof(_ctx_buf) + 15) & ~15
    _ctx = _CONTEXT.from_address(_addr)
    _frames = (_u64 * MAX_FRAMES)()
    _img = _u64()
    _handler = ctypes.c_void_p()
    _estab = _u64()
    _timer = _wt.HANDLE()
    _resume_ptr = ctypes.cast(_k32.ResumeThread, ctypes.c_void_p)
    _ready = True
    return True


def _stack_range():
    """画面のスレッドのスタックの範囲（StackLimit, StackBase）"""
    tbi = _TBI()
    if _ntdll.NtQueryInformationThread(_hthread, 0, ctypes.byref(tbi), ctypes.sizeof(tbi), None) != 0:
        return None
    teb = tbi.TebBaseAddress
    if not teb:
        return None
    base = _u64.from_address(teb + 8).value       # NT_TIB.StackBase
    limit = _u64.from_address(teb + 16).value     # NT_TIB.StackLimit
    return (limit, base) if limit < base else None


def capture_main() -> list:
    """画面のスレッドの今の戻り先の番地（新しい呼び出しが先）。調べられなければ例外"""
    with _lock:
        if not _prepare():
            raise RuntimeError("この環境では調べられません")
        rng = _stack_range()           # 止める前に（ここは確保をしてもよい）
        if rng is None:
            raise RuntimeError("スタックの範囲が分かりません")
        lo, hi = rng
        ctx, frames, img, handler, estab = _ctx, _frames, _img, _handler, _estab
        ctx_addr = ctypes.addressof(ctx)
        # 万一戻れなくなっても、0.8 秒後に Windows が直接再開させる
        if not _k32.CreateTimerQueueTimer(ctypes.byref(_timer), None, _resume_ptr, _hthread,
                                          SAFETY_RESUME_MS, 0, 0x0008 | 0x0020):
            raise RuntimeError(f"保険のタイマーを作れません（{ctypes.get_last_error()}）")
        n = 0
        suspended = False
        try:
            if _k32p.SuspendThread(_hthread) == 0xFFFFFFFF:
                raise RuntimeError(f"止められません（{ctypes.get_last_error()}）")
            suspended = True
            ctx.ContextFlags = _CONTEXT_FULL
            if not _k32p.GetThreadContext(_hthread, ctx_addr):
                raise RuntimeError(f"レジスタを読めません（{ctypes.get_last_error()}）")
            # ── ここから再開までは、用意した入れ物だけを使う ──
            while n < MAX_FRAMES:
                rip = ctx.Rip
                if not rip:
                    break
                frames[n] = rip
                n += 1
                fe = _ntp.RtlLookupFunctionEntry(rip, img, None)
                if fe:
                    _ntp.RtlVirtualUnwind(0, img.value, rip, fe, ctx_addr,
                                            handler, estab, None)
                else:
                    rsp = ctx.Rsp           # 巻き戻し表の無い末端の関数: 戻り先はスタックの頭
                    if not (lo <= rsp < hi - 8):
                        break
                    ctx.Rip = _u64.from_address(rsp).value
                    ctx.Rsp = rsp + 8
                if not (lo <= ctx.Rsp < hi):
                    break
        finally:
            if suspended:
                _k32p.ResumeThread(_hthread)
            _k32.DeleteTimerQueueTimer(None, _timer, None)
        return [frames[i] for i in range(n)]


def _module_of(addr: int):
    hm = _wt.HMODULE()
    if not _k32.GetModuleHandleExW(0x4 | 0x2, ctypes.c_void_p(addr), ctypes.byref(hm)) or not hm:
        return None, 0
    buf = ctypes.create_unicode_buffer(520)
    _k32.GetModuleFileNameW(hm, buf, 520)
    return os.path.basename(buf.value) or "?", int(hm.value or 0)


def _symbol_of(addr: int):
    """近い公開名と、そこからの距離（Qt の部品には公開名しか無い）。無ければ (None, 0)"""
    global _sym_ready
    try:
        dbg = ctypes.WinDLL("dbghelp")
        proc = _k32.GetCurrentProcess()
        if not _sym_ready:
            dbg.SymSetOptions.argtypes = [ctypes.c_uint32]
            dbg.SymSetOptions(0x2 | 0x4 | 0x200 | 0x80000)   # UNDNAME | DEFERRED_LOADS | FAIL_CRITICAL | NO_PROMPTS
            dbg.SymInitializeW.argtypes = [_wt.HANDLE, _wt.LPCWSTR, _wt.BOOL]
            dbg.SymInitializeW(proc, None, True)
            _sym_ready = True
        dbg.SymRefreshModuleList.argtypes = [_wt.HANDLE]
        info_buf = ctypes.create_string_buffer(ctypes.sizeof(_SYMBOL_INFOW) + 512 * 2)
        info = _SYMBOL_INFOW.from_buffer(info_buf)
        info.SizeOfStruct = ctypes.sizeof(_SYMBOL_INFOW)
        info.MaxNameLen = 512
        disp = _u64()
        dbg.SymFromAddrW.argtypes = [_wt.HANDLE, _u64, ctypes.POINTER(_u64), ctypes.c_void_p]
        dbg.SymFromAddrW.restype = _wt.BOOL
        if not dbg.SymFromAddrW(proc, addr, ctypes.byref(disp), ctypes.addressof(info)):
            dbg.SymRefreshModuleList(proc)            # 後から読み込まれた部品
            if not dbg.SymFromAddrW(proc, addr, ctypes.byref(disp), ctypes.addressof(info)):
                return None, 0
        name = ctypes.wstring_at(ctypes.addressof(info) + _SYMBOL_INFOW.Name.offset,
                                 min(info.NameLen, 512))
        return name, int(disp.value)
    except Exception:
        return None, 0


def describe(addrs: list) -> list:
    """番地 → 「部品名+0x位置（近い公開名+0x距離）」の行（画面のスレッドを再開させた後に呼ぶ）"""
    out = []
    for a in addrs:
        mod, base = _module_of(a)
        if mod is None:
            out.append(f"0x{a:x}（部品の外。JavaScript の実行中など）")
            continue
        s = f"{mod}+0x{a - base:x}"
        name, disp = _symbol_of(a)
        if name and disp < 0x4000:
            s += f"（{name}+0x{disp:x}）"
        out.append(s)
    return out


def main_thread_lines(prefix: str = "    ") -> list:
    """画面のスレッドの Qt の中の場所を、ログに書く行にして返す"""
    addrs = capture_main()
    return [prefix + ln for ln in describe(addrs)]
