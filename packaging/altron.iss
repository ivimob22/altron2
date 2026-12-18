; Установщик Альтрона (Inno Setup 6). Собирается в CI после PyInstaller:
;   iscc /DAppVersion=2.0.0 /DSourceDir=dist\Altron packaging\altron.iss
; Ставит в профиль пользователя без прав администратора: %LOCALAPPDATA%\Programs\Altron.
; Настройки, ключи и память создаются рядом с Altron.exe (config, data) и при удалении НЕ стираются.
; Веса моделей Ollama и голосовые модели в установщик не входят — их человек ставит сам и по согласию.

#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\Altron"
#endif

[Setup]
AppId={{6B1D3E2A-7F4C-4E8B-9A51-0C2D7E9F4A13}
AppName=Альтрон
AppVersion={#AppVersion}
AppPublisher=Altron
AppVerName=Альтрон {#AppVersion}
DefaultDirName={localappdata}\Programs\Altron
DefaultGroupName=Альтрон
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Altron-Setup-{#AppVersion}
SetupIconFile=altron.ico
UninstallDisplayIcon={app}\Altron.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Значок на рабочем столе"; GroupDescription: "Дополнительно:"
Name: "autostart"; Description: "Запускать Альтрона при входе в Windows (свёрнутым в трей)"; GroupDescription: "Дополнительно:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\config\config.example.yaml"; DestDir: "{app}\config"; Flags: ignoreversion
Source: "..\ollama\Modelfile"; DestDir: "{app}\ollama"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{app}\data"
Name: "{app}\config"

[Icons]
Name: "{group}\Альтрон"; Filename: "{app}\Altron.exe"
Name: "{group}\Проверка Альтрона (doctor)"; Filename: "{app}\Altron.exe"; Parameters: "doctor"
Name: "{group}\Удалить Альтрона"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Альтрон"; Filename: "{app}\Altron.exe"; Tasks: desktopicon

[Registry]
; То же значение, что пишет «Altron.exe autostart on» и галочка в «Настройки программы».
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Altron"; ValueData: """{app}\Altron.exe"" app --hidden"; Flags: uninsdeletevalue; Tasks: autostart
; При удалении убрать автозапуск, даже если его включали в окне Альтрона, а не здесь (сам ничего не создаёт).
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Altron"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\Altron.exe"; Description: "Запустить Альтрона"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Guid = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function WebView2Version(): String;
var
  v: String;
begin
  Result := '';
  if RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2Guid, 'pv', v) and (v <> '') and (v <> '0.0.0.0') then
    Result := v
  else if RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2Guid, 'pv', v) and (v <> '') and (v <> '0.0.0.0') then
    Result := v
  else if RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\' + WebView2Guid, 'pv', v) and (v <> '') and (v <> '0.0.0.0') then
    Result := v;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ErrorCode: Integer;
begin
  if (CurStep = ssPostInstall) and (WebView2Version() = '') and not WizardSilent() then
  begin
    // Без WebView2 Альтрон всё равно работает: откроется в браузере. Ставить или нет — решает человек.
    if MsgBox('Для своего окна Альтрону нужен Microsoft Edge WebView2 Runtime, а его на этом компьютере нет.' + #13#10 +
              'Без него Альтрон откроется в браузере.' + #13#10#13#10 +
              'Открыть страницу загрузки WebView2?', mbConfirmation, MB_YESNO) = IDYES then
      ShellExec('open', 'https://developer.microsoft.com/microsoft-edge/webview2/', '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
  end;
end;
