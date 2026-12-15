"""Finalização real em arquivos próprios, sem instalação, HKLM ou host comercial."""

import json
import re
import sys
from uuid import uuid4

import pytest

from tests.test_integridade_host_windows import _script

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Exige Windows PowerShell 5.1.")


@pytest.mark.parametrize(("case", "stage", "status"), [
    ("success", None, "IDLE"),
    ("identity", "INSTALLING", "INSTALLING"),
    ("invalid", "INSTALLING", "BLOCKED"),
    ("changed", "STATE_RECHECK", "BLOCKED"),
    ("locked", "PUBLISH_IDLE", "INSTALLING"),
    ("probe", "GRAPHIC_PROBE", "INSTALLING"),
    ("unexpected", "GRAPHIC_PROBE", "INSTALLING"),
    ("release", "RELEASE", "IDLE"),
])
def test_finalize_substitui_estado_real_e_preserva_identidade(tmp_path, case, stage, status):
    directory = tmp_path / "maintenance"
    directory.mkdir()
    path = directory / "state.json"
    original = {
        "contract_version": 1,
        "product_id": "62d747d5-49e6-47f8-9371-a8377c5857e2",
        "environment_id": "296d11ce-5363-45c1-8254-838b393b70e0",
        "installation_id": str(uuid4()),
        "status": "BLOCKED" if case == "invalid" else "INSTALLING",
    }
    path.write_text(json.dumps(original), encoding="utf-8")
    proc = _script(r"""
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'version' }
$ProgramDataRoot = $env:PDV_TEST_ROOT
$InstallationId = $env:PDV_TEST_ID
if ($env:PDV_TEST_CASE -eq 'identity') { $InstallationId = [guid]::NewGuid().ToString('D') }
$EnvironmentId = '296d11ce-5363-45c1-8254-838b393b70e0'
$RegistryBase = 'fake'
$Utf8NoBom = [Text.UTF8Encoding]::new($false)
$case = $env:PDV_TEST_CASE
$file = Join-Path $ProgramDataRoot 'maintenance\state.json'
function Assert-ContractArguments {}
function Prepare-NewInstallationFinalization {}
function Enter-FinalizationMutex {
    $mutex = [pscustomobject]@{}
    $mutex | Add-Member ScriptMethod ReleaseMutex {
        if ($case -eq 'release') { throw 'SENSIVEL' }
    }
    $mutex | Add-Member ScriptMethod Dispose {}
    return $mutex
}
function Open-LocalMachine64($writable) {
    $base = [pscustomobject]@{}
    $base | Add-Member ScriptMethod Dispose {}
    $base | Add-Member ScriptMethod OpenSubKey {
        $key = [pscustomobject]@{}
        $key | Add-Member ScriptMethod GetValueNames { return @() }
        $key | Add-Member ScriptMethod GetSubKeyNames { return @() }
        $key | Add-Member ScriptMethod Dispose {}
        return $key
    }
    return $base
}
function Invoke-GraphicSetupHost($proof) {
    if ($proof) { throw 'unexpected proof' }
    if ($case -eq 'probe') { return 1 }
    if ($case -eq 'unexpected') { return 0 }
    if ($case -eq 'changed') {
        $changed = New-MaintenanceDocument $InstallationId 'BLOCKED'
        [IO.File]::WriteAllText($file, ($changed | ConvertTo-Json), $Utf8NoBom)
    }
    return 10
}
if ($case -eq 'locked') {
    $lock = [IO.File]::Open($file, 'Open', 'Read', 'Read')
}
Invoke-FinalProvisioning
exit 0
""", PDV_TEST_ROOT=str(tmp_path), PDV_TEST_ID=original["installation_id"], PDV_TEST_CASE=case)
    assert proc.stdout == ""
    if stage:
        assert proc.returncode == 1
        assert re.fullmatch(rf"PDV_FINAL_V1\|FINAL_{stage}\|(UNKNOWN|IO|ACCESS_DENIED)\|[0-9A-F]{{8}}\|-\n", proc.stderr)
    else:
        assert proc.returncode == 0, proc.stderr
        assert proc.stderr == ""
    assert json.loads(path.read_bytes()) == {**original, "status": status}
    assert list(directory.iterdir()) == [path]


def test_replace_preserva_dacl_protegida(tmp_path):
    proc = _script(r"""
$file = Join-Path $env:PDV_TEST_ROOT 'state.json'
$Utf8NoBom = [Text.UTF8Encoding]::new($false)
[IO.File]::WriteAllText($file, '{"status":"INSTALLING"}')
$old = [IO.File]::GetAccessControl($file, 'Access').GetSecurityDescriptorSddlForm('Access')
# O usuário do teste representa o operador somente leitura no arquivo.
$operator = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.FileSecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in 'S-1-5-18','S-1-5-32-544',$operator.Value) {
    $rights = if ($sid -eq $operator.Value) { 'ReadAndExecute' } else { 'FullControl' }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        [Security.Principal.SecurityIdentifier]::new($sid), $rights, 'Allow'))
}
try {
    [IO.File]::SetAccessControl($file, $acl)
    Assert-DirectoryContract $file $operator 'ReadAndExecute' $false
    $before = (Get-Acl -LiteralPath $file).Sddl
    Replace-Utf8Json $file @{status='IDLE'}
    Assert-DirectoryContract $file $operator 'ReadAndExecute' $false
    if ((Get-Acl -LiteralPath $file).Sddl -cne $before) { throw 'ACL changed' }
} finally {
    $restore = [Security.AccessControl.FileSecurity]::new()
    $restore.SetSecurityDescriptorSddlForm($old, 'Access')
    [IO.File]::SetAccessControl($file, $restore)
}
""", PDV_TEST_ROOT=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    assert json.loads((tmp_path / "state.json").read_bytes()) == {"status": "IDLE"}


def test_replace_falha_ao_gravar_temporario(tmp_path):
    # O nome de destino cabe no NTFS, mas o sufixo do temporário excede 255 caracteres.
    path = tmp_path / ("s" * 230)
    path.write_bytes(b"INSTALLING")
    proc = _script(r"""
$Utf8NoBom = [Text.UTF8Encoding]::new($false)
try { Replace-Utf8Json $env:PDV_TEST_FILE @{status='IDLE'} }
catch { $_.Exception.GetBaseException().GetType().Name; exit 1 }
""", PDV_TEST_FILE=str(path))
    assert proc.returncode == 1
    assert proc.stdout.strip() == "PathTooLongException"
    assert path.read_bytes() == b"INSTALLING"


@pytest.mark.parametrize("broken", ["yes", "no"])
def test_diagnostico_final_nao_expoe_excecao_nem_autoriza_sucesso(broken):
    proc = _script(r"""
function Assert-ContractArguments { throw [ArgumentException]::new('C:\SENSIVEL\segredo') }
if ($env:PDV_TEST_BROKEN -eq 'yes') {
    function Write-ProvisioningDiagnostic { throw 'SENSIVEL' }
}
Invoke-FinalProvisioning
exit 0
""", PDV_TEST_BROKEN=broken)
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert proc.stderr == ("" if broken == "yes" else "PDV_FINAL_V1|FINAL_ARGUMENTS|ARGUMENT|80070057|-\n")
