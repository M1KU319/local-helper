"""问系统：现在前台是哪个应用。只用系统自带的库（ctypes），不起别的进程，不要辅助功能、屏幕录制、自动化权限。

只问三件事：锁没锁、多久没有输入、前台应用的标识（macOS 是 bundle id，没有的用可执行文件名；Windows 是可执行文件名）。
不问窗口标题、网址、按键内容、剪贴板、屏幕。锁着、闲着的时候不问前台是谁。Windows 只给得出完整路径，在这里当场截成文件名，路径不往外传。
建对象只装库，不问系统；sample() 才问。collectors/desktop.py 用它。"""

from __future__ import annotations

import ctypes
import ntpath
import sys
import time
from ctypes import POINTER, byref, c_bool, c_char_p, c_double, c_int32, c_ubyte, c_uint32, c_void_p, c_wchar_p
from datetime import datetime

APP, GAP = "app", "gap"
IDLE_MS = 5 * 60 * 1000             # 这么久没有任何输入，算 idle


class Unavailable(Exception):
    """系统没说清。写的是哪一问没有答案，不带内容。"""


class Probe:
    """三问各由平台实现，次序在这里。返回 (APP, 标识) 或 (GAP, 原因)。答不出抛 Unavailable，不猜。"""

    source = ""
    lock_apps: frozenset[str] = frozenset()     # 锁屏自己也是一个“前台应用”

    def locked(self) -> bool:
        raise NotImplementedError

    def idle_ms(self) -> int:
        raise NotImplementedError

    def app(self) -> str:
        raise NotImplementedError

    def sample(self) -> tuple[str, str]:
        if self.locked():
            return GAP, "locked"
        if self.idle_ms() >= IDLE_MS:
            return GAP, "idle"
        app = self.app()
        return (GAP, "locked") if app in self.lock_apps else (APP, app)


class Clock:
    """墙上时钟和单调时钟，毫秒。单调时钟要在睡眠时也走：不然分不清睡过去了和有人改了时间。"""

    def read(self) -> tuple[int, int]:
        # macOS 的 time.monotonic 睡眠时停，CLOCK_MONOTONIC_RAW 不停，也不受校时影响。Windows 的 time.monotonic 睡眠时照走
        mono = time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW) if sys.platform == "darwin" else time.monotonic_ns()
        return time.time_ns() // 1_000_000, mono // 1_000_000

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def offset(self) -> int | None:
        """现在当地和 UTC 差几分钟。"""
        if sys.platform == "win32":
            return _windows_offset()
        time.tzset()                            # 运行中换了时区
        return int(datetime.now().astimezone().utcoffset().total_seconds() // 60)


def _bind(lib, name: str, result, *args):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, list(args)
    return f


# ───────────── macOS ─────────────

class Mac(Probe):
    """要在主线程上用：前台换了没有，系统经主线程的 run loop 告诉 NSWorkspace，不跑它，答案一直是第一次的。"""

    source = "mac:activity"
    lock_apps = frozenset({"com.apple.loginwindow"})

    def __init__(self) -> None:
        frameworks = "/System/Library/Frameworks/{0}.framework/{0}"
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        self._appkit = ctypes.CDLL(frameworks.format("AppKit"))         # 装上它才有 NSWorkspace 这个类
        cf, cg = (ctypes.CDLL(frameworks.format(n)) for n in ("CoreFoundation", "CoreGraphics"))
        self._class = _bind(objc, "objc_getClass", c_void_p, c_char_p)
        self._selector = _bind(objc, "sel_registerName", c_void_p, c_char_p)
        self._push = _bind(objc, "objc_autoreleasePoolPush", c_void_p)
        self._pop = _bind(objc, "objc_autoreleasePoolPop", None, c_void_p)
        # objc_msgSend 要按每个方法真正的返回类型叫
        self._object = ctypes.CFUNCTYPE(c_void_p, c_void_p, c_void_p)(("objc_msgSend", objc))
        self._bool = ctypes.CFUNCTYPE(c_bool, c_void_p, c_void_p)(("objc_msgSend", objc))
        self._run = _bind(cf, "CFRunLoopRunInMode", c_int32, c_void_p, c_double, c_ubyte)
        self._mode = c_void_p.in_dll(cf, "kCFRunLoopDefaultMode")
        self._string = _bind(cf, "CFStringCreateWithCString", c_void_p, c_void_p, c_char_p, c_uint32)
        self._value = _bind(cf, "CFDictionaryGetValue", c_void_p, c_void_p, c_void_p)
        self._release = _bind(cf, "CFRelease", None, c_void_p)
        self._session = _bind(cg, "CGSessionCopyCurrentDictionary", c_void_p)
        self._since = _bind(cg, "CGEventSourceSecondsSinceLastEventType", c_double, c_int32, c_uint32)

    def _get(self, target: int | None, name: bytes) -> int | None:
        return self._object(target, self._selector(name))

    def _text(self, string: int | None) -> str:
        raw = self._get(string, b"UTF8String")
        return ctypes.string_at(raw).decode() if raw else ""

    def _flag(self, session: int, name: bytes) -> bool | None:
        key = self._string(None, name, 0x08000100)                      # UTF-8
        try:
            value = self._value(session, key)
        finally:
            self._release(key)
        return self._bool(value, self._selector(b"boolValue")) if value else None

    def locked(self) -> bool:
        """锁着，或者切到了别的用户。只取这两个键，里面的用户名不读。"""
        session = self._session()
        if not session:
            raise Unavailable("没有图形会话")
        try:
            console = self._flag(session, b"kCGSSessionOnConsoleKey")
            locked = self._flag(session, b"CGSSessionScreenIsLocked")   # 系统没有写进文档的键，只有锁着才有。没了它还有 lock_apps
        finally:
            self._release(session)
        if console is None:
            raise Unavailable("不知道会话在不在控制台")
        return not console or bool(locked)

    def idle_ms(self) -> int:
        return int(self._since(0, 0xFFFFFFFF) * 1000)                   # 本会话，任何输入。只有过了多久，没有是什么输入

    def _front(self) -> int | None:
        for _ in range(100):                                            # 把积着的通知收完；4：处理了一个，可能还有
            if self._run(self._mode, 0.0, 1) != 4:
                break
        return self._get(self._get(self._class(b"NSWorkspace"), b"sharedWorkspace"), b"frontmostApplication")

    def app(self) -> str:
        pool = self._push()
        try:
            front = self._front()
            name = self._text(self._get(front, b"bundleIdentifier")) or self._text(self._get(self._get(front, b"executableURL"), b"lastPathComponent"))
        finally:
            self._pop(pool)
        if not name:
            raise Unavailable("不知道前台是哪个应用")
        return name


# ───────────── Windows ─────────────

class _LastInput(ctypes.Structure):
    _fields_ = [("size", c_uint32), ("tick", c_uint32)]


class _SessionInfo(ctypes.Structure):
    """WTSINFOEXW 的开头。后面的用户名、域名不读。"""
    _fields_ = [("level", c_uint32), ("_", c_uint32), ("session", c_uint32), ("state", c_int32), ("flags", c_uint32)]


class _TimeZone(ctypes.Structure):
    """TIME_ZONE_INFORMATION"""
    _fields_ = [("bias", c_int32), ("standard_name", ctypes.c_uint16 * 32), ("standard_date", ctypes.c_uint16 * 8), ("standard_bias", c_int32),
                ("daylight_name", ctypes.c_uint16 * 32), ("daylight_date", ctypes.c_uint16 * 8), ("daylight_bias", c_int32)]


def _windows_offset(load=None) -> int | None:
    """运行中换了时区，C 库还记着旧的，所以直接问系统。"""
    zone = _TimeZone()
    which = _bind((load or ctypes.WinDLL)("kernel32"), "GetTimeZoneInformation", c_uint32, POINTER(_TimeZone))(byref(zone))
    if which not in (0, 1, 2):
        return None
    return -(zone.bias + (0, zone.standard_bias, zone.daylight_bias)[which])


class Windows(Probe):
    source = "windows:activity"
    lock_apps = frozenset({"LockApp.exe", "LogonUI.exe"})

    def __init__(self, load=None) -> None:
        user, kernel, wts = ((load or ctypes.WinDLL)(n) for n in ("user32", "kernel32", "wtsapi32"))
        self._window = _bind(user, "GetForegroundWindow", c_void_p)
        self._owner = _bind(user, "GetWindowThreadProcessId", c_uint32, c_void_p, POINTER(c_uint32))
        self._input = _bind(user, "GetLastInputInfo", c_int32, POINTER(_LastInput))
        self._tick = _bind(kernel, "GetTickCount", c_uint32)
        self._open = _bind(kernel, "OpenProcess", c_void_p, c_uint32, c_int32, c_uint32)
        self._image = _bind(kernel, "QueryFullProcessImageNameW", c_int32, c_void_p, c_uint32, c_wchar_p, POINTER(c_uint32))
        self._close = _bind(kernel, "CloseHandle", c_int32, c_void_p)
        self._query = _bind(wts, "WTSQuerySessionInformationW", c_int32, c_void_p, c_uint32, c_int32, POINTER(c_void_p), POINTER(c_uint32))
        self._free = _bind(wts, "WTSFreeMemory", None, c_void_p)

    def locked(self) -> bool:
        """锁着，或者会话断开了（切了用户、远程桌面断了）。"""
        data, size = c_void_p(), c_uint32()
        if not self._query(None, 0xFFFFFFFF, 25, byref(data), byref(size)) or not data.value:       # 本机、本会话、WTSSessionInfoEx
            raise Unavailable("问不到会话")
        try:
            if size.value < ctypes.sizeof(_SessionInfo):
                raise Unavailable("会话的回答不完整")
            info = _SessionInfo.from_address(data.value)
            level, state, flags = info.level, info.state, info.flags
        finally:
            self._free(data)
        if level != 1 or flags not in (0, 1):                           # 0 锁着，1 没锁，别的是不知道
            raise Unavailable("不知道锁没锁")
        return state != 0 or flags == 0                                 # 0：WTSActive

    def idle_ms(self) -> int:
        last = _LastInput(ctypes.sizeof(_LastInput))
        if not self._input(byref(last)):
            raise Unavailable("不知道上次输入的时间")
        passed = (self._tick() - last.tick) & 0xFFFFFFFF                # 32 位，49.7 天绕一圈
        return passed if passed < 1 << 31 else 0                        # 输入的时间比现在还晚几毫秒：刚刚有输入

    def app(self) -> str:
        pid = c_uint32()
        window = self._window()
        if not window or not self._owner(window, byref(pid)) or not pid.value:
            raise Unavailable("现在没有前台窗口")
        process = self._open(0x1000, 0, pid.value)                      # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            raise Unavailable("前台应用不让问")
        try:
            path, size = ctypes.create_unicode_buffer(32768), c_uint32(32768)
            if not self._image(process, 0, path, byref(size)):
                raise Unavailable("前台应用不让问")
        finally:
            self._close(process)
        if not (name := ntpath.basename(path.value)):
            raise Unavailable("不知道前台是哪个应用")
        return name


def here() -> Probe | None:
    """这台机器的。别的系统没有。"""
    kind = {"darwin": Mac, "win32": Windows}.get(sys.platform)
    return kind() if kind else None
