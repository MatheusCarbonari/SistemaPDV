[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("preflight", "begin", "finalize", "check-running", "check-host", "provision-diagnostic")]
    [string]$Mode,
    [Parameter(Mandatory = $true)]
    [ValidateSet("PRODUCAO", "HOMOLOGACAO")]
    [string]$Environment,
    [Parameter(Mandatory = $true)]
    [string]$EnvironmentId,
    [Parameter(Mandatory = $true)]
    [string]$InstallRoot,
    [Parameter(Mandatory = $true)]
    [string]$ExecutablePath,
    [Parameter(Mandatory = $true)]
    [string]$ProgramDataRoot,
    [Parameter(Mandatory = $true)]
    [string]$AppId,
    [Parameter(Mandatory = $true)]
    [string]$VersionId,
    [Parameter(Mandatory = $true)]
    [string]$ApplicationVersion,
    [Parameter(Mandatory = $true)]
    [string]$BuildId,
    [Parameter(Mandatory = $true)]
    [string]$PackageId,
    [Parameter(Mandatory = $true)]
    [string]$IntegritySha256,
    [string]$HostIntegritySha256,
    [string]$GraphicTrustIntegritySha256,
    [string]$InstallationId,
    [string]$InstallationIdFile,
    [switch]$MutexOwnedByInstaller
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 3.0

$ProductId = "62d747d5-49e6-47f8-9371-a8377c5857e2"
$ProductionId = "58450fc4-001f-4ce0-b8d2-26c86f436322"
$HomologationId = "296d11ce-5363-45c1-8254-838b393b70e0"
$OperatorsGroup = "Sistema-PDV-Operadores"
$RegistryBase = "SOFTWARE\Sistema-PDV\Installations"
$Utf8NoBom = [Text.UTF8Encoding]::new($false)

function Assert-ContractArguments {
    $expected = if ($Environment -eq "PRODUCAO") {
        $ProductionId
    }
    else {
        $HomologationId
    }
    if ($EnvironmentId -ne $expected) {
        throw "O identificador do ambiente não corresponde ao contrato T60-B."
    }
    foreach ($path in @($InstallRoot, $ExecutablePath, $ProgramDataRoot)) {
        if ($path -notmatch '^(?:[A-Za-z]:\\|\\\\[^\\]+\\[^\\]+\\)') {
            throw "Os caminhos administrativos devem ser absolutos."
        }
    }
    foreach ($identifier in @($ApplicationVersion, $BuildId, $PackageId)) {
        if ($identifier -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$') {
            throw "O layout versionado contém um identificador inválido."
        }
    }
    if ($VersionId -cnotmatch '\Av1-[a-z2-7]{5,204}\z') {
        throw "O identificador codificado da versão é inválido."
    }
    if ($IntegritySha256 -notmatch '^[0-9a-f]{64}$') {
        throw "A referência de integridade do payload é inválida."
    }
}

function Open-LocalMachine64([bool]$writable) {
    return [Microsoft.Win32.RegistryKey]::OpenBaseKey(
        [Microsoft.Win32.RegistryHive]::LocalMachine,
        [Microsoft.Win32.RegistryView]::Registry64
    )
}

function Get-RegistryText($key, [string]$name) {
    $value = $key.GetValue(
        $name,
        $null,
        [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
    )
    if ($null -eq $value -or $value -isnot [string] -or $value.Length -eq 0) {
        throw "O registro administrativo existente está parcialmente provisionado."
    }
    return $value
}

function Initialize-RegistryAnchorApi {
    if ("SistemaPdv.RegistryAnchor" -as [type]) { return }
    Add-Type -ErrorAction Stop -TypeDefinition @"
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

namespace SistemaPdv {
    public static class RegistryAnchor {
        [StructLayout(LayoutKind.Sequential)]
        struct SecurityAttributes {
            public int Length;
            public IntPtr Descriptor;
            public int Inherit;
        }

        [DllImport("advapi32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
        static extern int RegCreateKeyExW(SafeRegistryHandle parent, string name, int reserved,
            string cls, int options, int access, ref SecurityAttributes security,
            out SafeRegistryHandle key, out int disposition);

        [DllImport("advapi32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
        static extern int RegOpenKeyExW(SafeRegistryHandle parent, string name, int options,
            int access, out SafeRegistryHandle key);

        [DllImport("advapi32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
        static extern int RegQueryValueExW(SafeRegistryHandle key, string name, IntPtr reserved,
            out int type, IntPtr data, ref int size);

        static void CheckName(string name) {
            if (String.IsNullOrEmpty(name) || name.IndexOfAny(new char[]{'\\','/','\0'}) >= 0)
                throw new ArgumentException();
        }

        public static RegistryKey Open(RegistryKey parent, string name) {
            CheckName(name);
            SafeRegistryHandle handle;
            // REG_OPTION_OPEN_LINK, KEY_READ | KEY_WOW64_64KEY
            int rc = RegOpenKeyExW(parent.Handle, name, 8, 0x20119, out handle);
            if (rc == 2) return null;
            if (rc != 0) throw new Win32Exception(rc);
            try {
                int type, size = 0;
                rc = RegQueryValueExW(handle, "SymbolicLinkValue", IntPtr.Zero, out type, IntPtr.Zero, ref size);
                if (rc != 2) throw new InvalidOperationException();
                return RegistryKey.FromHandle(handle, RegistryView.Registry64);
            } catch { handle.Dispose(); throw; }
        }

        public static RegistryKey Create(RegistryKey parent, string name, byte[] descriptor,
                                         bool leaf, out bool created) {
            CheckName(name);
            GCHandle pin = GCHandle.Alloc(descriptor, GCHandleType.Pinned);
            try {
                var sa = new SecurityAttributes {
                    Length = Marshal.SizeOf(typeof(SecurityAttributes)),
                    Descriptor = pin.AddrOfPinnedObject()
                };
                SafeRegistryHandle handle;
                int disposition;
                int rc = RegCreateKeyExW(parent.Handle, name, 0, null, 0,
                    0x20119 | (leaf ? 2 : 4), ref sa, out handle, out disposition);
                if (rc != 0) throw new Win32Exception(rc);
                created = disposition == 1;
                if (!created) {
                    handle.Dispose();
                    if (disposition != 2 || leaf) throw new InvalidOperationException();
                    return Open(parent, name);
                }
                return RegistryKey.FromHandle(handle, RegistryView.Registry64);
            } finally { pin.Free(); }
        }
    }
}
"@
}

function New-RegistryAnchorSecurity($operatorsSid) {
    $acl = [Security.AccessControl.RegistrySecurity]::new()
    $acl.SetOwner([Security.Principal.SecurityIdentifier]::new("S-1-5-32-544"))
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in "S-1-5-18", "S-1-5-32-544") {
        $acl.AddAccessRule([Security.AccessControl.RegistryAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($sid), "FullControl", "Allow"))
    }
    if ($null -ne $operatorsSid) {
        $acl.AddAccessRule([Security.AccessControl.RegistryAccessRule]::new($operatorsSid, "ReadKey", "Allow"))
    }
    return $acl
}

function Assert-RegistryAnchorContract($key, $operatorsSid, [bool]$created) {
    if ($null -eq $key) { throw "Missing registry anchor." }
    $acl = $key.GetAccessControl()
    Assert-HostRegistryAcl $acl
    $read = [int][Security.AccessControl.RegistryRights]::ReadKey
    $readers = @("S-1-1-0", "S-1-5-11")
    if ($null -ne $operatorsSid) { $readers += $operatorsSid.Value }
    $granted = 0
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        $sid = $rule.IdentityReference.Value
        $rights = [int]$rule.RegistryRights
        # Same write policy as the host, including inherit-only grants.
        if ($rule.AccessControlType -eq "Allow" -and $sid -notin @("S-1-5-18", "S-1-5-32-544") -and
            ($rights -band 0x500D0026) -ne 0) { throw "Unsafe registry grant." }
        if (($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0) { continue }
        if ($null -ne $operatorsSid -and $rule.AccessControlType -eq "Deny" -and ($rights -band $read)) {
            throw "Registry read denied."
        }
        if ($sid -in $readers -and $rule.AccessControlType -eq "Allow") { $granted = $granted -bor $rights }
    }
    if ($null -ne $operatorsSid -and ($granted -band $read) -ne $read) { throw "Registry read unavailable." }
    if ($created) {
        $expected = New-RegistryAnchorSecurity $operatorsSid
        if (-not $acl.AreAccessRulesProtected -or
            $acl.GetSecurityDescriptorSddlForm("Owner,Access") -cne $expected.GetSecurityDescriptorSddlForm("Owner,Access")) {
            throw "New registry security diverged."
        }
    }
}

function Open-RegistryAnchor($parent, $name, $operatorsSid, [bool]$create, [bool]$leaf) {
    $key = [SistemaPdv.RegistryAnchor]::Open($parent, $name)
    $created = $false
    try {
        if ($null -ne $key -and $create -and $leaf) { throw "Installation ID collision." }
        if ($null -eq $key) {
            if (-not $create) { return $null }
            $security = New-RegistryAnchorSecurity $operatorsSid
            $key = [SistemaPdv.RegistryAnchor]::Create(
                $parent, $name, $security.GetSecurityDescriptorBinaryForm(), $leaf, [ref]$created)
        }
        Assert-RegistryAnchorContract $key $operatorsSid $created
        return $key
    }
    catch {
        if ($null -ne $key) { $key.Dispose() }
        throw
    }
}

function Publish-InstallationRegistryIdentity($catalog, $newId, $operatorsSid) {
    if ($HostIntegritySha256 -cnotmatch '\A[0-9a-f]{64}\z' -or
        [guid]::ParseExact($newId, "D").ToString("D") -cne $newId) { throw "Invalid identity." }
    $values = [ordered]@{
        ProductId = $ProductId
        Environment = $Environment
        EnvironmentId = $EnvironmentId
        InstallationId = $newId
        InstallRoot = [IO.Path]::GetFullPath($InstallRoot)
        ExecutablePath = [IO.Path]::GetFullPath($ExecutablePath)
        HostIntegritySha256 = $HostIntegritySha256
    }
    $key = Open-RegistryAnchor $catalog $newId $operatorsSid $true $true
    try {
        foreach ($item in $values.GetEnumerator()) {
            $key.SetValue($item.Key, $item.Value, [Microsoft.Win32.RegistryValueKind]::String)
        }
        $key.Flush()
    } finally { $key.Dispose() }
    $check = [SistemaPdv.RegistryAnchor]::Open($catalog, $newId)
    try {
        Assert-RegistryAnchorContract $check $operatorsSid $true
        foreach ($item in $values.GetEnumerator()) {
            if ((Get-RegistryText $check $item.Key) -cne $item.Value -or
                $check.GetValueKind($item.Key) -ne "String") { throw "Registry readback failed." }
        }
    } finally { if ($null -ne $check) { $check.Dispose() } }
}

function Assert-NoExistingRegistry {
    Initialize-RegistryAnchorApi
    $hklm = Open-LocalMachine64 $false
    try {
        $software = $hklm.OpenSubKey("SOFTWARE", $false)
        try { Invoke-InstallationCatalog $software $null $null }
        finally { $software.Dispose() }

        $uninstallPath = (
            "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\" +
            $AppId + "_is1"
        )
        $uninstallKey = $hklm.OpenSubKey($uninstallPath, $false)
        if ($null -ne $uninstallKey) {
            $uninstallKey.Dispose()
            throw "O Windows já registra este ambiente como instalado."
        }
    }
    finally {
        $hklm.Dispose()
    }
}

function Invoke-InstallationCatalog($software, $newId, $operatorsSid) {
    $create = $null -ne $newId
    $productKey = Open-RegistryAnchor $software "Sistema-PDV" $null $create $false
    if ($null -eq $productKey) { if ($create) { throw "Product missing." }; return }
    try {
        $base = Open-RegistryAnchor $productKey "Installations" $operatorsSid $create $false
        if ($null -eq $base) { if ($create) { throw "Catalog missing." }; return }
        try {
            $seenOther = $false
            foreach ($name in $base.GetSubKeyNames()) {
                $key = Open-RegistryAnchor $base $name $null $false $true
                try {
                    $product = Get-RegistryText $key "ProductId"
                    $environmentFound = Get-RegistryText $key "Environment"
                    $environmentIdFound = Get-RegistryText $key "EnvironmentId"
                    $installationFound = Get-RegistryText $key "InstallationId"
                    $null = Get-RegistryText $key "InstallRoot"
                    $null = Get-RegistryText $key "ExecutablePath"
                    $expectedOther = if ($environmentFound -eq "PRODUCAO") {
                        $ProductionId
                    }
                    elseif ($environmentFound -eq "HOMOLOGACAO") {
                        $HomologationId
                    }
                    else {
                        throw "Existe um registro administrativo de ambiente desconhecido."
                    }
                    if (
                        $name -cne $installationFound -or
                        $key.GetValueKind("HostIntegritySha256") -ne "String" -or
                        (Get-RegistryText $key "HostIntegritySha256") -cnotmatch '\A[0-9a-f]{64}\z' -or
                        $product -ne $ProductId -or
                        $environmentIdFound -ne $expectedOther -or
                        ([guid]::ParseExact($installationFound, "D").ToString("D") -ne
                            $installationFound)
                    ) {
                        throw "Existe um registro administrativo divergente."
                    }
                    if ($environmentFound -eq $Environment -or $seenOther) {
                        throw "Já existe uma instalação registrada para este ambiente."
                    }
                }
                finally {
                    if ($null -ne $key) { $key.Dispose() }
                }
                $seenOther = $true
            }
            if ($create) {
                $script:BeginStage = "REGISTRY_IDENTITY"
                Publish-InstallationRegistryIdentity $base $newId $operatorsSid
                $base.Flush()
                $productKey.Flush()
            }
        } finally { $base.Dispose() }
    } finally { $productKey.Dispose() }
}

function Publish-InstallationAnchors($newId, $operatorsSid) {
    # Retain the named object even if Setup exits during the publication.
    $guard = [Threading.Mutex]::OpenExisting("Global\Sistema-PDV-$ProductId-InstallationCatalog")
    try {
        $hklm = Open-LocalMachine64 $true
        try {
            $software = $hklm.OpenSubKey("SOFTWARE", $false)
            try { Invoke-InstallationCatalog $software $newId $operatorsSid }
            finally { $software.Dispose() }
        } finally { $hklm.Dispose() }
    } finally { $guard.Dispose() }
}

function Assert-NoProcessRunning {
    try {
        $processes = Get-CimInstance Win32_Process -Filter "Name='Sistema-PDV.exe'"
    }
    catch {
        throw "Não foi possível verificar os processos do Sistema-PDV."
    }
    foreach ($process in $processes) {
        $processPath = if ($process.ExecutablePath) {
            [IO.Path]::GetFullPath($process.ExecutablePath)
        }
        else {
            $null
        }
        $versionsPrefix = (
            [IO.Path]::GetFullPath((Join-Path $InstallRoot "versions"))
        ).TrimEnd('\') + '\'
        if (
            $processPath -and
            (
                [string]::Equals(
                    $processPath,
                    [IO.Path]::GetFullPath($ExecutablePath),
                    [StringComparison]::OrdinalIgnoreCase
                ) -or
                $processPath.StartsWith(
                    $versionsPrefix,
                    [StringComparison]::OrdinalIgnoreCase
                )
            )
        ) {
            throw "O executável desta instalação ainda está em execução."
        }
    }
}

function Assert-NotRunning {
    if (-not $MutexOwnedByInstaller) {
        $mutexName = "Global\Sistema-PDV-$ProductId-$EnvironmentId"
        $mutex = $null
        try {
            $mutex = [Threading.Mutex]::OpenExisting($mutexName)
        }
        catch [Threading.WaitHandleCannotBeOpenedException] {
            $mutex = $null
        }
        catch {
            throw "Não foi possível validar o mutex do ambiente com segurança."
        }
        if ($null -ne $mutex) {
            $mutex.Dispose()
            throw "O Sistema-PDV deste ambiente está em execução."
        }
    }
    Assert-NoProcessRunning
}

function Assert-NewInstallation {
    Assert-NoExistingRegistry
    Assert-NotRunning
    if (Test-Path -LiteralPath $InstallRoot) {
        throw "O diretório comercial do aplicativo já existe."
    }
    if (Test-Path -LiteralPath $ProgramDataRoot) {
        throw "O diretório comercial de dados já existe e exige manutenção."
    }
}

function Open-OperatorsGroup {
    $group = [ADSI]("WinNT://{0}/{1},group" -f [Environment]::MachineName, $OperatorsGroup)
    try {
        $native = $group.psbase.get_NativeObject()
    }
    catch {
        # Only NERR_GroupNotFound from this exact local group bind means absence.
        $cause = $_.Exception.GetBaseException()
        if ($cause -is [Runtime.InteropServices.COMException] -and $cause.HResult -eq 0x800708AC) {
            return $null
        }
        throw
    }
    if ($null -eq $native) { throw "Invalid local group binding." }
    return $group
}

function Assert-OperatorsAdministrator {
    $current = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $current.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw [UnauthorizedAccessException]::new()
    }
}

function New-OperatorsGroup {
    $computer = [ADSI]("WinNT://{0},computer" -f [Environment]::MachineName)
    return $computer.Create("group", $OperatorsGroup)
}

function Resolve-OperatorsSid {
    return [Security.Principal.NTAccount]::new(
        [Environment]::MachineName,
        $OperatorsGroup
    ).Translate([Security.Principal.SecurityIdentifier])
}

function Read-OperatorsAttribute($group, [string]$attribute) {
    return ,$group.psbase.InvokeGet($attribute)
}

function Get-OperatorsSid([bool]$create) {
    $script:BeginStage = "OPERATORS_LOOKUP"
    $group = Open-OperatorsGroup
    if ($null -eq $group) {
        if (-not $create) { throw "Local operators group unavailable." }
        $script:BeginStage = "OPERATORS_CREATE"
        Assert-OperatorsAdministrator
        $group = New-OperatorsGroup
        $script:BeginStage = "OPERATORS_COMMIT"
        $null = $group.SetInfo()
        $script:BeginStage = "OPERATORS_DESCRIPTION"
        $description = "Contas autorizadas a operar o Sistema-PDV"
        $null = $group.Put("Description", $description)
        $null = $group.SetInfo()
        $script:BeginStage = "OPERATORS_VERIFY"
        $group = Open-OperatorsGroup
        if ($null -eq $group -or (Read-OperatorsAttribute $group "Description") -cne $description) {
            throw "Local group verification failed."
        }
    }
    $script:BeginStage = "OPERATORS_VERIFY"
    $sid = [Security.Principal.SecurityIdentifier]::new((Read-OperatorsAttribute $group "objectSID"), 0)
    $script:BeginStage = "OPERATORS_TRANSLATE"
    $translated = Resolve-OperatorsSid
    if (-not $sid.Equals($translated)) {
        throw [Security.Principal.IdentityNotMappedException]::new()
    }
    return $sid
}

function New-AccessRule(
    [Security.Principal.IdentityReference]$identity,
    [Security.AccessControl.FileSystemRights]$rights
) {
    return [Security.AccessControl.FileSystemAccessRule]::new(
        $identity,
        $rights,
        (
            [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor
            [Security.AccessControl.InheritanceFlags]::ObjectInherit
        ),
        [Security.AccessControl.PropagationFlags]::None,
        [Security.AccessControl.AccessControlType]::Allow
    )
}

function Set-DirectoryContract(
    [string]$path,
    [Security.Principal.SecurityIdentifier]$operatorsSid,
    [Security.AccessControl.FileSystemRights]$operatorRights
) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $systemSid = [Security.Principal.SecurityIdentifier]::new("S-1-5-18")
    $adminsSid = [Security.Principal.SecurityIdentifier]::new("S-1-5-32-544")
    $acl.AddAccessRule((New-AccessRule $systemSid "FullControl"))
    $acl.AddAccessRule((New-AccessRule $adminsSid "FullControl"))
    $acl.AddAccessRule((New-AccessRule $operatorsSid $operatorRights))
    Set-Acl -LiteralPath $path -AclObject $acl
}

function Assert-DirectoryContract(
    [string]$path,
    [Security.Principal.SecurityIdentifier]$operatorsSid,
    [Security.AccessControl.FileSystemRights]$requiredRights,
    [bool]$allowOperatorWrite
) {
    $acl = Get-Acl -LiteralPath $path
    if (-not $acl.AreAccessRulesProtected) {
        throw "A ACL obrigatória não está protegida em $path."
    }
    $operatorRule = $false
    $systemRule = $false
    $administratorsRule = $false
    $writeMask = (
        [Security.AccessControl.FileSystemRights]::WriteData -bor
        [Security.AccessControl.FileSystemRights]::AppendData -bor
        [Security.AccessControl.FileSystemRights]::WriteAttributes -bor
        [Security.AccessControl.FileSystemRights]::WriteExtendedAttributes -bor
        [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
        [Security.AccessControl.FileSystemRights]::Delete -bor
        [Security.AccessControl.FileSystemRights]::ChangePermissions -bor
        [Security.AccessControl.FileSystemRights]::TakeOwnership
    )
    $operatorForbiddenMask = (
        [Security.AccessControl.FileSystemRights]::ChangePermissions -bor
        [Security.AccessControl.FileSystemRights]::TakeOwnership
    )
    foreach ($rule in $acl.Access) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if (
            $rule.AccessControlType -eq
                [Security.AccessControl.AccessControlType]::Allow -and
            $sid -eq $operatorsSid.Value -and
            (($rule.FileSystemRights -band $requiredRights) -eq $requiredRights)
        ) {
            $operatorRule = $true
            if (
                -not $allowOperatorWrite -and
                (($rule.FileSystemRights -band $writeMask) -ne 0)
            ) {
                throw "Operadores receberam escrita administrativa indevida."
            }
        }
        if (
            $rule.AccessControlType -eq
                [Security.AccessControl.AccessControlType]::Allow -and
            $sid -eq "S-1-5-18" -and
            (($rule.FileSystemRights -band
                [Security.AccessControl.FileSystemRights]::FullControl) -eq
                [Security.AccessControl.FileSystemRights]::FullControl)
        ) {
            $systemRule = $true
        }
        if (
            $rule.AccessControlType -eq
                [Security.AccessControl.AccessControlType]::Allow -and
            $sid -eq "S-1-5-32-544" -and
            (($rule.FileSystemRights -band
                [Security.AccessControl.FileSystemRights]::FullControl) -eq
                [Security.AccessControl.FileSystemRights]::FullControl)
        ) {
            $administratorsRule = $true
        }
        if (
            $rule.AccessControlType -eq
                [Security.AccessControl.AccessControlType]::Allow -and
            (($rule.FileSystemRights -band $writeMask) -ne 0) -and
            $sid -ne "S-1-5-18" -and
            $sid -ne "S-1-5-32-544" -and
            ($sid -ne $operatorsSid.Value -or -not $allowOperatorWrite)
        ) {
            throw "Uma identidade não autorizada recebeu escrita em $path."
        }
        if (
            $rule.AccessControlType -eq
                [Security.AccessControl.AccessControlType]::Allow -and
            $sid -eq $operatorsSid.Value -and
            (($rule.FileSystemRights -band $operatorForbiddenMask) -ne 0)
        ) {
            throw "Operadores receberam controle administrativo em $path."
        }
    }
    if (-not $operatorRule) {
        throw "A ACL obrigatória dos operadores não foi comprovada em $path."
    }
    if (-not $systemRule -or -not $administratorsRule) {
        throw "A ACL administrativa obrigatória não foi comprovada em $path."
    }
}

function Write-NewUtf8Json([string]$path, $document) {
    $temporary = "$path.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        [IO.File]::WriteAllText(
            $temporary,
            ($document | ConvertTo-Json -Compress),
            $Utf8NoBom
        )
        [IO.File]::Move($temporary, $path)
    }
    finally {
        Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
    }
}

function Replace-Utf8Json([string]$path, $document) {
    $temporary = "$path.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        [IO.File]::WriteAllText(
            $temporary,
            ($document | ConvertTo-Json -Compress),
            $Utf8NoBom
        )
        [IO.File]::Replace($temporary, $path, [System.Management.Automation.Language.NullString]::Value)
    }
    finally {
        Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
    }
}

function Write-NewCanonicalJson([string]$path, $document) {
    $temporary = "$path.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        $content = ($document | ConvertTo-Json -Compress -Depth 8) + "`n"
        [IO.File]::WriteAllText($temporary, $content, $Utf8NoBom)
        [IO.File]::Move($temporary, $path)
    }
    finally {
        Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
    }
}

function Assert-RegularEntry([string]$path, [bool]$directory) {
    $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
    if ([bool]$item.PSIsContainer -ne $directory) {
        throw "O layout contém uma entrada de tipo inesperado."
    }
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "O layout contém link ou redirecionamento não permitido."
    }
    return $item
}

function Initialize-PayloadFileReader {
    if ("SistemaPdv.Provisioning.PayloadFileReader" -as [type]) {
        return
    }
    Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using FILETIME = System.Runtime.InteropServices.ComTypes.FILETIME;

namespace SistemaPdv.Provisioning
{
    public static class PayloadFileReader
    {
        private const uint GenericRead = 0x80000000;
        private const uint OpenExisting = 3;
        private const uint OpenReparsePoint = 0x00200000;

        [StructLayout(LayoutKind.Sequential)]
        private struct FileInformation
        {
            public FileAttributes Attributes;
            public FILETIME CreationTime;
            public FILETIME LastAccessTime;
            public FILETIME LastWriteTime;
            public uint VolumeSerialNumber;
            public uint FileSizeHigh;
            public uint FileSizeLow;
            public uint NumberOfLinks;
            public uint FileIndexHigh;
            public uint FileIndexLow;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true,
            SetLastError = true)]
        private static extern SafeFileHandle CreateFileW(string path, uint access,
            FileShare share, IntPtr securityAttributes, uint disposition,
            uint flags, IntPtr template);

        [DllImport("kernel32.dll", ExactSpelling = true, SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GetFileInformationByHandle(SafeFileHandle handle,
            out FileInformation information);

        [DllImport("userenv.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int DeriveAppContainerSidFromAppContainerName(string name, out IntPtr sid);

        [DllImport("userenv.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int CreateAppContainerProfile(string name, string display, string description,
            IntPtr capabilities, uint count, out IntPtr sid);

        [DllImport("userenv.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int DeleteAppContainerProfile(string name);

        [DllImport("advapi32.dll", ExactSpelling = true)]
        private static extern IntPtr FreeSid(IntPtr sid);

        public static string ProbeDiagnosticSid(string installation)
        {
            string normalized = Guid.ParseExact(installation, "D").ToString("D");
            if (normalized != installation) throw new IOException("Identidade da instalacao invalida.");
            string name = "SistemaPDV.Diagnostico." + installation;
            IntPtr derived;
            int result = DeriveAppContainerSidFromAppContainerName(name, out derived);
            if (result != 0) throw new COMException("SID do AppContainer nao derivado.", result);
            string expected;
            try { expected = new System.Security.Principal.SecurityIdentifier(derived).Value; }
            finally { FreeSid(derived); }

            IntPtr instance;
            result = CreateAppContainerProfile(name, name, "Sondagem de provisionamento T60", IntPtr.Zero, 0, out instance);
            if (result != 0) throw new COMException("Perfil preexistente ou criacao do AppContainer recusada.", result);
            try
            {
                if (new System.Security.Principal.SecurityIdentifier(instance).Value != expected)
                    throw new IOException("SID criado diverge do SID derivado.");
            }
            finally
            {
                FreeSid(instance);
                result = DeleteAppContainerProfile(name);
                if (result != 0) throw new COMException("Remocao do perfil de sondagem falhou.", result);
            }
            return expected;
        }

        public static FileStream OpenSingleLinkFile(string path)
        {
            SafeFileHandle handle = CreateFileW(path, GenericRead, FileShare.Read,
                IntPtr.Zero, OpenExisting, OpenReparsePoint, IntPtr.Zero);
            try
            {
                FileInformation information;
                if (handle.IsInvalid || !GetFileInformationByHandle(handle, out information))
                    throw new Win32Exception(Marshal.GetLastWin32Error());

                const FileAttributes incompatible = FileAttributes.Directory |
                    FileAttributes.ReparsePoint | FileAttributes.Device;
                if ((information.Attributes & incompatible) != 0)
                    throw new IOException("Tipo de arquivo incompativel no payload.");
                if (information.NumberOfLinks != 1)
                    throw new IOException("O arquivo do payload deve ter exatamente um vinculo fisico.");

                return new FileStream(handle, FileAccess.Read);
            }
            catch
            {
                handle.Dispose();
                throw;
            }
        }
    }
}
'@
}

function Assert-PayloadIntegrity {
    $versions = Join-Path $InstallRoot "versions"
    $payload = Join-Path $versions $VersionId
    $maintenance = Join-Path $InstallRoot "maintenance"
    $integrityDirectory = Join-Path $maintenance "integrity"
    $integrityPath = Join-Path $integrityDirectory "$VersionId.json"
    $null = Assert-RegularEntry $InstallRoot $true
    $null = Assert-RegularEntry $versions $true
    $null = Assert-RegularEntry $payload $true
    $null = Assert-RegularEntry $maintenance $true
    $null = Assert-RegularEntry $integrityDirectory $true
    $null = Assert-RegularEntry $integrityPath $false
    $document = Read-AuthenticatedInventory $integrityPath $IntegritySha256
    $properties = @($document.PSObject.Properties.Name | Sort-Object)
    $expectedProperties = @(
        "application_version", "build_id", "contract_version", "files", "package_id",
        "product_id", "version_id"
    )
    if (
        (Compare-Object $properties $expectedProperties) -or
        $document.contract_version -ne 1 -or
        $document.product_id -ne $ProductId -or
        $document.version_id -cne $VersionId -or
        $document.application_version -cne $ApplicationVersion -or
        $document.build_id -cne $BuildId -or
        $document.package_id -cne $PackageId -or
        -not $document.files
    ) {
        throw "O contrato de integridade do payload é divergente."
    }
    Assert-InventoryTree $payload $document.files "Sistema-PDV.exe"
}

function Read-AuthenticatedInventory([string]$path, [string]$pin) {
    if ($pin -cnotmatch '\A[0-9a-f]{64}\z' -or $pin -eq ('0' * 64)) {
        throw "A referência autenticada de integridade está ausente ou é inválida."
    }
    Initialize-PayloadFileReader
    $inventoryStream = [SistemaPdv.Provisioning.PayloadFileReader]::OpenSingleLinkFile(
        $path
    )
    try {
        if ($inventoryStream.Length -gt 8MB) { throw "O inventário excede o limite." }
        $observedIntegrity = (
            Get-FileHash -InputStream $inventoryStream -Algorithm SHA256 -ErrorAction Stop
        ).Hash.ToLowerInvariant()
        if ($observedIntegrity -cne $pin) {
            throw "A referência protegida de integridade diverge do pin autenticado."
        }
        $inventoryStream.Position = 0
        $reader = [IO.StreamReader]::new($inventoryStream)
        try {
            $document = ConvertFrom-Json -InputObject ($reader.ReadToEnd()) -ErrorAction Stop
        }
        finally {
            $reader.Dispose()
        }
    }
    finally {
        $inventoryStream.Dispose()
    }
    return $document
}

function Assert-InventoryTree([string]$root, $files, [string]$executavel, [string[]]$sideEntries = @()) {
    $declared = @{}
    $expectedDirectories = @{}
    foreach ($file in $files) {
        $fileProperties = @($file.PSObject.Properties.Name | Sort-Object)
        if (
            $declared.Count -ge 20000 -or
            ($file.size -isnot [int] -and $file.size -isnot [long]) -or $file.size -lt 0 -or
            (Compare-Object $fileProperties @("path", "sha256", "size")) -or
            $file.path -cnotmatch '^[^:\\]+(?:/[^:\\]+)*$' -or
            $file.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
            $declared.ContainsKey($file.path.ToLowerInvariant())
        ) {
            throw "O inventário do payload é estruturalmente inválido."
        }
        $parts = $file.path.Split('/')
        if ($parts -contains "" -or $parts -contains "." -or $parts -contains "..") {
            throw "O inventário do payload contém caminho incompatível."
        }
        $directory = ""
        for ($index = 0; $index -lt ($parts.Length - 1); $index++) {
            if ($directory) { $directory += "/" }
            $directory += $parts[$index]
            if (
                $expectedDirectories.ContainsKey($directory) -and
                $expectedDirectories[$directory] -cne $directory
            ) {
                throw "O inventário do payload contém diretórios ambíguos."
            }
            $expectedDirectories[$directory] = $directory
        }
        $declared[$file.path.ToLowerInvariant()] = $file
    }
    $observed = @{}
    $rootPrefix = [IO.Path]::GetFullPath($root).TrimEnd('\') + '\'
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($root)
    while ($pending.Count -gt 0) {
        $directory = $pending.Pop()
        $null = Assert-RegularEntry $directory $true
        foreach ($entry in Get-ChildItem -LiteralPath $directory -Force -ErrorAction Stop) {
            $fullName = [IO.Path]::GetFullPath($entry.FullName)
            if (-not $fullName.StartsWith(
                $rootPrefix,
                [StringComparison]::OrdinalIgnoreCase
            )) {
                throw "O payload contém caminho fora da versão instalada."
            }
            $entry = Assert-RegularEntry $fullName $entry.PSIsContainer
            $relative = $fullName.Substring($rootPrefix.Length).Replace('\', '/')
            if ($relative -cin $sideEntries) {
                if ($relative -ceq 'integrity' -and -not $entry.PSIsContainer) { throw "Diretório de inventários inválido." }
                if ($relative -cne 'integrity' -and $entry.PSIsContainer) { throw "Inventário do host inválido." }
                continue
            }
            if ($entry.PSIsContainer) {
                if ($expectedDirectories[$relative] -cne $relative) {
                    throw "O payload contém diretório inesperado ou incompatível."
                }
                $expectedDirectories.Remove($relative)
                $pending.Push($fullName)
                continue
            }
            $key = $relative.ToLowerInvariant()
            if (
                $observed.ContainsKey($key) -or
                -not $declared.ContainsKey($key) -or
                $declared[$key].path -cne $relative
            ) {
                throw "O payload contém arquivo inesperado ou incompatível."
            }
            $expected = $declared[$key]
            $stream = [SistemaPdv.Provisioning.PayloadFileReader]::OpenSingleLinkFile($fullName)
            try {
                $hash = (
                    Get-FileHash -InputStream $stream -Algorithm SHA256 -ErrorAction Stop
                ).Hash.ToLowerInvariant()
                if ($stream.Length -ne [long]$expected.size -or $hash -cne $expected.sha256) {
                    throw "O payload diverge do inventário protegido."
                }
            }
            finally {
                $stream.Dispose()
            }
            $observed[$key] = $true
        }
    }
    if ($declared.Count -ne $observed.Count -or $expectedDirectories.Count -ne 0) {
        throw "O payload contém arquivos ausentes ou inesperados."
    }
    if (-not $observed.ContainsKey($executavel.ToLowerInvariant())) {
        throw "O executável do payload versionado está ausente."
    }
}

function Assert-CanonicalDacl($acl) {
    $raw = [Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(), 0)
    if ($null -eq $raw.DiscretionaryAcl -or -not $acl.AreAccessRulesCanonical) {
        throw "A DACL efetiva está ausente ou não é canônica."
    }
}

function Assert-ProtectedAcl($acl, [string]$rightsProperty, [int]$writeMask) {
    $administrators = "S-1-5-32-544"
    $system = "S-1-5-18"
    $sidType = [Security.Principal.SecurityIdentifier]
    Assert-CanonicalDacl $acl
    if ($acl.GetOwner($sidType).Value -notin @($administrators, $system)) {
        throw "O proprietário ou a DACL administrativa é incompatível."
    }
    foreach ($rule in $acl.GetAccessRules($true, $true, $sidType)) {
        if (
            $rule.AccessControlType -eq "Allow" -and
            ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -eq 0 -and
            $rule.IdentityReference.Value -notin @($administrators, $system) -and
            ([int]$rule.$rightsProperty -band $writeMask) -ne 0
        ) {
            throw "Uma identidade não administrativa pode alterar um artefato protegido."
        }
    }
}

function Assert-HostRegistryAcl($acl) {
    Assert-ProtectedAcl $acl "RegistryRights" 0x500D0026
}

function Get-TrustedHostPin([string]$installation) {
    Assert-RegistryIdentity $installation
    $hklm = Open-LocalMachine64 $false
    try {
        foreach ($name in @("SOFTWARE\Sistema-PDV", $RegistryBase, "$RegistryBase\$installation")) {
            $key = $hklm.OpenSubKey($name, $false)
            if ($null -eq $key) { throw "A âncora HKLM do host está ausente." }
            try {
                Assert-HostRegistryAcl $key.GetAccessControl()
                if ($name -ceq "$RegistryBase\$installation") {
                    $pin = Get-RegistryText $key "HostIntegritySha256"
                }
            }
            finally { $key.Dispose() }
        }
        return $pin
    }
    finally { $hklm.Dispose() }
}

function Assert-HostInventory(
    [string]$maintenance, [string]$pin,
    [string]$exe = "Sistema-PDV-Maintenance.exe",
    [string]$manifest = "maintenance-host-integrity.json",
    [string]$runtime = "_internal",
    [string]$lateral = "integrity"
) {
    $null = Assert-RegularEntry $maintenance $true
    $null = Assert-RegularEntry (Join-Path $maintenance $runtime) $true
    $document = Read-AuthenticatedInventory (Join-Path $maintenance $manifest) $pin
    if (
        (Compare-Object @($document.PSObject.Properties.Name | Sort-Object) @("contract_version", "files", "product_id")) -or
        $document.contract_version -isnot [int] -or $document.contract_version -ne 1 -or
        $document.product_id -cne $ProductId -or @($document.files).Count -lt 2
    ) {
        throw "O inventário autenticado do host possui contrato incompatível."
    }
    foreach ($file in $document.files) {
        if ($file.path -cne $exe -and $file.path -cnotmatch ('\A' + [regex]::Escape($runtime) + '/.+\z')) {
            throw "O inventário do host inclui entrada fora do runtime estável."
        }
    }
    Assert-InventoryTree $maintenance $document.files $exe @($manifest, $lateral)
}

function Assert-TrustedHost([string]$installation, [string]$setupPin = "") {
    $pin = Get-TrustedHostPin $installation
    if ($setupPin -and $setupPin -cne $pin) { throw "O pin HKLM do host diverge do Setup." }
    $maintenance = Join-Path $InstallRoot "maintenance"
    Assert-HostInventory $maintenance $pin
    foreach ($path in @($InstallRoot, $maintenance, (Join-Path $maintenance "maintenance-host-integrity.json"),
        (Join-Path $maintenance "Sistema-PDV-Maintenance.exe"))) {
        Assert-ProtectedAcl (Get-Acl -LiteralPath $path) "FileSystemRights" 0x500D0156
    }
    foreach ($entry in Get-VerifiedTree (Join-Path $maintenance "_internal")) {
        Assert-ProtectedAcl (Get-Acl -LiteralPath $entry.FullName) "FileSystemRights" 0x500D0156
    }
}

function Assert-InstalledGraphicLauncher($operatorsSid) {
    $installer = Join-Path $InstallRoot "installer"
    $runtime = Join-Path $installer "_graphic-trust-runtime"
    foreach ($folder in @($installer, $runtime)) {
        $null = Assert-RegularEntry $folder $true
        Set-DirectoryContract $folder $operatorsSid "ReadAndExecute"
        Assert-DirectoryContract $folder $operatorsSid "ReadAndExecute" $false
    }
    Assert-HostInventory $installer $GraphicTrustIntegritySha256 "Sistema-PDV-Graphic-Trust.exe" (
        "graphic-trust-launcher-integrity.json"
    ) "_graphic-trust-runtime" "provision_installation.ps1"
    foreach ($entry in Get-VerifiedTree $installer) {
        Assert-ProtectedAcl (Get-Acl -LiteralPath $entry.FullName) "FileSystemRights" 0x500D0156
    }
}

function Get-VerifiedTree([string]$root) {
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($root)
    while ($pending.Count) {
        $folder = Assert-RegularEntry $pending.Pop() $true
        $folder
        foreach ($entry in Get-ChildItem -LiteralPath $folder.FullName -Force -ErrorAction Stop) {
            $entry = Assert-RegularEntry $entry.FullName $entry.PSIsContainer
            if ($entry.PSIsContainer) { $pending.Push($entry.FullName) }
            else { $entry }
        }
    }
}

function Assert-DiagnosticAcl($acl, [string]$sid, [bool]$requireRx) {
    $packagePrincipals = @($sid, "S-1-15-2-1", "S-1-15-2-2")
    $sidType = [Security.Principal.SecurityIdentifier]
    Assert-CanonicalDacl $acl
    if ($acl.GetOwner($sidType).Value -in $packagePrincipals) {
        throw "A ACL efetiva não é adequada ao AppContainer."
    }
    $rx = 0x200A9
    $foundRx = $false
    foreach ($rule in $acl.GetAccessRules($true, $true, $sidType)) {
        $principal = $rule.IdentityReference.Value
        if ($principal -notin $packagePrincipals) { continue }
        $rights = [int]$rule.FileSystemRights
        $inheritOnly = ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0
        if ($rule.AccessControlType -eq "Allow" -and ($rights -band 0x500D0156) -ne 0) {
            throw "O AppContainer ou um grupo de pacotes recebeu escrita indevida."
        }
        if ($requireRx -and -not $inheritOnly -and $rule.AccessControlType -eq "Deny" -and ($rights -band $rx) -ne 0) {
            throw "A DACL efetiva nega RX ao AppContainer."
        }
        if (-not $inheritOnly -and $principal -eq $sid -and $rule.AccessControlType -eq "Allow" -and ($rights -band $rx) -eq $rx) {
            $foundRx = $true
        }
    }
    if ($requireRx -and -not $foundRx) { throw "RX do SID específico do AppContainer não comprovado." }
}

function Set-DiagnosticPayloadRx([string]$payload, [string]$sid, [string]$protectedRoot) {
    # Examina ACEs explícitas e herdadas antes de qualquer escrita de ACL.
    foreach ($entry in Get-VerifiedTree $protectedRoot) {
        Assert-DiagnosticAcl (Get-Acl -LiteralPath $entry.FullName) $sid $false
    }
    $entries = @(Get-VerifiedTree $payload)
    foreach ($entry in $entries) {
        $acl = Get-Acl -LiteralPath $entry.FullName
        Assert-ProtectedAcl $acl "FileSystemRights" 0x500D0156
        Assert-DiagnosticAcl $acl $sid $false
        if ($entry.FullName -ne $payload -and $acl.AreAccessRulesProtected) {
            throw "Um descendente do payload bloqueia a herança de RX."
        }
    }
    $acl = Get-Acl -LiteralPath $payload
    $principal = [Security.Principal.SecurityIdentifier]::new($sid)
    $acl.AddAccessRule((New-AccessRule $principal "ReadAndExecute"))
    Set-Acl -LiteralPath $payload -AclObject $acl
    foreach ($entry in Get-VerifiedTree $payload) {
        Assert-DiagnosticAcl (Get-Acl -LiteralPath $entry.FullName) $sid $true
    }
}

function Get-DiagnosticPayload {
    if ($Environment -cne "HOMOLOGACAO") { throw "O provisionamento diagnóstico exige homologação." }
    $administrative = Join-Path $ProgramDataRoot "administrative"
    $maintenance = Join-Path $ProgramDataRoot "maintenance"
    $descriptorPath = Join-Path $administrative "installation.json"
    $statePath = Join-Path $maintenance "state.json"
    $selectorPath = Join-Path $InstallRoot "active-version.json"
    foreach ($path in @($ProgramDataRoot, $administrative, $maintenance, (Join-Path $InstallRoot "versions"),
        (Join-Path $InstallRoot "maintenance\integrity"))) {
        $null = Assert-RegularEntry $path $true
        Assert-ProtectedAcl (Get-Acl -LiteralPath $path) "FileSystemRights" 0x500D0156
    }
    Initialize-PayloadFileReader
    $documents = foreach ($path in @($descriptorPath, $statePath, $selectorPath)) {
        Assert-ProtectedAcl (Get-Acl -LiteralPath $path) "FileSystemRights" 0x500D0156
        $stream = [SistemaPdv.Provisioning.PayloadFileReader]::OpenSingleLinkFile($path)
        try {
            if ($stream.Length -gt 32KB) { throw "Documento administrativo ultrapassa o limite." }
            $reader = [IO.StreamReader]::new($stream)
            try { ConvertFrom-Json -InputObject ($reader.ReadToEnd()) }
            finally { $reader.Dispose() }
        }
        finally { $stream.Dispose() }
    }
    $descriptor, $state, $selector = $documents
    foreach ($document in $documents) {
        if ($document.contract_version -ne 1 -or $document.product_id -cne $ProductId -or
            $document.environment_id -cne $EnvironmentId -or $document.installation_id -cne $InstallationId) {
            throw "Identidade protegida do diagnóstico divergente."
        }
    }
    if ($descriptor.install_root -ne $InstallRoot -or $descriptor.executable_path -ne $ExecutablePath -or
        $descriptor.environment -cne $Environment -or $selector.environment -cne $Environment -or
        $state.status -cne "APPLICATION_PUBLISHED" -or $state.coordinator_state -cne "APPLICATION_PUBLISHED" -or
        $selector.version_id -cne $VersionId -or $selector.payload_path -cne "versions/$VersionId" -or
        $selector.executable_path -cne "versions/$VersionId/Sistema-PDV.exe" -or
        $selector.integrity_path -cne "maintenance/integrity/$VersionId.json" -or
        $selector.integrity_sha256 -cne $IntegritySha256) {
        throw "A seleção protegida e a manutenção não autorizam provisionamento."
    }
    Assert-PayloadIntegrity
    return (Join-Path (Join-Path $InstallRoot "versions") $VersionId)
}

function Invoke-DiagnosticAdministration {
    $current = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $current.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -or
        [guid]::ParseExact($InstallationId, "D").ToString("D") -cne $InstallationId) {
        throw "O procedimento exige elevação e identidade canônica."
    }
    $environmentDir = if ($Environment -ceq "HOMOLOGACAO") { "Homologacao" } else { "Producao" }
    $knownAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)
    if ($ProgramDataRoot -ne (Join-Path $knownAppData "Sistema-PDV\$environmentDir") -or
        $ExecutablePath -ne (Join-Path $InstallRoot "Sistema-PDV.exe")) {
        throw "O procedimento não reconhece os caminhos administrativos."
    }
    foreach ($root in @($InstallRoot, $ProgramDataRoot)) {
        for ($path = [IO.Path]::GetFullPath($root); $path; $path = [IO.Path]::GetDirectoryName($path)) {
            $null = Assert-RegularEntry $path $true
        }
    }
    $security = [Security.AccessControl.MutexSecurity]::new()
    $administrators = [Security.Principal.SecurityIdentifier]::new("S-1-5-32-544")
    $security.SetOwner($administrators)
    $security.SetAccessRuleProtection($true, $false)
    foreach ($principal in @($administrators, [Security.Principal.SecurityIdentifier]::new("S-1-5-18"))) {
        $security.AddAccessRule([Security.AccessControl.MutexAccessRule]::new($principal, "FullControl", "Allow"))
    }
    $created = $false
    $mutex = [Threading.Mutex]::new($false, "Global\Sistema-PDV-$ProductId-$EnvironmentId", [ref]$created, $security)
    $owned = $false
    try {
        Assert-ProtectedAcl $mutex.GetAccessControl() "MutexRights" 0xD0000
        try { $owned = $mutex.WaitOne(0) }
        catch [Threading.AbandonedMutexException] { $owned = $true; throw }
        if (-not $owned) { throw "O ambiente está ocupado." }
        Assert-NoProcessRunning
        Assert-TrustedHost $InstallationId
        if ($Mode -ceq "provision-diagnostic") {
            $payload = Get-DiagnosticPayload
            $sid = [SistemaPdv.Provisioning.PayloadFileReader]::ProbeDiagnosticSid($InstallationId)
            Set-DiagnosticPayloadRx $payload $sid $ProgramDataRoot
            Assert-PayloadIntegrity
        }
    }
    finally {
        if ($owned) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

function New-MaintenanceDocument([string]$installation, [string]$status) {
    return [ordered]@{
        contract_version = 1
        product_id = $ProductId
        environment_id = $EnvironmentId
        installation_id = $installation
        status = $status
    }
}

function Start-Provisioning {
    $script:BeginStage = "PREFLIGHT"
    if (-not $MutexOwnedByInstaller -or $HostIntegritySha256 -cnotmatch '\A[0-9a-f]{64}\z') {
        throw "Missing installer contract."
    }
    Assert-NewInstallation
    if (-not $InstallationIdFile) {
        throw "O instalador não informou o arquivo de retorno da identidade."
    }
    $newId = [guid]::NewGuid().ToString("D")
    $script:BeginStage = "OPERATORS_LOOKUP"
    $operatorsSid = Get-OperatorsSid $true
    $data = Join-Path $ProgramDataRoot "data"
    $logs = Join-Path $ProgramDataRoot "logs"
    $config = Join-Path $ProgramDataRoot "config"
    $administrative = Join-Path $ProgramDataRoot "administrative"
    $manifests = Join-Path $administrative "manifests"
    $maintenance = Join-Path $ProgramDataRoot "maintenance"
    $script:BeginStage = "CREATE_DIRECTORY"
    New-Item -ItemType Directory -Path $ProgramDataRoot -ErrorAction Stop |
        Out-Null
    $script:BeginStage = "APPLY_ACL"
    Set-DirectoryContract $ProgramDataRoot $operatorsSid "ReadAndExecute"
    $script:BeginStage = "CREATE_DIRECTORY"
    New-Item -ItemType Directory -Path $maintenance -ErrorAction Stop |
        Out-Null
    $script:BeginStage = "APPLY_ACL"
    Set-DirectoryContract $maintenance $operatorsSid "ReadAndExecute"
    $script:BeginStage = "WRITE_INSTALLING"
    Write-NewUtf8Json (
        Join-Path $maintenance "state.json"
    ) (New-MaintenanceDocument $newId "INSTALLING")

    foreach ($directoryContract in @(
        [pscustomobject]@{ Path = $data; Rights = "Modify" },
        [pscustomobject]@{ Path = $logs; Rights = "Modify" },
        [pscustomobject]@{ Path = $config; Rights = "ReadAndExecute" },
        [pscustomobject]@{ Path = $administrative; Rights = "ReadAndExecute" },
        [pscustomobject]@{ Path = $manifests; Rights = "ReadAndExecute" }
    )) {
        $directory = $directoryContract.Path
        $rights = $directoryContract.Rights
        $script:BeginStage = "CREATE_DIRECTORY"
        New-Item -ItemType Directory -Path $directory -ErrorAction Stop |
            Out-Null
        $script:BeginStage = "APPLY_ACL"
        Set-DirectoryContract $directory $operatorsSid $rights
    }
    $script:BeginStage = "VERIFY_ACL"
    Assert-DirectoryContract $data $operatorsSid "Modify" $true
    Assert-DirectoryContract $logs $operatorsSid "Modify" $true
    Assert-DirectoryContract $ProgramDataRoot $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract $config $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract $administrative $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract $manifests $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract $maintenance $operatorsSid "ReadAndExecute" $false
    $script:BeginStage = "REGISTRY_CATALOG"
    Publish-InstallationAnchors $newId $operatorsSid
    $script:BeginStage = "WRITE_ID"
    [IO.File]::WriteAllText($InstallationIdFile, $newId, $Utf8NoBom)
}

function Assert-RegistryIdentity([string]$installation) {
    $hklm = Open-LocalMachine64 $false
    try {
        $key = $hklm.OpenSubKey("$RegistryBase\$installation", $false)
        if ($null -eq $key) {
            throw "A identidade HKLM não foi publicada."
        }
        try {
            $expected = [ordered]@{
                ProductId = $ProductId
                Environment = $Environment
                EnvironmentId = $EnvironmentId
                InstallationId = $installation
                InstallRoot = [IO.Path]::GetFullPath($InstallRoot)
                ExecutablePath = [IO.Path]::GetFullPath($ExecutablePath)
            }
            foreach ($item in $expected.GetEnumerator()) {
                if ((Get-RegistryText $key $item.Key) -ne $item.Value) {
                    throw "A identidade HKLM diverge do provisionamento."
                }
            }
        }
        finally {
            $key.Dispose()
        }
    }
    finally {
        $hklm.Dispose()
    }
}


function Enter-FinalizationMutex {
    $name = "Global\Sistema-PDV-$ProductId-$EnvironmentId"
    $security = [Security.AccessControl.MutexSecurity]::new()
    $security.SetSecurityDescriptorSddlForm('D:P(A;;GA;;;SY)(A;;GA;;;BA)')
    $created = $false
    $mutex = [Threading.Mutex]::new($true, $name, [ref]$created, $security)
    if (-not $created) {
        $mutex.Dispose()
        throw "A exclusividade administrativa da finalização não foi comprovada."
    }
    return $mutex
}

function Assert-InstallingState([string]$statePath) {
    $null = Assert-RegularEntry $statePath $false
    $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($state.contract_version -isnot [int] -or $state.contract_version -ne 1 -or
        $state.product_id -cne $ProductId -or $state.environment_id -cne $EnvironmentId -or
        $state.installation_id -cne $InstallationId -or $state.status -cne "INSTALLING") {
        throw "A finalização exige o estado INSTALLING da mesma instalação."
    }
}

function Stop-GraphicSetupCall([string]$kind) {
    $failure = [InvalidOperationException]::new()
    $failure.Data["GraphicSetupFailure"] = $kind
    throw $failure
}

function Invoke-GraphicSetupHost([string]$proof) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = Join-Path $InstallRoot "maintenance\Sistema-PDV-Maintenance.exe"
    $start.WorkingDirectory = [IO.Path]::GetDirectoryName($start.FileName)
    $start.Arguments = "--t60-setup-graphic-trust"
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.CreateNoWindow = $true
    # O host congelado e seus subprocessos não precisam do ambiente do chamador.
    $start.EnvironmentVariables.Clear()
    $windows = [Environment]::GetFolderPath('Windows')
    $start.EnvironmentVariables['SystemRoot'] = $windows
    $start.EnvironmentVariables['WINDIR'] = $windows
    $start.EnvironmentVariables['PATH'] = [Environment]::SystemDirectory
    try { $process = [Diagnostics.Process]::Start($start) }
    catch { Stop-GraphicSetupCall "HOST_START_FAILED" }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $timeout = 600000
    try {
        # Detecta o primeiro byte de cada canal e descarta o restante em blocos.
        # Nenhuma leitura depende de quebra de linha ou do encerramento do filho.
        $streams = [Collections.Generic.List[IO.Stream]]::new()
        $streams.Add($process.StandardOutput.BaseStream)
        $streams.Add($process.StandardError.BaseStream)
        $pending = [Collections.Generic.List[Threading.Tasks.Task]]::new()
        $drains = [Collections.Generic.List[Threading.Tasks.Task]]::new()
        foreach ($stream in $streams) {
            $pending.Add($stream.ReadAsync([byte[]]::new(1), 0, 1))
        }
        if ($proof) { $process.StandardInput.WriteLine($proof) }
        $process.StandardInput.Close()
        while ($pending.Count) {
            $remaining = [Math]::Max(0, [int]($timeout - $clock.ElapsedMilliseconds))
            $i = [Threading.Tasks.Task]::WaitAny($pending.ToArray(), $remaining)
            if ($i -lt 0) { Stop-GraphicSetupCall "HOST_TIMEOUT" }
            if ($pending[$i].GetAwaiter().GetResult() -gt 0) {
                $drains.Add($streams[$i].CopyToAsync([IO.Stream]::Null, 16384))
            }
            $pending.RemoveAt($i)
            $streams.RemoveAt($i)
        }
        $remaining = [Math]::Max(0, [int]($timeout - $clock.ElapsedMilliseconds))
        if (-not $process.WaitForExit($remaining)) { Stop-GraphicSetupCall "HOST_TIMEOUT" }
        $remaining = [Math]::Max(0, [int]($timeout - $clock.ElapsedMilliseconds))
        if (-not [Threading.Tasks.Task]::WaitAll($drains.ToArray(), $remaining)) {
            Stop-GraphicSetupCall "HOST_TIMEOUT"
        }
        $code = $process.ExitCode
        if ($code -eq 1) { Stop-GraphicSetupCall "HOST_REJECTED" }
        if ($code -eq 5) { Stop-GraphicSetupCall "HOST_ACCESS_DENIED" }
        if (($proof -and $code -ne 0) -or (-not $proof -and $code -notin @(10, 11))) {
            Stop-GraphicSetupCall "HOST_UNEXPECTED_EXIT"
        }
        if ($drains.Count) { Stop-GraphicSetupCall "HOST_OUTPUT_INVALID" }
        return $code
    }
    finally {
        try {
            if (-not $process.HasExited) {
                try { $process.Kill() } catch [InvalidOperationException] { }
            }
        }
        finally { $process.Dispose() }
    }
}

function Assert-GraphicSetupUnused($key) {
    if ($null -eq $key -or
        $key.GetValueNames() -contains "GraphicTrustProvisioningState" -or
        $key.GetValueNames() -contains "GraphicTrustBootstrapProofSha256" -or
        $key.GetSubKeyNames() -contains "GraphicTrust") {
        throw "O provisionamento gráfico já possui estado ou material administrativo."
    }
}

function New-GraphicSetupProof($key) {
    Assert-GraphicSetupUnused $key
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [byte[]]::new(32)
        $random.GetBytes($bytes)
        $digest = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant()
        $proof = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
        $key.SetValue("GraphicTrustBootstrapProofSha256", $digest, [Microsoft.Win32.RegistryValueKind]::String)
        $key.Flush()
        $key.SetValue("GraphicTrustProvisioningState", "authorized-v1", [Microsoft.Win32.RegistryValueKind]::String)
        $key.Flush()
        return $proof
    }
    finally {
        $sha.Dispose()
        $random.Dispose()
    }
}

function Prepare-NewInstallationFinalization {
    $normalizedId = [guid]::ParseExact($InstallationId, "D").ToString("D")
    if ($normalizedId -ne $InstallationId) {
        throw "O GUID da instalação não está normalizado."
    }
    Assert-NoProcessRunning
    if (-not (Test-Path -LiteralPath $ExecutablePath -PathType Leaf)) {
        throw "O executável principal não foi instalado."
    }
    $script:FinalStage = "FINAL_ACL"
    $operatorsSid = Get-OperatorsSid $false
    Set-DirectoryContract $InstallRoot $operatorsSid "ReadAndExecute"
    Set-DirectoryContract (
        Join-Path $InstallRoot "versions"
    ) $operatorsSid "ReadAndExecute"
    Set-DirectoryContract (
        Join-Path (Join-Path $InstallRoot "versions") $VersionId
    ) $operatorsSid "ReadAndExecute"
    Set-DirectoryContract (
        Join-Path $InstallRoot "maintenance"
    ) $operatorsSid "ReadAndExecute"
    $hostRuntime = Join-Path $InstallRoot "maintenance\_internal"
    $null = Assert-RegularEntry $hostRuntime $true
    Set-DirectoryContract $hostRuntime $operatorsSid "ReadAndExecute"
    Set-DirectoryContract (
        Join-Path $InstallRoot "maintenance\integrity"
    ) $operatorsSid "ReadAndExecute"
    $script:FinalStage = "FINAL_INTEGRITY"
    Assert-PayloadIntegrity
    Assert-RegistryIdentity $InstallationId
    if (-not $HostIntegritySha256) { throw "O pin de integridade do Setup está ausente." }
    Assert-TrustedHost $InstallationId $HostIntegritySha256
    Assert-InstalledGraphicLauncher $operatorsSid
    $script:FinalStage = "FINAL_ACL"
    Assert-DirectoryContract $InstallRoot $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path $InstallRoot "versions"
    ) $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path (Join-Path $InstallRoot "versions") $VersionId
    ) $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path $InstallRoot "maintenance"
    ) $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract $hostRuntime $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path $InstallRoot "maintenance\integrity"
    ) $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path $ProgramDataRoot "data"
    ) $operatorsSid "Modify" $true
    Assert-DirectoryContract (
        Join-Path $ProgramDataRoot "logs"
    ) $operatorsSid "Modify" $true
    Assert-DirectoryContract $ProgramDataRoot $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path $ProgramDataRoot "config"
    ) $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path $ProgramDataRoot "administrative"
    ) $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path (
            Join-Path $ProgramDataRoot "administrative"
        ) "manifests"
    ) $operatorsSid "ReadAndExecute" $false
    Assert-DirectoryContract (
        Join-Path $ProgramDataRoot "maintenance"
    ) $operatorsSid "ReadAndExecute" $false

    $script:FinalStage = "FINAL_DESCRIPTOR"
    $descriptorPath = Join-Path (
        Join-Path $ProgramDataRoot "administrative"
    ) "installation.json"
    $descriptor = [ordered]@{
        contract_version = 1
        product_id = $ProductId
        environment = $Environment
        environment_id = $EnvironmentId
        installation_id = $InstallationId
        install_root = [IO.Path]::GetFullPath($InstallRoot)
        executable_path = [IO.Path]::GetFullPath($ExecutablePath)
    }
    Write-NewUtf8Json $descriptorPath $descriptor

    $script:FinalStage = "FINAL_SELECTOR"
    $selectorPath = Join-Path $InstallRoot "active-version.json"
    if (Test-Path -LiteralPath $selectorPath) {
        throw "O seletor ativo existente não pode ser sobrescrito."
    }
    $selector = [ordered]@{
        application_version = $ApplicationVersion
        build_id = $BuildId
        contract_version = 1
        environment = $Environment
        environment_id = $EnvironmentId
        executable_path = "versions/$VersionId/Sistema-PDV.exe"
        installation_id = $InstallationId
        integrity_path = "maintenance/integrity/$VersionId.json"
        integrity_sha256 = $IntegritySha256
        package_id = $PackageId
        payload_path = "versions/$VersionId"
        product_id = $ProductId
        version_id = $VersionId
    }
    Write-NewCanonicalJson $selectorPath $selector
}

function Complete-Provisioning {
    $script:FinalStage = "FINAL_MUTEX"
    $mutex = Enter-FinalizationMutex
    try {
        $script:FinalStage = "FINAL_INSTALLING"
        $statePath = Join-Path (Join-Path $ProgramDataRoot "maintenance") "state.json"
        Assert-InstallingState $statePath
        $script:FinalStage = "FINAL_PREPARE"
        Prepare-NewInstallationFinalization

        # O host já foi autenticado pelo pin protegido no HKLM64 e pelo pin do Setup.
        $script:FinalStage = "FINAL_GRAPHIC_REGISTRY"
        $hklm = Open-LocalMachine64 $true
        try {
            $key = $hklm.OpenSubKey("$RegistryBase\$InstallationId", $true)
            try {
                Assert-GraphicSetupUnused $key
                $script:FinalStage = "FINAL_GRAPHIC_PROBE"
                $availability = Invoke-GraphicSetupHost ""
                if ($availability -eq 11) {
                    $script:FinalStage = "FINAL_GRAPHIC_PROVISION"
                    $proof = New-GraphicSetupProof $key
                    $mutex.ReleaseMutex()
                    $mutex.Dispose()
                    $mutex = $null
                    $result = Invoke-GraphicSetupHost $proof
                    $proof = $null
                    if ($result -ne 0) {
                        throw "O host recusou o provisionamento inicial ou deixou resultado incerto."
                    }
                    $script:FinalStage = "FINAL_REACQUIRE"
                    $mutex = Enter-FinalizationMutex
                    $script:FinalStage = "FINAL_HOST_RECHECK"
                    Assert-NoProcessRunning
                    Assert-TrustedHost $InstallationId $HostIntegritySha256
                    if ((Get-RegistryText $key "GraphicTrustProvisioningState") -cne "ready-v1") {
                        throw "O provisionamento gráfico não confirmou sua persistência."
                    }
                }
                elseif ($availability -ne 10) {
                    throw "A sondagem do host gráfico não comprovou o estado da instalação."
                }
            }
            finally {
                if ($null -ne $key) { $key.Dispose() }
            }
        }
        finally {
            $hklm.Dispose()
        }

        $script:FinalStage = "FINAL_STATE_RECHECK"
        Assert-InstallingState $statePath
        $script:FinalStage = "FINAL_PUBLISH_IDLE"
        Replace-Utf8Json $statePath (
            New-MaintenanceDocument $InstallationId "IDLE"
        )
        $script:FinalStage = "FINAL_RELEASE"
    }
    finally {
        if ($null -ne $mutex) {
            $mutex.ReleaseMutex()
            $mutex.Dispose()
        }
    }
}

function Write-ProvisioningDiagnostic([System.Management.Automation.ErrorRecord]$failure, [bool]$final) {
    $hresult = "-"
    $win32 = "-"
    $class = "UNKNOWN"
    $exception = $failure.Exception
    if ($final -and $script:FinalStage -cin @("FINAL_GRAPHIC_PROBE", "FINAL_GRAPHIC_PROVISION")) {
        $kind = $exception.Data["GraphicSetupFailure"]
        if ($kind -cin @("HOST_REJECTED", "HOST_ACCESS_DENIED", "HOST_UNEXPECTED_EXIT",
                "HOST_START_FAILED", "HOST_TIMEOUT", "HOST_OUTPUT_INVALID")) {
            [Console]::Error.WriteLine("PDV_FINAL_V1|$script:FinalStage|$kind|-|-")
            return
        }
    }
    # Descarta propriedades textuais do ErrorRecord e das exceções encadeadas.
    for ($depth = 0; $depth -lt 8 -and $null -ne $exception; $depth++) {
        $hresult = $exception.HResult.ToString("X8", [Globalization.CultureInfo]::InvariantCulture)
        if ($exception -is [ComponentModel.Win32Exception]) {
            $win32 = $exception.NativeErrorCode.ToString("X8", [Globalization.CultureInfo]::InvariantCulture)
        }
        if ($exception -is [UnauthorizedAccessException] -or
            $exception -is [Security.SecurityException] -or
            $hresult -ceq "80070005" -or $win32 -ceq "00000005") {
            $class = "ACCESS_DENIED"
        } elseif ($class -ceq "UNKNOWN") {
            if ($exception -is [Security.Principal.IdentityNotMappedException]) {
                $class = "IDENTITY"
            } elseif ($exception -is [System.Management.Automation.CommandNotFoundException]) {
                $class = "COMMAND_UNAVAILABLE"
            } elseif ($exception -is [IO.IOException]) {
                $class = "IO"
            } elseif ($final -and $exception -is [ArgumentException]) {
                $class = "ARGUMENT"
            }
        }
        $exception = $exception.InnerException
    }
    if ($final) {
        [Console]::Error.WriteLine("PDV_FINAL_V1|$script:FinalStage|$class|$hresult|$win32")
    } else {
        [Console]::Error.WriteLine("PDV_BEGIN_V1|$script:BeginStage|$class|$hresult|$win32")
    }
}

function Write-BeginDiagnostic($failure) {
    Write-ProvisioningDiagnostic $failure $false
}

function Invoke-FinalProvisioning {
    $script:FinalStage = "FINAL_ARGUMENTS"
    try {
        Assert-ContractArguments *> $null
        Complete-Provisioning *> $null
    }
    catch {
        try { Write-ProvisioningDiagnostic $_ $true }
        catch { }
        exit 1
    }
}

function Invoke-BeginProvisioning {
    $script:BeginStage = "ARGUMENTS"
    try {
        Assert-ContractArguments *> $null
        Start-Provisioning *> $null
    }
    catch {
        try { Write-BeginDiagnostic $_ }
        catch { }
        exit 1
    }
}

if ($Mode -eq "finalize") {
    Invoke-FinalProvisioning
    exit 0
}

if ($Mode -eq "begin") {
    Invoke-BeginProvisioning
    exit 0
}

Assert-ContractArguments
switch ($Mode) {
    "preflight" { Assert-NewInstallation }
    "check-running" { Assert-NotRunning }
    "check-host" { Invoke-DiagnosticAdministration }
    "provision-diagnostic" { Invoke-DiagnosticAdministration }
}
