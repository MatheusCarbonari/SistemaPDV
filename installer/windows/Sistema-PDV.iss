#ifndef AmbienteCodigo
  #define AmbienteCodigo "1"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\windows"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist\installers"
#endif
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef VersionId
  #define VersionId "v1-gaxdclrqhj3ws3rnorsxg5a"
#endif
#ifndef BuildId
  #define BuildId "win-test"
#endif
#ifndef PackageId
  #define PackageId "initial-win-test"
#endif
#ifndef IntegritySha256
  #define IntegritySha256 "0000000000000000000000000000000000000000000000000000000000000000"
#endif

#ifndef HostIntegritySha256
  #error "HostIntegritySha256 must come from the verified host build"
#endif

#ifndef GraphicTrustIntegritySha256
  #error "GraphicTrustIntegritySha256 must come from the verified launcher build"
#endif

#define ProductId "62d747d5-49e6-47f8-9371-a8377c5857e2"

#if AmbienteCodigo == "1"
  #define Environment "PRODUCAO"
  #define EnvironmentId "58450fc4-001f-4ce0-b8d2-26c86f436322"
  #define EnvironmentDir "Producao"
  #define EnvironmentDisplay "Produção"
  #define StableAppId "Sistema-PDV-Producao"
#elif AmbienteCodigo == "2"
  #define Environment "HOMOLOGACAO"
  #define EnvironmentId "296d11ce-5363-45c1-8254-838b393b70e0"
  #define EnvironmentDir "Homologacao"
  #define EnvironmentDisplay "Homologação"
  #define StableAppId "Sistema-PDV-Homologacao"
#else
  #error AmbienteCodigo deve ser 1 (Produção) ou 2 (Homologação)
#endif

#define AppDisplayName "Sistema-PDV - " + EnvironmentDisplay
#define CatalogMutexName "Global\Sistema-PDV-" + ProductId + "-InstallationCatalog"
#define AppMutexName "Global\Sistema-PDV-" + ProductId + "-" + EnvironmentId

[Setup]
AppId={#StableAppId}
AppName={#AppDisplayName}
AppVersion={#AppVersion}
AppPublisher=Sistema-PDV
DefaultDirName={autopf}\Sistema-PDV\{#EnvironmentDir}
DefaultGroupName={#AppDisplayName}
DisableDirPage=yes
DisableProgramGroupPage=yes
UsePreviousAppDir=no
UsePreviousGroup=no
UsePreviousTasks=no
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#OutputDir}
OutputBaseFilename=Sistema-PDV-{#EnvironmentDir}-{#AppVersion}-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
Uninstallable=yes
UninstallDisplayName={#AppDisplayName}
UninstallDisplayIcon={app}\Sistema-PDV.exe
CreateUninstallRegKey=yes
AppMutex={#AppMutexName}
CloseApplications=no
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na área de trabalho"; GroupDescription: "Atalhos adicionais:"; Flags: unchecked

[Files]
Source: "provision_installation.ps1"; Flags: dontcopy noencryption
Source: "provision_installation.ps1"; DestDir: "{app}\installer"; Flags: ignoreversion
Source: "{#SourceDir}\Sistema-PDV-Graphic-Trust\Sistema-PDV-Graphic-Trust.exe"; DestDir: "{app}\installer"; Flags: ignoreversion
Source: "{#SourceDir}\Sistema-PDV-Graphic-Trust\_graphic-trust-runtime\*"; DestDir: "{app}\installer\_graphic-trust-runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\Sistema-PDV-Graphic-Trust\graphic-trust-launcher-integrity.json"; DestDir: "{app}\installer"; Flags: ignoreversion
Source: "{#SourceDir}\Sistema-PDV-Launcher.exe"; DestDir: "{app}"; DestName: "Sistema-PDV.exe"; Flags: ignoreversion
Source: "{#SourceDir}\Sistema-PDV\*"; DestDir: "{app}\versions\{#VersionId}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\Sistema-PDV-Maintenance\Sistema-PDV-Maintenance.exe"; DestDir: "{app}\maintenance"; Flags: ignoreversion
Source: "{#SourceDir}\Sistema-PDV-Maintenance\_internal\*"; DestDir: "{app}\maintenance\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\maintenance-host-integrity.json"; DestDir: "{app}\maintenance"; Flags: ignoreversion
Source: "{#SourceDir}\payload-integrity.json"; DestDir: "{app}\maintenance\integrity"; DestName: "{#VersionId}.json"; Flags: ignoreversion

[UninstallDelete]
Type: files; Name: "{app}\active-version.json"
Type: dirifempty; Name: "{app}\versions\{#VersionId}"
Type: dirifempty; Name: "{app}\versions"
Type: dirifempty; Name: "{app}\maintenance\integrity"
Type: dirifempty; Name: "{app}\maintenance"

[Registry]
Root: HKLM64; Subkey: "SOFTWARE\Sistema-PDV\Installations\{code:GetInstallationId}"; Flags: dontcreatekey uninsdeletekey

[Icons]
Name: "{commonprograms}\{#AppDisplayName}"; Filename: "{app}\Sistema-PDV.exe"; WorkingDir: "{app}"
Name: "{commondesktop}\{#AppDisplayName}"; Filename: "{app}\Sistema-PDV.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Code]
type
  TSecurityAttributes = record
    Length: LongWord;
    SecurityDescriptor: LongWord;
    InheritHandle: LongWord;
  end;

var
  InstallationId: String;
  ProvisioningStarted: Boolean;
  AdministrativeMutex, CatalogMutex: THandle;

const
  ERROR_ALREADY_EXISTS = 183;

function CreateMutex(
  var MutexAttributes: TSecurityAttributes;
  InitialOwner: Boolean;
  Name: String
): THandle;
  external 'CreateMutexW@kernel32.dll stdcall';
function ReleaseMutex(Mutex: THandle): Boolean;
  external 'ReleaseMutex@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';
function GetLastError(): LongWord;
  external 'GetLastError@kernel32.dll stdcall';
function ConvertStringSecurityDescriptorToSecurityDescriptor(
  StringSecurityDescriptor: String;
  StringSDRevision: LongWord;
  var SecurityDescriptor: LongWord;
  var SecurityDescriptorSize: LongWord
): Boolean;
  external 'ConvertStringSecurityDescriptorToSecurityDescriptorW@advapi32.dll stdcall';
function LocalFree(Memory: LongWord): LongWord;
  external 'LocalFree@kernel32.dll stdcall';

function QuoteArgument(const Value: String): String;
begin
  Result := Value;
  StringChangeEx(Result, '"', '\"', True);
  Result := '"' + Result + '"';
end;

function PowerShellPath(): String;
begin
  Result := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
end;

function HelperPath(const Uninstalling: Boolean): String;
begin
  if Uninstalling then
    Result := ExpandConstant('{app}\installer\provision_installation.ps1')
  else
    Result := ExpandConstant('{tmp}\provision_installation.ps1');
end;

function CommonHelperArguments(const Mode: String; const Uninstalling: Boolean): String;
begin
  Result :=
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ' +
    QuoteArgument(HelperPath(Uninstalling)) +
    ' -Mode ' + QuoteArgument(Mode) +
    ' -Environment ' + QuoteArgument('{#Environment}') +
    ' -EnvironmentId ' + QuoteArgument('{#EnvironmentId}') +
    ' -InstallRoot ' + QuoteArgument(ExpandConstant('{app}')) +
    ' -ExecutablePath ' + QuoteArgument(ExpandConstant('{app}\Sistema-PDV.exe')) +
    ' -ProgramDataRoot ' +
      QuoteArgument(ExpandConstant('{commonappdata}\Sistema-PDV\{#EnvironmentDir}')) +
    ' -AppId ' + QuoteArgument('{#StableAppId}');
  Result := Result +
    ' -VersionId ' + QuoteArgument('{#VersionId}') +
    ' -ApplicationVersion ' + QuoteArgument('{#AppVersion}') +
    ' -BuildId ' + QuoteArgument('{#BuildId}') +
    ' -PackageId ' + QuoteArgument('{#PackageId}') +
    ' -IntegritySha256 ' + QuoteArgument('{#IntegritySha256}') +
    ' -HostIntegritySha256 ' + QuoteArgument('{#HostIntegritySha256}') +
    ' -GraphicTrustIntegritySha256 ' + QuoteArgument('{#GraphicTrustIntegritySha256}');
end;

function RunHelper(
  const Mode: String;
  const ExtraArguments: String;
  const Uninstalling: Boolean;
  var ResultCode: Integer
): Boolean;
var
  Arguments: String;
begin
  Arguments := CommonHelperArguments(Mode, Uninstalling);
  if ExtraArguments <> '' then
    Arguments := Arguments + ' ' + ExtraArguments;
  Result := Exec(
    PowerShellPath(),
    Arguments,
    '',
    SW_HIDE,
    ewWaitUntilTerminated,
    ResultCode
  );
  Result := Result and (ResultCode = 0);
end;

function TakeBeginField(var Remaining: String): String;
var
  Delimiter: Integer;
begin
  Delimiter := Pos('|', Remaining);
  if Delimiter = 0 then
    RaiseException('Invalid begin diagnostic');
  Result := Copy(Remaining, 1, Delimiter - 1);
  Delete(Remaining, 1, Delimiter);
end;

function BeginTechnicalCode(const Value: String): Boolean;
var
  I: Integer;
begin
  Result := True;
  if Value = '-' then
    Exit;
  Result := False;
  if Length(Value) <> 8 then
    Exit;
  for I := 1 to 8 do
    if Pos(Value[I], '0123456789ABCDEF') = 0 then
      Exit;
  Result := True;
end;

function ValidateProvisioningDiagnostic(const Line: String; IsFinal: Boolean; var Diagnostic: String): Boolean;
var
  Remaining, Stage, FailureClass, HResult: String;
begin
  Result := False;
  Diagnostic := '';
  if (Length(Line) > 128) or
     (IsFinal and (Copy(Line, 1, 13) <> 'PDV_FINAL_V1|')) or
     (not IsFinal and (Copy(Line, 1, 13) <> 'PDV_BEGIN_V1|')) then
    Exit;
  Remaining := Copy(Line, 14, Length(Line));
  try
    Stage := TakeBeginField(Remaining);
    FailureClass := TakeBeginField(Remaining);
    HResult := TakeBeginField(Remaining);
  except
    Exit;
  end;

  if IsFinal then
  begin
    if (Stage <> 'FINAL_ARGUMENTS') and
       (Stage <> 'FINAL_MUTEX') and
       (Stage <> 'FINAL_INSTALLING') and
       (Stage <> 'FINAL_PREPARE') and
       (Stage <> 'FINAL_ACL') and
       (Stage <> 'FINAL_INTEGRITY') and
       (Stage <> 'FINAL_DESCRIPTOR') and
       (Stage <> 'FINAL_SELECTOR') and
       (Stage <> 'FINAL_GRAPHIC_REGISTRY') and
       (Stage <> 'FINAL_GRAPHIC_PROBE') and
       (Stage <> 'FINAL_GRAPHIC_PROVISION') and
       (Stage <> 'FINAL_REACQUIRE') and
       (Stage <> 'FINAL_HOST_RECHECK') and
       (Stage <> 'FINAL_STATE_RECHECK') and
       (Stage <> 'FINAL_PUBLISH_IDLE') and
       (Stage <> 'FINAL_RELEASE') then
      Exit;
  end
  else if (Stage <> 'ARGUMENTS') and (Stage <> 'PREFLIGHT') and
     (Stage <> 'OPERATORS_LOOKUP') and (Stage <> 'OPERATORS_CREATE') and
     (Stage <> 'OPERATORS_COMMIT') and (Stage <> 'OPERATORS_DESCRIPTION') and
     (Stage <> 'OPERATORS_VERIFY') and (Stage <> 'OPERATORS_TRANSLATE') and
     (Stage <> 'CREATE_DIRECTORY') and
     (Stage <> 'APPLY_ACL') and (Stage <> 'WRITE_INSTALLING') and
     (Stage <> 'VERIFY_ACL') and (Stage <> 'REGISTRY_CATALOG') and
     (Stage <> 'REGISTRY_IDENTITY') and (Stage <> 'WRITE_ID') then
    Exit;
  if IsFinal and ((Stage = 'FINAL_GRAPHIC_PROBE') or (Stage = 'FINAL_GRAPHIC_PROVISION')) and
     ((FailureClass = 'HOST_REJECTED') or (FailureClass = 'HOST_ACCESS_DENIED') or
      (FailureClass = 'HOST_UNEXPECTED_EXIT') or (FailureClass = 'HOST_START_FAILED') or
      (FailureClass = 'HOST_TIMEOUT') or (FailureClass = 'HOST_OUTPUT_INVALID')) then
  begin
    if (HResult <> '-') or (Remaining <> '-') then
      Exit;
    Diagnostic := Stage + '/' + FailureClass;
    Result := True;
    Exit;
  end;
  if (FailureClass <> 'UNKNOWN') and (FailureClass <> 'ACCESS_DENIED') and
     (FailureClass <> 'IDENTITY') and (FailureClass <> 'COMMAND_UNAVAILABLE') and
     (FailureClass <> 'IO') and (not IsFinal or (FailureClass <> 'ARGUMENT')) then
    Exit;
  if not BeginTechnicalCode(HResult) or not BeginTechnicalCode(Remaining) then
    Exit;
  Diagnostic := Stage + '/' + FailureClass + ' HRESULT=' + HResult +
    ' WIN32=' + Remaining;
  Result := True;
end;

function CaptureProvisioning(
  const Filename, Arguments: String;
  IsFinal: Boolean;
  var Diagnostic: String
): Boolean;
var
  ExitCode: Integer;
  Output: TExecOutput;
begin
  Result := False;
  Diagnostic := 'CAPTURE_UNAVAILABLE';
  try
    if not ExecAndCaptureOutput(
      Filename, Arguments, '', SW_SHOWNORMAL, ewWaitUntilTerminated, ExitCode, Output
    ) then
    begin
      Diagnostic := 'PROCESS_NOT_STARTED WIN32=' + IntToStr(ExitCode);
      Exit;
    end;
    if Output.Error then
      Exit;
    if IsFinal and (GetArrayLength(Output.StdOut) <> 0) then
    begin
      Diagnostic := 'UNEXPECTED_STDOUT';
      Exit;
    end;
    if ExitCode = 0 then
    begin
      if GetArrayLength(Output.StdErr) <> 0 then
      begin
        Diagnostic := 'UNEXPECTED_STDERR';
        Exit;
      end;
      Diagnostic := '';
      Result := True;
      Exit;
    end;

    if (GetArrayLength(Output.StdErr) = 1) and (not IsFinal or (ExitCode = 1)) then
      if ValidateProvisioningDiagnostic(Output.StdErr[0], IsFinal, Diagnostic) then
        Exit;
    Diagnostic := 'DIAGNOSTIC_UNAVAILABLE EXIT_CODE=' + IntToStr(ExitCode);
  except
    Result := False;
    Diagnostic := 'CAPTURE_UNAVAILABLE';
  end;
end;

function CaptureBegin(const Filename, Arguments: String; var Diagnostic: String): Boolean;
begin
  Result := CaptureProvisioning(Filename, Arguments, False, Diagnostic);
end;

function FinalFailureMessage(const Diagnostic: String): String;
begin
  if (Pos('FINAL_', Diagnostic) = 1) and
     (Pos('FINAL_PUBLISH_IDLE/', Diagnostic) <> 1) and
     (Pos('FINAL_RELEASE/', Diagnostic) <> 1) then
    Result := 'A finalização falhou antes da publicação de IDLE. '
  else
    Result := 'A finalização falhou. O estado de publicação de IDLE é incerto. ';
  Result := Result + 'A instalação exige manutenção. Diagnóstico: ' + Diagnostic;
end;

function AcquireExclusiveMutex(const Name: String; var Handle: THandle): Boolean;
var
  LastError: LongWord;
  SecurityAttributes: TSecurityAttributes;
  SecurityDescriptor: LongWord;
  SecurityDescriptorSize: LongWord;
begin
  Result := False;
  if Handle <> 0 then
  begin
    Result := True;
    Exit;
  end;
  SecurityDescriptor := 0;
  SecurityDescriptorSize := 0;
  if not ConvertStringSecurityDescriptorToSecurityDescriptor(
    'D:P(A;;GA;;;SY)(A;;GA;;;BA)',
    1,
    SecurityDescriptor,
    SecurityDescriptorSize
  ) then
    Exit;
  SecurityAttributes.Length := SizeOf(SecurityAttributes);
  SecurityAttributes.SecurityDescriptor := SecurityDescriptor;
  SecurityAttributes.InheritHandle := 0;
  Handle := CreateMutex(
    SecurityAttributes,
    True,
    Name
  );
  LastError := GetLastError();
  LocalFree(SecurityDescriptor);
  if Handle = 0 then
    Exit;
  if LastError = ERROR_ALREADY_EXISTS then
  begin
    CloseHandle(Handle);
    Handle := 0;
    Exit;
  end;
  Result := True;
end;

procedure ReleaseExclusiveMutex(var Handle: THandle);
begin
  if Handle <> 0 then
  begin
    ReleaseMutex(Handle);
    CloseHandle(Handle);
    Handle := 0;
  end;
end;

function AcquireAdministrativeMutex(): Boolean;
begin
  Result := AcquireExclusiveMutex('{#AppMutexName}', AdministrativeMutex);
  if Result then
  begin
    Result := AcquireExclusiveMutex('{#CatalogMutexName}', CatalogMutex);
    if not Result then
      ReleaseExclusiveMutex(AdministrativeMutex);
  end;
end;

procedure ReleaseAdministrativeMutex();
begin
  ReleaseExclusiveMutex(CatalogMutex);
  ReleaseExclusiveMutex(AdministrativeMutex);
end;

function ValidInstallationId(const Id: String): Boolean;
var
  I: Integer;
  Key, Value: String;
begin
  Result := False;
  if Length(Id) <> 36 then Exit;
  for I := 1 to 36 do
    if (I = 9) or (I = 14) or (I = 19) or (I = 24) then
    begin
      if Id[I] <> '-' then Exit;
    end
    else if Pos(Id[I], '0123456789abcdef') = 0 then Exit;
  Key := 'SOFTWARE\Sistema-PDV\Installations\' + Id;
  if not RegQueryStringValue(HKLM64, Key, 'InstallationId', Value) or (Value <> Id) then Exit;
  if not RegQueryStringValue(HKLM64, Key, 'EnvironmentId', Value) or (Value <> '{#EnvironmentId}') then Exit;
  if not RegQueryStringValue(HKLM64, Key, 'ProductId', Value) or (Value <> '{#ProductId}') then Exit;
  if not RegQueryStringValue(HKLM64, Key, 'InstallRoot', Value) or (Value <> ExpandConstant('{app}')) then Exit;
  Result := True;
end;

function GetInstallationId(Param: String): String;
begin
  if not ValidInstallationId(InstallationId) then
    RaiseException('Identidade de desinstalação não comprovada.');
  Result := InstallationId;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  IdFile: String;
  IdContent: AnsiString;
  BeginDiagnostic: String;
  ExpectedDir: String;
begin
  Result := '';
  ExpectedDir := ExpandConstant('{autopf}\Sistema-PDV\{#EnvironmentDir}');
  if CompareText(ExpandConstant('{app}'), ExpectedDir) <> 0 then
  begin
    Result := 'O diretório comercial é fixo e não pode ser redirecionado.';
    Exit;
  end;
  if ProvisioningStarted then
    Exit;

  ExtractTemporaryFile('provision_installation.ps1');
  if not RunHelper('preflight', '', False, ResultCode) then
  begin
    Result := 'A pré-validação recusou a instalação inicial. ' +
      'Nenhum dado existente será sobrescrito.';
    Exit;
  end;

  if not AcquireAdministrativeMutex() then
  begin
    Result := 'O ambiente ficou ocupado antes do provisionamento. ' +
      'Feche o Sistema-PDV e tente novamente.';
    Exit;
  end;

  IdFile := ExpandConstant('{tmp}\installation-id.txt');
  if not CaptureBegin(
    PowerShellPath(),
    CommonHelperArguments('begin', False) +
      ' -InstallationIdFile ' + QuoteArgument(IdFile) + ' -MutexOwnedByInstaller',
    BeginDiagnostic
  ) then
  begin
    Result := 'O provisionamento administrativo falhou. A instalação ' +
      'permanece bloqueada para manutenção. Diagnóstico: ' + BeginDiagnostic;
    Log('T60 begin: ' + BeginDiagnostic);
    Exit;
  end;
  if not LoadStringFromFile(IdFile, IdContent) then
  begin
    Result := 'O GUID da instalação não pôde ser recuperado.';
    Exit;
  end;
  InstallationId := Trim(String(IdContent));
  if not ValidInstallationId(InstallationId) then
  begin
    Result := 'A identidade publicada não corresponde à instalação.';
    Exit;
  end;
  ProvisioningStarted := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Diagnostic: String;
begin
  if CurStep = ssPostInstall then
  begin
    ReleaseAdministrativeMutex();
    if not CaptureProvisioning(
      PowerShellPath(),
      CommonHelperArguments('finalize', False) +
        ' -InstallationId ' + QuoteArgument(InstallationId),
      True, Diagnostic
    ) then
    begin
      Log('T60 finalize: ' + Diagnostic);
      RaiseException(FinalFailureMessage(Diagnostic));
    end;
  end;
end;

procedure DeinitializeSetup();
begin
  ReleaseAdministrativeMutex();
end;

function InitializeUninstall(): Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  if not FileExists(HelperPath(True)) then
  begin
    MsgBox(
      'O componente de validação da desinstalação está ausente. ' +
      'A remoção foi bloqueada.',
      mbError,
      MB_OK
    );
    Exit;
  end;
  if not AcquireAdministrativeMutex() then
  begin
    MsgBox(
      'O Sistema-PDV deste ambiente está em execução. Feche-o antes de ' +
      'desinstalar.',
      mbError,
      MB_OK
    );
    Exit;
  end;
  if not RunHelper(
    'check-running',
    '-MutexOwnedByInstaller',
    True,
    ResultCode
  ) then
  begin
    ReleaseAdministrativeMutex();
    MsgBox(
      'Feche o Sistema-PDV deste ambiente antes de desinstalar. ' +
      'Nenhum processo será encerrado à força.',
      mbError,
      MB_OK
    );
    Exit;
  end;
  Result := True;
end;

procedure DeinitializeUninstall();
begin
  ReleaseAdministrativeMutex();
end;
