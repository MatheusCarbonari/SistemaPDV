import json
import sys
from dataclasses import asdict, replace
from hashlib import sha256
from io import StringIO
from secrets import token_hex
from types import SimpleNamespace
from uuid import uuid4

import pytest

import maintenance_host
from services import checkpoint_confianca_grafica_service as codec
from services import provisionamento_checkpoint_grafico_service as provisionamento
from services.integridade_host_service import validar_integridade_host_instalado
from services.layout_publicavel_service import IntegridadePayloadError
from tests.test_checkpoint_confianca_grafica_service import (
    documentos as fixture_documentos,
)
from tests.test_confianca_grafica_service import canonico
from tests.test_confianca_grafica_service import vetor as fixture_vetor
from tests.test_coordenador_atualizacao_service import (
    BackendMutexMemoria,
    _acl_valida,
    _criar_contexto,
)
from tests.test_integridade_host_windows import _adulterar
from tests.test_integridade_host_windows import host as fixture_host

host = fixture_host
documentos = fixture_documentos
vetor = fixture_vetor


class RegistroTeste:
    def __init__(self):
        self.fase = provisionamento._AUTORIZADO
        self.material = None
        self.eventos = []
        self.prova = token_hex(32)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def estado(self):
        return self.fase

    def marcar(self, fase):
        self.eventos.append(fase)
        self.fase = fase

    def prova_setup_sha256(self):
        return sha256(bytes.fromhex(self.prova)).hexdigest()

    def tem_material(self):
        return self.material is not None

    def gravar_material(self, material):
        self.eventos.append("material")
        self.material = material

    def ler_material(self, identidade):
        assert identidade == self.material.identidade
        return self.material


@pytest.fixture
def instalacao(tmp_path, documentos, monkeypatch):
    contexto = _criar_contexto(tmp_path)
    identidade = provisionamento._identidade(contexto)
    caminho_estado = contexto.caminhos.estado_manutencao

    def estado(status, **alteracoes):
        caminho_estado.write_bytes(canonico({
            "contract_version": 1, **asdict(identidade), "status": status, **alteracoes,
        }))

    estado("INSTALLING")
    politica = {**documentos.raiz, **asdict(identidade)}
    del politica["installation_id"], politica["hmac_key_id"]
    politica = canonico(politica)
    monkeypatch.setattr(provisionamento, "_RAIZES_APROVADAS", {identidade.environment_id: politica})
    registro = RegistroTeste()
    mutex = BackendMutexMemoria()
    destino = contexto.caminhos.administrativo / "graphic-trust" / "checkpoint.json"
    monkeypatch.setattr(provisionamento, "_contexto_host", lambda: contexto)
    monkeypatch.setattr(provisionamento, "_RegistroGrafico", lambda *args, **kwargs: registro)
    monkeypatch.setattr(provisionamento, "_verificar_host_instalado", lambda *args: None)
    monkeypatch.setattr(
        provisionamento, "adquirir_manutencao_exclusiva",
        lambda contexto: provisionamento.b2.adquirir_manutencao_exclusiva(contexto, backend=mutex),
    )
    monkeypatch.setattr(
        provisionamento.coordenador, "_ler_acls_windows",
        lambda caminhos, grupo: [_acl_valida() for _ in caminhos],
    )

    def mover(origem, destino):
        assert not destino.exists()
        origem.rename(destino)
        registro.eventos.append("substituição")

    def sincronizar(pasta):
        assert pasta == destino.parent and destino.is_file()
        registro.eventos.append("barreira")

    monkeypatch.setattr(provisionamento, "_mover_sem_substituir_windows", mover)
    monkeypatch.setattr(provisionamento.b2, "sincronizar_volume_windows", sincronizar)
    return SimpleNamespace(destino=destino, registro=registro, estado=estado, politica=politica,
                           prova=registro.prova,
                           identidade=identidade, mutex=mutex)


def test_instalacao_nova_e_repeticao_apos_atualizacao(instalacao):
    assert not instalacao.destino.exists()
    provisionamento.provisionar_checkpoint_inicial(prova_setup=instalacao.prova)
    assert instalacao.registro.eventos == [
        "started-v1", "material", "substituição", "barreira", "ready-v1",
    ]
    instalacao.estado("IDLE")
    material = provisionamento.obter_contexto_leitura_checkpoint()
    original = instalacao.destino.read_bytes()
    assert codec.inspecionar_checkpoint(original, material).estado is codec.EstadoCheckpoint.INICIAL
    assert len(material.segredo) == 32
    assert material.segredo.hex() not in repr(material)
    assert material.identidade == instalacao.identidade
    assert material.hmac_key_id == json.loads(material.configuracao_raiz)["hmac_key_id"]
    instalacao.estado("IDLE")
    instalacao.registro.eventos.clear()
    provisionamento.provisionar_checkpoint_inicial()
    assert provisionamento.obter_contexto_leitura_checkpoint() == material
    assert instalacao.destino.read_bytes() == original and instalacao.registro.eventos == []


@pytest.mark.parametrize("caso", ["atualizacao", "sem_autorizacao", "sem_raiz", "identidade", "area_existente"])
def test_recusa_inicio_sem_evidencias(instalacao, monkeypatch, caso):
    if caso == "atualizacao":
        instalacao.estado("IDLE")
    elif caso == "sem_autorizacao":
        instalacao.registro.fase = None
    elif caso == "sem_raiz":
        monkeypatch.setattr(provisionamento, "_RAIZES_APROVADAS", {})
    elif caso == "identidade":
        instalacao.estado("INSTALLING", installation_id=str(uuid4()))
    else:
        instalacao.destino.parent.mkdir()
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
        provisionamento.provisionar_checkpoint_inicial(prova_setup=instalacao.prova)
    assert not instalacao.destino.exists() and instalacao.registro.eventos == []


@pytest.mark.parametrize("caso", [
    "raiz", "hmac_ausente", "hmac_tamanho", "hmac_diverge", "id_hmac", "checkpoint_ausente",
    "estado_ausente", "checkpoint_adulterado", "dacl",
])
def test_provisionamento_pronto_danificado_nao_recria(instalacao, monkeypatch, caso):
    provisionamento.provisionar_checkpoint_inicial(prova_setup=instalacao.prova)
    instalacao.registro.eventos.clear()
    instalacao.estado("IDLE")
    material = instalacao.registro.material
    if caso == "raiz":
        raiz = json.loads(material.configuracao_raiz)
        instalacao.registro.material = replace(material, configuracao_raiz=canonico({
            **raiz, "root_generation": raiz["root_generation"] + 1,
        }))
    elif caso == "hmac_ausente":
        def ausente(_identidade):
            raise FileNotFoundError("HmacSecret")
        monkeypatch.setattr(instalacao.registro, "ler_material", ausente)
    elif caso == "hmac_tamanho":
        instalacao.registro.material = replace(material, segredo=b"")
    elif caso == "hmac_diverge":
        instalacao.registro.material = replace(material, segredo=bytes(x ^ 1 for x in material.segredo))
    elif caso == "id_hmac":
        instalacao.registro.material = replace(material, hmac_key_id=str(uuid4()))
    elif caso == "checkpoint_ausente":
        instalacao.destino.unlink()
    elif caso == "estado_ausente":
        instalacao.registro.fase = None
    elif caso == "checkpoint_adulterado":
        instalacao.destino.write_bytes(b"{}")
    else:
        monkeypatch.setattr(
            provisionamento.coordenador, "_ler_acls_windows",
            lambda caminhos, grupo: [{} for _ in caminhos],
        )
    original = instalacao.destino.read_bytes() if instalacao.destino.exists() else None
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
        provisionamento.obter_contexto_leitura_checkpoint()
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
        provisionamento.provisionar_checkpoint_inicial()
    assert (instalacao.destino.read_bytes() if instalacao.destino.exists() else None) == original
    assert instalacao.registro.eventos == []


@pytest.mark.parametrize("etapa", ["material", "substituicao", "barreira", "antes_marcacao"])
def test_interrupcao_deixa_estado_incompleto_inutilizavel(instalacao, monkeypatch, etapa):
    def interromper(*args):
        raise SystemExit(93)

    with monkeypatch.context() as falha:
        if etapa == "material":
            falha.setattr(instalacao.registro, "gravar_material", interromper)
        elif etapa == "substituicao":
            falha.setattr(provisionamento, "_mover_sem_substituir_windows", interromper)
        elif etapa == "barreira":
            falha.setattr(provisionamento.b2, "sincronizar_volume_windows", interromper)
        else:
            marcar = instalacao.registro.marcar

            def interromper_pronto(fase):
                if fase == provisionamento._PRONTO:
                    interromper()
                marcar(fase)

            falha.setattr(instalacao.registro, "marcar", interromper_pronto)
        with pytest.raises(SystemExit) as erro:
            provisionamento.provisionar_checkpoint_inicial(prova_setup=instalacao.prova)
        assert erro.value.code == 93

    instalacao.estado("IDLE")
    assert instalacao.registro.fase == provisionamento._INICIADO
    assert instalacao.destino.exists() == (etapa in {"barreira", "antes_marcacao"})
    eventos = instalacao.registro.eventos[:]
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError, match="incompleto"):
        provisionamento.obter_contexto_leitura_checkpoint()
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
        provisionamento.provisionar_checkpoint_inicial(prova_setup=instalacao.prova)
    assert instalacao.registro.eventos == eventos



@pytest.mark.skipif(sys.platform != "win32", reason="Exige Windows PowerShell 5.1.")
@pytest.mark.parametrize("caso", ["protegida", "herdavel", "leitura_operador", "escrita_ancora"])
def test_dacl_real_em_memoria_sem_alterar_hklm(caso):
    from tests.test_provisionamento_payload_windows import _powershell

    script = r"""
$ErrorActionPreference = 'Stop'
$admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$operators = [Security.Principal.SecurityIdentifier]::new('S-1-5-11')
$sids = @($admins.Value, $system.Value)
$acl = [Security.AccessControl.RegistrySecurity]::new()
$acl.SetOwner($admins)
$acl.SetAccessRuleProtection($env:PDV_B41_CASO -ne 'herdavel', $false)
foreach ($sid in @($admins, $system)) {
    $acl.AddAccessRule([Security.AccessControl.RegistryAccessRule]::new($sid, 'FullControl', 'Allow'))
}
if ($env:PDV_B41_CASO -eq 'leitura_operador') {
    $acl.AddAccessRule([Security.AccessControl.RegistryAccessRule]::new($operators, 'ReadKey', 'Allow'))
} elseif ($env:PDV_B41_CASO -eq 'escrita_ancora') {
    $acl.AddAccessRule([Security.AccessControl.RegistryAccessRule]::new($operators, 'SetValue', 'Allow'))
}
$key = [pscustomobject]@{ Security = $acl }
Add-Member -InputObject $key -Name GetAccessControl -MemberType ScriptMethod -Value { return $this.Security }
try {
    Assert-RegistryAcl $key ($env:PDV_B41_CASO -ne 'escrita_ancora')
} catch {
    if ($env:PDV_B41_CASO -eq 'protegida') { throw }
    if ($_.Exception.Message -notmatch 'DACL|Escrita') { throw }
    [Console]::Write('recusada')
    exit 0
}
[Console]::Write('aceita')
"""
    funcao = provisionamento._ACL_REGISTRO.split("function Assert-RegistryAcl", 1)[1].split("$base =", 1)[0]
    resultado = _powershell("function Assert-RegistryAcl" + funcao + script, PDV_B41_CASO=caso)
    assert resultado.returncode == 0, resultado.stderr
    assert resultado.stdout == ("aceita" if caso == "protegida" else "recusada")


@pytest.mark.parametrize("caso", ["legitimo", "dll", "arquivo_extra", "pasta_extra", "inventario_forjado",
                                  "hardlink", "integrity_arquivo"])
def test_verificador_host_instalado_aceita_so_excecoes_previstas(host, caso):

    raiz, documento, digest = host
    if caso != "legitimo" and caso != "integrity_arquivo":
        _adulterar(raiz, documento, caso)
    documento.rename(raiz / documento.name)
    integrity = raiz / "integrity"
    if caso == "integrity_arquivo":
        integrity.write_bytes(b"entrada inesperada")
    else:
        integrity.mkdir()
        (integrity / "versao.json").write_bytes(b"inventario de uma versao")
    if caso == "legitimo":
        validar_integridade_host_instalado(raiz, digest)
    else:
        with pytest.raises(IntegridadePayloadError):
            validar_integridade_host_instalado(raiz, digest)


@pytest.mark.parametrize("caso", ["aprovada", "ausente", "atualizacao", "repeticao", "parcial"])
def test_sonda_do_setup_preserva_estado(instalacao, monkeypatch, caso):
    instalacao.registro.fase = None
    if caso == "ausente":
        monkeypatch.setattr(provisionamento, "_RAIZES_APROVADAS", {})
    elif caso == "atualizacao":
        instalacao.estado("IDLE")
    elif caso == "repeticao":
        instalacao.registro.fase = provisionamento._PRONTO
    elif caso == "parcial":
        instalacao.registro.fase = provisionamento._INICIADO
    if caso in {"atualizacao", "repeticao", "parcial"}:
        with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
            provisionamento.sondar_provisionamento_setup()
    else:
        assert provisionamento.sondar_provisionamento_setup() is (caso == "aprovada")
    assert not instalacao.destino.exists()
    assert instalacao.registro.eventos == []


@pytest.mark.parametrize("caso", ["sem_prova", "prova_errada", "prova_malformada", "replay"])
def test_autorizacao_hklm_sem_prova_original_nao_provisiona(instalacao, caso):
    prova = None
    if caso == "prova_errada":
        prova = token_hex(32)
    elif caso == "prova_malformada":
        prova = "texto"
    elif caso == "replay":
        prova = instalacao.prova
        provisionamento.provisionar_checkpoint_inicial(prova_setup=prova)
        instalacao.registro.eventos.clear()

    with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
        provisionamento.provisionar_checkpoint_inicial(prova_setup=prova)

    assert instalacao.destino.exists() is (caso == "replay")
    assert instalacao.registro.eventos == []


def test_leitura_operacional_recusa_setup_interrompido_apos_publicacao(instalacao):
    provisionamento.provisionar_checkpoint_inicial(prova_setup=instalacao.prova)
    assert instalacao.registro.fase == provisionamento._PRONTO and instalacao.destino.exists()
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
        provisionamento.obter_contexto_leitura_checkpoint()


@pytest.mark.parametrize(("entrada", "apta", "codigo", "chamadas"), [
    ("", False, 10, ["sonda"]),
    ("", True, 11, ["sonda"]),
    ("a" * 64 + "\n", True, 0, ["a" * 64]),
    ("a" * 64, True, 5, []),
    ("a" * 65 + "\n", True, 5, []),
    ("a" * 64 + "\nextra", True, 5, []),
])
def test_entrada_privada_recebe_prova_apenas_pelo_stdin(monkeypatch, entrada, apta, codigo, chamadas):
    observadas = []

    def sondar():
        observadas.append("sonda")
        return apta

    monkeypatch.setattr(provisionamento, "sondar_provisionamento_setup", sondar)
    monkeypatch.setattr(provisionamento, "provisionar_checkpoint_inicial",
                        lambda *, prova_setup: observadas.append(prova_setup))
    monkeypatch.setattr(maintenance_host, "administrador_elevado", lambda: True)
    monkeypatch.setattr(sys, "argv", ["host.exe", maintenance_host._ENTRADA_SETUP_GRAFICO])
    monkeypatch.setattr(sys, "stdin", StringIO(entrada))
    assert maintenance_host.main() == codigo
    assert observadas == chamadas


def test_entrada_privada_recusa_prova_em_argumentos_e_processo_sem_elevacao(monkeypatch):
    monkeypatch.setattr(maintenance_host, "administrador_elevado", lambda: True)
    monkeypatch.setattr(sys, "argv", ["host.exe", maintenance_host._ENTRADA_SETUP_GRAFICO, token_hex(32)])
    assert maintenance_host.main() == 2
    monkeypatch.setattr(maintenance_host, "administrador_elevado", lambda: False)
    monkeypatch.setattr(sys, "argv", ["host.exe", maintenance_host._ENTRADA_SETUP_GRAFICO])
    assert maintenance_host.main() == 5


@pytest.mark.parametrize(("caso", "esperado"), [
    ("nova", "INSTALLING,prepare,probe,grant,release,host,acquire,ready,INSTALLING,IDLE,release"),
    ("sem_politica", "INSTALLING,prepare,probe,INSTALLING,IDLE,release"),
    ("atualizacao", "INSTALLING,release"),
    ("repeticao", "INSTALLING,prepare,release"),
    ("sonda_falhou", "INSTALLING,prepare,probe,release"),
    ("interrupcao", "INSTALLING,prepare,probe,grant,release,host"),
    ("sem_ready", "INSTALLING,prepare,probe,grant,release,host,acquire,ready,release"),
])
def test_setup_acopla_host_antes_de_publicar_idle(caso, esperado):
    from tests.test_integridade_host_windows import _script

    script = r"""
$script:events = [Collections.Generic.List[string]]::new()
$script:case = $env:PDV_B41_SETUP_CASE
$script:acquisitions = 0
$script:locked = $false
$script:registry = @{}
$InstallationId = '7b6211f5-2e7d-4fae-9d3b-28188e0cfb2a'
$EnvironmentId = '296d11ce-5363-45c1-8254-838b393b70e0'
$HostIntegritySha256 = 'pin-aprovado'
$ProgramDataRoot = [IO.Path]::GetTempPath()
$RegistryBase = 'fake'
function Enter-FinalizationMutex {
    if ($script:locked) { throw "mutex já adquirido" }
    if ($script:acquisitions -gt 0) { $script:events.Add('acquire') }
    $script:acquisitions++
    $script:locked = $true
    $mock = [pscustomobject]@{}
    Add-Member -InputObject $mock -Name ReleaseMutex -MemberType ScriptMethod -Value {
        if (-not $script:locked) { throw "mutex já liberado" }
        $script:locked = $false
        $script:events.Add('release')
    }
    Add-Member -InputObject $mock -Name Dispose -MemberType ScriptMethod -Value {}
    return $mock
}
function Assert-InstallingState($path) {
    if (-not $script:locked) { throw "inspeção sem mutex" }
    $script:events.Add('INSTALLING')
    if ($script:case -eq 'atualizacao') { throw "instalação existente" }
}
function Prepare-NewInstallationFinalization {
    if (-not $script:locked) { throw "preparo sem mutex" }
    $script:events.Add('prepare')
    if ($script:case -eq 'repeticao') {
        $script:registry['GraphicTrustProvisioningState'] = 'started-v1'
    }
}
function Open-LocalMachine64($writable) {
    $base = [pscustomobject]@{}
    Add-Member -InputObject $base -Name Dispose -MemberType ScriptMethod -Value {}
    Add-Member -InputObject $base -Name OpenSubKey -MemberType ScriptMethod -Value {
        param($path, $writable)
        $key = [pscustomobject]@{}
        Add-Member -InputObject $key -Name Dispose -MemberType ScriptMethod -Value {}
        Add-Member -InputObject $key -Name GetValueNames -MemberType ScriptMethod -Value {
            return @($script:registry.Keys)
        }
        Add-Member -InputObject $key -Name GetSubKeyNames -MemberType ScriptMethod -Value { return @() }
        Add-Member -InputObject $key -Name SetValue -MemberType ScriptMethod -Value {
            param($name, $value, $kind)
            if (-not $script:locked -or $script:registry.ContainsKey($name)) { throw "autorização reemitida" }
            if ($name -eq 'GraphicTrustProvisioningState') { $script:events.Add('grant') }
            $script:registry[$name] = $value
        }
        Add-Member -InputObject $key -Name Flush -MemberType ScriptMethod -Value {}
        return $key
    }
    return $base
}
function Invoke-GraphicSetupHost($proof) {
    if (-not $proof) {
        if (-not $script:locked -or $script:registry.Count) { throw "sondagem fora do estado novo" }
        $script:events.Add('probe')
        if ($script:case -eq 'sem_politica') { return 10 }
        if ($script:case -eq 'sonda_falhou') { return 1 }
        return 11
    }
    if ($script:locked -or $script:registry['GraphicTrustProvisioningState'] -ne 'authorized-v1' -or
        $proof -cnotmatch '^[0-9a-f]{64}$') { throw "chamada de publicação indevida" }
    $bytes = [byte[]]@(for ($i = 0; $i -lt 64; $i += 2) { [Convert]::ToByte($proof.Substring($i, 2), 16) })
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $sha.Dispose() }
    if ($hash -cne $script:registry['GraphicTrustBootstrapProofSha256']) { throw "prova divergente" }
    $script:events.Add('host')
    $script:registry['GraphicTrustProvisioningState'] = 'started-v1'
    if ($script:case -eq 'interrupcao') { return 1 }
    if ($script:case -ne 'sem_ready') { $script:registry['GraphicTrustProvisioningState'] = 'ready-v1' }
    return 0
}
function Assert-NoProcessRunning {}
function Assert-TrustedHost($installation, $pin) {
    if (-not $script:locked -or $pin -cne $HostIntegritySha256) { throw "pin ou mutex divergente" }
}
function Get-RegistryText($key, $name) {
    $script:events.Add('ready')
    return $script:registry[$name]
}
function Replace-Utf8Json($path, $document) {
    if (-not $script:locked -or $document.status -ne 'IDLE') { throw "IDLE indevido" }
    $script:events.Add('IDLE')
}
try {
    Complete-Provisioning
    if ($script:case -notin @('nova', 'sem_politica')) { throw 'resultado aceito indevidamente' }
}
catch {
    if ($script:case -in @('nova', 'sem_politica') -or $_.Exception.Message -eq 'resultado aceito indevidamente') {
        throw
    }
}
[Console]::Write($script:events -join ',')
"""
    resultado = _script(script, PDV_B41_SETUP_CASE=caso)
    assert resultado.returncode == 0, resultado.stderr
    assert resultado.stdout == esperado


def test_inno_entrega_mutex_ao_helper_do_setup():
    from tests.test_instalador_windows import SCRIPT_INNO

    trecho = SCRIPT_INNO.read_text(encoding="utf-8").split("procedure CurStepChanged", 1)[1]
    finalizacao = trecho.split("procedure DeinitializeSetup", 1)[0]
    assert finalizacao.index("ReleaseAdministrativeMutex();") < finalizacao.index("'finalize'")
    assert "-MutexOwnedByInstaller" not in finalizacao


@pytest.mark.skipif(sys.platform != "win32", reason="Exige o subprocesso real do Windows PowerShell.")
def test_setup_encaminha_stdin_ao_executavel_sem_herdar_ambiente(tmp_path):
    from tests.test_integridade_host_windows import _script

    pasta = tmp_path / "maintenance"
    pasta.mkdir()
    resultado = _script(r"""
$InstallRoot = $env:PDV_B41_TEMP
$hostExe = Join-Path $InstallRoot 'maintenance\Sistema-PDV-Maintenance.exe'
Add-Type -OutputAssembly $hostExe -OutputType ConsoleApplication -TypeDefinition '
using System;
public static class HostTest {
    public static int Main(string[] args) {
        if (args.Length != 1 || args[0] != "--t60-setup-graphic-trust" ||
            Environment.GetEnvironmentVariable("PDV_B41_SENTINEL") != null) {
            return 1;
        }
        string input = Console.ReadLine();
        if (input == null) { return 10; }
        return input == new String((char)97, 64) && Console.ReadLine() == null ? 0 : 2;
    }
}
'
$probe = Invoke-GraphicSetupHost ''
$run = Invoke-GraphicSetupHost ('a' * 64)
[Console]::Write("$probe,$run")
""", PDV_B41_TEMP=str(tmp_path), PDV_B41_SENTINEL="somente-setup")
    assert resultado.returncode == 0, resultado.stderr
    assert resultado.stdout == "10,0"
