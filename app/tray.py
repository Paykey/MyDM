"""작업 표시줄 오른쪽 알림 영역(트레이) 아이콘. 외부 패키지 없이 Win32 API(ctypes)로 만든다.

아이콘 창과 메시지 루프는 별도 스레드에서 돌고, 클릭·메뉴 선택은 on_action(이름)으로 알린다.
on_action은 그 스레드에서 불리므로, 화면 쪽은 큐로 받아 tkinter 스레드에서 처리해야 한다.
"""
import ctypes
import os
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_TRAY_UPDATE = WM_APP + 2

NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 0x1, 0x2, 0x4, 0x10, 0x80
NIIF_INFO, NIIF_NOSOUND = 0x1, 0x10
NOTIFYICON_VERSION_4 = 4
NIN_SELECT = 0x0400
NIN_KEYSELECT = 0x0401

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x10
LR_DEFAULTSIZE = 0x40
IDI_APPLICATION = 32512
SM_CXSMICON, SM_CYSMICON = 49, 50

MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY, TPM_BOTTOMALIGN = 0x2, 0x100, 0x80, 0x20


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD), ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
    ]


def _sig(fn, res, *args):
    fn.restype = res
    fn.argtypes = list(args)


_sig(user32.DefWindowProcW, LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32.RegisterClassW, wintypes.ATOM, ctypes.POINTER(WNDCLASSW))
_sig(user32.UnregisterClassW, wintypes.BOOL, wintypes.LPCWSTR, wintypes.HINSTANCE)
_sig(user32.CreateWindowExW, wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
     ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
     wintypes.HINSTANCE, wintypes.LPVOID)
_sig(user32.DestroyWindow, wintypes.BOOL, wintypes.HWND)
_sig(user32.GetMessageW, wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
_sig(user32.TranslateMessage, wintypes.BOOL, ctypes.POINTER(wintypes.MSG))
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wintypes.MSG))
_sig(user32.PostMessageW, wintypes.BOOL, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32.PostQuitMessage, None, ctypes.c_int)
_sig(user32.RegisterWindowMessageW, wintypes.UINT, wintypes.LPCWSTR)
_sig(user32.LoadImageW, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
     ctypes.c_int, ctypes.c_int, wintypes.UINT)
_sig(user32.LoadIconW, wintypes.HICON, wintypes.HINSTANCE, wintypes.LPVOID)
_sig(user32.DestroyIcon, wintypes.BOOL, wintypes.HICON)
_sig(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_sig(user32.CreatePopupMenu, wintypes.HMENU)
_sig(user32.AppendMenuW, wintypes.BOOL, wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
_sig(user32.SetMenuDefaultItem, wintypes.BOOL, wintypes.HMENU, wintypes.UINT, wintypes.UINT)
_sig(user32.TrackPopupMenu, wintypes.BOOL, wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, wintypes.HWND, wintypes.LPVOID)
_sig(user32.DestroyMenu, wintypes.BOOL, wintypes.HMENU)
_sig(user32.GetCursorPos, wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
_sig(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
_sig(shell32.Shell_NotifyIconW, wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
_sig(kernel32.GetModuleHandleW, wintypes.HMODULE, wintypes.LPCWSTR)


def _loword(value):
    return value & 0xFFFF


class TrayIcon:
    """menu: [(이름, 표시 글자) 또는 None(구분선)]. 첫 항목이 기본 동작(굵게, 왼쪽 클릭)."""

    CLASS_NAME = "MyDMTrayWindow"

    def __init__(self, icon_path, tooltip, menu, on_action):
        self.icon_path = icon_path
        self.tooltip = tooltip
        self.menu = menu
        self.on_action = on_action
        self.hwnd = None
        self.hicon = None
        self._lock = threading.Lock()
        self._pending = None        # 다른 스레드에서 바꾼 툴팁·알림 (아이콘 스레드가 반영)
        self._ready = threading.Event()
        self._thread = None
        self._wndproc = WNDPROC(self._proc)     # 가비지 컬렉션되지 않도록 붙잡아 둔다
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._v4 = False
        self.ok = False

    # ---- 바깥(tkinter 스레드)에서 부르는 함수
    def start(self, timeout=5):
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self.ok

    def stop(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        if self._thread:
            self._thread.join(timeout=3)

    def set_tooltip(self, text):
        self._post({"tip": text})

    def notify(self, title, message):
        """윈도우 알림(풍선 / 토스트)."""
        self._post({"info": (title, message)})

    def _post(self, change):
        with self._lock:
            self._pending = {**(self._pending or {}), **change}
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_TRAY_UPDATE, 0, 0)

    # ---- 아이콘 스레드
    def _data(self, flags):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = self.tooltip[:127]
        return nid

    def _add(self):
        nid = self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP)
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            return False
        nid.uVersion = NOTIFYICON_VERSION_4
        self._v4 = bool(shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(nid)))
        return True

    def _load_icon(self):
        cx, cy = user32.GetSystemMetrics(SM_CXSMICON), user32.GetSystemMetrics(SM_CYSMICON)
        if self.icon_path and os.path.exists(self.icon_path):
            h = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
            if h:
                return h
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _run(self):
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        user32.RegisterClassW(ctypes.byref(wc))     # 이미 등록돼 있어도 계속 진행
        self.hwnd = user32.CreateWindowExW(0, self.CLASS_NAME, "MyDM", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd:
            self._ready.set()
            return
        self.hicon = self._load_icon()
        self.ok = self._add()
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if self.hicon:
            user32.DestroyIcon(self.hicon)
        user32.UnregisterClassW(self.CLASS_NAME, hinst)

    def _apply_pending(self):
        with self._lock:
            change, self._pending = self._pending, None
        if not change:
            return
        if "tip" in change and change["tip"] != self.tooltip:
            self.tooltip = change["tip"]
            nid = self._data(NIF_TIP | NIF_SHOWTIP)
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        if "info" in change:
            title, message = change["info"]
            nid = self._data(NIF_INFO)
            nid.szInfoTitle = title[:63]
            nid.szInfo = message[:255]
            nid.dwInfoFlags = NIIF_INFO | NIIF_NOSOUND
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _show_menu(self):
        hmenu = user32.CreatePopupMenu()
        ids = {}
        for i, item in enumerate(self.menu, start=1):
            if item is None:
                user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            else:
                ids[i] = item[0]
                user32.AppendMenuW(hmenu, MF_STRING, i, item[1])
        user32.SetMenuDefaultItem(hmenu, 1, 0)
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)   # 이걸 해야 메뉴 밖을 누르면 메뉴가 닫힌다
        cmd = user32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY | TPM_BOTTOMALIGN,
                                    pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(hmenu)
        if cmd in ids:
            self._emit(ids[cmd])

    def _emit(self, action):
        try:
            self.on_action(action)
        except Exception:  # noqa: BLE001 - 트레이 스레드가 죽지 않도록
            pass

    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = _loword(lparam)     # NOTIFYICON_VERSION_4: 아래 16비트가 이벤트
                # 버전 4는 클릭 한 번에 WM_LBUTTONUP+NIN_SELECT, WM_RBUTTONUP+WM_CONTEXTMENU를 함께 보내므로 하나만 쓴다
                select = (NIN_SELECT, NIN_KEYSELECT) if self._v4 else (WM_LBUTTONUP,)
                context = (WM_CONTEXTMENU,) if self._v4 else (WM_RBUTTONUP,)
                if event in select:
                    if self.menu and self.menu[0]:
                        self._emit(self.menu[0][0])
                elif event in context:
                    self._show_menu()
                return 0
            if msg == WM_TRAY_UPDATE:
                self._apply_pending()
                return 0
            if msg == self._taskbar_created and msg:
                self._add()                 # 탐색기가 다시 시작되면 아이콘을 다시 올린다
                return 0
            if msg == WM_CLOSE:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data(0)))
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self.hwnd = None
                user32.PostQuitMessage(0)
                return 0
        except Exception:  # noqa: BLE001
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
