import json
import sys
from dataclasses import asdict, replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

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

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def estado(self):
        return self.fase

    def marcar(self, fase):
        self.eventos.append(fase)
        self.fase = fase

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
                           identidade=identidade, mutex=mutex)


def test_instalacao_nova_e_repeticao_apos_atualizacao(instalacao):
    assert not instalacao.destino.exists()
    provisionamento.provisionar_checkpoint_inicial()
    assert instalacao.registro.eventos == [
        "started-v1", "material", "substituição", "barreira", "ready-v1",
    ]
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
        provisionamento.provisionar_checkpoint_inicial()
    assert not instalacao.destino.exists() and instalacao.registro.eventos == []


@pytest.mark.parametrize("caso", [
    "raiz", "hmac_ausente", "hmac_tamanho", "hmac_diverge", "id_hmac", "checkpoint_ausente",
    "estado_ausente", "checkpoint_adulterado", "dacl",
])
def test_provisionamento_pronto_danificado_nao_recria(instalacao, monkeypatch, caso):
    provisionamento.provisionar_checkpoint_inicial()
    instalacao.registro.eventos.clear()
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
            provisionamento.provisionar_checkpoint_inicial()
        assert erro.value.code == 93

    assert instalacao.registro.fase == provisionamento._INICIADO
    assert instalacao.destino.exists() == (etapa in {"barreira", "antes_marcacao"})
    eventos = instalacao.registro.eventos[:]
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError, match="incompleto"):
        provisionamento.obter_contexto_leitura_checkpoint()
    with pytest.raises(provisionamento.ProvisionamentoCheckpointError):
        provisionamento.provisionar_checkpoint_inicial()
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
