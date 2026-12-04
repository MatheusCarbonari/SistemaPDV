"""Contrato do host e verificadores reais do Windows, com arquivos inertes."""

from contextlib import ExitStack
import hashlib
import os
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest

from services.integridade_host_service import validar_integridade_host
from services.layout_publicavel_service import IntegridadePayloadError
from tests.test_provisionamento_payload_windows import HELPER, _powershell
from tools.instalador_windows import gerar_integridade_host


@pytest.fixture
def host(tmp_path):
    raiz = tmp_path / "Sistema-PDV-Maintenance"
    runtime = raiz / "_internal" / "native"
    runtime.mkdir(parents=True)
    (raiz / "Sistema-PDV-Maintenance.exe").write_bytes(b"host inerte")
    (runtime / "runtime.dll").write_bytes(b"dll inerte")
    inventario = gerar_integridade_host(tmp_path)
    digest = hashlib.sha256(inventario.read_bytes()).hexdigest()
    return raiz, inventario, digest


def _adulterar(raiz, documento, caso):
    dll = raiz / "_internal/native/runtime.dll"
    if caso == "dll":
        dll.write_bytes(b"DLL inerte")
    elif caso == "exe":
        (raiz / "Sistema-PDV-Maintenance.exe").write_bytes(b"Host inerte")
    elif caso == "arquivo_ausente":
        dll.unlink()
    elif caso == "arquivo_extra":
        (dll.parent / "extra.dll").touch()
    elif caso == "pasta_extra":
        (dll.parent / "extra").mkdir()
    elif caso == "inventario_ausente":
        documento.unlink()
    elif caso == "inventario_alterado":
        documento.write_bytes(documento.read_bytes() + b" ")
    elif caso == "inventario_forjado":
        dll.write_bytes(b"forjado")
        documento.unlink()
        novo = gerar_integridade_host(raiz.parent)
        if novo != documento:
            novo.rename(documento)
    elif caso == "hardlink":
        os.link(dll, raiz.parent / "outro-vinculo.dll")


CASOS = ["dll", "exe", "arquivo_ausente", "arquivo_extra", "pasta_extra", "inventario_ausente",
         "inventario_alterado", "inventario_forjado", "hardlink"]


def test_contrato_host_aceita_pin_externo(host):
    validar_integridade_host(*host)
    with pytest.raises(IntegridadePayloadError, match="pin"):
        validar_integridade_host(host[0], host[1], "0" * 64)


@pytest.mark.parametrize("caso", CASOS)
def test_contrato_host_recusa_arvore_ou_inventario_adulterado(host, caso):
    raiz, documento, _ = host
    _adulterar(raiz, documento, caso)
    with pytest.raises(IntegridadePayloadError):
        validar_integridade_host(*host)


_CARREGAR_HELPER = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3.0
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput(
    [IO.File]::ReadAllText($env:PDV_TEST_HELPER), [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw $errors[0].Message }
foreach ($definition in $ast.FindAll({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst]}, $false)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$ProductId = '62d747d5-49e6-47f8-9371-a8377c5857e2'
"""


def _script(codigo, **variaveis):
    return _powershell(_CARREGAR_HELPER + "\n" + codigo, PDV_TEST_HELPER=str(HELPER), **variaveis)


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell Windows")
@pytest.mark.parametrize("caso", ["legitimo", "sem_pin", *CASOS])
def test_verificador_externo_windows(host, caso):
    raiz, inventario, digest = host
    maintenance = raiz.rename(raiz.parent / "maintenance")
    copiado = inventario.rename(maintenance / inventario.name)
    (maintenance / "integrity").mkdir()
    if caso == "inventario_forjado":
        # Constrói um segundo inventário coerente, mantendo o pin anterior.
        distribuicao = maintenance.parent / "origem-diferente"
        outro = shutil.copytree(maintenance, distribuicao / "Sistema-PDV-Maintenance",
                                ignore=shutil.ignore_patterns(inventario.name, "integrity"))
        (outro / "_internal/native/runtime.dll").write_bytes(b"nova dll")
        shutil.copyfile(outro / "_internal/native/runtime.dll", maintenance / "_internal/native/runtime.dll")
        shutil.copyfile(gerar_integridade_host(distribuicao), copiado)
    elif caso not in {"legitimo", "sem_pin"}:
        _adulterar(maintenance, copiado, caso)
    resultado = _script(
        "Assert-HostInventory $env:PDV_TEST_ROOT $env:PDV_TEST_PIN",
        PDV_TEST_ROOT=str(maintenance), PDV_TEST_PIN="0" * 64 if caso == "sem_pin" else digest,
    )
    if caso == "legitimo":
        assert resultado.returncode == 0, resultado.stderr
        return
    motivo = {
        "sem_pin": "referência autenticada de integridade está ausente ou é inválida",
        "dll": "diverge do inventário protegido",
        "exe": "diverge do inventário protegido",
        "arquivo_ausente": "arquivos ausentes ou inesperados",
        "arquivo_extra": "arquivo inesperado ou incompatível",
        "pasta_extra": "diretório inesperado ou incompatível",
        "inventario_ausente": "OpenSingleLinkFile",
        "inventario_alterado": "diverge do pin autenticado",
        "inventario_forjado": "diverge do pin autenticado",
        "hardlink": "exatamente um vinculo fisico",
    }[caso]
    assert resultado.returncode != 0
    assert motivo in " ".join(resultado.stderr.split()), resultado.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="junction Windows")
def test_verificador_host_recusa_junction_intermediaria(host, tmp_path):
    raiz, inventario, digest = host
    inventario.rename(raiz / inventario.name)
    alvo = (raiz / "_internal/native").rename(tmp_path / "alvo")
    resultado = _script(
        r"""$null = New-Item -Path (Join-Path $env:PDV_ROOT '_internal\native') -ItemType Junction -Target $env:PDV_ALVO
            Assert-HostInventory $env:PDV_ROOT $env:PDV_PIN""",
        PDV_ROOT=str(raiz), PDV_ALVO=str(alvo), PDV_PIN=digest,
    )
    assert resultado.returncode != 0 and "redirecionamento" in resultado.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="DACL Windows")
@pytest.mark.parametrize("caso", ["rx", "sem_rx", "escrita", "pacotes_escrita"])
def test_politica_recusa_rx_ausente_e_escrita_indevida(caso):
    resultado = _script(
        r"""
        $sid = 'S-1-15-2-1-2-3-4-5-6-7'
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
        $acl.AddAccessRule((New-AccessRule ([Security.Principal.SecurityIdentifier]::new('S-1-5-18')) 'FullControl'))
        if ($env:PDV_CASO -eq 'rx') {
            $acl.AddAccessRule((New-AccessRule ([Security.Principal.SecurityIdentifier]::new($sid)) 'ReadAndExecute'))
        } elseif ($env:PDV_CASO -like '*escrita') {
            $autor = if ($env:PDV_CASO -eq 'escrita') { $sid } else { 'S-1-15-2-1' }
            $acl.AddAccessRule((New-AccessRule ([Security.Principal.SecurityIdentifier]::new($autor)) 'Write'))
        }
        Assert-DiagnosticAcl $acl $sid ($env:PDV_CASO -notlike '*escrita')
        """, PDV_CASO=caso,
    )
    assert (resultado.returncode == 0) == (caso == "rx"), resultado.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="DACL Windows")
@pytest.mark.parametrize("acesso", ["ReadKey", "SetValue"])
def test_pin_hklm_admite_leitura_e_recusa_escrita_nao_administrativa(acesso):
    resultado = _script(
        r"""
        $acl = [Security.AccessControl.RegistrySecurity]::new()
        $acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
        $group = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
        $rights = [Security.AccessControl.RegistryRights]$env:PDV_DIREITO
        $acl.AddAccessRule([Security.AccessControl.RegistryAccessRule]::new($group, $rights, 'Allow'))
        Assert-HostRegistryAcl $acl
        """, PDV_DIREITO=acesso,
    )
    assert (resultado.returncode == 0) == (acesso == "ReadKey"), resultado.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="userenv Windows")
def test_sid_diagnostico_e_deterministico_e_recusa_perfil_existente():
    from services import diagnostico_win32 as win

    instalacao = str(uuid4())
    codigo = "Initialize-PayloadFileReader; [SistemaPdv.Provisioning.PayloadFileReader]::ProbeDiagnosticSid($env:PDV_ID)"
    resultado = _script(codigo, PDV_ID=instalacao)
    assert resultado.returncode == 0, resultado.stderr
    with win.perfil(f"SistemaPDV.Diagnostico.{instalacao}") as (_, sid):
        assert resultado.stdout.strip() == sid
        recusado = _script(codigo, PDV_ID=instalacao)
        assert recusado.returncode != 0 and "preexistente" in recusado.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="AccessCheck com token AppContainer real")
def test_dacl_efetiva_com_appcontainer_real_suspenso(tmp_path):
    from services import diagnostico_win32 as win
    from services.diagnostico_publicado_service import _confirmar_encerramento, _exigir_acesso_diagnostico

    imagem = tmp_path / "imagem.exe"
    shutil.copyfile(win.caminho_sistema("whoami.exe"), imagem)
    protegido = tmp_path / "dado-inerte.txt"
    protegido.write_bytes(b"dado inerte")
    with ExitStack() as stack:
        sid, sid_texto = stack.enter_context(win.perfil(f"SistemaPDV.Diagnostico.{uuid4()}"))

        def conceder(caminho, direitos):
            subprocess.run([win.caminho_sistema("icacls.exe"), caminho, "/grant:r", f"*{sid_texto}:{direitos}"],
                           check=True, capture_output=True, timeout=10)

        conceder(imagem, "RX")
        job = stack.enter_context(win.job())
        leitura, escrita = win._abrir_canal_resposta("D:P(A;;GA;;;OW)")
        stack.enter_context(win.handle(leitura))
        stack.enter_context(win.handle(escrita))
        system32 = win.caminho_sistema("kernel32.dll").parent
        ambiente = {"LOCALAPPDATA": os.environ["LOCALAPPDATA"], "SystemRoot": str(system32.parent),
                    "PATH": str(system32)}
        with win.duplicar_para_filho(leitura, win.LER_PIPE) as herdado:
            info = win.criar_suspenso(imagem, [], ambiente, sid, (herdado,), job)
        stack.enter_context(win.handle(info.processo))
        stack.enter_context(win.handle(info.thread))
        try:
            win.comprovar_token(win.token(info.processo), sid_texto)
            with win.verificador_dacl(info.processo) as direitos:
                _exigir_acesso_diagnostico(direitos(imagem), exigir_rx=True)
                _exigir_acesso_diagnostico(direitos(protegido), exigir_rx=False)
                with pytest.raises(RuntimeError, match="RX"):
                    _exigir_acesso_diagnostico(direitos(protegido), exigir_rx=True)
                conceder(protegido, "W")
                with pytest.raises(RuntimeError, match="escrita"):
                    _exigir_acesso_diagnostico(direitos(protegido), exigir_rx=False)
        finally:
            _confirmar_encerramento(win, job, info.processo)
    assert protegido.read_bytes() == b"dado inerte"
