# Piloto de CI: executa testes Windows reais com conta LOCAL PADRAO efemera.
# Nao modifica os testes nem politicas de UAC/seguranca do host.
# Execucao restrita a runner GitHub descartavel; nunca executar em host comercial.
param(
    [Parameter(Mandatory=$true)][string]$Python
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if (-not $env:GITHUB_ACTIONS -or -not $env:RUNNER_TEMP -or -not $env:GITHUB_WORKSPACE) {
    throw 'Este piloto exige runner GitHub Actions.'
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Python selecionado nao encontrado.'
}

$nome = 'pdvci' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$identidade = "$env:COMPUTERNAME\$nome"
$senha = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(48))
$segura = ConvertTo-SecureString $senha -AsPlainText -Force
$senha = $null
$criada = $false
$saida = Join-Path $env:RUNNER_TEMP "pdv-standard-$nome"
$relatorio = Join-Path $saida 'appcontainer-results.xml'

try {
    New-LocalUser -Name $nome -Password $segura -PasswordNeverExpires -AccountNeverExpires -UserMayNotChangePassword | Out-Null
    $criada = $true
    # Provisiona o perfil de primeira utilizacao antes de carregar HKCU.
    # CreateProfile exige admin, usado somente na VM descartavel do runner.
    Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class PdvCiUserProfile {
    [DllImport("userenv.dll", CharSet = CharSet.Unicode)]
    public static extern int CreateProfile(string sid, string user, StringBuilder path, uint pathLength);
}
'@
    $sidUsuario = (Get-LocalUser -Name $nome).SID.Value
    $caminhoPerfil = [Text.StringBuilder]::new(1024)
    $hresult = [PdvCiUserProfile]::CreateProfile(
        $sidUsuario, $nome, $caminhoPerfil, [uint32]$caminhoPerfil.Capacity
    )
    if ($hresult -ne 0) {
        throw ('Falha ao provisionar perfil padrao: HRESULT 0x{0:x8}' -f ($hresult -band 0xffffffff))
    }
    # A conta nao recebe associacao ao grupo Administradores.
    $membros = @(Get-LocalGroupMember -Group 'Administrators' -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -eq $identidade })
    if ($membros.Count -gt 0) { throw 'Conta de testes inesperadamente administrativa.' }

    $null = New-Item -ItemType Directory -Path $saida -Force
    # Nao expor arquivos temporarios de teste a outros usuarios comuns da VM.
    & icacls.exe $saida /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "${identidade}:(OI)(CI)M" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao preparar ACL da area temporaria.' }

    $filho = Join-Path $saida 'executar-como-padrao.ps1'
    @'
param([Parameter(Mandatory=$true)][string]$Python, [Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference = 'Stop'
$env:TEMP = $Output
$env:TMP = $Output
# Perfil da conta inicializado por CreateProfile e carregado pelo processo.
$env:LOCALAPPDATA = [Environment]::GetFolderPath('LocalApplicationData')
if (-not $env:LOCALAPPDATA -or -not (Test-Path -LiteralPath $env:LOCALAPPDATA)) {
    throw 'Perfil LocalAppData da conta padrao indisponivel.'
}
$testes = @(
    'tests/test_integridade_host_windows.py::test_sid_diagnostico_e_deterministico_e_recusa_perfil_existente',
    'tests/test_integridade_host_windows.py::test_dacl_efetiva_com_appcontainer_real_suspenso'
)
& $Python -B -m pytest -p no:cacheprovider -vv --tb=short --basetemp (Join-Path $Output 'pytest-temp') --junitxml (Join-Path $Output 'appcontainer-results.xml') @testes *> (Join-Path $Output 'pytest.log')
exit $LASTEXITCODE
'@ | Set-Content -LiteralPath $filho -Encoding UTF8

    $credencial = [pscredential]::new($identidade, $segura)
    $argumentos = @(
        '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
        '-File', "`"$filho`"", '-Python', "`"$Python`"", '-Output', "`"$saida`""
    )
    Write-Host 'Executando 2 testes em conta Windows local padrao, perfil carregado.'
    $processo = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') `
        -ArgumentList $argumentos -Credential $credencial -LoadUserProfile `
        -WorkingDirectory $env:GITHUB_WORKSPACE -Wait -PassThru `
        -RedirectStandardOutput (Join-Path $saida 'child-stdout.log') `
        -RedirectStandardError (Join-Path $saida 'child-stderr.log')
    if (Test-Path -LiteralPath (Join-Path $saida 'pytest.log')) {
        Get-Content -LiteralPath (Join-Path $saida 'pytest.log')
    }
    if (Test-Path -LiteralPath (Join-Path $saida 'child-stderr.log')) {
        Get-Content -LiteralPath (Join-Path $saida 'child-stderr.log')
    }
    if (Test-Path -LiteralPath $relatorio) {
        Copy-Item -LiteralPath $relatorio -Destination (Join-Path $env:GITHUB_WORKSPACE 'appcontainer-results.xml') -Force
    }
    if ($processo.ExitCode -ne 0) {
        throw "A execucao na conta padrao falhou (codigo $($processo.ExitCode))."
    }
    if (-not (Test-Path -LiteralPath $relatorio)) {
        throw 'Execucao sem relatorio JUnit.'
    }
}
finally {
    if ($criada) {
        Remove-LocalUser -Name $nome -ErrorAction Stop
    }
}
