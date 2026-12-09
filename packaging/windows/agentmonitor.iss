#define AppVersion "1.3.2"
#ifndef BundleDir
  #define BundleDir "..\..\dist\AgentMonitor"
#endif
#ifndef BuildOutput
  #define BuildOutput "..\..\dist"
#endif

[Setup]
AppId=dev.agentmonitor.desktop
AppName=AgentMonitor
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\AgentMonitor
DefaultGroupName=AgentMonitor
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.22000
OutputDir={#BuildOutput}
OutputBaseFilename=AgentMonitor-{#AppVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
SetupIconFile=..\assets\AgentMonitor.ico
UninstallDisplayIcon={app}\AgentMonitor.exe

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\AgentMonitor"; Filename: "{app}\AgentMonitor.exe"
Name: "{autodesktop}\AgentMonitor"; Filename: "{app}\AgentMonitor.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\AgentMonitor.exe"; Description: "Open AgentMonitor"; Flags: postinstall nowait skipifsilent

[Code]
var
  RemoveUserData: Boolean;
  HookCleanupOk: Boolean;

function RunUninstallCleanup(): Boolean;
var
  ProgramPath: String;
  ExitCode: Integer;
begin
  ProgramPath := ExpandConstant('{app}\AgentMonitor.exe');
  Result := not FileExists(ProgramPath);
  if not Result then
    if Exec(ProgramPath, '--uninstall-cleanup', ExtractFileDir(ProgramPath),
            SW_HIDE, ewWaitUntilTerminated, ExitCode) then
      Result := ExitCode = 0;
end;

function StopRunningAgentMonitor(): Boolean;
var
  ProgramPath: String;
  ExitCode: Integer;
begin
  ProgramPath := ExpandConstant('{app}\AgentMonitor.exe');
  Result := not FileExists(ProgramPath);
  if not Result then
    if Exec(ProgramPath, '--installer-stop', ExtractFileDir(ProgramPath),
            SW_HIDE, ewWaitUntilTerminated, ExitCode) then
      Result := ExitCode = 0;
end;

function CanReplaceFile(const Path: String): Boolean;
var
  FileStream: TFileStream;
begin
  Result := not FileExists(Path);
  if not Result then
  begin
    try
      FileStream := TFileStream.Create(Path, fmOpenReadWrite or fmShareExclusive);
      FileStream.Free;
      Result := True;
    except
      Result := False;
    end;
  end;
end;

function BundleFilesUnlocked(const Directory: String): Boolean;
var
  Rec: TFindRec;
  Path, Extension: String;
begin
  Result := True;
  if FindFirst(AddBackslash(Directory) + '*', Rec) then
  try
    repeat
      if (Rec.Name <> '.') and (Rec.Name <> '..') then
      begin
        Path := AddBackslash(Directory) + Rec.Name;
        if (Rec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
        begin
          if (Rec.Attributes and FILE_ATTRIBUTE_REPARSE_POINT) = 0 then
            Result := BundleFilesUnlocked(Path);
        end
        else
        begin
          Extension := Lowercase(ExtractFileExt(Rec.Name));
          if (Extension = '.exe') or (Extension = '.dll') or (Extension = '.pyd') then
            Result := CanReplaceFile(Path);
        end;
      end;
    until not Result or not FindNext(Rec);
  finally
    FindClose(Rec);
  end;
end;

function WaitForBundleUnlock(): Boolean;
var
  Attempt: Integer;
begin
  Result := False;
  for Attempt := 1 to 40 do
  begin
    Result := CanReplaceFile(ExpandConstant('{app}\AgentMonitor.exe'))
      and CanReplaceFile(ExpandConstant('{app}\agent-monitor-hook.exe'))
      and BundleFilesUnlocked(ExpandConstant('{app}\_internal'));
    if Result then
      Exit;
    Sleep(150);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not StopRunningAgentMonitor() then
    Result := 'AgentMonitor could not shut down. Quit AgentMonitor from the system tray and retry.'
  else if not WaitForBundleUnlock() then
    Result := 'Some AgentMonitor program files are still in use. Quit AgentMonitor, wait for any running hooks to finish, and retry.';
end;

function ConfirmUninstallOptions(): Boolean;
var
  Dialog: TSetupForm;
  KeepSettings: TNewCheckBox;
  ContinueButton, CancelButton: TNewButton;
begin
  Dialog := CreateCustomForm(410, 112, False, False);
  try
    Dialog.Caption := 'Uninstall AgentMonitor';
    Dialog.Position := poScreenCenter;
    KeepSettings := TNewCheckBox.Create(Dialog);
    KeepSettings.Parent := Dialog;
    KeepSettings.SetBounds(ScaleX(16), ScaleY(15), ScaleX(375), ScaleY(25));
    KeepSettings.Caption := 'Keep user settings && paired devices';
    KeepSettings.Checked := True;

    ContinueButton := TNewButton.Create(Dialog);
    ContinueButton.Parent := Dialog;
    ContinueButton.SetBounds(ScaleX(190), ScaleY(66), ScaleX(105), ScaleY(28));
    ContinueButton.ModalResult := mrOk;
    ContinueButton.Default := True;
    ContinueButton.Caption := 'Uninstall';

    CancelButton := TNewButton.Create(Dialog);
    CancelButton.Parent := Dialog;
    CancelButton.SetBounds(ScaleX(302), ScaleY(66), ScaleX(92), ScaleY(28));
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;
    CancelButton.Caption := 'Cancel';

    Result := Dialog.ShowModal = mrOk;
    RemoveUserData := Result and not KeepSettings.Checked;
  finally
    Dialog.Free;
  end;
end;

function InitializeUninstall(): Boolean;
begin
  RemoveUserData := False;
  HookCleanupOk := False;
  // Confirm before stopping the running core so cancelling leaves monitoring active.
  if UninstallSilent then
    Result := True
  else
    Result := ConfirmUninstallOptions();
  if not Result then
    Exit;
  HookCleanupOk := RunUninstallCleanup();
  Result := StopRunningAgentMonitor();
  // Retry through the offline path if the core could not finish cleanup.
  if Result and (not HookCleanupOk) then
    HookCleanupOk := RunUninstallCleanup();
  if Result then
    Result := WaitForBundleUnlock();
  if not Result then
    SuppressibleMsgBox('Quit AgentMonitor from the system tray before uninstalling.',
                       mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir, ManifestPath, SavedManifest: String;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;
  DataDir := ExpandConstant('{localappdata}\AgentMonitor');
  ManifestPath := AddBackslash(DataDir) + 'managed-hooks.json';
  if RemoveUserData then
  begin
    SavedManifest := '';
    if (not HookCleanupOk) and FileExists(ManifestPath) then
    begin
      SavedManifest := ExpandConstant('{tmp}\agentmonitor-managed-hooks-preserve.json');
      FileCopy(ManifestPath, SavedManifest, False);
    end;
    if DirExists(DataDir) and not DelTree(DataDir, True, True, True) then
      MsgBox('Some AgentMonitor user files could not be removed.', mbError, MB_OK);
    if (SavedManifest <> '') and FileExists(SavedManifest) then
    begin
      ForceDirectories(DataDir);
      FileCopy(SavedManifest, ManifestPath, False);
      DeleteFile(SavedManifest);
      MsgBox('One or more agent hook entries could not be removed automatically. managed-hooks.json was preserved so you can review and clean them safely.',
             mbInformation, MB_OK);
    end;
  end
  else if (not HookCleanupOk) and (not UninstallSilent) then
  begin
    if FileExists(ManifestPath) then
      MsgBox('One or more agent hook entries could not be removed automatically. managed-hooks.json was kept in the AgentMonitor data folder for manual review.',
             mbInformation, MB_OK)
    else
      MsgBox('One or more agent hook entries could not be removed automatically. Review your agent hook settings for any remaining AgentMonitor entries.',
             mbInformation, MB_OK);
  end;
end;
