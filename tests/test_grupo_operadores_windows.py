"""Regressões do grupo de operadores. A suíte nunca cria grupos reais."""

import re
import subprocess
import sys

import pytest

from tests.test_integridade_host_windows import _script

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Exige Windows.")


def test_consulta_adsi_real_ausencia_e_recusa_sem_elevacao():
    proc = _script(r"""
$OperatorsGroup = 'PDV' + [guid]::NewGuid().ToString('N').Substring(0, 15)
function New-OperatorsGroup { throw 'unexpected creation' }
if ($null -ne (Open-OperatorsGroup)) { throw 'unexpected binding' }
try { Get-OperatorsSid $false; throw 'unexpected success' }
catch {
    if ($script:BeginStage -ne 'OPERATORS_LOOKUP' -or $_.Exception.Message -ne 'Local operators group unavailable.') { throw }
}
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    try { Get-OperatorsSid $true; throw 'unexpected success' }
    catch [UnauthorizedAccessException] { 'denied' }
} else { 'elevated' }
""")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() in ("denied", "elevated")


def test_adsi_real_reabre_grupo_existente_somente_leitura():
    proc = _script(r"""
$expected = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$OperatorsGroup = $expected.Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]
$entry = Open-OperatorsGroup
$sid = [Security.Principal.SecurityIdentifier]::new((Read-OperatorsAttribute $entry 'objectSID'), 0)
if (-not $sid.Equals($expected)) { throw 'wrong SID' }
""")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(("case", "stage", "trace"), [
    ("existing", "OK", "RST"),
    ("success", "OK", "RACPWDRBST"),
    ("denied", "CREATE", "RA"),
    ("create", "CREATE", "RAC"),
    ("commit", "COMMIT", "RACP"),
    ("put", "DESCRIPTION", "RACPW"),
    ("description", "DESCRIPTION", "RACPWD"),
    ("missing", "VERIFY", "RACPWDR"),
    ("wrong_description", "VERIFY", "RACPWDRB"),
    ("sid", "VERIFY", "RACPWDRBS"),
    ("translate", "TRANSLATE", "RACPWDRBST"),
    ("mismatch", "TRANSLATE", "RACPWDRBST"),
])
def test_fluxo_grupo_sem_mutacao_real(case, stage, trace):
    proc = _script(r"""
$case = $env:PDV_GROUP_CASE
$script:trace = ''
$expected = [Security.Principal.SecurityIdentifier]::new('S-1-5-21-1-2-3-1001')
function Step($mark, $failure) {
    $script:trace += $mark
    if ($case -eq $failure) { throw 'SENSIVEL' }
}
function Open-OperatorsGroup {
    Step R lookup
    if ($case -eq 'existing' -or ($script:trace -eq 'RACPWDR' -and $case -ne 'missing')) {
        return 'reopened'
    }
}
function Assert-OperatorsAdministrator { Step A denied }
function New-OperatorsGroup {
    Step C create
    $obj = [pscustomobject]@{}
    $obj | Add-Member ScriptMethod SetInfo {
        if ($script:trace.EndsWith('W')) { Step D description } else { Step P commit }
    }
    $obj | Add-Member ScriptMethod Put {
        param($key, $value)
        if ($key -cne 'Description' -or $value -cne 'Contas autorizadas a operar o Sistema-PDV') { throw 'bad put' }
        Step W put
    }
    return $obj
}
function Read-OperatorsAttribute($group, $attribute) {
    if ($group -ne 'reopened') { throw 'wrong entry' }
    if ($attribute -eq 'Description') {
        Step B read
        if ($case -eq 'wrong_description') { return 'wrong' }
        return 'Contas autorizadas a operar o Sistema-PDV'
    }
    if ($attribute -ne 'objectSID') { throw 'wrong attribute' }
    Step S sid
    $bytes = [byte[]]::new($expected.BinaryLength)
    $expected.GetBinaryForm($bytes, 0)
    return ,$bytes
}
function Resolve-OperatorsSid {
    Step T translate
    if ($case -eq 'mismatch') { return [Security.Principal.SecurityIdentifier]::new('S-1-5-18') }
    return $expected
}
try {
    $result = Get-OperatorsSid $true
    if ($result -isnot [Security.Principal.SecurityIdentifier] -or -not $expected.Equals($result)) { throw 'wrong return' }
    'OK'
} catch {
    Write-BeginDiagnostic $_
    $script:BeginStage
}
$script:trace
""", PDV_GROUP_CASE=case)
    assert proc.returncode == 0, proc.stderr
    expected = "OK" if stage == "OK" else "OPERATORS_" + stage
    assert proc.stdout.splitlines() == [expected, trace]
    assert "SENSIVEL" not in proc.stderr
    if stage != "OK":
        assert proc.stderr.startswith(f"PDV_BEGIN_V1|{expected}|")
    if case == "mismatch":
        assert "|IDENTITY|" in proc.stderr


_SIMULAR_BIND = r"""
$OperatorsGroup = 'PDV' + [guid]::NewGuid().ToString('N').Substring(0, 15)
# Substitui exclusivamente a chamada COM, mantendo o catch original.
$body = ${function:Open-OperatorsGroup}.ToString()
$bind = '$native = $group.psbase.get_NativeObject()'
if (-not $body.Contains($bind)) { throw 'bind missing' }
${function:Open-OperatorsGroup} = [scriptblock]::Create($body.Replace($bind, $env:PDV_TEST_FAILURE))
"""


@pytest.mark.parametrize(("create", "admin", "stage", "trace"), [
    ("no", "yes", "LOOKUP", ""),
    ("yes", "no", "CREATE", "A"),
    ("yes", "yes", "CREATE", "AC"),
])
def test_com_grupo_ausente_exige_criacao_autorizada_e_elevacao(create, admin, stage, trace):
    proc = _script(_SIMULAR_BIND + r"""
$script:trace = ''
function Assert-OperatorsAdministrator {
    $script:trace += 'A'
    if ($env:PDV_TEST_ADMIN -ne 'yes') { throw [UnauthorizedAccessException]::new() }
}
function New-OperatorsGroup {
    $script:trace += 'C'
    throw 'SENSIVEL'
}
try { Get-OperatorsSid ($env:PDV_TEST_CREATE -eq 'yes'); exit 2 }
catch {
    Write-BeginDiagnostic $_
    "trace=$script:trace"
    exit 1
}
""", PDV_TEST_FAILURE="throw [Runtime.InteropServices.COMException]::new('SENSIVEL', 0x800708AC)",
                   PDV_TEST_CREATE=create, PDV_TEST_ADMIN=admin)
    assert proc.returncode == 1
    assert proc.stdout.splitlines() == [f"trace={trace}"]
    assert proc.stderr.startswith(f"PDV_BEGIN_V1|OPERATORS_{stage}|")
    assert "SENSIVEL" not in proc.stderr
    if admin == "no":
        assert "|ACCESS_DENIED|" in proc.stderr


@pytest.mark.parametrize("failure", [
    "throw [Runtime.InteropServices.COMException]::new('SENSIVEL', 0x80070005)",
    "throw [Runtime.InteropServices.COMException]::new('SENSIVEL', 0x80004005)",
    "throw [Runtime.InteropServices.COMException]::new('SENSIVEL', 0x800708AD)",
    "throw [Runtime.InteropServices.ExternalException]::new('SENSIVEL', 0x800708AC)",
    "throw 'SENSIVEL'",
    "$native = $null",
])
def test_falha_de_bind_nao_autoriza_criacao(failure):
    proc = _script(_SIMULAR_BIND + r"""
function New-OperatorsGroup { throw 'unexpected creation' }
try { Get-OperatorsSid $true; exit 2 }
catch { Write-BeginDiagnostic $_; exit 1 }
""", PDV_TEST_FAILURE=failure)
    assert proc.returncode == 1
    assert proc.stderr.startswith("PDV_BEGIN_V1|OPERATORS_LOOKUP|")
    assert "SENSIVEL" not in proc.stderr


_ETAPA = (
    r"OPERATORS_(?:LOOKUP|CREATE|COMMIT|DESCRIPTION|VERIFY|TRANSLATE)"
    r"|VM_(?:ADMIN|LOOKUP|PERSISTENCE|CHANGE|REUSE)"
)
_DIAGNOSTICO = re.compile(
    rf"PDV_BEGIN_V1\|({_ETAPA})\|(UNKNOWN|ACCESS_DENIED|IDENTITY|COMMAND_UNAVAILABLE|IO)"
    r"\|([0-9A-F]{8}|-)\|([0-9A-F]{8}|-)\n?"
)


def _falha_vm(proc):
    etapa = proc.stdout.removesuffix("\n")
    if not re.fullmatch(_ETAPA, etapa):
        etapa = "UNKNOWN"
    mensagem = f"Etapa={etapa} EXIT_CODE={proc.returncode}"
    diag = _DIAGNOSTICO.fullmatch(proc.stderr)
    if diag and diag[1] == etapa:
        return f"{mensagem} CLASS={diag[2]} HRESULT={diag[3]} WIN32={diag[4]}"
    return mensagem + " DIAGNOSTIC_UNAVAILABLE"


@pytest.mark.parametrize("erro", [
    "", "SENSIVEL", "PDV_BEGIN_V1|OPERATORS_CREATE|IO|SENSIVEL|-",
    "PDV_BEGIN_V1|VM_ADMIN|IO|80004005|-", "PDV_BEGIN_V1|OPERATORS_CREATE|SENSIVEL|-|-",
    "PDV_BEGIN_V1|OPERATORS_CREATE|IO|80004005|-\nSENSIVEL",
])
def test_diagnostico_vm_descarta_saida_invalida(erro):
    proc = subprocess.CompletedProcess(["SENSIVEL"], 9, "OPERATORS_CREATE\n", erro)
    assert _falha_vm(proc) == "Etapa=OPERATORS_CREATE EXIT_CODE=9 DIAGNOSTIC_UNAVAILABLE"
    proc.stdout = "SENSIVEL"
    assert _falha_vm(proc) == "Etapa=UNKNOWN EXIT_CODE=9 DIAGNOSTIC_UNAVAILABLE"


def test_diagnostico_vm_com_erro_real_sem_mutacao():
    proc = _script(r"""
$script:BeginStage = 'OPERATORS_COMMIT'
try { throw [ComponentModel.Win32Exception]::new(5, 'SENSIVEL') }
catch { $script:BeginStage; Write-BeginDiagnostic $_; exit 1 }
""")
    assert re.fullmatch(
        r"Etapa=OPERATORS_COMMIT EXIT_CODE=1 CLASS=ACCESS_DENIED HRESULT=[0-9A-F]{8} WIN32=00000005",
        _falha_vm(proc),
    )


_ENSAIO_VM = r"""
$script:BeginStage = 'VM_ADMIN'
try {
    Assert-OperatorsAdministrator
    $script:BeginStage = 'VM_LOOKUP'
    $OperatorsGroup = 'PDV' + [guid]::NewGuid().ToString('N').Substring(0, 15)
    if ($null -ne (Open-OperatorsGroup)) { throw 'unexpected collision' }
    $first = Get-OperatorsSid $true
    $script:BeginStage = 'VM_PERSISTENCE'
    $stored = Get-LocalGroup -Name $OperatorsGroup
    if ($stored.Description -cne 'Contas autorizadas a operar o Sistema-PDV' -or
        -not $stored.SID.Equals($first)) { throw 'persistence failed' }
    $script:BeginStage = 'VM_CHANGE'
    Set-LocalGroup -SID $first -Description 'VM preservation test'
    foreach ($create in @($true, $false)) {
        $again = Get-OperatorsSid $create
        $script:BeginStage = 'VM_REUSE'
        if (-not $first.Equals($again) -or
            (Get-LocalGroup -SID $first).Description -cne 'VM preservation test') { throw 'reuse failed' }
    }
    'OK'
} catch {
    $script:BeginStage
    try { Write-BeginDiagnostic $_ } catch { }
    exit 1
}
"""


def ensaio_vm_isolada():
    """Somente em snapshot descartável. Não exclui grupos após falha ou sucesso."""
    try:
        proc = _script(_ENSAIO_VM)
    except (OSError, subprocess.SubprocessError):
        raise SystemExit("Etapa=VM_PROCESS EXIT_CODE=UNAVAILABLE DIAGNOSTIC_UNAVAILABLE") from None
    if proc.returncode != 0 or proc.stdout != "OK\n" or proc.stderr:
        raise SystemExit(_falha_vm(proc))
    print("OK")


if __name__ == "__main__" and sys.argv[1:] == ["--vm-descartavel"]:
    ensaio_vm_isolada()
