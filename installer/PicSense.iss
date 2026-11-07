; PicSense 安装包脚本（修正版）
; ==============================
;
; 基于向导生成的 PicSense.iss，修正了 4 个会导致故障的点：
;
;   ① MyAppExeName 写成 B_picture.exe，且 Source 指向 dist\B_picture\
;      → 新包里根本没有这个 exe（现在叫 PicSense.exe），编译会直接失败；
;        就算把 dist\B_picture 塞回去，装出来的还是旧程序。
;   ② [Files] 用 dist\PicSense\* 全域打包，会把开发机上的
;      config.json / patterns.json / data.db / logs 一起装给用户，
;      升级时**覆盖用户已调好的配置**。→ 加 Excludes。
;   ③ [Languages] 把中文叫 "chs" 却指向 Default.isl（英文），
;      English.isl 实际也是英文 → 中文用户看到英文界面。
;      → 中文指向 ChineseSimplified.isl。
;   ④ OutputBaseFilename 是 PicSense_1.001.setup，
;      和清单里约定的 PicSense_Setup_1.001.exe 不一致，
;      发版脚本的“文件名版本号比对”会失效。→ 统一命名。
;
; AppId 保留原值（{E78C9839-...}）—— 只要它不变，装过的旧版就能被覆盖升级，
; 而不是变成“装了两份”。
;
; 编译方式（任选）：
;   1. 双击本文件，Inno Setup 编译器里按 Ctrl+F9
;   2. 命令行：
;      "E:\Inno Setup 6\ISCC.exe" "D:\我的资料库\Desktop\新建文件夹\PicSense.iss"
;
; 产物：与脚本同目录的 PicSense_Setup_1.001.exe
; 之后把它和 version.json 一起上传到 http://justinhugh.cn:9999/

#define MyAppName "PicSense"
#define MyAppVersion "1.001"
#define MyAppPublisher "JUSTIN·HUGH"
#define MyAppURL "http://justinhugh.cn:9999"
#define MyAppExeName "PicSense.exe"

; 项目路径（换机器只需改这一行）
#define MyProjectDir "D:\pythonProject\B_picture_pyside6_1.000"
#define MyDistDir MyProjectDir + "\dist\PicSense"

[Setup]
; 此 AppId 已用于 1.000，永远不要再改，否则升级会变成并装
AppId={{E78C9839-E0EC-4BA5-B302-107C23ADD4C2}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
; 固定目录，不带版本号。
; ⚠️ 不能再用 {autopf}（=C:\Program Files，只读）：程序把 config.json / patterns.json /
;    data.db 写在安装目录，普通用户（非管理员）点“保存配置”会往只读目录写盘，
;    主线程卡死、界面白屏无响应，只有“以管理员身份运行”才正常。
;    改用 {commonappdata}（=C:\ProgramData\PicSense）：机器级、所有用户可见，
;    且标准用户对其内自己创建的文件有读写权限 → 保存配置不再卡死。
DefaultDirName={commonappdata}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; 升级时沿用上次装的目录
UsePreviousAppDir=yes
; 客户端“一键更新”会传 /CLOSEAPPLICATIONS，必须允许检测/关闭旧进程
CloseApplications=yes
; 保持 admin：提权由系统 UAC 完成，客户端自己不需要管理员权限
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=D:\我的资料库\Desktop\新建文件夹
; 名字要和 version.json 里 url 的文件名一致
OutputBaseFilename=PicSense_Setup_{#MyAppVersion}
SetupIconFile={#MyProjectDir}\assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
; 中文用真正的简体中文语言文件（Default.isl 是英文）
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; ① 整个 onedir 产物（含 _internal）
; ② Excludes 是关键：dist\ 里会残留开发机的 config.json / patterns.json /
;    data.db / logs（冒烟测试生成），不排除就会覆盖用户配置
Source: "{#MyDistDir}\*"; DestDir: "{app}"; \
    Excludes: "\config.json,\patterns.json,\data.db,\data.db-wal,\data.db-shm,\logs\*"; \
    Flags: ignoreversion recursesubdirs createallsubdirs

; ③ 版本文件：让用户/支持人员可直接核对装的到底是哪个版本
Source: "{#MyProjectDir}\version.json"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 只清运行期垃圾，不删用户配置与数据库
Type: filesandordirs; Name: "{app}\logs"
