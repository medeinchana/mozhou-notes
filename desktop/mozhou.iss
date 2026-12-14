[Setup]
AppId=Mozhou.Notes
AppName=墨舟笔记
AppVersion=1.4.0
DefaultDirName={localappdata}\Programs\Mozhou
DefaultGroupName=墨舟笔记
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern dynamic
SetupIconFile=mozhou.ico
UninstallDisplayIcon={app}\Mozhou.exe
Uninstallable=not ExtractOnly
OutputDir=..\output
#ifdef SplitInstaller
OutputBaseFilename=Mozhou-Setup-x64-1.4.0
DiskSpanning=yes
DiskSliceSize=1550000000
SlicesPerDisk=1
#else
OutputBaseFilename=Mozhou-Setup-x64
#endif
Compression=lzma2/fast
SolidCompression=yes
CloseApplications=no
ChangesAssociations=no

[Files]
Source: "..\output\Mozhou-win-x64\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__,*.pyc,*.log,*.db,*.db-wal,*.db-shm,.env,*.lib,\resources\python\Lib\site-packages\torch\include,\resources\python\Lib\site-packages\tornado\test,\resources\python\Lib\site-packages\future\backports\test,\resources\python\Lib\site-packages\Crypto\SelfTest,\resources\python\Lib\site-packages\Cryptodome\SelfTest"

[Icons]
Name: "{userprograms}\墨舟笔记"; Filename: "{app}\Mozhou.exe"; AppUserModelID: "Mozhou.Notes"; Check: not ExtractOnly
Name: "{userdesktop}\墨舟笔记"; Filename: "{app}\Mozhou.exe"; AppUserModelID: "Mozhou.Notes"; Check: not ExtractOnly

[Run]
Filename: "{app}\Mozhou.exe"; Description: "打开墨舟笔记"; Flags: nowait postinstall skipifsilent; Check: not ExtractOnly

[Code]
function ExtractOnly: Boolean;
begin
  Result := ExpandConstant('{param:EXTRACTONLY|0}') = '1';
end;

[Messages]
SetupAppTitle=安装墨舟笔记
SetupWindowTitle=安装 %1
ButtonBack=< 上一步
ButtonNext=下一步 >
ButtonInstall=安装
ButtonFinish=完成
ButtonCancel=取消
ButtonOK=确定
ButtonYes=是
ButtonNo=否
ButtonWizardBrowse=浏览…
WizardSelectDir=选择安装位置
SelectDirDesc=将 [name] 安装到哪个文件夹？
SelectDirLabel3=[name] 将安装到以下目录。
SelectDirBrowseLabel=点击「下一步」继续，或点击「浏览」更改位置。
DiskSpaceGBLabel=至少需要 [gb] GB 可用磁盘空间。
DiskSpaceMBLabel=至少需要 [mb] MB 可用磁盘空间。
WizardReady=准备安装
ReadyLabel1=即将为当前用户安装 [name]。
ReadyLabel2a=点击「安装」开始，或点击「上一步」更改选项。
ReadyLabel2b=点击「安装」开始。
ReadyMemoDir=安装目录
WizardPreparing=正在准备安装
WizardInstalling=正在安装
InstallingLabel=正在安装 [name]，请稍候。
StatusCreateDirs=正在创建目录…
StatusExtractFiles=正在解压本地运行环境…
StatusCreateIcons=正在创建快捷方式…
FinishedHeadingLabel=[name] 已安装
FinishedLabel=可从桌面和开始菜单打开 [name]。笔记保存在本机，卸载不会删除资料。
FinishedLabelNoIcons=[name] 已安装。
ClickFinish=点击「完成」退出安装程序。
ExitSetupTitle=取消安装
ExitSetupMessage=安装尚未完成，确认退出吗？
