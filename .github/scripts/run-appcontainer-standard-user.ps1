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
$perfil = [Environment]::GetFolderPath('UserProfile')
$appLocal = [Environment]::GetFolderPath('LocalApplicationData')
$appRoaming = [Environment]::GetFolderPath('ApplicationData')
if (-not $perfil -or -not $appLocal -or -not $appRoaming -or -not (Test-Path -LiteralPath $perfil -PathType Container)) {
    throw 'Perfil da conta padrao nao carregado.'
}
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
& $PythonPath -B -m pytest -p no:cacheprovider -vv --tb=short "--junitxml=$ReportPath" @testes
exit $LASTEXITCODE
