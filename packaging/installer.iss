; Inno Setup 6+ installer script for ORBIT AI (Windows 10/11 x64)
; Build first: pyinstaller --noconfirm --clean packaging/orbit_ai.spec

[Setup]
AppId={{8D6B4A2E-1B89-4F0E-A917-9F1E2F4C0A01}
AppName=ORBIT AI
AppVersion=0.4.1
AppPublisher=ORBIT AI Contributors
VersionInfoVersion=0.4.1.0
VersionInfoCompany=ORBIT AI Contributors
VersionInfoDescription=ORBIT AI Desktop Assistant Setup
VersionInfoProductName=ORBIT AI
VersionInfoProductVersion=0.4.1
VersionInfoCopyright=Copyright (C) 2026 ORBIT AI Contributors (MIT License)
DefaultDirName={localappdata}\Programs\ORBIT AI
DefaultGroupName=ORBIT AI
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\Output
OutputBaseFilename=ORBIT-AI-Setup-0.4.1-win64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\icons\orbit_logo.ico
WizardImageFile=..\assets\images\installer_wizard.bmp
WizardSmallImageFile=..\assets\images\installer_wizard_small.bmp
UninstallDisplayIcon={app}\ORBIT-AI.exe

[Files]
Source: "..\dist\ORBIT-AI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\ORBIT AI"; Filename: "{app}\ORBIT-AI.exe"; IconFilename: "{app}\ORBIT-AI.exe"
Name: "{group}\Uninstall ORBIT AI"; Filename: "{uninstallexe}"
Name: "{autodesktop}\ORBIT AI"; Filename: "{app}\ORBIT-AI.exe"; IconFilename: "{app}\ORBIT-AI.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[Run]
Filename: "{app}\ORBIT-AI.exe"; Description: "Launch ORBIT AI"; Flags: nowait postinstall skipifsilent

[Registry]
; Remove optional per-user auto-startup entry on uninstall without modifying install state or shared Run key
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "ORBIT_AI"; Flags: dontcreatekey uninsdeletevalue

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
