"""설치 파일 만들기: python build.py

1. 아이콘 생성 (tools/make_icons.py)
2. PyInstaller로 MyDM.exe + MyDMHost.exe 묶기 (작업 폴더는 OneDrive 밖의 임시 폴더)
3. Inno Setup으로 dist/MyDM-Setup-<버전>.exe 만들기

필요한 도구: pip install pyinstaller, Inno Setup 6 (winget install JRSoftware.InnoSetup)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(tempfile.gettempdir(), "mydm-build")
ISS = os.path.join(ROOT, "installer", "MyDM.iss")


def app_version():
    with open(os.path.join(ROOT, "app", "config.py"), encoding="utf-8") as f:
        return re.search(r'APP_VERSION\s*=\s*"([^"]+)"', f.read()).group(1)


def find_iscc():
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Inno Setup 6", "ISCC.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Inno Setup 6", "ISCC.exe"),
    ]
    return next((p for p in candidates if os.path.isfile(p)), None) or shutil.which("ISCC")


def ensure_bom(path):
    # Inno Setup은 BOM이 있어야 .iss의 한글을 UTF-8로 읽는다
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(b"\xef\xbb\xbf"):
        with open(path, "wb") as f:
            f.write(b"\xef\xbb\xbf" + data)


def run(cmd):
    print(">", " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)


def main():
    version = app_version()
    with open(os.path.join(ROOT, "extension", "manifest.json"), encoding="utf-8") as f:
        ext_version = json.load(f)["version"]
    if ext_version != version:
        print(f"주의: 앱 버전({version})과 확장 프로그램 버전({ext_version})이 다릅니다.")

    iscc = find_iscc()
    if not iscc:
        sys.exit("Inno Setup 6을 찾지 못했습니다. winget install JRSoftware.InnoSetup 으로 설치하세요.")

    run([sys.executable, os.path.join("tools", "make_icons.py")])
    dist = os.path.join(WORK, "dist")
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
         "--distpath", dist, "--workpath", os.path.join(WORK, "build"), "MyDM.spec"])
    ensure_bom(ISS)
    run([iscc, "/Q", f"/DAppVersion={version}", f"/DSrcDir={os.path.join(dist, 'MyDM')}", ISS])
    print(f"\n완료: {os.path.join(ROOT, 'dist', f'MyDM-Setup-{version}.exe')}")


if __name__ == "__main__":
    main()
