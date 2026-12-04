; ica-mcp-server 安装脚本（Inno Setup 6）
; 编译：ISCC.exe installer\ica-mcp-server.iss
; 产物：installer\Output\ica-mcp-server-setup-<version>.exe

#define MyAppName "ica-mcp-server"
#define MyAppVersion "0.0.12"
#define MyAppPublisher "ICA Tools"
; 运行时为捆绑的可移动 Python；GUI 入口 run_gui.py（pythonw 直接跑源码，无 PyInstaller exe）
#define MyAppPython "python\pythonw.exe"
#define MyAppEntry "run_gui.py"

[Setup]
AppId={{8F2C4A19-6B7E-4D2A-9C31-5E8A0B7D6F42}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; 默认装到 D:\ica-mcp（向导中可改）；无 D: 盘时由 NextButtonClick 提示
DefaultDirName=D:\ica-mcp
DefaultGroupName={#MyAppName}
UninstallDisplayIcon={app}\thirdparty\logo\logo.ico
OutputDir=Output
OutputBaseFilename=ica-mcp-server-setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
SetupIconFile=..\thirdparty\logo\logo.ico

[Languages]
; ChineseSimplified.isl 从官方仓库下载放入 Inno Setup 的 Languages 目录
; （https://github.com/jrsoftware/issrc/blob/main/Files/Languages/ChineseSimplified.isl）
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加选项:"

[Files]
; 可移动 Python 运行时（python.org release MSI 组装，Lib\site-packages 含应用依赖，签名完好）
Source: "..\runtime\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
; 应用源码与入口（run_gui.py 负责 sys.path/PYTHONPATH 引导）
Source: "..\run_gui.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\src\*"; DestDir: "{app}\src"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.pyc,*.pyo,__pycache__\*,mcp_tool_collection.egg-info\*"
Source: "..\extensions\*"; DestDir: "{app}\extensions"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.pyc,*.pyo,__pycache__\*"
Source: "..\config\*"; DestDir: "{app}\config"; Flags: ignoreversion; Excludes: "*.bak"
; GUI 窗口图标（gui._set_icon 读 thirdparty/logo/logo.png）与快捷方式图标
Source: "..\thirdparty\logo\*"; DestDir: "{app}\thirdparty\logo"; Flags: ignoreversion; Excludes: "*Zone.Identifier*"
; 内置 tftpd32（tftpd32.exe + Tftpd32.ini + 帮助）；config 的 tftpd32_dir 由 ssPostInstall 指向这里
Source: "..\thirdparty\tftpd32\*"; DestDir: "{app}\tftpd32"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*Zone.Identifier*"
; MCP 工具使用文档
Source: "..\MCP-TOOLS.md"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
; TFTP 文件交换目录
Name: "{app}\files"

[Icons]
; 快捷方式指向捆绑的签名 pythonw.exe（杀软视角 = python.org 官方解释器），WorkingDir 必须为 {app}
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppPython}"; Parameters: "{#MyAppEntry}"; WorkingDir: "{app}"; IconFilename: "{app}\thirdparty\logo\logo.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppPython}"; Parameters: "{#MyAppEntry}"; WorkingDir: "{app}"; IconFilename: "{app}\thirdparty\logo\logo.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppPython}"; Parameters: "{#MyAppEntry}"; WorkingDir: "{app}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 卸载时清掉运行期产物（日志、崩溃报告）；用户配置随程序目录一起删除
Type: files; Name: "{app}\crash.log"
Type: files; Name: "{app}\gui.log"
Type: files; Name: "{app}\server.log"
; 清理旧版（PyInstaller onedir 布局）升级残留
Type: filesandordirs; Name: "{app}\dependency"
Type: files; Name: "{app}\ica-mcp-gui.exe"

[Code]
{ ---------- 公网中转：内置接入参数 ----------
  这两个值绝不硬编码在本文件里（本文件入库）。编译时用 /D 注入：

    ISCC.exe /DRelayWorkerUrl="wss://dc.monci.top/device/connect" ^
             /DRelayToken="<real token>" installer\ica-mcp-server.iss

  未注入时退回占位符，安装出来的 config 里就是空 relay 配置，不会把
  任何真实 token 写进分发包。也可在 GUI 里让用户事后自己填。 }
#ifndef RelayWorkerUrl
  #define RelayWorkerUrl ""
#endif
#ifndef RelayToken
  #define RelayToken ""
#endif

var
  RelayPage: TWizardPage;
  RelayEnabledCheck: TNewCheckBox;
  RelayNameLabel: TNewStaticText;
  RelayNameEdit: TNewEdit;

function IsValidRelayName(const S: string): Boolean;
var
  I: Integer;
  C: Char;
begin
  Result := True;
  for I := 1 to Length(S) do
  begin
    C := S[I];
    if not (((C >= 'a') and (C <= 'z')) or ((C >= 'A') and (C <= 'Z')) or
            ((C >= '0') and (C <= '9')) or (C = '_') or (C = '-')) then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

{ 安装向导新增「公网中转配置」页：启用开关 + 身份名（默认计算机名） }
procedure InitializeWizard;
begin
  RelayPage := CreateCustomPage(wpSelectTasks, '公网中转配置',
    '本机接入公网中转（无公网 IP 也能被远程访问）');
  RelayEnabledCheck := TNewCheckBox.Create(RelayPage);
  RelayEnabledCheck.Parent := RelayPage.Surface;
  RelayEnabledCheck.Caption := '启用公网桥接';
  RelayEnabledCheck.Checked := True;
  RelayEnabledCheck.Width := RelayPage.SurfaceWidth;

  RelayNameLabel := TNewStaticText.Create(RelayPage);
  RelayNameLabel.Parent := RelayPage.Surface;
  RelayNameLabel.Top := RelayEnabledCheck.Top + RelayEnabledCheck.Height + 8;
  RelayNameLabel.Width := RelayPage.SurfaceWidth;
  RelayNameLabel.Caption := '设备 ID（多台 Test PC 时每台唯一，留空 = default）：';

  RelayNameEdit := TNewEdit.Create(RelayPage);
  RelayNameEdit.Parent := RelayPage.Surface;
  RelayNameEdit.Top := RelayNameLabel.Top + RelayNameLabel.Height + 4;
  RelayNameEdit.Width := RelayPage.SurfaceWidth;
  RelayNameEdit.Text := GetComputerNameString;
end;

{ 选择目录页：校验盘符存在（默认 D:\ica-mcp，无 D: 盘时提示改路径） }
function NextButtonClick(CurPageID: Integer): Boolean;
var
  Drive: string;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    Drive := ExtractFileDrive(WizardDirValue);
    if not DirExists(Drive) then
    begin
      MsgBox('所选盘符不存在，请选择其他安装路径。', mbError, MB_OK);
      Result := False;
    end;
  end
  else if CurPageID = RelayPage.ID then
  begin
    if RelayEnabledCheck.Checked and (RelayNameEdit.Text <> '') and
       not IsValidRelayName(RelayNameEdit.Text) then
    begin
      MsgBox('身份名只能包含字母、数字、下划线或连字符。', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

// 安装完成后改写 config：tftpd32_dir 指向安装目录 tftpd32，staging_dir 指向安装目录 files，
// 并按向导输入写入公网中转（relay_*）。JSON 中反斜杠需双写。
// 编码注意：config 为 UTF-8 无 BOM 且含中文路径，必须用 LoadStringsFromFile
// （自动检测 UTF-8）+ SaveStringsToUTF8FileWithoutBOM，不能用
// TStringList.LoadFromFile/SaveToFile（ANSI，中文会乱码）。
function JsonLineSuffix(const Lines: TArrayOfString; Index: Integer): string;
var
  J: Integer;
  T: string;
begin
  Result := '';
  for J := Index + 1 to GetArrayLength(Lines) - 1 do
  begin
    T := Trim(Lines[J]);
    if T <> '' then
    begin
      if Copy(T, 1, 1) <> '}' then
        Result := ',';
      Exit;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  CfgPath, NewWork, NewTftp, Line, Suffix, Trimmed: string;
  Lines, OutLines: TArrayOfString;
  I, O: Integer;
  HasRelayName: Boolean;
begin
  if CurStep = ssPostInstall then
  begin
    CfgPath := ExpandConstant('{app}\config\mcp-server.config.json');
    if FileExists(CfgPath) then
    begin
      NewWork := ExpandConstant('{app}\files');
      StringChangeEx(NewWork, '\', '\\', True);
      NewTftp := ExpandConstant('{app}\tftpd32');
      StringChangeEx(NewTftp, '\', '\\', True);
      if LoadStringsFromFile(CfgPath, Lines) then
      begin
        { 先扫描：打包的 config 是否已带 relay_name（防止既替换又插入产生两行） }
        HasRelayName := False;
        for I := 0 to GetArrayLength(Lines) - 1 do
          if Pos('"relay_name"', Lines[I]) > 0 then
            HasRelayName := True;

        SetArrayLength(OutLines, GetArrayLength(Lines) + 1);
        O := 0;
        for I := 0 to GetArrayLength(Lines) - 1 do
        begin
          Line := Lines[I];
          Suffix := JsonLineSuffix(Lines, I);
          if (Pos('"staging_dir"', Line) > 0) or (Pos('"work_dir"', Line) > 0) then
            Line := '  "staging_dir": "' + NewWork + '"' + Suffix
          else if Pos('"tftpd32_dir"', Line) > 0 then
            Line := '  "tftpd32_dir": "' + NewTftp + '"' + Suffix
          { relay_*：勾选 → 写入向导值；取消勾选 → 显式写回关闭状态。
            之前只在勾选时替换，覆盖安装时旧 config 里的 relay_enabled=true
            会被保留下来，用户明明没勾却仍开着中转。 }
          else if Pos('"relay_enabled"', Line) > 0 then
            if RelayEnabledCheck.Checked then
              Line := '  "relay_enabled": true' + Suffix
            else
              Line := '  "relay_enabled": false' + Suffix
          else if Pos('"relay_worker_url"', Line) > 0 then
            if RelayEnabledCheck.Checked then
              Line := '  "relay_worker_url": "' + '{#RelayWorkerUrl}' + '"' + Suffix
            else
              Line := '  "relay_worker_url": ""' + Suffix
          else if Pos('"relay_token"', Line) > 0 then
            if RelayEnabledCheck.Checked then
              Line := '  "relay_token": "' + '{#RelayToken}' + '"' + Suffix
            else
              Line := '  "relay_token": ""' + Suffix;
          { relay_name：勾选时以向导输入为准——包内已有该键则替换，没有则在
            relay_local_url 后插入一次。根据下一行是否为右花括号决定是否加逗号，
            避免末行多余尾逗号导致 JSON 解析报错。 }
          if RelayEnabledCheck.Checked and (Pos('"relay_name"', Line) > 0) then
            Line := '  "relay_name": "' + RelayNameEdit.Text + '"' + Suffix
          else if RelayEnabledCheck.Checked and (not HasRelayName) and
                  (RelayNameEdit.Text <> '') and (Pos('"relay_local_url"', Line) > 0) then
          begin
            Trimmed := Trim(Line);
            if (Trimmed <> '') and (Copy(Trimmed, Length(Trimmed), 1) <> ',') then
              Line := Line + ',';
            OutLines[O] := Line;
            O := O + 1;
            Line := '  "relay_name": "' + RelayNameEdit.Text + '"' + Suffix;
          end;
          OutLines[O] := Line;
          O := O + 1;
        end;
        SetArrayLength(OutLines, O);
        SaveStringsToUTF8FileWithoutBOM(CfgPath, OutLines, False);
      end;
    end;
  end;
end;
