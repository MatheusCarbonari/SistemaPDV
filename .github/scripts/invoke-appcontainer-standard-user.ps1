# Conta Windows padrao efemera, apenas em VM GitHub-hosted.
param(
    [Parameter(Mandatory = $true)][string]$PythonPath,
    [Parameter(Mandatory = $true)][string]$WorkspacePath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'Exige GitHub Actions em VM hospedada pelo GitHub.'
}
if (-not [IO.Path]::IsPathRooted($PythonPath) -or -not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw 'Python absoluto nao encontrado.'
}
if (-not [IO.Path]::IsPathRooted($WorkspacePath) -or -not (Test-Path -LiteralPath (Join-Path $WorkspacePath 'tests/test_integridade_host_windows.py'))) {
    throw 'Checkout de teste nao identificado.'
}

$sufixo = [guid]::NewGuid().ToString('N').Substring(0, 12)
$usuario = "pdvci$sufixo"
$saida = Join-Path $env:RUNNER_TEMP "pdv-appcontainer-$sufixo"
$logStdout = Join-Path $saida 'stdout.txt'
$logStderr = Join-Path $saida 'stderr.txt'
$relatorio = Join-Path $saida 'appcontainer-results.xml'
$destinoRelatorio = Join-Path $WorkspacePath 'appcontainer-results.xml'
$criado = $false
$codigoSaida = $null
$falhaLimpeza = $null

try {
    New-Item -ItemType Directory -Path $saida -Force | Out-Null
    $senhaTexto = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(36)) + 'aA1!'
    $senhaProtegida = ConvertTo-SecureString $senhaTexto -AsPlainText -Force
    $senhaTexto = $null
    $conta = New-LocalUser -Name $usuario -Password $senhaProtegida -UserMayNotChangePassword -Description 'Conta efemera de testes AppContainer CI'
    $criado = $true

    $grupoUsuarios = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
    $membros = @(Get-LocalGroupMember -SID $grupoUsuarios)
    if (@($membros | Where-Object { $_.SID.Value -eq $conta.SID.Value }).Count -eq 0) {
        Add-LocalGroupMember -SID $grupoUsuarios -Member $conta
    }

    # Leitura especifica da copia do checkout, escrita em diretorio de resultado.
    & icacls.exe $WorkspacePath /grant:r "*$($conta.SID.Value):(OI)(CI)RX" /T /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Nao foi possivel conceder leitura ao checkout.' }
    & icacls.exe $saida /grant:r "*$($conta.SID.Value):(OI)(CI)M" /T /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Nao foi possivel preparar a pasta de saida.' }

    $credencial = [pscredential]::new("$env:COMPUTERNAME\$usuario", $senhaProtegida)
    $trabalhador = Join-Path $WorkspacePath '.github/scripts/run-appcontainer-standard-user.ps1'
    $powerShell = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $argumentos = @(
        '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
        '-File', ('"' + $trabalhador + '"'),
        '-PythonPath', ('"' + $PythonPath + '"'),
        '-WorkspacePath', ('"' + $WorkspacePath + '"'),
        '-ReportPath', ('"' + $relatorio + '"')
    )

    Write-Host 'Executando os dois testes AppContainer sob conta padrao, com perfil carregado.'
    $processo = Start-Process -FilePath $powerShell -Credential $credencial -LoadUserProfile -WorkingDirectory $WorkspacePath -ArgumentList $argumentos -Wait -PassThru -RedirectStandardOutput $logStdout -RedirectStandardError $logStderr
    $codigoSaida = $processo.ExitCode
}
finally {
    if (Test-Path -LiteralPath $logStdout) {
        Write-Host '=== Saida da conta padrao ==='
        Get-Content -LiteralPath $logStdout
    }
    if (Test-Path -LiteralPath $logStderr) {
        Write-Host '=== Erros da conta padrao ==='
        Get-Content -LiteralPath $logStderr
    }
    if (Test-Path -LiteralPath $relatorio) {
        Copy-Item -LiteralPath $relatorio -Destination $destinoRelatorio -Force
    }
    if ($criado) {
        try {
            Remove-LocalUser -Name $usuario -ErrorAction Stop
            Write-Host 'Conta local temporaria removida.'
        }
        catch {
            $falhaLimpeza = 'Nao foi possivel remover a conta temporaria; runner deve ser descartado.'
            Write-Error -Message $falhaLimpeza -ErrorAction Continue
        }
    }
}

if ($falhaLimpeza) { throw $falhaLimpeza }
if ($null -eq $codigoSaida -or $codigoSaida -ne 0) {
    throw "Testes sob conta padrao nao foram aprovados (codigo: $codigoSaida)."
}
