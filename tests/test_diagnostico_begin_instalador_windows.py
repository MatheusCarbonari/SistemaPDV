"""Diagnóstico do Setup com PowerShell 5.1 e um instalador inerte."""

import os
import re
import shutil
import subprocess
import sys

import pytest

from tests.test_instalador_windows import SCRIPT_INNO, _localizar_iscc_7
from tests.test_integridade_host_windows import _CARREGAR_HELPER, _script
from tests.test_provisionamento_payload_windows import HELPER

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Exige Windows.")


@pytest.mark.parametrize(("case", "stage", "kind", "native"), [
    ("arguments", "ARGUMENTS", "UNKNOWN", "-"),
    ("preflight", "PREFLIGHT", "UNKNOWN", "-"),
    ("group", "OPERATORS_LOOKUP", "UNKNOWN", "00000020"),
    ("create", "CREATE_DIRECTORY", "IO", "-"),
    ("apply", "APPLY_ACL", "ACCESS_DENIED", "00000005"),
    ("state", "WRITE_INSTALLING", "IO", "-"),
    ("verify", "VERIFY_ACL", "UNKNOWN", "-"),
    ("registry", "REGISTRY_CATALOG", "UNKNOWN", "-"),
    ("uuid", "WRITE_ID", "IO", "-"),
])
def test_begin_limita_diagnostico_e_preserva_saida_de_erro(tmp_path, case, stage, kind, native):
    result = _script(r"""
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {
    throw 'O teste exige Windows PowerShell 5.1.'
}
$ProductId = 'teste'
$MutexOwnedByInstaller = $true
$HostIntegritySha256 = 'a' * 64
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
function Publish-InstallationAnchors($newId, $operatorsSid) {
    if ($env:PDV_TEST_CASE -eq 'registry') { throw 'SENSIVEL' }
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
def child_exe(tmp_path_factory):
    exe = tmp_path_factory.mktemp("host-test") / "Sistema-PDV-Maintenance.exe"
    proc = _script(r"""
Add-Type -OutputAssembly $env:PDV_TEST_EXE -OutputType ConsoleApplication -TypeDefinition '
using System;
using System.IO;
using System.Threading;
public static class HostProbe {
    static void Flood(TextWriter dst) {
        string block = "SENSIVEL" + new String((char)88, 16384);
        for (int i = 0; i < 512; i++) dst.Write(block);
        dst.Flush();
    }
    public static int Main() {
        string mode = File.ReadAllText("case.txt");
        if (mode == "timeout") { Thread.Sleep(30000); return 10; }
        if (mode == "flood") {
            Thread t = new Thread(() => Flood(Console.Error));
            t.Start(); Flood(Console.Out); t.Join();
            return 10;
        }
        if (mode == "reject") {
            Console.Error.WriteLine("SENSIVEL");
            return 1;
        }
        if (mode == "noise") { Console.Out.Write("SENSIVEL"); return 10; }
        return Int32.Parse(mode);
    }
}
'
""", PDV_TEST_EXE=str(exe))
    assert proc.returncode == 0, proc.stderr
    return exe


def _install_child(root, exe, mode):
    folder = root / "maintenance"
    folder.mkdir()
    if mode != "missing":
        shutil.copyfile(exe, folder / exe.name)
    (folder / "case.txt").write_text(mode, encoding="ascii")


_PROBE = r"""
$InstallRoot = $env:PDV_TEST_ROOT
function Assert-ContractArguments {}
function Complete-Provisioning {
    $script:FinalStage = "FINAL_GRAPHIC_PROBE"
    if ((Invoke-GraphicSetupHost '') -ne 10) { throw 'unexpected return' }
}
Invoke-FinalProvisioning
exit 0
"""


@pytest.mark.parametrize(("mode", "failure"), [
    ("10", None), ("1", "REJECTED"), ("reject", "REJECTED"), ("5", "ACCESS_DENIED"),
    ("0", "UNEXPECTED_EXIT"), ("87", "UNEXPECTED_EXIT"), ("noise", "OUTPUT_INVALID"),
    ("flood", "OUTPUT_INVALID"), ("timeout", "TIMEOUT"), ("missing", "START_FAILED"),
])
def test_host_real_isola_canais(tmp_path, child_exe, mode, failure):
    _install_child(tmp_path, child_exe, mode)
    # Reduz somente o prazo da cópia em memória, sem parâmetro no Setup.
    limit = r"""
$body = ${function:Invoke-GraphicSetupHost}.ToString()
if (-not $body.Contains('$timeout = 600000')) { throw 'missing deadline' }
${function:Invoke-GraphicSetupHost} = [scriptblock]::Create($body.Replace('$timeout = 600000', '$timeout = 1500'))
""" if mode == "timeout" else ""
    proc = _script(limit + _PROBE, PDV_TEST_ROOT=str(tmp_path))
    assert proc.stdout == ""
    assert proc.returncode == (1 if failure else 0)
    assert proc.stderr == (f"PDV_FINAL_V1|FINAL_GRAPHIC_PROBE|HOST_{failure}|-|-\n" if failure else "")


@pytest.fixture(scope="module")
def inno_capture_probe(tmp_path_factory, child_exe):
    tmp_path = tmp_path_factory.mktemp("inno-capture")
    compiler = _localizar_iscc_7()
    if compiler is None:
        pytest.skip("Inno Setup 7 ausente")
    _install_child(tmp_path, child_exe, "reject")
    ps = tmp_path / "simulated-helper.ps1"
    ps.write_text(r"""
param([string]$Case)
if ($Case -eq 'final_child') {
""" + _CARREGAR_HELPER + _PROBE + r"""
}
$valid = 'PDV_BEGIN_V1|APPLY_ACL|UNKNOWN|80004005|00000020'
$final = 'PDV_FINAL_V1|FINAL_PUBLISH_IDLE|ARGUMENT|80070057|-'
switch ($Case) {
    'final_host_code' { [Console]::Error.WriteLine('PDV_FINAL_V1|FINAL_GRAPHIC_PROBE|HOST_REJECTED|00000001|-'); exit 1 }
    'final_host_stage' { [Console]::Error.WriteLine('PDV_FINAL_V1|FINAL_RELEASE|HOST_REJECTED|-|-'); exit 1 }
    'final_ok' { exit 0 }
    'final_replace' { [Console]::Error.WriteLine($final); exit 1 }
    'final_release' { [Console]::Error.WriteLine($final.Replace('PUBLISH_IDLE','RELEASE')); exit 1 }
    'final_probe' { [Console]::Error.WriteLine($final.Replace('PUBLISH_IDLE','GRAPHIC_PROBE')); exit 1 }
    'final_wrong_mode' { [Console]::Error.WriteLine($valid); exit 1 }
    'final_conflict' { [Console]::Error.WriteLine($final); exit 0 }
    'final_exit' { [Console]::Error.WriteLine($final); exit 9 }
    'final_stdout' { [Console]::WriteLine('SENSIVEL'); exit 0 }
    'final_bad' { [Console]::Error.WriteLine($final.Replace('80070057','SENSIVEL')); exit 1 }
    'final_stage' { [Console]::Error.WriteLine($final.Replace('PUBLISH_IDLE','SENSIVEL')); exit 1 }
    'final_missing' { exit 1 }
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
    capture = source[source.index("function TakeBeginField"):source.index("function AcquireExclusiveMutex")]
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
  if Pos('final_', Scenario) = 1 then
  begin
    if CaptureProvisioning(Filename, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
         ExpandConstant('{src}\simulated-helper.ps1') + '" ' + Scenario, True, Diagnostic) then
      Log('PDV_TEST=CONTINUE')
    else if Pos('antes da', FinalFailureMessage(Diagnostic)) > 0 then
      Log('PDV_TEST=BEFORE ' + Diagnostic)
    else if Pos('incerto', FinalFailureMessage(Diagnostic)) > 0 then
      Log('PDV_TEST=UNCERTAIN ' + Diagnostic);
  end
  else if CaptureBegin(Filename, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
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
    ("final_child", "BEFORE FINAL_GRAPHIC_PROBE/HOST_REJECTED"),
    ("final_host_code", "UNCERTAIN DIAGNOSTIC_UNAVAILABLE EXIT_CODE=1"),
    ("final_host_stage", "UNCERTAIN DIAGNOSTIC_UNAVAILABLE EXIT_CODE=1"),
    ("final_ok", "CONTINUE"),
    ("final_replace", "UNCERTAIN FINAL_PUBLISH_IDLE/ARGUMENT HRESULT=80070057 WIN32=-"),
    ("final_release", "UNCERTAIN FINAL_RELEASE/ARGUMENT HRESULT=80070057 WIN32=-"),
    ("final_probe", "BEFORE FINAL_GRAPHIC_PROBE/ARGUMENT HRESULT=80070057 WIN32=-"),
    ("final_wrong_mode", "UNCERTAIN DIAGNOSTIC_UNAVAILABLE EXIT_CODE=1"),
    ("final_conflict", "UNCERTAIN UNEXPECTED_STDERR"),
    ("final_exit", "UNCERTAIN DIAGNOSTIC_UNAVAILABLE EXIT_CODE=9"),
    ("final_stdout", "UNCERTAIN UNEXPECTED_STDOUT"),
    ("final_bad", "UNCERTAIN DIAGNOSTIC_UNAVAILABLE EXIT_CODE=1"),
    ("final_stage", "UNCERTAIN DIAGNOSTIC_UNAVAILABLE EXIT_CODE=1"),
    ("final_missing", "UNCERTAIN DIAGNOSTIC_UNAVAILABLE EXIT_CODE=1"),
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
    ], check=False, env={
        **{key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"},
        "PDV_TEST_HELPER": str(HELPER), "PDV_TEST_ROOT": str(inno_capture_probe.parent),
    }, timeout=60)
    assert proc.returncode != 0  # InitializeSetup sempre encerra a sonda antes de instalar.
    output = log.read_text(encoding="utf-8-sig")
    records = [line.split("PDV_TEST=", 1)[1] for line in output.splitlines() if "PDV_TEST=" in line]
    assert records == [expected]
    assert "SENSIVEL" not in output
