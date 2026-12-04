"""Testes do verificador real em Windows PowerShell 5.1, sem instalar o PDV."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest

from services.layout_publicavel_service import criar_identificador_versao
from tools.instalador_windows import gerar_integridade_payload


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Exige Windows.")
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
    r"System32\WindowsPowerShell\v1.0\powershell.exe"
)
HELPER = Path(__file__).resolve().parents[1] / "installer/windows/provision_installation.ps1"
APP_VERSION = "0.1.0"
BUILD_ID = "win-test"
VERSION_ID = criar_identificador_versao(APP_VERSION, BUILD_ID)


@pytest.fixture
def layout(tmp_path):
    distribuicao = tmp_path / "dist"
    payload = distribuicao / "Sistema-PDV"
    diretorio = payload / "_internal" / "lib"
    diretorio.mkdir(parents=True)
    (payload / "Sistema-PDV.exe").write_bytes(b"executavel simulado")
    (diretorio / "runtime.dll").write_bytes(b"runtime de teste")
    inventario = gerar_integridade_payload(
        distribuicao, versao_aplicativo=APP_VERSION, build_id=BUILD_ID
    )
    raiz = tmp_path / "instalacao"
    versoes = raiz / "versions"
    versoes.mkdir(parents=True)
    versao = payload.rename(versoes / VERSION_ID)
    integridade = raiz / "maintenance" / "integrity"
    integridade.mkdir(parents=True)
    caminho = inventario.rename(integridade / f"{VERSION_ID}.json")
    return raiz, versao, hashlib.sha256(caminho.read_bytes()).hexdigest()


def _powershell(comando, **variaveis):
    # O Windows PowerShell precisa montar seu próprio caminho de módulos.
    ambiente = {
        nome: valor
        for nome, valor in {**os.environ, **variaveis}.items()
        if nome.upper() != "PSMODULEPATH"
    }
    return subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", comando],
        env=ambiente,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def test_powershell_usa_modulos_nativos_sem_alterar_ambiente_python(monkeypatch, tmp_path):
    modulo_herdado = str(tmp_path / "PowerShell7" / "Modules")
    caminho_herdado = os.pathsep.join(
        filter(None, (modulo_herdado, os.environ.get("PSModulePath")))
    )
    monkeypatch.setenv("PSModulePath", caminho_herdado)

    resultado = _powershell(
        r"""
        $ErrorActionPreference = 'Stop'
        if (($env:PSModulePath -split ';') -contains $env:PDV_TEST_MODULO_HERDADO) {
            throw 'O subprocesso herdou o caminho de módulos do Python.'
        }
        $stream = [IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes('Sistema-PDV'))
        try { (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash }
        finally { $stream.Dispose() }
        """,
        PDV_TEST_MODULO_HERDADO=modulo_herdado,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert resultado.stdout.strip().lower() == hashlib.sha256(b"Sistema-PDV").hexdigest()
    assert os.environ["PSModulePath"] == caminho_herdado


def _validar(layout):
    raiz, _, sha256 = layout
    # Carrega apenas as funções reais do helper. O despacho de modos do
    # instalador não participa e nenhum registro, ACL ou estado real é alterado.
    return _powershell(
        r"""
        [Console]::OutputEncoding = [Text.Encoding]::UTF8
        $ErrorActionPreference = 'Stop'
        Set-StrictMode -Version 3.0
        $tokens = $null
        $errors = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseInput(
            [IO.File]::ReadAllText($env:PDV_TEST_HELPER), [ref]$tokens, [ref]$errors
        )
        if ($errors.Count) { throw $errors[0].Message }
        $functions = @('Assert-RegularEntry', 'Initialize-PayloadFileReader',
            'Read-AuthenticatedInventory', 'Assert-InventoryTree', 'Assert-PayloadIntegrity')
        foreach ($name in $functions) {
            $definition = $ast.Find({
                param($node)
                $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
                $node.Name -eq $name
            }, $false)
            if (-not $definition) { throw "Funcao ausente: $name" }
            . ([scriptblock]::Create($definition.Extent.Text))
        }
        $InstallRoot = $env:PDV_TEST_INSTALL_ROOT
        $VersionId = $env:PDV_TEST_VERSION_ID
        $ApplicationVersion = $env:PDV_TEST_APPLICATION_VERSION
        $BuildId = $env:PDV_TEST_BUILD_ID
        $PackageId = "initial-$BuildId"
        $ProductId = '62d747d5-49e6-47f8-9371-a8377c5857e2'
        $IntegritySha256 = $env:PDV_TEST_INTEGRITY_SHA256
        try {
            Assert-PayloadIntegrity
        }
        catch {
            [Console]::Error.WriteLine($_.Exception.Message)
            exit 1
        }
        """,
        PDV_TEST_HELPER=str(HELPER),
        PDV_TEST_INSTALL_ROOT=str(raiz),
        PDV_TEST_VERSION_ID=VERSION_ID,
        PDV_TEST_APPLICATION_VERSION=APP_VERSION,
        PDV_TEST_BUILD_ID=BUILD_ID,
        PDV_TEST_INTEGRITY_SHA256=sha256,
    )


def _assert_recusado(layout, motivo):
    resultado = _validar(layout)
    assert resultado.returncode == 1, resultado.stdout
    assert motivo in resultado.stderr, resultado.stderr


def test_provisionamento_aceita_payload_legitimo_com_subdiretorios(layout):
    resultado = _validar(layout)
    assert resultado.returncode == 0, resultado.stderr


def test_provisionamento_recusa_diretorio_vazio_fora_do_inventario(layout):
    _, payload, _ = layout
    (payload / "_internal" / "extra").mkdir()
    _assert_recusado(layout, "diretório inesperado ou incompatível")


def test_provisionamento_recusa_diretorio_no_lugar_de_arquivo(layout):
    _, payload, _ = layout
    executavel = payload / "Sistema-PDV.exe"
    executavel.unlink()
    executavel.mkdir()
    _assert_recusado(layout, "diretório inesperado ou incompatível")


def test_provisionamento_recusa_arquivo_extra(layout):
    _, payload, _ = layout
    (payload / "_internal" / "extra.dll").write_bytes(b"nao declarado")
    _assert_recusado(layout, "arquivo inesperado ou incompatível")


def test_provisionamento_recusa_arquivo_declarado_ausente(layout):
    _, payload, _ = layout
    (payload / "_internal" / "lib" / "runtime.dll").unlink()
    _assert_recusado(layout, "arquivos ausentes ou inesperados")


def test_provisionamento_recusa_hash_divergente_com_mesmo_tamanho(layout):
    _, payload, _ = layout
    (payload / "_internal" / "lib" / "runtime.dll").write_bytes(b"runtime adulter!")
    _assert_recusado(layout, "diverge do inventário protegido")


def test_provisionamento_recusa_junction_intermediaria_real(layout, tmp_path):
    _, payload, _ = layout
    diretorio = payload / "_internal" / "lib"
    destino = diretorio.rename(tmp_path / "alvo-junction")
    resultado = _powershell(
        """
        $ErrorActionPreference = 'Stop'
        New-Item -ItemType Junction -Path $env:PDV_TEST_LINK -Target $env:PDV_TEST_TARGET |
            Out-Null
        """,
        PDV_TEST_LINK=str(diretorio),
        PDV_TEST_TARGET=str(destino),
    )
    if resultado.returncode:
        pytest.skip(f"Homologação em VM: junction indisponível ({resultado.stderr.strip()}).")
    assert diretorio.is_junction()
    _assert_recusado(layout, "link ou redirecionamento")


def test_provisionamento_recusa_link_simbolico_de_arquivo_real(layout, tmp_path):
    _, payload, _ = layout
    arquivo = payload / "_internal" / "lib" / "runtime.dll"
    destino = arquivo.rename(tmp_path / "alvo.dll")
    try:
        arquivo.symlink_to(destino)
    except OSError as erro:
        pytest.skip(f"Homologação em VM: symlink indisponível ({erro}).")
    _assert_recusado(layout, "link ou redirecionamento")


def test_provisionamento_recusa_hardlink_adicional_fora_do_payload(layout, tmp_path):
    _, payload, _ = layout
    arquivo = payload / "_internal" / "lib" / "runtime.dll"
    try:
        os.link(arquivo, tmp_path / "outro-nome.dll")
    except OSError as erro:
        pytest.skip(f"Homologação em VM: hard link indisponível ({erro}).")
    assert arquivo.stat().st_nlink == 2
    _assert_recusado(layout, "exatamente um vinculo fisico")
