"""Âncoras: HKCU descartável na suíte, HKLM somente por comando explícito em VM."""

import sys

import pytest

from services.provisionamento_checkpoint_grafico_service import _ACL_REGISTRO
from tests.test_integridade_host_windows import _script

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Requer Windows PowerShell 5.1")


@pytest.mark.parametrize(("ace", "allowed"), [
    ("", True),
    ("(A;CIIOID;KA;;;CO)", False),
    ("(A;CIIOID;KA;;;AU)", False),
    ("(A;CIID;KA;;;AU)", False),
    ("(A;ID;KR;;;AU)", True),
])
def test_ancora_compativel_com_validador_do_host(ace, allowed):
    host = _ACL_REGISTRO.split("function Assert-RegistryAcl", 1)[1].split("$base =", 1)[0]
    result = _script("function Assert-RegistryAcl" + host + r"""
$admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$sids = @($admins.Value, $system.Value)
$acl = [Security.AccessControl.RegistrySecurity]::new()
$acl.SetSecurityDescriptorSddlForm("O:BAG:BAD:AI(A;;KA;;;SY)(A;;KA;;;BA)$env:TEST_ACE")
$key = [pscustomobject]@{Descriptor=$acl}
$key | Add-Member ScriptMethod GetAccessControl { return $this.Descriptor }
if ($acl.AreAccessRulesProtected -or -not $acl.AreAccessRulesCanonical) { throw 'fixture' }
if ($env:TEST_ACE -eq '(A;CIIOID;KA;;;CO)') {
    $ace = $acl.GetAccessRules($false,$true,[Security.Principal.SecurityIdentifier])[0]
    if ($ace.IdentityReference.Value -ne 'S-1-3-0' -or -not $ace.IsInherited -or
        $ace.PropagationFlags -ne 'InheritOnly' -or $ace.InheritanceFlags -ne 'ContainerInherit' -or
        $ace.RegistryRights -ne 'FullControl') { throw 'fixture VM' }
}
try { Assert-RegistryAnchorContract $key $null $false; 'ok' } catch { 'blocked' }
try { Assert-RegistryAcl $key $false; 'ok' } catch { 'blocked' }
""", TEST_ACE=ace)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == (["ok"] if allowed else ["blocked"]) * 2


_CATALOG = r"""
Initialize-RegistryAnchorApi
$ProductionId = '58450fc4-001f-4ce0-b8d2-26c86f436322'
$HomologationId = '296d11ce-5363-45c1-8254-838b393b70e0'
$HostIntegritySha256 = 'a' * 64
$operators = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
$admin = 'S-1-5-32-544'
if ($env:TEST_HIVE -ceq 'CurrentUser') {
    # Só no processo de teste HKCU, substitui o administrador pelo proprietário do sandbox.
    $admin = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    foreach ($fn in 'New-RegistryAnchorSecurity','Assert-RegistryAnchorContract','Assert-ProtectedAcl') {
        $body = (Get-Item "Function:\$fn").Definition.Replace('S-1-5-32-544',$admin)
        Set-Item "Function:\$fn" ([scriptblock]::Create($body))
    }
} elseif ($env:TEST_HIVE -ceq 'LocalMachine') {
    Assert-OperatorsAdministrator
} else { throw 'unexpected hive' }
$hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey($env:TEST_HIVE, 'Registry64')
$parent = $hive.OpenSubKey('SOFTWARE',$false)
$name = 'PDV-Registry-Test-' + [guid]::NewGuid().ToString('N')
$created = $false
$root = $null
function Expect-Refusal([scriptblock]$action) {
    try { & $action } catch { return }
    throw 'unexpected acceptance'
}
function Select-TestEnvironment($production) {
    $script:Environment = if ($production) { 'PRODUCAO' } else { 'HOMOLOGACAO' }
    $script:EnvironmentId = if ($production) { $ProductionId } else { $HomologationId }
    $script:InstallRoot = Join-Path $env:TEMP $script:Environment
    $script:ExecutablePath = Join-Path $script:InstallRoot 'Sistema-PDV.exe'
}
try {
    $security = [Security.AccessControl.RegistrySecurity]::new()
    $security.SetSecurityDescriptorSddlForm("O:$($admin)G:BAD:P(A;;KA;;;$admin)(A;;KA;;;SY)(A;CIIO;KA;;;CO)")
    $root = [SistemaPdv.RegistryAnchor]::Create($parent,$name,$security.GetSecurityDescriptorBinaryForm(),$false,[ref]$created)
    if (-not $created) { throw 'collision' }
    # O handle devolvido por Create inclui CreateSubKey. Reabra como o SOFTWARE do Setup.
    $root.Dispose()
    $root = $parent.OpenSubKey($name, $false)
    if ($null -eq $root) { throw 'missing test root' }
    # Chave sem vínculo de confiança: a regra herdável do pai não pode atravessar a DACL protegida.
    Expect-Refusal { [SistemaPdv.RegistryAnchor]::Open($root,'one\two') }
    $first = [guid]::NewGuid().ToString('D')
    $second = [guid]::NewGuid().ToString('D')
    $production = $env:TEST_ORDER -eq 'prod'
    Select-TestEnvironment $production
    Invoke-InstallationCatalog $root $null $null
    if ($root.SubKeyCount) { throw 'preflight wrote' }
    Invoke-InstallationCatalog $root $first $operators
    $product = Open-RegistryAnchor $root 'Sistema-PDV' $null $false $false
    $catalog = Open-RegistryAnchor $product 'Installations' $operators $false $false
    try {
        Assert-RegistryAnchorContract $product $null $true
        Assert-RegistryAnchorContract $catalog $operators $true
        $before = $catalog.GetAccessControl().GetSecurityDescriptorSddlForm('Owner,Access')
        $other = [guid]::NewGuid().ToString('D')
        Expect-Refusal { Invoke-InstallationCatalog $root $other $operators }
        Expect-Refusal { Publish-InstallationRegistryIdentity $catalog $first $operators }
        Select-TestEnvironment (-not $production)
        Invoke-InstallationCatalog $root $second $operators
        if ($catalog.SubKeyCount -ne 2 -or
            $catalog.GetAccessControl().GetSecurityDescriptorSddlForm('Owner,Access') -cne $before) { throw 'shared' }
        foreach ($id in $first,$second) {
            $leaf = Open-RegistryAnchor $catalog $id $operators $false $true
            try {
                Assert-RegistryAnchorContract $leaf $operators $true
                if ($leaf.ValueCount -ne 7 -or $leaf.GetValue('InstallationId') -cne $id) { throw 'identity' }
            } finally { $leaf.Dispose() }
        }
        # Somente a identidade descartável da segunda instalação.
        $writable = $parent.OpenSubKey("$name\Sistema-PDV\Installations",$true)
        try { $writable.DeleteSubKey($second) } finally { $writable.Dispose() }
        if ($catalog.SubKeyCount -ne 1 -or $catalog.GetSubKeyNames()[0] -cne $first) { throw 'removal' }
        $partial = Open-RegistryAnchor $catalog $second $operators $true $true
        $partial.Dispose()
        Expect-Refusal { Invoke-InstallationCatalog $root $other $operators }
        $existing = $false
        $again = [SistemaPdv.RegistryAnchor]::Create($product,'Installations',
            $security.GetSecurityDescriptorBinaryForm(),$false,[ref]$existing)
        try {
            if ($existing -or $again.GetAccessControl().GetSecurityDescriptorSddlForm('Owner,Access') -cne $before) {
                throw 'unexpected rewrite'
            }
        } finally { $again.Dispose() }
    } finally { $catalog.Dispose(); $product.Dispose() }
    'OK'
} finally {
    if ($null -ne $root) { $root.Dispose() }
    if ($created -and $name -cmatch '^PDV-Registry-Test-[0-9a-f]{32}$') {
        $cleanup = $hive.OpenSubKey('SOFTWARE',$true)
        try { $cleanup.DeleteSubKeyTree($name) } finally { $cleanup.Dispose() }
    }
    $parent.Dispose()
    $hive.Dispose()
}
"""


@pytest.mark.parametrize("order", ["prod", "hom"])
def test_catalogo_real_hkcu_descartavel(order):
    result = _script(_CATALOG, TEST_HIVE="CurrentUser", TEST_ORDER=order)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK"


@pytest.mark.parametrize(("owner", "dacl", "accepted"), [
    ("BA", "P(A;;KA;;;SY)(A;;KA;;;BA)(A;;KR;;;BU)", True),
    ("BA", "AI(A;ID;KA;;;SY)(A;ID;KA;;;BA)(A;ID;KR;;;AU)", True),
    ("BU", "P(A;;KA;;;SY)(A;;KA;;;BA)(A;;KR;;;BU)", False),
    ("BA", "P(A;;KA;;;SY)(A;;KA;;;BA)", False),
    ("BA", "P(D;;KR;;;BU)(A;;KA;;;SY)(A;;KA;;;BA)(A;;KR;;;BU)", False),
    ("BA", "P(A;;KA;;;SY)(A;;KA;;;BA)(A;;KA;;;BU)", False),
    ("BA", "P(A;;KA;;;SY)(A;;KA;;;BA)(A;CIIO;KR;;;BU)", False),
    ("BA", "P(A;;KA;;;SY)(A;;KA;;;BA)(A;;KR;;;BU)(D;;KR;;;BU)", False),
])
def test_catalogo_existente_verifica_operadores_sem_alterar_acl(owner, dacl, accepted):
    result = _script(r"""
$acl = [Security.AccessControl.RegistrySecurity]::new()
$acl.SetSecurityDescriptorSddlForm($env:TEST_DESCRIPTOR)
$before = $acl.GetSecurityDescriptorSddlForm('Owner,Access')
$key = [pscustomobject]@{Descriptor=$acl}
$key | Add-Member ScriptMethod GetAccessControl { return $this.Descriptor }
$operators = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
try { Assert-RegistryAnchorContract $key $operators $false; 'ok' } catch { 'blocked' }
if ($before -cne $acl.GetSecurityDescriptorSddlForm('Owner,Access')) { throw 'changed' }
""", TEST_DESCRIPTOR=f"O:{owner}G:BAD:{dacl}")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ("ok" if accepted else "blocked")


@pytest.mark.parametrize("stop", [0, 1, 6, 7])
def test_falha_entre_valores_nao_entrega_identidade(stop):
    result = _script(r"""
$script:count = 0
$script:limit = [int]$env:TEST_STOP
$HostIntegritySha256 = 'f' * 64
$InstallRoot = $env:TEMP
$ExecutablePath = Join-Path $InstallRoot 'Sistema-PDV.exe'
$Environment = 'HOMOLOGACAO'
$EnvironmentId = '296d11ce-5363-45c1-8254-838b393b70e0'
function Assert-ContractArguments {}
function Open-RegistryAnchor {
    $key = [pscustomobject]@{}
    $key | Add-Member ScriptMethod SetValue {
        if ($script:count -eq $script:limit) { throw 'SENSIVEL' }
        $script:count++
    }
    $key | Add-Member ScriptMethod Flush { throw 'SENSIVEL' }
    $key | Add-Member ScriptMethod Dispose { [Console]::Write($script:count) }
    return $key
}
function Start-Provisioning {
    $script:BeginStage = 'REGISTRY_IDENTITY'
    Publish-InstallationRegistryIdentity $null ([guid]::NewGuid().ToString('D')) $null
    [Console]::Write('unexpected success')
}
Invoke-BeginProvisioning
""", TEST_STOP=str(stop))
    assert result.returncode == 1
    assert result.stdout == str(stop)
    assert result.stderr.startswith("PDV_BEGIN_V1|REGISTRY_IDENTITY|")
    assert "SENSIVEL" not in result.stderr


def test_leitor_real_sem_elevacao_em_chave_descartavel():
    result = _script(r"""
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if ([Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    'elevated'
    exit 0
}
Initialize-RegistryAnchorApi
$name = 'PDV-Reader-Test-' + [guid]::NewGuid().ToString('N')
$root = [Microsoft.Win32.RegistryKey]::OpenBaseKey('CurrentUser', 'Registry64')
$sw = $root.OpenSubKey('SOFTWARE',$false)
$created = $false
$holder = $null
try {
    $security = [Security.AccessControl.RegistrySecurity]::new()
    $security.SetSecurityDescriptorSddlForm("O:$($identity.User.Value)G:BAD:P(A;;KA;;;$($identity.User.Value))")
    $holder = [SistemaPdv.RegistryAnchor]::Create($sw,$name,$security.GetSecurityDescriptorBinaryForm(),$true,[ref]$created)
    if (-not $created) { throw 'collision' }
    $holder.SetValue('InstallationId','test')
    $control = $sw.OpenSubKey($name, 'ReadWriteSubTree', 'FullControl')
    try {
        # HKCU: o próprio usuário representa o leitor, sem o privilégio de definir proprietário BA.
        $reader = New-RegistryAnchorSecurity $identity.User
        $onlyDacl = [Security.AccessControl.RegistrySecurity]::new()
        $onlyDacl.SetSecurityDescriptorSddlForm($reader.GetSecurityDescriptorSddlForm('Access'), 'Access')
        $control.SetAccessControl($onlyDacl)
        $read = $sw.OpenSubKey($name, 'ReadSubTree', 'ReadKey')
        try {
            if ($read.GetValue('InstallationId') -cne 'test' -or $read.GetSubKeyNames().Count -ne 0) { throw 'read' }
            # A mesma API nativa deve recusar o pai cuja DACL só autoriza leitura.
            $childCreated = $false
            try {
                $child = [SistemaPdv.RegistryAnchor]::Create(
                    $read, 'Blocked', $security.GetSecurityDescriptorBinaryForm(), $false, [ref]$childCreated)
                $child.Dispose()
                throw 'unexpected native creation'
            } catch {
                $cause = $_.Exception.GetBaseException()
                if ($cause -isnot [ComponentModel.Win32Exception] -or $cause.NativeErrorCode -ne 5) { throw }
            }
            if ($childCreated -or $read.SubKeyCount -ne 0) { throw 'unexpected child' }
        } finally { $read.Dispose() }
        foreach ($right in 'SetValue','CreateSubKey','Delete') {
            try { $unexpected = $sw.OpenSubKey($name, 'ReadWriteSubTree', $right) }
            catch [Security.SecurityException] { continue }
            catch [UnauthorizedAccessException] { continue }
            if ($null -ne $unexpected) { $unexpected.Dispose(); throw 'unexpected write access' }
        }
    } finally {
        $restore = [Security.AccessControl.RegistrySecurity]::new()
        $restore.SetSecurityDescriptorSddlForm($security.GetSecurityDescriptorSddlForm('Access'), 'Access')
        $control.SetAccessControl($restore)
        $control.Dispose()
    }
    'OK'
} finally {
    if ($null -ne $holder) { $holder.Dispose() }
    if ($created) {
        $cleanup = $root.OpenSubKey('SOFTWARE',$true)
        try { $cleanup.DeleteSubKeyTree($name) } finally { $cleanup.Dispose() }
    }
    $sw.Dispose()
    $root.Dispose()
}
""")
    assert result.returncode == 0, result.stderr
    if result.stdout.strip() == "elevated":
        pytest.skip("Requer token sem elevação para exercitar ReadKey.")
    assert result.stdout.strip() == "OK"


if __name__ == "__main__" and sys.argv[1:] == ["--vm-hklm-descartavel"]:
    for order in ("prod", "hom"):
        result = _script(_CATALOG, TEST_HIVE="LocalMachine", TEST_ORDER=order)
        if result.returncode or result.stdout.strip() != "OK":
            raise SystemExit(f"HKLM64 {order} falhou (exit={result.returncode})")
        print(f"HKLM64 {order} OK")
