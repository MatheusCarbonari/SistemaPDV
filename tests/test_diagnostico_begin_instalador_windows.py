"""Diagnóstico do Setup com PowerShell 5.1 e um instalador inerte."""

import os
import re
import subprocess
import sys

import pytest

from tests.test_instalador_windows import SCRIPT_INNO, _localizar_iscc_7
from tests.test_integridade_host_windows import _script

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Exige Windows.")


@pytest.mark.parametrize(("case", "stage", "kind", "native"), [
    ("arguments", "ARGUMENTS", "UNKNOWN", "-"),
    ("preflight", "PREFLIGHT", "UNKNOWN", "-"),
    ("group", "OPERATORS_LOOKUP", "UNKNOWN", "00000020"),
    ("create", "CREATE_DIRECTORY", "IO", "-"),
    ("apply", "APPLY_ACL", "ACCESS_DENIED", "00000005"),
    ("state", "WRITE_INSTALLING", "IO", "-"),
    ("verify", "VERIFY_ACL", "UNKNOWN", "-"),
    ("uuid", "WRITE_ID", "IO", "-"),
])
def test_begin_limita_diagnostico_e_preserva_saida_de_erro(tmp_path, case, stage, kind, native):
    result = _script(r"""
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {
    throw 'O teste exige Windows PowerShell 5.1.'
}
$ProductId = 'teste'
$EnvironmentId = 'teste'
$ProgramDataRoot = $env:PDV_TEST_ROOT
$Utf8NoBom = [Text.UTF8Encoding]::new($false)
$InstallationIdFile = Join-Path $ProgramDataRoot 'missing\id.txt'
function Assert-ContractArguments {
    Write-Output "argumento SENSIVEL"
    Write-Warning "caminho SENSIVEL"
    if ($env:PDV_TEST_CASE -eq 'arguments') { throw 'C:\SENSIVEL\segredo' }
}
function Assert-NewInstallation {
    if ($env:PDV_TEST_CASE -eq 'preflight') { throw 'Operador SENSIVEL' }
}
function Get-OperatorsSid($create) {
    if ($env:PDV_TEST_CASE -eq 'group') { throw [ComponentModel.Win32Exception]::new(32, 'SENSIVEL') }
    return 'dummy'
}
function New-Item($ItemType, $Path, $ErrorAction) {
    if ($env:PDV_TEST_CASE -eq 'create') { throw [IO.IOException]::new('SENSIVEL') }
}
function Set-DirectoryContract($path, $sid, $rights) {
    if ($env:PDV_TEST_CASE -eq 'apply') { throw [ComponentModel.Win32Exception]::new(5, 'SENSIVEL') }
}
function Write-NewUtf8Json($path, $document) {
    if ($env:PDV_TEST_CASE -eq 'state') { throw [IO.IOException]::new('SENSIVEL') }
}
function Assert-DirectoryContract($path, $sid, $rights, $allow) {
    if ($env:PDV_TEST_CASE -eq 'verify') { throw 'ACL SENSIVEL' }
}
Invoke-BeginProvisioning
exit 0
""", PDV_TEST_ROOT=str(tmp_path), PDV_TEST_CASE=case)
    assert result.returncode == 1
    assert result.stdout == ""
    assert re.fullmatch(rf"PDV_BEGIN_V1\|{stage}\|{kind}\|[0-9A-F]{{8}}\|{native}\n", result.stderr)
    assert not (tmp_path / "missing" / "id.txt").exists()


def test_falha_ao_gerar_diagnostico_preserva_saida_de_erro():
    result = _script(r"""
function Assert-ContractArguments { throw 'SENSIVEL original' }
function Write-BeginDiagnostic($failure) { throw 'SENSIVEL durante diagnóstico' }
Invoke-BeginProvisioning
exit 0
""")
    assert result.returncode == 1
    assert result.stdout == result.stderr == ""


@pytest.fixture(scope="module")
def inno_capture_probe(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("inno-capture")
    compiler = _localizar_iscc_7()
    if compiler is None:
        pytest.skip("Inno Setup 7 ausente")
    ps = tmp_path / "simulated-helper.ps1"
    ps.write_text(r"""
param([string]$Case)
$valid = 'PDV_BEGIN_V1|APPLY_ACL|UNKNOWN|80004005|00000020'
switch ($Case) {
    'success' { exit 0 }
    'valid' { [Console]::Error.WriteLine($valid); exit 9 }
    'operators' { [Console]::Error.WriteLine($valid.Replace('APPLY_ACL', 'OPERATORS_TRANSLATE')); exit 9 }
    'absent' { exit 9 }
    'sensitive' { [Console]::Error.WriteLine('PDV_BEGIN_V1|APPLY_ACL|UNKNOWN|C:\SENSIVEL\secret|00000020'); exit 9 }
    'unknown_stage' { [Console]::Error.WriteLine($valid.Replace('APPLY_ACL', 'OTHER')); exit 9 }
    'unknown_class' { [Console]::Error.WriteLine($valid.Replace('UNKNOWN', 'PASSWORD')); exit 9 }
    'extra_field' { [Console]::Error.WriteLine($valid + '|SENSIVEL'); exit 9 }
    'two_lines' { [Console]::Error.WriteLine($valid); [Console]::Error.WriteLine('SENSIVEL'); exit 9 }
    'stdout' { [Console]::WriteLine('SENSIVEL'); [Console]::Error.WriteLine($valid); exit 9 }
    'conflicting' { [Console]::Error.WriteLine($valid); exit 0 }
    'excess' { [Console]::Error.WriteLine(($valid + ('SENSIVEL' * 32))); exit 9 }
    'capture_limit' {
        # Exerce o limite nativo de linhas sem transferir 10 MB pelo pipe.
        $bytes = [Text.Encoding]::ASCII.GetBytes(([string][char]10) * 1000000)
        $stream = [Console]::OpenStandardError()
        try { $stream.Write($bytes, 0, $bytes.Length) } catch { }
        exit 9
    }
}
""", encoding="utf-8")
    source = SCRIPT_INNO.read_text(encoding="utf-8")
    capture = source[source.index("function TakeBeginField"):source.index("function AcquireAdministrativeMutex")]
    probe = tmp_path / "capture.iss"
    probe.write_text(
        "[Setup]\nAppName=Begin Capture Probe\nAppVersion=1\nDefaultDirName={tmp}\\Unused\n"
        "PrivilegesRequired=lowest\nOutputDir=.\nOutputBaseFilename=capture-probe\n"
        "Uninstallable=no\n[Code]\n" + capture + r"""
function InitializeSetup(): Boolean;
var
  Scenario, Filename, Diagnostic: String;
begin
  Scenario := ExpandConstant('{param:Case|absent}');
  Filename := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
  if Scenario = 'start_failure' then
    Filename := ExpandConstant('{src}\missing.exe');
  if CaptureBegin(Filename, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
       ExpandConstant('{src}\simulated-helper.ps1') + '" ' + Scenario, Diagnostic) then
    Log('PDV_TEST=CONTINUE')
  else
    Log('PDV_TEST=BLOCKED ' + Diagnostic);
  Result := False;
end;
""",
        encoding="utf-8",
    )
    proc = subprocess.run([str(compiler), "/Qp", str(probe)], check=False, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return tmp_path / "capture-probe.exe"


@pytest.mark.parametrize(("case", "expected"), [
    ("success", "CONTINUE"),
    ("valid", "BLOCKED APPLY_ACL/UNKNOWN HRESULT=80004005 WIN32=00000020"),
    ("operators", "BLOCKED OPERATORS_TRANSLATE/UNKNOWN HRESULT=80004005 WIN32=00000020"),
    ("absent", "BLOCKED DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("sensitive", "BLOCKED DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("unknown_stage", "BLOCKED DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("unknown_class", "BLOCKED DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("extra_field", "BLOCKED DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("two_lines", "BLOCKED DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("stdout", "BLOCKED APPLY_ACL/UNKNOWN HRESULT=80004005 WIN32=00000020"),
    ("conflicting", "BLOCKED UNEXPECTED_STDERR"),
    ("excess", "BLOCKED DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("capture_limit", "BLOCKED CAPTURE_UNAVAILABLE"),
    ("start_failure", "BLOCKED PROCESS_NOT_STARTED WIN32=2"),
])
def test_inno_real_bloqueia_falha_e_registra_apenas_protocolo(inno_capture_probe, case, expected):
    log = inno_capture_probe.parent / f"{case}.log"
    proc = subprocess.run([
        str(inno_capture_probe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        f"/LOG={log}", f"/Case={case}",
    ], check=False, env={key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}, timeout=60)
    assert proc.returncode != 0  # InitializeSetup sempre encerra a sonda antes de instalar.
    output = log.read_text(encoding="utf-8-sig")
    records = [line.split("PDV_TEST=", 1)[1] for line in output.splitlines() if "PDV_TEST=" in line]
    assert records == [expected]
    assert "SENSIVEL" not in output
