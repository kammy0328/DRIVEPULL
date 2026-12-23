; Drivepull 설치 패키지 (Inno Setup 6). 관리자 권한 없이 사용자 폴더에 설치한다.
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
DisableDirPage=auto
PrivilegesRequired=lowest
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
