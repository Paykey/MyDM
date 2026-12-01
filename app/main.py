"""MyDM 실행 진입점."""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import media  # noqa: E402
import platform_utils as pu  # noqa: E402
from config import DB_PATH, Settings  # noqa: E402
from database import Database  # noqa: E402
from downloader import DownloadEngine  # noqa: E402
from gui import MainWindow  # noqa: E402
from server import BridgeServer  # noqa: E402


def _show_existing_instance(port):
    """이미 실행 중인 MyDM이 있으면 그 창을 앞으로 가져오고 True를 돌려준다."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/show", data=b"{}", method="POST",
        headers={"X-MyDM-Instance": "1", "Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=1.5) as resp:
            return json.load(resp).get("ok") is True
    except Exception:  # noqa: BLE001
        return False


def main():
    pu.enable_dpi_awareness()
    settings = Settings()
    port = int(settings["port"])
    if _show_existing_instance(port):
        return

    media.auto_update_ytdlp()       # bin의 yt-dlp가 7일 넘었으면 백그라운드 업데이트
    db = Database(DB_PATH)
    engine = DownloadEngine(db, settings)
    app = MainWindow(engine, settings, start_minimized="--minimized" in sys.argv)
    server = BridgeServer(port, app.requests.put)
    try:
        server.start()
        app.set_bridge_status(True, port)
    except OSError as e:
        app.set_bridge_status(False, port, e)
    try:
        app.run()
    finally:
        server.stop()
        engine.shutdown()
        db.close()


if __name__ == "__main__":
    main()
