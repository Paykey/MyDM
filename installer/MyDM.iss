; MyDM 설치 프로그램 (Inno Setup 6) — 직접 컴파일하지 말고 `python build.py`를 쓰세요.
; build.py가 AppVersion, SrcDir(PyInstaller 결과 폴더)를 넘겨준다.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SrcDir
  #define SrcDir "..\dist\MyDM"
#endif
#define AppName "MyDM"
#define AppExe "MyDM.exe"

[Setup]
AppId={{3F6B1C2E-8A4D-4F7B-9C1E-5D2A7B8E4F60}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=MyDM contributors
VersionInfoVersion={#AppVersion}
; 사용자 폴더에 설치: 관리자 권한이 필요 없고, 앱이 bin 폴더(yt-dlp)를 직접 업데이트할 수 있다
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
OutputDir=..\dist
OutputBaseFilename=MyDM-Setup-{#AppVersion}
SetupIconFile=..\app\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName} 다운로드 매니저
LicenseFile=..\LICENSE
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 바로가기 만들기"; GroupDescription: "추가 작업:"
Name: "autostart"; Description: "Windows 시작 시 자동 실행 (최소화 상태로)"; GroupDescription: "추가 작업:"

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "native-host.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\extension\*"; DestDir: "{app}\extension"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autoprograms}\{#AppName} 크롬 확장 프로그램 폴더"; Filename: "{app}\extension"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; 크롬 · 엣지가 꺼진 MyDM을 켤 수 있도록 Native Messaging 호스트 등록
Root: HKCU; Subkey: "Software\Google\Chrome\NativeMessagingHosts\com.mydm.host"; ValueType: string; ValueName: ""; ValueData: "{app}\native-host.json"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Edge\NativeMessagingHosts\com.mydm.host"; ValueType: string; ValueName: ""; ValueData: "{app}\native-host.json"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "MyDM"; ValueData: """{app}\{#AppExe}"" --minimized"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#AppExe}"; Description: "MyDM 실행"; Flags: nowait postinstall skipifsilent
Filename: "{app}\extension"; Description: "크롬 확장 프로그램 폴더 열기 (처음 설치했다면 크롬에 로드하세요)"; Flags: shellexec postinstall skipifsilent unchecked

[UninstallDelete]
; 앱에서 설치한 yt-dlp · FFmpeg · Deno
Type: filesandordirs; Name: "{app}\bin"

[Code]
procedure StopMyDM();
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM MyDM.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM MyDMHost.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Sleep(500);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  { 업데이트 설치: 실행 중인 MyDM을 끈다. 받던 다운로드는 다음 실행 때 이어받을 수 있다. }
  StopMyDM();
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    StopMyDM();
    { 앱 설정에서 켠 자동 실행도 함께 지운다 }
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'MyDM');
  end;
end;
