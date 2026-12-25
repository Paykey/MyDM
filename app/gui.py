"""MyDM 화면 (tkinter)."""
import os
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

import chzzk
import media
import platform_utils as pu
import tray
from config import APP_NAME, APP_VERSION, ASSETS_DIR, DATA_DIR, EXTENSION_ID, INSTALL_DIR
from downloader import STATUS_LABELS, describe_error, human_size, human_time, normalize_url, probe

CATEGORIES = [
    ("동영상", {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg", ".ts", ".3gp"}),
    ("음악", {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".oga", ".wma", ".opus"}),
    ("압축 파일", {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".alz", ".egg", ".tgz"}),
    ("문서", {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp", ".hwpx", ".txt", ".csv", ".epub"}),
    ("프로그램", {".exe", ".msi", ".msix", ".appx", ".apk", ".dmg", ".bat", ".cmd"}),
    ("이미지", {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic", ".tif", ".tiff"}),
]
STATUS_FILTERS = [
    ("all", "전체"),
    ("active", "다운로드 중"),
    ("waiting", "대기 · 일시정지"),
    ("completed", "완료"),
    ("error", "오류"),
]


def category_of(name):
    ext = os.path.splitext(name or "")[1].lower()
    for cat, exts in CATEGORIES:
        if ext in exts:
            return cat
    return "기타"


def shorten(text, limit=90):
    text = text or ""
    return text if len(text) <= limit else text[: limit // 2 - 2] + " … " + text[-(limit // 2 - 2):]


def bring_to_front(win):
    try:
        win.deiconify()
        win.lift()
        win.attributes("-topmost", True)
        win.after(400, lambda: win.winfo_exists() and win.attributes("-topmost", False))
        win.focus_force()
    except tk.TclError:
        pass


def center_over(win, parent):
    win.update_idletasks()
    try:
        if parent.state() in ("iconic", "withdrawn"):
            raise tk.TclError
        x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_reqheight()) // 3
    except tk.TclError:
        x = (win.winfo_screenwidth() - win.winfo_reqwidth()) // 2
        y = (win.winfo_screenheight() - win.winfo_reqheight()) // 3
    win.geometry(f"+{max(0, x)}+{max(0, y)}")


# ====================================================================== 메인 창

class MainWindow:
    REFRESH_MS = 500
    COLUMNS = (
        ("name", "파일 이름", 280, "w"),
        ("size", "크기", 85, "e"),
        ("progress", "진행률", 75, "e"),
        ("speed", "속도", 85, "e"),
        ("eta", "남은 시간", 85, "e"),
        ("status", "상태", 95, "center"),
        ("created", "추가한 날짜", 125, "center"),
        ("url", "주소", 320, "w"),
    )

    def __init__(self, engine, settings, start_minimized=False):
        self.engine = engine
        self.settings = settings
        self.requests = queue.Queue()       # 브라우저 연동 서버에서 들어온 요청
        self.root = tk.Tk()
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.root.title(f"{APP_NAME} 다운로드 매니저")
        self.root.geometry(f"{self.px(1120)}x{self.px(640)}")
        self.root.minsize(self.px(760), self.px(400))
        self._setup_style()
        self._set_icon()

        self.filter_key = "s:all"
        self.sort_col, self.sort_rev = "created", True
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh())
        self.progress_windows = {}
        self._row_cache = {}
        self._snaps = {}
        self._flash_text, self._flash_until = "", 0.0
        self._bridge_text = "브라우저 연동: 준비 중"
        # 크롬 확장 프로그램 연결 감시 (확장 프로그램이 5분마다 /hello를 보낸다)
        self._started = time.monotonic()
        self._ext_last = None
        self._ext_dismissed = False
        self._chrome_running = None
        self._chrome_since = None
        self._chrome_checking = False
        self._last_chrome_check = -1e9

        self._build_menu()
        self._build_toolbar()
        self._build_ext_banner()
        self._build_statusbar()
        self._build_body()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._closing = False
        self.tray = None
        self._tray_tip = ""
        self._start_tray()
        if start_minimized:
            if self.tray:
                self.root.withdraw()        # 트레이 아이콘만 남긴다
            else:
                self.root.iconify()
        self.root.after(100, self._tick)

    def px(self, n):
        return int(round(n * self.scale))

    # ---- 꾸미기
    def _setup_style(self):
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont"):
            try:
                tkfont.nametofont(name).configure(family="Malgun Gothic", size=9)
            except tk.TclError:
                pass
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        style.configure("Treeview", rowheight=int(line * 1.7))
        style.configure("Treeview.Heading", font=("Malgun Gothic", 9, "bold"))
        style.configure("Muted.TLabel", foreground="#6b7280")
        style.configure("Heading.TLabel", font=("Malgun Gothic", 10, "bold"))

    def _set_icon(self):
        path = os.path.join(ASSETS_DIR, "icon64.png")
        if os.path.exists(path):
            try:
                self._icon = tk.PhotoImage(file=path)
                self.root.iconphoto(True, self._icon)
            except tk.TclError:
                pass

    # ---- 화면 구성
    def _build_menu(self):
        menubar = tk.Menu(self.root)
        m_file = tk.Menu(menubar, tearoff=False)
        m_file.add_command(label="새 다운로드...", accelerator="Ctrl+N", command=self.open_add_dialog)
        m_file.add_separator()
        m_file.add_command(label="종료", command=self.quit_app)
        menubar.add_cascade(label="파일", menu=m_file)

        m_dl = tk.Menu(menubar, tearoff=False)
        m_dl.add_command(label="재개", command=self.resume_selected)
        m_dl.add_command(label="일시정지", command=self.pause_selected)
        m_dl.add_command(label="모두 재개", command=self.resume_all)
        m_dl.add_command(label="모두 일시정지", command=self.pause_all)
        m_dl.add_separator()
        m_dl.add_command(label="선택 항목 삭제...", accelerator="Del", command=self.delete_selected)
        m_dl.add_command(label="완료 항목 기록 정리...", command=self.clear_completed)
        menubar.add_cascade(label="다운로드", menu=m_dl)

        m_tools = tk.Menu(menubar, tearoff=False)
        m_tools.add_command(label="설정...", command=self.open_settings)
        m_tools.add_command(label="동영상 다운로드 구성요소 (yt-dlp)...", command=lambda: ComponentsDialog(self))
        m_tools.add_command(label="기본 저장 폴더 열기", command=lambda: pu.open_folder(self.settings["download_dir"]))
        m_tools.add_command(label="데이터 폴더 열기", command=lambda: pu.open_folder(DATA_DIR))
        menubar.add_cascade(label="도구", menu=m_tools)

        m_help = tk.Menu(menubar, tearoff=False)
        m_help.add_command(label="크롬 확장 프로그램이 사라졌을 때...", command=self.open_ext_help)
        m_help.add_separator()
        m_help.add_command(label="정보", command=self.show_about)
        menubar.add_cascade(label="도움말", menu=m_help)
        self.root.config(menu=menubar)
        self.root.bind_all("<Control-n>", lambda e: self.open_add_dialog())

    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(self.px(8), self.px(6)))
        bar.pack(side="top", fill="x")
        self.toolbar = bar

        def button(text, cmd):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(0, self.px(4)))

        def gap():
            ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=self.px(6))

        button("＋ 새 다운로드", self.open_add_dialog)
        gap()
        button("재개", self.resume_selected)
        button("일시정지", self.pause_selected)
        button("모두 재개", self.resume_all)
        button("모두 일시정지", self.pause_all)
        gap()
        button("삭제", self.delete_selected)
        button("완료 항목 정리", self.clear_completed)
        gap()
        button("설정", self.open_settings)

        entry = ttk.Entry(bar, textvariable=self.search_var, width=28)
        entry.pack(side="right")
        ttk.Label(bar, text="검색").pack(side="right", padx=(0, self.px(6)))
        self.root.bind_all("<Control-f>", lambda e: entry.focus_set())

    def _build_ext_banner(self):
        bg, fg = "#fef3c7", "#92400e"
        self.ext_banner = tk.Frame(self.root, bg=bg, padx=self.px(10), pady=self.px(5))
        tk.Label(self.ext_banner, bg=bg, fg=fg,
                 text="⚠  크롬 확장 프로그램이 응답하지 않습니다. 크롬의 '개발자 모드'가 꺼지면서 "
                      "MyDM 확장 프로그램도 꺼졌을 수 있습니다.").pack(side="left")
        ttk.Button(self.ext_banner, text="닫기", command=self._dismiss_ext_banner).pack(side="right")
        ttk.Button(self.ext_banner, text="해결 방법", command=self.open_ext_help).pack(
            side="right", padx=(0, self.px(6)))
        self._ext_banner_shown = False

    def _dismiss_ext_banner(self):
        self._ext_dismissed = True
        self._check_extension()

    def _on_ext_hello(self, real_hello):
        self._ext_last = time.monotonic()
        self._ext_dismissed = False
        if real_hello and not self.settings["ext_seen"]:
            self.settings.update(ext_seen=True)

    EXT_SILENCE = 12 * 60       # 확장 프로그램은 5분마다 신호를 보내므로, 12분 동안 없으면 끊긴 것으로 본다

    def _check_extension(self):
        now = time.monotonic()
        if now - self._last_chrome_check >= 60 and not self._chrome_checking:
            self._last_chrome_check = now
            self._chrome_checking = True

            def work():
                try:
                    self._chrome_running = pu.is_process_running("chrome.exe")
                finally:
                    self._chrome_checking = False

            threading.Thread(target=work, daemon=True).start()
        if self._chrome_running:
            if self._chrome_since is None:
                self._chrome_since = now
        elif self._chrome_running is False:
            self._chrome_since = None
        last = self._ext_last if self._ext_last is not None else self._started
        show = bool(self.settings["ext_warning"] and self.settings["ext_seen"] and not self._ext_dismissed
                    and self._chrome_since is not None and now - self._chrome_since >= self.EXT_SILENCE
                    and now - last >= self.EXT_SILENCE)
        if show != self._ext_banner_shown:
            self._ext_banner_shown = show
            if show:
                self.ext_banner.pack(side="top", fill="x", after=self.toolbar)
            else:
                self.ext_banner.pack_forget()

    def open_ext_help(self):
        win = getattr(self, "_ext_help", None)
        if win is not None and win.winfo_exists():
            bring_to_front(win)
            return
        self._ext_help = ExtensionHelpDialog(self)

    def _build_statusbar(self):
        bar = ttk.Frame(self.root, padding=(self.px(10), self.px(3)))
        bar.pack(side="bottom", fill="x")
        self.status_left = ttk.Label(bar)
        self.status_left.pack(side="left")
        self.status_bridge = ttk.Label(bar, style="Muted.TLabel")
        self.status_bridge.pack(side="right")
        self.status_speed = ttk.Label(bar)
        self.status_speed.pack(side="right", padx=(0, self.px(20)))

    def _build_body(self):
        paned = ttk.Panedwindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=self.px(8), pady=(0, self.px(2)))

        nav_frame = ttk.Frame(paned)
        self.nav = ttk.Treeview(nav_frame, show="tree", selectmode="browse")
        self.nav.column("#0", width=self.px(175))
        self.nav.pack(fill="both", expand=True)
        group = self.nav.insert("", "end", iid="g:status", text="상태", open=True)
        for key, label in STATUS_FILTERS:
            self.nav.insert(group, "end", iid=f"s:{key}", text=label)
        group = self.nav.insert("", "end", iid="g:category", text="파일 종류", open=True)
        for cat in [c for c, _ in CATEGORIES] + ["기타"]:
            self.nav.insert(group, "end", iid=f"c:{cat}", text=cat)
        self.nav.selection_set("s:all")
        self.nav.bind("<<TreeviewSelect>>", self._on_nav)
        paned.add(nav_frame, weight=0)

        list_frame = ttk.Frame(paned)
        self.tree = ttk.Treeview(list_frame, columns=[c[0] for c in self.COLUMNS],
                                 show="headings", selectmode="extended")
        for key, title, width, anchor in self.COLUMNS:
            self.tree.heading(key, text=title, command=lambda k=key: self._sort_by(k))
            self.tree.column(key, width=self.px(width), anchor=anchor, stretch=key in ("name", "url"))
        vs = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(list_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        list_frame.rowconfigure(0, weight=1)
        list_frame.columnconfigure(0, weight=1)
        paned.add(list_frame, weight=1)

        self.tree.tag_configure("completed", foreground="#15803d")
        self.tree.tag_configure("downloading", foreground="#1d4ed8")
        self.tree.tag_configure("error", foreground="#b91c1c")
        self.tree.tag_configure("paused", foreground="#6b7280")
        self.tree.tag_configure("queued", foreground="#6b7280")

        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<Return>", lambda e: self.open_selected())
        self.tree.bind("<Delete>", lambda e: self.delete_selected())
        self.tree.bind("<Control-a>", lambda e: (self.tree.selection_set(self.tree.get_children()), "break")[1])
        self.tree.bind("<Button-3>", self._on_right_click)
        self._sort_by(self.sort_col, keep=True)

    # ---- 주기적 갱신
    def _tick(self):
        if self._closing:
            return
        try:
            self._process_requests()
            if self._closing:       # 트레이 메뉴의 '종료'로 창이 이미 닫혔다
                return
            self._process_events()
            self._refresh()
            self._check_extension()
        finally:
            if not self._closing:
                self.root.after(self.REFRESH_MS, self._tick)

    def _process_requests(self):
        while True:
            try:
                req = self.requests.get_nowait()
            except queue.Empty:
                return
            if req.get("type") == "show":
                bring_to_front(self.root)
            elif req.get("type") == "tray":
                self._tray_action(req.get("action"))
            elif req.get("type") == "hello":
                self._on_ext_hello(True)
            elif req.get("type") == "add":
                self._on_ext_hello(False)
                self.handle_browser_request(req)

    def _process_events(self):
        while True:
            try:
                status, did = self.engine.events.get_nowait()
            except queue.Empty:
                return
            d = self.engine.get(did)
            if d is None:
                continue
            if status == "completed":
                self.flash(f"다운로드 완료: {d.filename}")
                self._notify_hidden("다운로드 완료", d.filename or d.url)
            elif status == "error":
                self.flash(f"오류: {d.filename or d.url} - {d.error}")
                self._notify_hidden("다운로드 오류", f"{d.filename or d.url}\n{d.error}")

    def flash(self, text, seconds=6):
        self._flash_text, self._flash_until = text, time.monotonic() + seconds

    def _match(self, s, q):
        key, st = self.filter_key, s["status"]
        if key == "s:active" and st != "downloading":
            return False
        if key == "s:waiting" and st not in ("queued", "paused"):
            return False
        if key == "s:completed" and st != "completed":
            return False
        if key == "s:error" and st != "error":
            return False
        if key.startswith("c:") and category_of(s["filename"]) != key[2:]:
            return False
        if q and q not in (s["filename"] or "").lower() and q not in s["url"].lower():
            return False
        return True

    def _sort_key(self, s):
        col = self.sort_col
        if col == "name":
            return (s["filename"] or "").lower()
        if col == "size":
            return s["total"] if s["total"] is not None else -1
        if col == "progress":
            if s["status"] == "completed":
                return 1.0
            return s["done"] / s["total"] if s["total"] else 0.0
        if col == "speed":
            return s["speed"] if s["status"] == "downloading" else 0.0
        if col == "eta":
            return s["eta"] if s["eta"] is not None else float("inf")
        if col == "status":
            return STATUS_LABELS.get(s["status"], s["status"])
        if col == "url":
            return s["url"]
        return s["created_at"]

    def _row_values(self, s):
        st, total, done = s["status"], s["total"], s["done"]
        if st == "completed":
            progress = "100%"
        elif total:
            progress = f"{done / total * 100:.1f}%"
        elif done:
            progress = human_size(done)
        else:
            progress = ""
        size = human_size(total) if total is not None else ""
        speed = f"{human_size(s['speed'])}/s" if st == "downloading" and s["speed"] > 0 else ""
        eta = human_time(s["eta"]) if st == "downloading" else ""
        label = "멈추는 중..." if s["stopping"] else (s["phase"] or STATUS_LABELS.get(st, st))
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(s["created_at"]))
        return (s["filename"] or "(파일 이름 확인 중)", size, progress, speed, eta, label, created, s["url"])

    def _refresh(self):
        snaps = self.engine.snapshots()
        self._snaps = {s["id"]: s for s in snaps}

        counts = {"s:all": len(snaps)}
        for s in snaps:
            st = s["status"]
            key = {"downloading": "s:active", "queued": "s:waiting", "paused": "s:waiting",
                   "completed": "s:completed", "error": "s:error"}.get(st)
            if key:
                counts[key] = counts.get(key, 0) + 1
            ckey = "c:" + category_of(s["filename"])
            counts[ckey] = counts.get(ckey, 0) + 1
        for key, label in STATUS_FILTERS:
            self.nav.item(f"s:{key}", text=f"{label} ({counts.get('s:' + key, 0)})")
        for cat in [c for c, _ in CATEGORIES] + ["기타"]:
            self.nav.item(f"c:{cat}", text=f"{cat} ({counts.get('c:' + cat, 0)})")

        q = self.search_var.get().strip().lower()
        visible = sorted((s for s in snaps if self._match(s, q)), key=self._sort_key, reverse=self.sort_rev)
        wanted = [str(s["id"]) for s in visible]
        existing = set(self.tree.get_children())
        for s in visible:
            iid = str(s["id"])
            row = (self._row_values(s), s["status"])
            if iid not in existing:
                self.tree.insert("", "end", iid=iid, values=row[0], tags=(row[1],))
                self._row_cache[iid] = row
            elif self._row_cache.get(iid) != row:
                self.tree.item(iid, values=row[0], tags=(row[1],))
                self._row_cache[iid] = row
        for iid in existing - set(wanted):
            self.tree.delete(iid)
            self._row_cache.pop(iid, None)
        if list(self.tree.get_children()) != wanted:
            for i, iid in enumerate(wanted):
                self.tree.move(iid, "", i)

        active = [s for s in snaps if s["status"] == "downloading"]
        if time.monotonic() < self._flash_until:
            self.status_left.configure(text=self._flash_text)
        else:
            sel = len(self.tree.selection())
            text = f"전체 {len(snaps)}개 · 진행 중 {len(active)}개"
            if sel:
                text += f" · {sel}개 선택됨"
            self.status_left.configure(text=text)
        total_speed = sum(s["speed"] for s in active)
        limit = self.settings["speed_limit_kb"]
        speed_text = f"전체 속도 {human_size(total_speed)}/s" if active else ""
        if limit:
            speed_text += f"  (제한 {limit} KB/s)"
        self.status_speed.configure(text=speed_text)
        self.status_bridge.configure(text=self._bridge_text)
        self._update_tray_tip(active, total_speed)

        for did, win in list(self.progress_windows.items()):
            if not win.winfo_exists():
                del self.progress_windows[did]
            else:
                win.update_from(self._snaps.get(did))

    def set_bridge_status(self, ok, port, error=None):
        if ok:
            self._bridge_text = f"브라우저 연동: 127.0.0.1:{port} 연결 대기 중"
        else:
            self._bridge_text = f"브라우저 연동 꺼짐 (포트 {port} 사용 불가)"
            self.root.after(500, lambda: messagebox.showwarning(
                APP_NAME, f"브라우저 연동용 포트 {port}를 열지 못했습니다.\n"
                          f"설정에서 다른 포트로 바꾸고, 확장 프로그램 설정도 같은 포트로 맞춰 주세요.\n\n{error}",
                parent=self.root))

    # ---- 정렬 · 필터
    def _sort_by(self, col, keep=False):
        if not keep:
            if self.sort_col == col:
                self.sort_rev = not self.sort_rev
            else:
                self.sort_col, self.sort_rev = col, col in ("created", "size", "speed", "progress")
        for key, title, _, _ in self.COLUMNS:
            arrow = (" ▼" if self.sort_rev else " ▲") if key == self.sort_col else ""
            self.tree.heading(key, text=title + arrow)
        if not keep:
            self._refresh()

    def _on_nav(self, _event):
        sel = self.nav.selection()
        if not sel:
            return
        key = sel[0]
        self.filter_key = "s:all" if key.startswith("g:") else key
        self._refresh()

    # ---- 선택 · 조작
    def _selected(self):
        return [int(i) for i in self.tree.selection()]

    def _selected_snaps(self):
        return [self._snaps[i] for i in self._selected() if i in self._snaps]

    def resume_selected(self):
        self.engine.resume(self._selected())
        self._refresh()

    def pause_selected(self):
        self.engine.pause(self._selected())
        self._refresh()

    def resume_all(self):
        self.engine.resume([s["id"] for s in self._snaps.values() if s["status"] in ("paused", "error")])
        self._refresh()

    def pause_all(self):
        self.engine.pause([s["id"] for s in self._snaps.values() if s["status"] in ("downloading", "queued")])
        self._refresh()

    def open_selected(self):
        for s in self._selected_snaps()[:5]:
            if s["status"] == "completed":
                self._open_file(s)
            else:
                self.open_progress(s["id"])

    def _open_file(self, s):
        if not os.path.isfile(s["path"]):
            messagebox.showwarning(APP_NAME, f"파일을 찾을 수 없습니다.\n{s['path']}", parent=self.root)
            return
        try:
            pu.open_file(s["path"])
        except OSError as e:
            messagebox.showerror(APP_NAME, f"파일을 열지 못했습니다.\n{e}", parent=self.root)

    def open_folder_selected(self):
        snaps = self._selected_snaps()
        if snaps:
            s = snaps[0]
            pu.open_folder(s["path"] if s["status"] == "completed" else s["save_dir"])

    def copy_urls(self):
        urls = [s["url"] for s in self._selected_snaps()]
        if urls:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(urls))
            self.flash(f"주소 {len(urls)}개를 복사했습니다.", 3)

    def redownload_selected(self):
        for s in self._selected_snaps():
            d = self.engine.redownload(s["id"])
            if d and self.settings["show_progress_window"]:
                self.open_progress(d.id)

    def delete_selected(self, with_files=False):
        snaps = self._selected_snaps()
        if not snaps:
            return
        result = DeleteDialog.ask(self, snaps, with_files)
        if result is None:
            return
        self._delete([s["id"] for s in snaps], result)

    def clear_completed(self):
        ids = [s["id"] for s in self._snaps.values() if s["status"] == "completed"]
        if not ids:
            messagebox.showinfo(APP_NAME, "정리할 완료 항목이 없습니다.", parent=self.root)
            return
        if messagebox.askyesno(APP_NAME, f"완료된 {len(ids)}개 항목을 기록에서 지울까요?\n"
                                         "(받은 파일은 그대로 남습니다)", parent=self.root):
            self._delete(ids, False)

    def _delete(self, ids, delete_files):
        for did in ids:
            win = self.progress_windows.pop(did, None)
            if win is not None and win.winfo_exists():
                win.destroy()
        failed = self.engine.delete(ids, delete_files, trash=pu.move_to_trash)
        self._refresh()
        if failed:
            messagebox.showwarning(APP_NAME, "다음 파일은 지우지 못했습니다(사용 중일 수 있음):\n\n" +
                                   "\n".join(failed[:10]), parent=self.root)
        else:
            self.flash(f"{len(ids)}개 항목을 삭제했습니다.", 3)

    def _on_double(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        s = self._snaps.get(int(row))
        if s is None:
            return
        if s["status"] == "completed":
            self._open_file(s)
        else:
            self.open_progress(s["id"])

    def _on_right_click(self, event):
        row = self.tree.identify_row(event.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
        snaps = self._selected_snaps()
        if not snaps:
            return
        statuses = {s["status"] for s in snaps}
        completed = statuses == {"completed"}
        menu = tk.Menu(self.root, tearoff=False)
        if completed:
            menu.add_command(label="열기", command=self.open_selected)
        else:
            menu.add_command(label="진행 상황 보기", command=self.open_selected)
        menu.add_command(label="폴더 열기", command=self.open_folder_selected)
        menu.add_separator()
        if statuses & {"paused", "error"}:
            menu.add_command(label="재개", command=self.resume_selected)
        if statuses & {"downloading", "queued"}:
            menu.add_command(label="일시정지", command=self.pause_selected)
        menu.add_command(label="다시 다운로드", command=self.redownload_selected)
        menu.add_command(label="주소 복사", command=self.copy_urls)
        menu.add_separator()
        menu.add_command(label="기록에서 삭제...", command=self.delete_selected)
        if "completed" in statuses:
            menu.add_command(label="기록과 파일 모두 삭제...", command=lambda: self.delete_selected(True))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ---- 창 열기
    def open_add_dialog(self, **kwargs):
        AddDialog(self, **kwargs)

    def open_progress(self, did):
        win = self.progress_windows.get(did)
        if win is not None and win.winfo_exists():
            bring_to_front(win)
            return
        if did in self._snaps or self.engine.get(did):
            self.progress_windows[did] = ProgressWindow(self, did)

    def open_settings(self):
        SettingsDialog(self)

    def show_about(self):
        messagebox.showinfo(
            APP_NAME,
            f"{APP_NAME} {APP_VERSION}\n\n다중 연결 분할 다운로드 · 이어받기 · 크롬 연동\n"
            f"데이터 위치: {DATA_DIR}",
            parent=self.root)

    def handle_browser_request(self, req):
        headers = {}
        if req.get("cookies"):
            headers["Cookie"] = req["cookies"]
        if req.get("referrer"):
            headers["Referer"] = req["referrer"]
        if req.get("userAgent"):
            headers["User-Agent"] = req["userAgent"]
        filename = req.get("filename") or ""
        if req.get("media") or media.is_stream_url(req["url"]):
            # 동영상 페이지 · HLS 스트림은 화질을 골라야 하므로 항상 확인 창을 띄운다.
            # filename에는 확장 프로그램이 넘긴 탭 제목이 들어 있다 (m3u8 주소엔 제목이 없으므로).
            AddDialog(self, url=req["url"], filename=filename, headers=headers, from_browser=True, media_mode=True)
            return
        if self.settings["confirm_browser_downloads"]:
            AddDialog(self, url=req["url"], filename=filename, headers=headers, from_browser=True)
            return
        d = self.engine.add(req["url"], filename=filename or None, headers=headers)
        if self.settings["show_progress_window"]:
            self.open_progress(d.id)
            win = self.progress_windows.get(d.id)
            if win is not None:
                bring_to_front(win)
        else:
            self.flash(f"브라우저에서 추가됨: {filename or req['url']}")

    # ---- 작업 표시줄 알림 영역(트레이)
    TRAY_MENU = [
        ("open", "MyDM 열기"),
        ("new", "새 다운로드..."),
        None,
        ("resume_all", "모두 재개"),
        ("pause_all", "모두 일시정지"),
        None,
        ("settings", "설정..."),
        None,
        ("quit", "종료"),
    ]

    def _start_tray(self):
        try:
            icon = tray.TrayIcon(os.path.join(ASSETS_DIR, "icon.ico"), f"{APP_NAME} 다운로드 매니저",
                                 self.TRAY_MENU, lambda action: self.requests.put({"type": "tray", "action": action}))
            if icon.start():
                self.tray = icon
        except Exception:  # noqa: BLE001 - 트레이가 안 돼도 앱은 쓸 수 있다
            self.tray = None

    def _tray_action(self, action):
        if action == "quit":
            self.quit_app()
            return
        if action in ("open", "new", "settings"):
            self.show_window()
        if action == "new":
            self.open_add_dialog()
        elif action == "settings":
            self.open_settings()
        elif action == "resume_all":
            self.resume_all()
        elif action == "pause_all":
            self.pause_all()

    def show_window(self):
        bring_to_front(self.root)

    def _window_hidden(self):
        try:
            return self.root.state() in ("withdrawn", "iconic")
        except tk.TclError:
            return True

    def _notify_hidden(self, title, message):
        """창이 숨어 있을 때만 윈도우 알림으로 알린다 (창이 보이면 아래 상태 표시줄로 충분)."""
        if self.tray and self._window_hidden():
            self.tray.notify(title, message)

    def _update_tray_tip(self, active, total_speed):
        if not self.tray:
            return
        tip = f"{APP_NAME} 다운로드 매니저"
        if active:
            tip = f"{APP_NAME} · {len(active)}개 받는 중 · {human_size(total_speed)}/s"
        if tip != self._tray_tip:
            self._tray_tip = tip
            self.tray.set_tooltip(tip)

    def on_close(self):
        """창의 X 버튼: 설정에 따라 트레이로 숨기거나 끈다."""
        if self.tray and self.settings["close_to_tray"]:
            self.root.withdraw()
            if not self.settings["tray_hint_shown"]:
                self.settings.update(tray_hint_shown=True)
                self.tray.notify(f"{APP_NAME}이(가) 계속 실행 중입니다",
                                 "작업 표시줄 오른쪽 아이콘을 누르면 다시 열 수 있습니다. "
                                 "끄려면 아이콘을 오른쪽 클릭하고 '종료'를 누르세요.")
            return
        self.quit_app()

    def quit_app(self):
        active = [s for s in self._snaps.values() if s["status"] == "downloading"]
        if active:
            self.show_window()      # 숨어 있으면 확인 창이 안 보이므로 먼저 꺼낸다
        if active and not messagebox.askyesno(
                APP_NAME,
                f"진행 중인 다운로드가 {len(active)}개 있습니다.\n"
                "종료하면 일시정지되며, 다음에 실행해서 이어받을 수 있습니다.\n\n"
                "앱을 끄면 브라우저 연동도 꺼집니다. 종료할까요?",
                parent=self.root):
            return
        self._closing = True
        self._stop_tray()
        self.root.destroy()

    def _stop_tray(self):
        if self.tray:
            self.tray.stop()        # 아이콘을 지우지 않으면 마우스를 올릴 때까지 유령 아이콘이 남는다
            self.tray = None

    def run(self):
        try:
            self.root.mainloop()
        finally:
            self._stop_tray()


# ====================================================================== 새 다운로드 창

def format_duration(sec):
    if not sec:
        return ""
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


class AddDialog(tk.Toplevel):
    def __init__(self, app, url="", filename="", headers=None, from_browser=False, media_mode=False):
        super().__init__(app.root)
        self.app = app
        self.headers = headers or {}
        self.force_media = media_mode
        self.title("새 다운로드" + (" - 브라우저에서 받음" if from_browser else ""))
        self.resizable(False, False)
        px = app.px

        self.url_var = tk.StringVar(value=url)
        self.name_var = tk.StringVar(value=filename)
        self.dir_var = tk.StringVar(value=app.settings["download_dir"])
        self.conn_var = tk.StringVar(value=str(app.settings["connections"]))
        self.info_var = tk.StringVar()
        self.name_edited = bool(filename)
        self.name_typed = False         # 사용자가 이 창에서 직접 고쳐 썼는지
        self.probe_info, self.probe_url = None, None
        self.media_info = None
        self.media_error = None
        self._quality_keys = []
        self._probe_token = None
        self._debounce = None

        frm = ttk.Frame(self, padding=px(14))
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)
        pad = {"pady": px(4)}

        ttk.Label(frm, text="주소").grid(row=0, column=0, sticky="w", padx=(0, px(10)), **pad)
        self.url_entry = ttk.Entry(frm, textvariable=self.url_var, width=70)
        self.url_entry.grid(row=0, column=1, columnspan=2, sticky="ew", **pad)

        ttk.Label(frm, text="파일 이름").grid(row=1, column=0, sticky="w", padx=(0, px(10)), **pad)
        self.name_entry = ttk.Entry(frm, textvariable=self.name_var)
        self.name_entry.grid(row=1, column=1, columnspan=2, sticky="ew", **pad)
        self.name_entry.bind("<Key>", self._on_name_key)

        self.q_label = ttk.Label(frm, text="화질")
        self.q_label.grid(row=2, column=0, sticky="w", padx=(0, px(10)), **pad)
        self.q_combo = ttk.Combobox(frm, state="readonly", width=24)
        self.q_combo.grid(row=2, column=1, sticky="w", **pad)

        ttk.Label(frm, text="저장 위치").grid(row=3, column=0, sticky="w", padx=(0, px(10)), **pad)
        ttk.Entry(frm, textvariable=self.dir_var).grid(row=3, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="찾아보기...", command=self._browse).grid(row=3, column=2, padx=(px(6), 0), **pad)

        self.conn_label = ttk.Label(frm, text="연결 수")
        self.conn_label.grid(row=4, column=0, sticky="w", padx=(0, px(10)), **pad)
        ttk.Spinbox(frm, from_=1, to=16, textvariable=self.conn_var, width=6).grid(row=4, column=1, sticky="w", **pad)

        ttk.Label(frm, textvariable=self.info_var, style="Muted.TLabel", wraplength=px(560), justify="left").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(px(6), px(4)))
        self.install_btn = ttk.Button(frm, text="동영상 구성요소 설치...", command=self._install)
        self.install_btn.grid(row=6, column=0, columnspan=3, sticky="w", pady=(0, px(4)))

        btns = ttk.Frame(frm)
        btns.grid(row=7, column=0, columnspan=3, sticky="e", pady=(px(6), 0))
        self.start_btn = ttk.Button(btns, text="다운로드 시작", command=lambda: self._submit(True))
        self.start_btn.pack(side="left", padx=px(3))
        self.later_btn = ttk.Button(btns, text="나중에 받기", command=lambda: self._submit(False))
        self.later_btn.pack(side="left", padx=px(3))
        ttk.Button(btns, text="취소", command=self.destroy).pack(side="left", padx=(px(3), 0))

        self._set_media_mode(False)
        self.install_btn.grid_remove()

        self.bind("<Return>", lambda e: self._submit(True))
        self.bind("<Escape>", lambda e: self.destroy())
        self.url_var.trace_add("write", self._on_url_change)

        if url:
            self._start_probe()
        else:
            try:
                clip = app.root.clipboard_get().strip()
            except tk.TclError:
                clip = ""
            if clip.lower().startswith(("http://", "https://")) and "\n" not in clip:
                self.url_var.set(clip)

        center_over(self, app.root)
        if from_browser:
            bring_to_front(self)
            self.focus_set()
        else:
            self.transient(app.root)
            self.url_entry.focus_set()
            self.url_entry.select_range(0, "end")

    def _on_name_key(self, event):
        if event.keysym not in ("Tab", "Return", "Escape", "Left", "Right", "Home", "End",
                                "Shift_L", "Shift_R", "Control_L", "Control_R"):
            self.name_edited = self.name_typed = True

    # ---- 모드 전환
    def _is_media_target(self, url):
        return self.force_media or media.is_media_url(url) or media.is_stream_url(url)

    def _set_media_mode(self, on):
        if on:
            self.q_label.grid()
            self.q_combo.grid()
            self.conn_label.configure(text="동시 조각 수")
        else:
            self.q_label.grid_remove()
            self.q_combo.grid_remove()
            self.conn_label.configure(text="연결 수")
            self.name_entry.configure(state="normal")

    def _set_buttons(self, enabled):
        state = "normal" if enabled else "disabled"
        self.start_btn.configure(state=state)
        self.later_btn.configure(state=state)

    def _browse(self):
        folder = filedialog.askdirectory(parent=self, initialdir=self.dir_var.get() or None)
        if folder:
            self.dir_var.set(os.path.normpath(folder))

    def _install(self):
        ComponentsDialog(self.app, on_done=self._start_probe, parent=self)

    # ---- 주소 분석
    def _on_url_change(self, *_):
        if self._debounce:
            self.after_cancel(self._debounce)
        self._debounce = self.after(600, self._start_probe)

    def _start_probe(self):
        self._debounce = None
        if not self.winfo_exists():
            return
        url = self.url_var.get().strip()
        self.probe_info = self.media_info = self.media_error = None
        self.install_btn.grid_remove()
        self._set_buttons(True)
        if not url.lower().startswith(("http://", "https://")):
            self._probe_token = None
            self._set_media_mode(False)
            self.info_var.set("http:// 또는 https:// 로 시작하는 주소를 입력하세요." if url else "")
            return
        token = object()
        self._probe_token = token
        box = {}
        headers = dict(self.headers)
        as_media = self._is_media_target(url)
        self._set_media_mode(as_media)
        if as_media:
            self.q_combo.configure(values=[])
            self.q_combo.set("")
        self.info_var.set("영상 정보를 확인하는 중... (몇 초 걸릴 수 있습니다)" if as_media
                          else "파일 정보를 확인하는 중...")

        def work():
            try:
                if chzzk.video_no(url):
                    # 치지직 다시보기는 MyDM이 직접 받는다 (yt-dlp가 지금 치지직 MPD를 못 읽음)
                    info = chzzk.extract_info(url, headers)
                    if info["source"] is None:
                        if not media.available():
                            box["need_install"] = True
                            return
                        fallback = media.extract_info(url, headers)
                        fallback["date"] = info["date"]
                        info = fallback
                    box["media"] = info
                    return
                if as_media:
                    if not media.available():
                        box["need_install"] = True
                        return
                    box["media"] = media.extract_info(url, headers)
                    return
                info = probe(normalize_url(url), headers)
                if info["content_type"] in media.STREAM_TYPES:
                    # 확장자 없는 HLS/DASH 주소: 재생목록 파일이 아니라 영상으로 받는다
                    if not media.available():
                        box["need_install"] = True
                        return
                    box["media"] = media.extract_info(url, headers)
                    return
                if info["content_type"] in ("text/html", "application/xhtml+xml") and media.available():
                    # 일반 웹페이지라면 영상이 들어 있는지 yt-dlp로 한 번 더 확인한다
                    try:
                        box["media"] = media.extract_info(url, headers)
                        return
                    except media.MediaError:
                        pass
                box["ok"] = info
            except Exception as e:  # noqa: BLE001
                box["err"] = describe_error(e)

        threading.Thread(target=work, daemon=True).start()
        self.after(150, self._poll_probe, token, url, box)

    def _poll_probe(self, token, url, box):
        if token is not self._probe_token or not self.winfo_exists():
            return
        if not box:
            self.after(150, self._poll_probe, token, url, box)
            return
        if box.get("need_install"):
            self.info_var.set("이 사이트의 영상을 받으려면 동영상 구성요소(yt-dlp)를 먼저 설치해야 합니다.")
            self.install_btn.grid()
            self._set_buttons(False)
        elif "media" in box:
            self._apply_media(box["media"], url)
        elif "ok" in box:
            self._set_media_mode(False)
            info = box["ok"]
            self.probe_info, self.probe_url = info, url
            if not self.name_edited:
                self.name_var.set(info["filename"])
            size = human_size(info["total_size"]) if info["total_size"] is not None else "알 수 없음"
            mode = "이어받기 · 분할 다운로드 지원" if info["resumable"] else "이어받기 미지원 (연결 1개로 받음)"
            self.info_var.set(f"크기: {size}    ·    {mode}")
        else:
            if self._is_media_target(url):
                self.media_error = box["err"]
                self.info_var.set(f"영상 정보를 가져오지 못했습니다: {box['err']}")
                self._set_buttons(False)
            else:
                self.info_var.set(f"정보 확인 실패: {box['err']}  (그래도 받기를 시도할 수 있습니다)")

    def _apply_media(self, info, url):
        self.media_info, self.probe_url = info, url
        self._set_media_mode(True)
        choices = media.quality_choices(info)
        self._quality_keys = [k for k, _ in choices]
        self.q_combo.configure(values=[label for _, label in choices])
        self.q_combo.current(0)
        if info["type"] == "playlist":
            self.name_var.set("(영상마다 제목으로 저장)")
            self.name_entry.configure(state="disabled")
            n = len(info["entries"])
            self.info_var.set(f"재생목록 「{info['title']}」 · 영상 {n}개 — 각각 따로 받습니다.")
            self._set_buttons(n > 0)
            return
        self.name_entry.configure(state="normal")
        if info.get("source") == "chzzk":
            self.conn_label.configure(text="연결 수")     # 완성 파일을 분할 다운로드로 받는다
        if "date" in info:
            # 치지직: 탭 제목 대신 영상 제목을 쓰고, 설정에 따라 방송 날짜를 앞에 붙인다
            if not self.name_typed:
                self.name_var.set(self._dated_name(info))
        elif not self.name_edited:
            self.name_var.set(info["title"])
        if info["is_live"]:
            self.info_var.set("지금 진행 중인 라이브 방송은 받을 수 없습니다. 방송이 끝난 뒤 다시보기 주소로 받아 주세요.")
            self._set_buttons(False)
            return
        parts = [info["site"], format_duration(info["duration"]), info["uploader"]]
        if info.get("date"):
            parts.append(f"방송일 {info['date']:%Y-%m-%d}")
        if info["size"]:
            parts.append(f"약 {human_size(info['size'])} (최고 화질 기준)")
        self.info_var.set("  ·  ".join(p for p in parts if p))

    def _dated_name(self, info):
        title = info["title"]
        s = self.app.settings
        if not (s["chzzk_date_prefix"] and info.get("date")):
            return title
        date = chzzk.format_date(info["date"], s["date_format"])
        return title if title.startswith(date) else f"{date} {title}"

    # ---- 추가
    def _submit(self, start):
        if str(self.start_btn["state"]) == "disabled":
            return
        url = self.url_var.get().strip()
        if not url.lower().startswith(("http://", "https://")):
            messagebox.showwarning(APP_NAME, "http:// 또는 https:// 로 시작하는 주소를 입력하세요.", parent=self)
            return
        if self._is_media_target(url) and self.media_info is None:
            messagebox.showinfo(APP_NAME, "영상 정보를 확인하는 중입니다. 잠시 후 다시 눌러 주세요.", parent=self)
            return
        save_dir = self.dir_var.get().strip()
        try:
            os.makedirs(save_dir, exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"저장 폴더를 만들 수 없습니다.\n{e}", parent=self)
            return
        try:
            conns = max(1, min(16, int(self.conn_var.get())))
        except ValueError:
            conns = self.app.settings["connections"]

        engine = self.app.engine
        if self.media_info is not None and self.probe_url == url:
            info = self.media_info
            idx = self.q_combo.current()
            quality = self._quality_keys[idx] if 0 <= idx < len(self._quality_keys) else "best"
            if info["type"] == "playlist":
                for e in info["entries"]:
                    engine.add(e["url"], filename=e["title"], save_dir=save_dir, headers=self.headers,
                               connections=conns, start=start, kind="media",
                               media_options={"quality": quality, "title": e["title"]})
                self.destroy()
                self.app.flash(f"재생목록 영상 {len(info['entries'])}개를 추가했습니다.", 5)
                return
            if info.get("source") == "chzzk":
                stem = self.name_var.get().strip() or info["title"]
                for ext in media.MEDIA_EXTS:
                    if stem.lower().endswith(ext):
                        stem = stem[: -len(ext)] or info["title"]
                        break
                ext = ".m4a" if quality == "audio-m4a" else ".mp4"
                d = engine.add(info["url"], filename=stem[:150] + ext, save_dir=save_dir, headers=self.headers,
                               connections=conns, start=start,
                               extra={"source": "chzzk", "quality": quality, "title": info["title"],
                                      "size": info["size"] if quality == "best" else None})
            else:
                d = engine.add(info["url"], filename=self.name_var.get().strip() or None, save_dir=save_dir,
                               headers=self.headers, connections=conns, start=start, kind="media",
                               media_options={"quality": quality, "title": info["title"],
                                              "size": info["size"] if quality == "best" else None})
        else:
            probe_info = self.probe_info if self.probe_url == url else None
            d = engine.add(url, filename=self.name_var.get().strip() or None, save_dir=save_dir,
                           headers=self.headers, connections=conns, start=start, probe_info=probe_info)
        self.destroy()
        if start and self.app.settings["show_progress_window"]:
            self.app.open_progress(d.id)
        else:
            self.app.flash(f"추가됨: {d.filename or url}", 3)


# ====================================================================== 동영상 구성요소 창

class ComponentsDialog(tk.Toplevel):
    def __init__(self, app, on_done=None, parent=None):
        super().__init__(parent or app.root)
        self.app = app
        self.on_done = on_done
        self.title("동영상 다운로드 구성요소")
        self.resizable(False, False)
        self.transient(parent or app.root)
        px = app.px
        frm = ttk.Frame(self, padding=px(16))
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, justify="left", text=(
            "유튜브 · 치지직 같은 동영상 사이트는 아래 프로그램을 이용해 받습니다.\n"
            f"설치하면 {media.BIN_DIR} 폴더에 저장됩니다.\n"
            "설치 버튼을 다시 누르면 yt-dlp가 최신 버전으로 바뀝니다 (사이트가 바뀌어 안 받아질 때)."
        )).pack(anchor="w")
        self.table = ttk.Frame(frm)
        self.table.pack(fill="x", pady=(px(12), px(8)))
        self.bar = ttk.Progressbar(frm, maximum=1000, length=px(520))
        self.bar.pack(fill="x")
        self.msg = tk.StringVar()
        ttk.Label(frm, textvariable=self.msg, style="Muted.TLabel").pack(anchor="w", pady=(px(4), 0))
        btns = ttk.Frame(frm)
        btns.pack(anchor="e", pady=(px(12), 0))
        self.install_btn = ttk.Button(btns, text="설치 / 업데이트", command=self._install)
        self.install_btn.pack(side="left", padx=px(3))
        ttk.Button(btns, text="닫기", command=self.destroy).pack(side="left")
        self._fill()
        center_over(self, app.root)
        self.grab_set()

    def _fill(self):
        for w in self.table.winfo_children():
            w.destroy()
        px = self.app.px
        for i, (name, path, desc) in enumerate(media.component_status()):
            ttk.Label(self.table, text=name, font=("Malgun Gothic", 9, "bold")).grid(
                row=i * 2, column=0, sticky="w", padx=(0, px(12)), pady=(px(4), 0))
            ok = bool(path)
            tk.Label(self.table, text="설치됨" if ok else "없음", fg="#15803d" if ok else "#b91c1c").grid(
                row=i * 2, column=1, sticky="w", pady=(px(4), 0))
            ttk.Label(self.table, text=f"{desc}" + (f"\n{path}" if path else ""), style="Muted.TLabel").grid(
                row=i * 2 + 1, column=0, columnspan=2, sticky="w")

    def _install(self):
        self.install_btn.configure(state="disabled")
        self.state = {}
        threading.Thread(target=media.install_components, args=(self.state,), daemon=True).start()
        self.after(200, self._poll)

    def _poll(self):
        if not self.winfo_exists():
            return
        st = self.state
        if "result" in st:
            self._fill()
            self.install_btn.configure(state="normal")
            if st["result"] == "ok":
                self.bar["value"] = 1000
                self.msg.set("설치를 마쳤습니다.")
                if self.on_done:
                    self.on_done()
            else:
                self.bar["value"] = 0
                self.msg.set(st["result"])
            return
        done, total = st.get("done", 0), st.get("total", 0)
        if total:
            self.bar["value"] = done / total * 1000
            self.msg.set(f"{st.get('label', '')} 받는 중... {human_size(done)} / {human_size(total)}")
        else:
            self.msg.set(f"{st.get('label', '준비')} ...")
        self.after(200, self._poll)


# ====================================================================== 진행 창

class ProgressWindow(tk.Toplevel):
    FIELDS = (("url", "주소"), ("path", "저장 위치"), ("status", "상태"), ("size", "파일 크기"),
              ("done", "받은 크기"), ("speed", "전송 속도"), ("eta", "남은 시간"),
              ("resume", "이어받기"), ("conns", "연결"))

    def __init__(self, app, did):
        super().__init__(app.root)
        self.app = app
        self.did = did
        self.resizable(False, False)
        px = app.px
        self.bar_w, self.bar_h = px(540), px(14)

        frm = ttk.Frame(self, padding=px(14))
        frm.pack(fill="both", expand=True)
        self.vars = {k: tk.StringVar() for k, _ in self.FIELDS}
        self.labels = {}
        for i, (key, label) in enumerate(self.FIELDS):
            self.labels[key] = ttk.Label(frm, text=label, style="Muted.TLabel")
            self.labels[key].grid(row=i, column=0, sticky="w", padx=(0, px(14)))
            ttk.Label(frm, textvariable=self.vars[key]).grid(row=i, column=1, sticky="w")
        row = len(self.FIELDS)
        self.bar = ttk.Progressbar(frm, maximum=1000, length=self.bar_w)
        self.bar.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(px(12), px(6)))
        self.canvas = tk.Canvas(frm, width=self.bar_w, height=self.bar_h, highlightthickness=0, bg="#e5e7eb")
        self.canvas.grid(row=row + 1, column=0, columnspan=2, sticky="w")
        ttk.Label(frm, text="구간별 진행 상황 (파란 부분 = 받은 데이터)", style="Muted.TLabel").grid(
            row=row + 2, column=0, columnspan=2, sticky="w", pady=(px(2), px(10)))

        btns = ttk.Frame(frm)
        btns.grid(row=row + 3, column=0, columnspan=2, sticky="e")
        self.btn_toggle = ttk.Button(btns, text="일시정지", command=self._toggle)
        self.btn_toggle.pack(side="left", padx=px(3))
        self.btn_open = ttk.Button(btns, text="파일 열기", command=self._open)
        self.btn_open.pack(side="left", padx=px(3))
        ttk.Button(btns, text="폴더 열기", command=self._folder).pack(side="left", padx=px(3))
        ttk.Button(btns, text="닫기", command=self.destroy).pack(side="left", padx=(px(3), 0))
        self.bind("<Escape>", lambda e: self.destroy())

        self._snap = None
        self.update_from(app._snaps.get(did) or (app.engine.get(did).snapshot() if app.engine.get(did) else None))
        center_over(self, app.root)

    def update_from(self, snap):
        if snap is None:
            self.destroy()
            return
        self._snap = snap
        st, total, done = snap["status"], snap["total"], snap["done"]
        if st == "completed":
            pct = 100.0
        else:
            pct = done / total * 100 if total else 0.0
        self.title(f"{pct:.0f}% - {snap['filename'] or '다운로드'}")
        v = self.vars
        v["url"].set(shorten(snap["url"], 80))
        v["path"].set(shorten(snap["path"] or snap["save_dir"], 80))
        label = "멈추는 중..." if snap["stopping"] else (snap["phase"] or STATUS_LABELS.get(st, st))
        v["status"].set(f"{label} - {snap['error']}" if st == "error" and snap["error"] else label)
        v["size"].set(human_size(total) if total is not None else "알 수 없음")
        v["done"].set(f"{human_size(done)}  ({pct:.1f}%)" if total else human_size(done))
        v["speed"].set(f"{human_size(snap['speed'])}/s" if st == "downloading" else "-")
        v["eta"].set((human_time(snap["eta"]) or "-") if st == "downloading" else "-")
        if total is None and st != "completed":
            v["resume"].set("확인 중" if st == "downloading" and not snap["filename"] else "미지원")
        else:
            v["resume"].set("지원 (끊겨도 이어받기 가능)" if snap["resumable"] else "미지원 (일시정지하면 처음부터)")
        v["conns"].set(f"{snap['active_conns']} / {snap['connections']}" if st == "downloading" else "-")
        if snap["kind"] == "media":
            self.labels["conns"].configure(text="화질")
            v["conns"].set(media.quality_label(snap["quality"] or "best"))
            v["resume"].set("지원 (yt-dlp)")
            if total and st != "completed":
                v["size"].set(f"약 {human_size(total)}")
        self.bar["value"] = pct * 10

        if st == "completed":
            self.btn_toggle.configure(text="완료", state="disabled")
            self.btn_open.configure(state="normal")
        elif st in ("downloading", "queued"):
            self.btn_toggle.configure(text="일시정지", state="disabled" if snap["stopping"] else "normal")
            self.btn_open.configure(state="disabled")
        else:
            self.btn_toggle.configure(text="재개", state="normal")
            self.btn_open.configure(state="disabled")
        self._draw(snap)

    def _draw(self, snap):
        c, w, h = self.canvas, self.bar_w, self.bar_h
        c.delete("all")
        total = snap["total"]
        if snap["status"] == "completed":
            c.create_rectangle(0, 0, w, h, fill="#16a34a", width=0)
            return
        if not total:
            return
        if snap["segments"]:
            for start, end, pos in snap["segments"]:
                x0, x1 = start / total * w, min(pos, end + 1) / total * w
                if x1 > x0:
                    c.create_rectangle(x0, 0, x1, h, fill="#2563eb", width=0)
                if start:
                    c.create_line(x0, 0, x0, h, fill="#ffffff")
        elif snap["done"]:
            c.create_rectangle(0, 0, snap["done"] / total * w, h, fill="#2563eb", width=0)

    def _toggle(self):
        if not self._snap:
            return
        if self._snap["status"] in ("downloading", "queued"):
            self.app.engine.pause([self.did])
        else:
            self.app.engine.resume([self.did])

    def _open(self):
        if self._snap:
            self.app._open_file(self._snap)

    def _folder(self):
        if self._snap:
            s = self._snap
            pu.open_folder(s["path"] if s["status"] == "completed" else s["save_dir"])


# ====================================================================== 삭제 확인 창

class DeleteDialog(tk.Toplevel):
    @classmethod
    def ask(cls, app, snaps, with_files=False):
        dlg = cls(app, snaps, with_files)
        app.root.wait_window(dlg)
        return dlg.result

    def __init__(self, app, snaps, with_files):
        super().__init__(app.root)
        self.result = None
        self.title("기록 삭제")
        self.resizable(False, False)
        self.transient(app.root)
        px = app.px
        frm = ttk.Frame(self, padding=px(16))
        frm.pack(fill="both", expand=True)

        n = len(snaps)
        names = [s["filename"] or s["url"] for s in snaps[:5]]
        text = f"선택한 {n}개 항목을 다운로드 기록에서 삭제할까요?\n\n" + "\n".join("  · " + shorten(x, 60) for x in names)
        if n > 5:
            text += f"\n  · 외 {n - 5}개"
        ttk.Label(frm, text=text, justify="left").pack(anchor="w")

        completed = sum(1 for s in snaps if s["status"] == "completed")
        unfinished = n - completed
        self.files_var = tk.BooleanVar(value=with_files and completed > 0)
        if completed:
            ttk.Checkbutton(frm, text=f"받은 파일도 삭제 ({completed}개, 휴지통으로 이동)",
                            variable=self.files_var).pack(anchor="w", pady=(px(12), 0))
        if unfinished:
            ttk.Label(frm, text=f"받다 만 항목 {unfinished}개는 임시 파일(.mydm)도 함께 지워집니다.",
                      style="Muted.TLabel").pack(anchor="w", pady=(px(8), 0))

        btns = ttk.Frame(frm)
        btns.pack(anchor="e", pady=(px(16), 0))
        ttk.Button(btns, text="삭제", command=self._ok).pack(side="left", padx=px(3))
        ttk.Button(btns, text="취소", command=self.destroy).pack(side="left")
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())
        center_over(self, app.root)
        self.grab_set()
        self.focus_set()

    def _ok(self):
        self.result = bool(self.files_var.get())
        self.destroy()


# ====================================================================== 확장 프로그램 안내 창

class ExtensionHelpDialog(tk.Toplevel):
    EXT_PAGE = "chrome://extensions"

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("크롬 확장 프로그램이 사라졌을 때")
        self.resizable(False, False)
        px = app.px
        wrap = px(560)
        self.folder = os.path.join(INSTALL_DIR, "extension")
        frm = ttk.Frame(self, padding=px(16))
        frm.pack(fill="both", expand=True)

        def text(t, style=None, top=0):
            ttk.Label(frm, text=t, wraplength=wrap, justify="left", style=style or "TLabel").pack(
                anchor="w", pady=(px(top), 0))

        def buttons(*items):
            row = ttk.Frame(frm)
            row.pack(anchor="w", padx=(px(18), 0), pady=(px(4), 0))
            for label, cmd in items:
                ttk.Button(row, text=label, command=cmd).pack(side="left", padx=(0, px(6)))

        text("왜 사라지나요?", "Heading.TLabel")
        text("크롬은 웹 스토어가 아닌 폴더에서 직접 불러온 확장 프로그램을 '개발자 모드'가 켜져 있을 때만 "
             "실행합니다 (Chrome 133부터). 개발자 모드가 꺼지면 MyDM 확장 프로그램도 꺼져 목록에서 사라진 것처럼 "
             "보입니다. 지워진 것은 아니므로 다시 추가하지 않아도 됩니다.")
        text("다시 켜는 방법", "Heading.TLabel", top=12)
        text(f"1. 크롬 주소창에 {self.EXT_PAGE} 를 붙여 넣고 엽니다.")
        buttons(("주소 복사", lambda: self._copy(self.EXT_PAGE, "주소를 복사했습니다. 크롬 주소창에 붙여 넣으세요.")))
        text("2. 오른쪽 위의 '개발자 모드' 스위치를 켭니다. 꺼져 있던 MyDM이 다시 나타나 켜집니다.", top=6)
        text("3. 그래도 목록에 없으면 '압축해제된 확장 프로그램을 로드합니다'를 누르고 아래 폴더를 고릅니다.", top=6)
        text(f"     {self.folder}", "Muted.TLabel")
        buttons(("폴더 열기", lambda: pu.open_folder(self.folder)),
                ("경로 복사", lambda: self._copy(self.folder, "폴더 경로를 복사했습니다.")))
        text(f"4. MyDM이 두 개 보이면 ID가 {EXTENSION_ID} 가 아닌 쪽을 삭제합니다. "
             "(두 개가 함께 켜져 있으면 다운로드 창이 두 번 뜰 수 있습니다.)", top=6)
        text("크롬이 개발자 모드를 다시 끄면 같은 일이 생길 수 있습니다. 확장 프로그램 신호가 12분 넘게 없으면 "
             "MyDM 창 위쪽에 알려 드립니다 (설정에서 끌 수 있음).", "Muted.TLabel", top=12)

        self.msg_var = tk.StringVar()
        ttk.Label(frm, textvariable=self.msg_var, foreground="#15803d").pack(anchor="w", pady=(px(8), 0))
        ttk.Button(frm, text="닫기", command=self.destroy).pack(anchor="e", pady=(px(6), 0))
        self.bind("<Escape>", lambda e: self.destroy())
        center_over(self, app.root)
        bring_to_front(self)

    def _copy(self, value, message):
        self.clipboard_clear()
        self.clipboard_append(value)
        self.msg_var.set(message)


# ====================================================================== 설정 창

class SettingsDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        s = app.settings
        self.title("설정")
        self.resizable(False, False)
        self.transient(app.root)
        px = app.px
        frm = ttk.Frame(self, padding=px(16))
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        self.dir_var = tk.StringVar(value=s["download_dir"])
        self.conn_var = tk.StringVar(value=str(s["connections"]))
        self.max_var = tk.StringVar(value=str(s["max_concurrent"]))
        self.limit_var = tk.StringVar(value=str(s["speed_limit_kb"]))
        self.port_var = tk.StringVar(value=str(s["port"]))
        self.confirm_var = tk.BooleanVar(value=s["confirm_browser_downloads"])
        self.progress_var = tk.BooleanVar(value=s["show_progress_window"])
        self.autostart_var = tk.BooleanVar(value=pu.is_autostart_enabled())
        self.date_var = tk.BooleanVar(value=s["chzzk_date_prefix"])
        self.ext_warn_var = tk.BooleanVar(value=s["ext_warning"])
        self.tray_var = tk.BooleanVar(value=s["close_to_tray"])
        self._date_keys = list(chzzk.DATE_FORMATS)

        pad = {"pady": px(4)}
        ttk.Label(frm, text="기본 저장 폴더").grid(row=0, column=0, sticky="w", padx=(0, px(12)), **pad)
        ttk.Entry(frm, textvariable=self.dir_var, width=48).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="찾아보기...", command=self._browse).grid(row=0, column=2, padx=(px(6), 0), **pad)

        rows = [
            ("파일당 연결 수 (1~16)", self.conn_var, 1, 16),
            ("동시 다운로드 개수 (1~10)", self.max_var, 1, 10),
            ("속도 제한 KB/s (0 = 무제한)", self.limit_var, 0, 1000000),
            ("브라우저 연동 포트", self.port_var, 1024, 65535),
        ]
        for i, (label, var, lo, hi) in enumerate(rows, start=1):
            ttk.Label(frm, text=label).grid(row=i, column=0, sticky="w", padx=(0, px(12)), **pad)
            ttk.Spinbox(frm, from_=lo, to=hi, textvariable=var, width=10).grid(row=i, column=1, sticky="w", **pad)

        checks = [
            ("브라우저에서 넘어온 다운로드는 확인 창을 띄우기", self.confirm_var),
            ("다운로드를 시작하면 진행 창 보여주기", self.progress_var),
            ("Windows 시작 시 자동 실행 (최소화 상태로)", self.autostart_var),
            ("창을 닫아도 끄지 않고 작업 표시줄 오른쪽(알림 영역)에서 계속 실행", self.tray_var),
            ("크롬 확장 프로그램 연결이 끊긴 것 같으면 알려 주기", self.ext_warn_var),
        ]
        for i, (label, var) in enumerate(checks, start=len(rows) + 1):
            ttk.Checkbutton(frm, text=label, variable=var).grid(row=i, column=0, columnspan=3, sticky="w", **pad)

        row = len(rows) + len(checks) + 1
        date_row = ttk.Frame(frm)
        date_row.grid(row=row, column=0, columnspan=3, sticky="w", **pad)
        ttk.Checkbutton(date_row, text="치지직 영상 파일 이름 앞에 방송 날짜 붙이기", variable=self.date_var,
                        command=self._sync_date).pack(side="left")
        self.date_combo = ttk.Combobox(date_row, state="readonly", width=24,
                                       values=[f"{ex} 제목" for _, ex in chzzk.DATE_FORMATS.values()])
        key = s["date_format"] if s["date_format"] in chzzk.DATE_FORMATS else "dash"
        self.date_combo.current(self._date_keys.index(key))
        self.date_combo.pack(side="left", padx=(px(8), 0))
        self._sync_date()

        btns = ttk.Frame(frm)
        btns.grid(row=20, column=0, columnspan=3, sticky="e", pady=(px(14), 0))
        ttk.Button(btns, text="저장", command=self._save).pack(side="left", padx=px(3))
        ttk.Button(btns, text="취소", command=self.destroy).pack(side="left")
        self.bind("<Escape>", lambda e: self.destroy())
        center_over(self, app.root)
        self.grab_set()

    def _browse(self):
        folder = filedialog.askdirectory(parent=self, initialdir=self.dir_var.get() or None)
        if folder:
            self.dir_var.set(os.path.normpath(folder))

    def _sync_date(self):
        self.date_combo.configure(state="readonly" if self.date_var.get() else "disabled")

    def _int(self, var, lo, hi, name):
        try:
            value = int(var.get())
        except ValueError:
            value = None
        if value is None or not lo <= value <= hi:
            messagebox.showwarning(APP_NAME, f"{name}은(는) {lo}~{hi} 사이의 숫자여야 합니다.", parent=self)
            return None
        return value

    def _save(self):
        conns = self._int(self.conn_var, 1, 16, "연결 수")
        max_c = conns and self._int(self.max_var, 1, 10, "동시 다운로드 개수")
        limit = max_c and self._int(self.limit_var, 0, 1000000, "속도 제한")
        if limit is None:
            return
        port = self._int(self.port_var, 1024, 65535, "포트")
        if port is None:
            return
        folder = self.dir_var.get().strip()
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"저장 폴더를 만들 수 없습니다.\n{e}", parent=self)
            return

        s = self.app.settings
        old_port = s["port"]
        s.update(download_dir=folder, connections=conns, max_concurrent=max_c, speed_limit_kb=limit,
                 port=port, confirm_browser_downloads=bool(self.confirm_var.get()),
                 show_progress_window=bool(self.progress_var.get()),
                 chzzk_date_prefix=bool(self.date_var.get()), ext_warning=bool(self.ext_warn_var.get()),
                 close_to_tray=bool(self.tray_var.get()),
                 date_format=self._date_keys[max(0, self.date_combo.current())])
        self.app.engine.set_speed_limit(limit)
        try:
            if self.autostart_var.get() != pu.is_autostart_enabled():
                pu.set_autostart(bool(self.autostart_var.get()))
        except OSError as e:
            messagebox.showwarning(APP_NAME, f"자동 실행 설정을 바꾸지 못했습니다.\n{e}", parent=self)
        self.destroy()
        if port != old_port:
            messagebox.showinfo(APP_NAME, "포트 변경은 앱을 다시 시작하면 적용됩니다.\n"
                                          "크롬 확장 프로그램 설정의 포트도 같은 값으로 바꿔 주세요.",
                                parent=self.app.root)
