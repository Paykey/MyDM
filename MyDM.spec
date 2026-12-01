# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 설정 — 직접 실행하지 말고 `python build.py`를 쓰세요.
# 결과: MyDM/ 폴더 안에 MyDM.exe(앱, 창 모드)와 MyDMHost.exe(크롬 연동 호스트, 콘솔 모드)가 함께 들어간다.
import os

ROOT = os.path.abspath(SPECPATH)
APP = os.path.join(ROOT, "app")
ICON = os.path.join(APP, "assets", "icon.ico")
EXCLUDES = ["unittest", "pydoc", "doctest", "lib2to3", "test"]

app = Analysis(
    [os.path.join(APP, "main.py")],
    pathex=[APP],
    datas=[(os.path.join(APP, "assets"), "assets")],
    excludes=EXCLUDES,
)
host = Analysis(
    [os.path.join(APP, "native_host.py")],
    pathex=[APP],
    excludes=EXCLUDES + ["tkinter", "sqlite3"],
)

app_exe = EXE(
    PYZ(app.pure),
    app.scripts,
    [],
    exclude_binaries=True,
    name="MyDM",
    icon=ICON,
    console=False,
    upx=False,
)
host_exe = EXE(
    PYZ(host.pure),
    host.scripts,
    [],
    exclude_binaries=True,
    name="MyDMHost",
    icon=ICON,
    console=True,      # 크롬이 stdin/stdout으로 통신하므로 콘솔 프로그램이어야 한다 (창은 뜨지 않음)
    upx=False,
)

COLLECT(
    app_exe, app.binaries, app.datas,
    host_exe, host.binaries, host.datas,
    name="MyDM",
    upx=False,
)
