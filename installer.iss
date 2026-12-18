#define AppName "AI 學習答題助手"
#define AppVersion "3.0"
[Setup]
AppId={{B0E4B2F1-30A0-4F15-9A5C-3A1D30000001}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=AI 學習答題助手
DefaultDirName={autopf}\AI 學習答題助手
DefaultGroupName={#AppName}
OutputDir=installer_output
OutputBaseFilename=AI 學習答題助手_1.0_Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
DisableProgramGroupPage=yes
[Files]
Source: "dist\AI 學習答題助手.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "first_run_setup.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{autoprograms}\AI 學習答題助手"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\first_run_setup.ps1"""; WorkingDir: "{app}"
Name: "{autodesktop}\AI 學習答題助手"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\first_run_setup.ps1"""; WorkingDir: "{app}"
Name: "{autoprograms}\AI 環境設定與修復"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\first_run_setup.ps1"""; WorkingDir: "{app}"
[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\first_run_setup.ps1"""; WorkingDir: "{app}"; Description: "執行首次環境設定並下載 AI 模型"; Flags: postinstall nowait skipifsilent
