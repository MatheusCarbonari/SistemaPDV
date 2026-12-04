# Processo filho com perfil de conta local padrao.
param(
    [Parameter(Mandatory = $true)][string]$PythonPath,
    [Parameter(Mandatory = $true)][string]$WorkspacePath,
    [Parameter(Mandatory = $true)][string]$ReportPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$identidade = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identidade)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'O executor ainda possui privilegios administrativos.'
}
# Validar hive de registro e ProfileList pelo SID do usuario efetivo.
# A API de pastas conhecidas pode retornar vazio no primeiro logon.
$sid = $identidade.User.Value
$hiveCarregado = Test-Path -LiteralPath "Registry::HKEY_USERS\$sid"
$registroPerfil = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid"
$temRegistroPerfil = Test-Path -LiteralPath $registroPerfil
Write-Host "PERFIL_CONTA_PADRAO: hive_carregado=$hiveCarregado perfil_registrado=$temRegistroPerfil"
if (-not $hiveCarregado -or -not $temRegistroPerfil) {
    throw 'Perfil e hive de registro da conta padrao nao estao carregados.'
}
$perfil = [Environment]::ExpandEnvironmentVariables(
    (Get-ItemProperty -LiteralPath $registroPerfil).ProfileImagePath
)
if (-not [IO.Path]::IsPathRooted($perfil) -or -not (Test-Path -LiteralPath $perfil -PathType Container)) {
    throw 'Diretorio de perfil para o SID corrente nao esta disponivel.'
}
$appLocal = Join-Path $perfil 'AppData\Local'
$appRoaming = Join-Path $perfil 'AppData\Roaming'
New-Item -ItemType Directory -Path $appLocal -Force | Out-Null
New-Item -ItemType Directory -Path $appRoaming -Force | Out-Null
$env:USERPROFILE = $perfil
$env:HOME = $perfil
$env:LOCALAPPDATA = $appLocal
$env:APPDATA = $appRoaming
$env:TEMP = Join-Path $appLocal 'Temp'
$env:TMP = $env:TEMP
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
New-Item -ItemType Directory -Path $env:TEMP -Force | Out-Null
Set-Location -LiteralPath $WorkspacePath

& $PythonPath -B -c "from services import diagnostico_win32 as w; d=w.token(w.current()); assert not d['elevado'] and not d['container'], 'token do executor elevado'; print('CONTA_PADRAO_COMPROVADA: token nao elevado')"
if ($LASTEXITCODE -ne 0) { throw 'Token do executor nao foi comprovado.' }

$testes = @(
    'tests/test_integridade_host_windows.py::test_sid_diagnostico_e_deterministico_e_recusa_perfil_existente',
    'tests/test_integridade_host_windows.py::test_dacl_efetiva_com_appcontainer_real_suspenso'
)
Write-Host 'SONDAGEM_PROCESSO_FILHO_CONTA_PADRAO:'
& $PythonPath -B -c "import runpy; runpy.run_path('.github/scripts/diagnostico_appcontainer_runner.py', run_name='__main__')"
if ($LASTEXITCODE -ne 0) { Write-Warning 'Sondagem nao concluida; criterio do pytest permanece inalterado.' }

& $PythonPath -B -m pytest -p no:cacheprovider -vv --tb=short "--junitxml=$ReportPath" @testes
exit $LASTEXITCODE
