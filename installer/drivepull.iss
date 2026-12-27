; Drivepull 설치 패키지 (Inno Setup 6). C:\Program Files\Drivepull 에 설치 (설치할 때 폴더 변경 가능).
#ifndef AppVer
  #define AppVer "0.0.0"
#endif

[Setup]
AppId={{6B1F6A53-2D0E-4C59-9E0B-9D6E0B7C41A2}
AppName=Drivepull
AppVersion={#AppVer}
AppVerName=Drivepull {#AppVer}
AppPublisher=DIAP
AppPublisherURL=https://github.com/kammy0328/DRIVEPULL
DefaultDirName={autopf}\Drivepull
DisableProgramGroupPage=yes
DisableDirPage=no
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=DRIVEPULL_Setup
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\DRIVEPULL.exe
UninstallDisplayName=Drivepull
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; 켜져 있으면 먼저 닫으라고 안내 (받던 파일이 깨지지 않게 강제로 끄지 않음)
AppMutex=DrivepullRunning
CloseApplications=no

[Languages]
Name: "ko"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; 업데이트할 때 예전 버전 파일이 섞이지 않게
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist_dir\DRIVEPULL\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Drivepull"; Filename: "{app}\DRIVEPULL.exe"; AppUserModelID: "diap.drivepull"
Name: "{autodesktop}\Drivepull"; Filename: "{app}\DRIVEPULL.exe"; AppUserModelID: "diap.drivepull"; Tasks: desktopicon

[Run]
Filename: "{app}\DRIVEPULL.exe"; Description: "{cm:LaunchProgram,Drivepull}"; Flags: nowait postinstall skipifsilent
; 앱 안에서 업데이트한 경우: 끝나면 원래 사용자 권한으로 다시 켬
Filename: "{app}\DRIVEPULL.exe"; Flags: nowait runasoriginaluser; Check: IsUpdate

[Code]
const
  OldKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{6B1F6A53-2D0E-4C59-9E0B-9D6E0B7C41A2}_is1';

function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:update|0}') = '1';
end;

{ 방금 닫은 앱의 프로세스가 아직 끝나지 않았으면 파일을 바꿀 수 없어서 설치가 실패한다. 끝날 때까지 최대 90초 기다린다.
  (0.17.0 까지는 창을 닫아도 1분 가까이 남아 있을 수 있었음) }
function InUse(const Path: String): Boolean;
var
  S: TFileStream;
begin
  Result := False;
  if FileExists(Path) then
    try
      S := TFileStream.Create(Path, fmOpenReadWrite or fmShareExclusive);
      S.Free;
    except
      Result := True;
    end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  I: Integer;
begin
  Result := '';
  for I := 1 to 360 do
  begin
    if not InUse(ExpandConstant('{app}\DRIVEPULL.exe')) then
      Break;
    Sleep(250);
  end;
end;

{ 0.9.0 은 사용자 폴더(AppData)에 설치됐다. 두 개가 같이 남지 않게 먼저 제거한다. 설정과 받은 기록은 그대로 남는다. }
procedure CurStepChanged(CurStep: TSetupStep);
var
  Cmd: String;
  Code: Integer;
begin
  if (CurStep = ssInstall) and RegQueryStringValue(HKCU, OldKey, 'UninstallString', Cmd) then
    Exec(RemoveQuotes(Cmd), '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;
