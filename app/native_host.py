"""크롬 Native Messaging 호스트 (MyDMHost.exe).

MyDM이 꺼져 있을 때 확장 프로그램이 {"action": "launch"}를 보내면 앱을 켜고,
다운로드를 받을 준비(로컬 서버 응답)가 될 때까지 기다린 뒤 결과를 돌려준다.
크롬은 이 프로그램을 stdin/stdout으로 연결해 실행한다 (메시지 = 4바이트 길이 + JSON).
설치 프로그램이 레지스트리에 등록한다 (HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts).
"""
import json
import os
import struct
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import APP_NAME, FROZEN, INSTALL_DIR, Settings  # noqa: E402

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
START_TIMEOUT = 20


def read_message():
    raw = sys.stdin.buffer.read(4)
    if len(raw) < 4:
        return None
    length = struct.unpack("<I", raw)[0]
    if length > 1 << 20:
        return None
    try:
        return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))
    except ValueError:
        return None


def send_message(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


def app_running(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/ping", timeout=1) as resp:
            return json.load(resp).get("app") == APP_NAME
    except Exception:  # noqa: BLE001
        return False


def app_command():
    if FROZEN:
        return [os.path.join(INSTALL_DIR, "MyDM.exe")]
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return [pythonw if os.path.exists(pythonw) else exe, os.path.join(INSTALL_DIR, "app", "main.py")]


def launch_app():
    # 크롬이 호스트를 끝낼 때 앱까지 같이 꺼지지 않도록 크롬과 분리해서 실행한다
    base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  close_fds=True, cwd=INSTALL_DIR)
    try:
        subprocess.Popen(app_command(), creationflags=base | CREATE_BREAKAWAY_FROM_JOB, **kwargs)
    except OSError:
        subprocess.Popen(app_command(), creationflags=base, **kwargs)


def main():
    msg = read_message() or {}
    port = int(Settings()["port"])
    if msg.get("action") != "launch":
        send_message({"ok": False, "error": "unknown action"})
        return
    if app_running(port):
        send_message({"ok": True, "started": False, "port": port})
        return
    try:
        launch_app()
    except OSError as e:
        send_message({"ok": False, "error": f"MyDM을 실행하지 못했습니다: {e}"})
        return
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if app_running(port):
            send_message({"ok": True, "started": True, "port": port})
            return
        time.sleep(0.3)
    send_message({"ok": False, "error": "MyDM이 제시간에 켜지지 않았습니다."})


if __name__ == "__main__":
    main()
