; ica-mcp-server 安装脚本（Inno Setup 6）
; 编译：ISCC.exe installer\ica-mcp-server.iss
; 产物：installer\Output\ica-mcp-server-setup-<version>.exe

#define MyAppName "ica-mcp-server"
#define MyAppVersion "0.0.3"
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
  end;
end;

// 安装完成后改写 config：tftpd32_dir 指向安装目录 tftpd32，work_dir 指向安装目录 files
// （JSON 中反斜杠需双写）。编码注意：config 为 UTF-8 无 BOM 且含中文路径，
// 必须用 LoadStringsFromFile（自动检测 UTF-8）+ SaveStringsToUTF8FileWithoutBOM，
// 不能用 TStringList.LoadFromFile/SaveToFile（ANSI，中文会乱码）。
procedure CurStepChanged(CurStep: TSetupStep);
var
  CfgPath, NewWork, NewTftp: string;
  Lines: TArrayOfString;
  I: Integer;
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
        for I := 0 to GetArrayLength(Lines) - 1 do
        begin
          if Pos('"work_dir"', Lines[I]) > 0 then
            Lines[I] := '  "work_dir": "' + NewWork + '",'
          else if Pos('"tftpd32_dir"', Lines[I]) > 0 then
            Lines[I] := '  "tftpd32_dir": "' + NewTftp + '",';
        end;
        SaveStringsToUTF8FileWithoutBOM(CfgPath, Lines, False);
      end;
    end;
  end;
end;
