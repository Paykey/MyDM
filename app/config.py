"""앱 설정과 데이터 경로."""
import json
import os
import sys
import threading

APP_NAME = "MyDM"
APP_VERSION = "1.1.0"
NATIVE_HOST_NAME = "com.mydm.host"
EXTENSION_ID = "dglihecdfbngnngfbkembclbimfiigpc"     # manifest.json의 key로 고정된 확장 프로그램 ID

# 소스로 실행(python app/main.py)과 설치 버전(MyDM.exe) 양쪽에서 경로를 맞춘다
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    APP_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))   # 묶인 파일(아이콘 등)
    INSTALL_DIR = os.path.dirname(os.path.abspath(sys.executable))       # MyDM.exe가 있는 폴더
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))                 # .../MyDM/app
    INSTALL_DIR = os.path.dirname(APP_DIR)                               # .../MyDM
ASSETS_DIR = os.path.join(APP_DIR, "assets")
DATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
DB_PATH = os.path.join(DATA_DIR, "history.db")


def _default_download_dir():
    path = os.path.join(os.path.expanduser("~"), "Downloads")
    return path if os.path.isdir(path) else os.path.expanduser("~")


DEFAULTS = {
    "download_dir": _default_download_dir(),
    "connections": 8,            # 파일 하나당 동시 연결 수
    "max_concurrent": 3,         # 동시에 받을 파일 수
    "speed_limit_kb": 0,         # 전체 속도 제한(KB/s), 0 = 무제한
    "port": 9614,                # 크롬 확장 프로그램과 통신하는 포트
    "confirm_browser_downloads": True,   # 브라우저에서 넘어온 다운로드에 확인 창 표시
    "show_progress_window": True,        # 다운로드 시작 시 진행 창 표시
    "chzzk_date_prefix": True,           # 치지직 영상 파일 이름 앞에 방송 날짜 붙이기
    "date_format": "dash",               # dash = 2026-12-24, compact = 20261224, short = 261224
    "ext_seen": False,                   # 크롬 확장 프로그램이 한 번이라도 연결된 적 있는지
    "ext_warning": True,                 # 확장 프로그램 연결이 끊기면 알려 주기
    "close_to_tray": True,               # 창을 닫으면 끄지 않고 알림 영역(트레이)으로 숨기기
    "tray_hint_shown": False,            # "트레이에서 계속 실행 중" 안내를 이미 보여 줬는지
}


class Settings:
    def __init__(self, path=SETTINGS_PATH):
        self.path = path
        self._lock = threading.Lock()
        self._data = dict(DEFAULTS)
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self._data.update({k: v for k, v in loaded.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass

    def __getitem__(self, key):
        with self._lock:
            return self._data[key]

    def update(self, **values):
        with self._lock:
            self._data.update({k: v for k, v in values.items() if k in DEFAULTS})
            data = dict(self._data)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
