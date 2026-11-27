from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

import services.coordenador_atualizacao_service as coordenador
from services.coordenador_atualizacao_service import EstadoAtualizacao
from services.layout_publicavel_service import criar_documento_integridade, criar_identificador_versao
from services.publicacao_aplicacao_service import (
    bytes_documento,
    gravar_novo,
    sha256_documento,
    sincronizar_volume_windows,
    substituir_seletor_windows,
)
from tests.test_coordenador_atualizacao_service import (
    BUILD_ID,
    CHAVE_ID,
    VERSAO_APP,
    BackendMutexMemoria,
    _acrescentar_evento,
    _acl_valida,
    _avancar_migracao,
    _estado_manutencao,
    _preparar_operacao_migracao,
    _reescrever_diario,
)
from tools.manifesto_pacote import assinar_manifesto


@pytest.fixture
def operacao(tmp_path, monkeypatch):
    contexto, _, preparacao, backup = _preparar_operacao_migracao(tmp_path, monkeypatch)
    raiz = contexto.raiz_instalacao
    versao = criar_identificador_versao(VERSAO_APP, "win-anterior")
    payload = raiz / "versions" / versao
    payload.mkdir(parents=True)
    (payload / "Sistema-PDV.exe").write_bytes(b"versao anterior")
    (payload / "biblioteca.dll").write_bytes(b"biblioteca anterior")
    integridade = raiz / "maintenance" / "integrity"
    integridade.mkdir(parents=True)
    (integridade.parent / "Sistema-PDV-Maintenance.exe").write_bytes(b"host estavel")
    (integridade.parent / "_internal").mkdir()
    (integridade.parent / "_internal" / "runtime.dll").write_bytes(b"runtime administrativo estavel")
    (integridade.parent / "maintenance-host-integrity.json").write_bytes(b"inventario estavel")
    inventario = criar_documento_integridade(
        payload, produto_id=contexto.produto_id, pacote_id="pacote-anterior",
        versao_aplicativo=VERSAO_APP, build_id="win-anterior",
    )
    caminho = integridade / f"{versao}.json"
    caminho.write_bytes(bytes_documento(inventario))
    seletor = {
        **{campo: inventario[campo] for campo in (
            "contract_version", "product_id", "package_id", "application_version",
            "version_id", "build_id",
        )},
        "environment": contexto.ambiente.value,
        "environment_id": contexto.ambiente_id,
        "installation_id": contexto.instalacao_id,
        "payload_path": f"versions/{versao}",
        "executable_path": f"versions/{versao}/Sistema-PDV.exe",
        "integrity_path": f"maintenance/integrity/{versao}.json",
        "integrity_sha256": sha256_documento(inventario),
    }
    (raiz / "active-version.json").write_bytes(bytes_documento(seletor))
    (contexto.caminhos.logs / "registros.log").write_bytes(b"log preservado")
    _avancar_migracao(preparacao.operacao_id, contexto)
    monkeypatch.setattr(coordenador, "sincronizar_volume_windows", lambda caminho: None)
    if sys.platform != "win32":
        monkeypatch.setattr(coordenador, "substituir_seletor_windows", os.replace)
    return contexto, preparacao, backup, seletor


def _opcoes(**extras):
    return {
        "verificar_administrador": lambda: True,
        "verificar_aplicativo_encerrado": lambda: True,
        "backend_mutex": BackendMutexMemoria(),
        "verificar_acl_administrativa": _acl_valida,
        **extras,
    }


def _avancar(fixture, **opcoes):
    contexto, preparacao, _, _ = fixture
    return coordenador.avancar_publicacao_aplicacao(
        preparacao.operacao_id, contexto, **_opcoes(**opcoes),
    )


def _inspecionar(fixture):
    contexto, preparacao, _, _ = fixture
    return coordenador.inspecionar_publicacao_aplicacao(
        contexto, preparacao.operacao_id, **_opcoes(),
    )


def _conferir_restricao(fixture):
    contexto, preparacao, _, _ = fixture
    assert _estado_manutencao(contexto)["status"] == "UPDATE_RESTRICTED"
    assert coordenador.inspecionar_diario_atualizacao(
        contexto, preparacao.operacao_id,
    )["state"] == "RESTRICTED_MAINTENANCE"


def _seletor(fixture):
    return fixture[0].raiz_instalacao / "active-version.json"


def _artefatos(fixture):
    return fixture[1].diario.parent / "publication"


def test_publica_e_preserva_versao_anterior_e_dados(operacao):
    contexto, preparacao, backup, anterior = operacao
    raiz = contexto.raiz_instalacao
    caminhos = [
        contexto.caminhos.banco, contexto.caminhos.descritor_identidade,
        contexto.caminho_executavel, raiz / "maintenance/Sistema-PDV-Maintenance.exe",
        raiz / "maintenance/_internal/runtime.dll", raiz / "maintenance/maintenance-host-integrity.json",
        raiz / anterior["integrity_path"],
        *tuple((raiz / anterior["payload_path"]).iterdir()),
        *tuple(contexto.caminhos.logs.iterdir()),
        *tuple(contexto.caminhos.configuracao.iterdir()),
        *tuple((contexto.caminhos.raiz_ambiente / "backups").iterdir()),
        *tuple(backup.evidencia.parent.iterdir()),
        *tuple(item for item in preparacao.staging.rglob("*") if item.is_file()),
    ]
    antes = {path: path.read_bytes() for path in caminhos}
    resultado = _avancar(operacao)

    assert resultado == _inspecionar(operacao)
    assert resultado.estado is EstadoAtualizacao.APPLICATION_PUBLISHED
    assert resultado.seletor_observado == "NEW"
    assert resultado.continuidade_autorizada
    assert resultado.publicacao_historica == resultado.artefato
    assert _estado_manutencao(contexto)["status"] == "APPLICATION_PUBLISHED"
    seletor = json.loads(_seletor(operacao).read_bytes())
    assert seletor["version_id"] == criar_identificador_versao(VERSAO_APP, BUILD_ID)
    assert (raiz / seletor["executable_path"]).read_bytes() == b"candidato inerte"
    assert all(path.read_bytes() == dados for path, dados in antes.items())
    assert not list(contexto.caminhos.dados.glob("sistema_acougue.db-*"))
    with pytest.raises(coordenador.PublicacaoCoordenadaError):
        _avancar(operacao)


@pytest.mark.parametrize(
    ("etapa", "observado", "evidencia"),
    [
        ("BEFORE_PREPARATION", "UNKNOWN", False),
        ("ATTEMPT_RECORDED", "PREVIOUS", False),
        ("DURING_COPY", "PREVIOUS", False),
        ("PAYLOAD_VALIDATED", "PREVIOUS", False),
        ("BEFORE_SWITCH", "PREVIOUS", False),
        ("SWITCH_STARTED", "PREVIOUS", False),
        ("SELECTOR_SWITCHED", "NEW", False),
        ("EVIDENCE_PUBLISHED", "NEW", True),
    ],
)
def test_interrupcao_preserva_evidencias_e_impede_repeticao(operacao, etapa, observado, evidencia):
    def interromper(atual):
        if atual == etapa:
            raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        _avancar(operacao, ao_avancar=interromper)
    _conferir_restricao(operacao)
    resultado = _inspecionar(operacao)
    assert (resultado.seletor_observado, resultado.evidencia is not None) == (observado, evidencia)
    assert resultado.estado is EstadoAtualizacao.RESTRICTED_MAINTENANCE
    assert not resultado.continuidade_autorizada
    assert resultado.publicacao_historica is None
    if etapa == "EVIDENCE_PUBLISHED":
        assert resultado.evidencia == _artefatos(operacao) / "publication-evidence.json"
        assert resultado.evidencia.is_file()
    falha = json.loads((_artefatos(operacao) / "publication-failure.json").read_bytes())
    assert falha["selector_may_have_changed"] == (
        etapa in {"SWITCH_STARTED", "SELECTOR_SWITCHED", "EVIDENCE_PUBLISHED"}
    )
    with pytest.raises(coordenador.PublicacaoCoordenadaError):
        _avancar(operacao)


def test_bloqueio_sem_transicao_impede_continuidade_apesar_do_evento(operacao):
    contexto, preparacao, _, _ = operacao
    _avancar(operacao)
    coordenador._publicar_bloqueio_operacao_existente(
        contexto, preparacao.operacao_id, EstadoAtualizacao.APPLICATION_PUBLISHED,
    )

    resultado = _inspecionar(operacao)

    assert resultado.estado is EstadoAtualizacao.APPLICATION_PUBLISHED
    assert resultado.seletor_observado == "NEW"
    assert resultado.evidencia is not None
    assert not resultado.continuidade_autorizada
    assert resultado.artefato is None and resultado.publicacao_historica is not None


def test_evento_historico_preserva_diagnostico_apos_restricao(operacao, monkeypatch):
    contexto, preparacao, _, _ = operacao

    def falhar_apos_evento(caminho):
        if _estado_manutencao(contexto)["status"] == "APPLICATION_PUBLISHED":
            raise OSError("falha na sincronização final")

    monkeypatch.setattr(coordenador, "sincronizar_volume_windows", falhar_apos_evento)
    with pytest.raises(coordenador.PublicacaoCoordenadaError):
        _avancar(operacao)
    _conferir_restricao(operacao)
    assert coordenador._evento_publicacao(
        preparacao.diario.parent, EstadoAtualizacao.APPLICATION_PUBLISHED,
    )

    resultado = _inspecionar(operacao)

    assert resultado.estado is EstadoAtualizacao.RESTRICTED_MAINTENANCE
    assert resultado.seletor_observado == "NEW"
    assert resultado.evidencia is not None
    assert not resultado.continuidade_autorizada
    assert resultado.artefato is None and resultado.publicacao_historica is not None


def test_inspecao_historica_conserva_identidade_do_evento_original(operacao):
    contexto, preparacao, _, _ = operacao
    publicado = _avancar(operacao)
    evento = coordenador._evento_publicacao(preparacao.diario.parent, EstadoAtualizacao.APPLICATION_PUBLISHED)
    _reescrever_diario(
        preparacao, contexto,
        lambda eventos: _acrescentar_evento(eventos, "HEALTH_VALIDATED", "APPLICATION_PUBLISHED"),
    )
    estado = coordenador.inspecionar_diario_atualizacao(contexto, preparacao.operacao_id)
    arquivos = (preparacao.diario, contexto.caminhos.estado_manutencao, publicado.evidencia)
    antes = tuple(caminho.read_bytes() for caminho in arquivos)

    resultado = _inspecionar(operacao)

    assert resultado.estado is EstadoAtualizacao.HEALTH_VALIDATED
    assert resultado.evidencia == publicado.evidencia
    assert resultado.seletor_observado == "NEW"
    assert resultado.artefato is None and not resultado.continuidade_autorizada
    assert resultado.publicacao_historica == publicado.artefato
    historico = resultado.publicacao_historica
    assert historico.sequencia_evento == evento["sequence"] < estado["sequence"]
    assert historico.sha256_evento == sha256_documento(evento) != estado["last_event_sha256"]
    assert historico.sha256_imagem == hashlib.sha256(historico.selecao.executavel.read_bytes()).hexdigest()
    assert historico.sha256_evidencia == hashlib.sha256(resultado.evidencia.read_bytes()).hexdigest()
    assert tuple(caminho.read_bytes() for caminho in arquivos) == antes
    assert not (preparacao.diario.parent / "health").exists()


def test_inspecao_historica_recusa_vinculo_original_divergente(operacao):
    contexto, preparacao, _, _ = operacao
    _avancar(operacao)

    def adulterar(eventos):
        eventos[-1]["validation"] = "APPLICATION_SELECTOR_PUBLISHED:" + "0" * 64
        _acrescentar_evento(eventos, "HEALTH_VALIDATED", "APPLICATION_PUBLISHED")

    _reescrever_diario(preparacao, contexto, adulterar)
    with pytest.raises(coordenador.PublicacaoCoordenadaError, match="diário diverge da evidência"):
        _inspecionar(operacao)


def test_evento_publicado_com_estado_corrente_antigo_e_recusado(operacao):
    contexto, preparacao, _, _ = operacao
    manutencao = contexto.caminhos.estado_manutencao
    estado_anterior = preparacao.diario.read_bytes()
    manutencao_anterior = manutencao.read_bytes()
    _avancar(operacao)
    preparacao.diario.write_bytes(estado_anterior)
    manutencao.write_bytes(manutencao_anterior)

    with pytest.raises(coordenador.DiarioAtualizacaoError, match="estado corrente diverge"):
        _inspecionar(operacao)


def test_evento_corrente_com_vinculo_divergente_da_evidencia_e_recusado(operacao):
    contexto, preparacao, _, _ = operacao
    _avancar(operacao)
    _reescrever_diario(
        preparacao, contexto,
        lambda eventos: eventos[-1].update(validation="APPLICATION_SELECTOR_PUBLISHED:" + "0" * 64),
    )

    with pytest.raises(coordenador.PublicacaoCoordenadaError, match="diário diverge da evidência"):
        _inspecionar(operacao)


def test_interrupcao_abrupta_com_marcador_existente_nao_recomeca(operacao):
    _artefatos(operacao).mkdir()
    assert _inspecionar(operacao).seletor_observado == "UNKNOWN"
    with pytest.raises(coordenador.PublicacaoCoordenadaError):
        _avancar(operacao)
    _conferir_restricao(operacao)
    assert list(_artefatos(operacao).iterdir()) == []
    assert _seletor(operacao).read_bytes() == bytes_documento(operacao[3])


@pytest.mark.parametrize(
    ("opcoes", "erro"),
    [
        ({"verificar_administrador": lambda: False}, coordenador.AutorizacaoCoordenadorError),
        ({"verificar_aplicativo_encerrado": lambda: False}, coordenador.ExclusividadeAtualizacaoError),
        ({"backend_mutex": BackendMutexMemoria(abandonado=True)}, coordenador.ExclusividadeAtualizacaoError),
    ],
)
def test_sem_precondicoes_nao_inicia_publicacao(operacao, opcoes, erro):
    with pytest.raises(erro):
        _avancar(operacao, **opcoes)
    assert not _artefatos(operacao).exists()
    assert _estado_manutencao(operacao[0])["status"] == "MIGRATION_COMPLETED"


@pytest.mark.parametrize("alteracao", ["bytes", "outro-assinado", "ausente"])
def test_recusa_staging_adulterado_ou_reassinado_com_os_mesmos_ids(
    operacao, tmp_path, alteracao,
):
    staging = operacao[1].staging
    executavel = staging / "Sistema-PDV" / "Sistema-PDV.exe"
    if alteracao == "ausente":
        executavel.unlink()
    else:
        executavel.write_bytes(b"alterado")
    if alteracao == "outro-assinado":
        caminho_manifesto = staging / "package-manifest.json"
        manifesto = json.loads(caminho_manifesto.read_bytes())
        for arquivo in manifesto["files"]:
            if arquivo["path"] == "Sistema-PDV/Sistema-PDV.exe":
                conteudo = executavel.read_bytes()
                arquivo.update(size=len(conteudo), sha256=hashlib.sha256(conteudo).hexdigest())
        caminho_manifesto.write_bytes(bytes_documento(manifesto))
        (staging / "package-manifest.sig").unlink()
        assinar_manifesto(staging, next(tmp_path.glob("chave-*.pem")), CHAVE_ID)
    with pytest.raises(coordenador.CoordenadorAtualizacaoError):
        _avancar(operacao)
    _conferir_restricao(operacao)
    assert _seletor(operacao).read_bytes() == bytes_documento(operacao[3])


def test_recusa_migracao_sem_prova_historica(operacao):
    contexto, preparacao, _, _ = operacao
    _reescrever_diario(
        preparacao, contexto,
        lambda eventos: eventos[-1].update(validation="SQLITE_MIGRATION_AND_POST_VALIDATION_COMPLETED"),
    )
    with pytest.raises(coordenador.PublicacaoCoordenadaError, match="evidência original da migração"):
        _avancar(operacao)
    _conferir_restricao(operacao)


@pytest.mark.parametrize("auxiliar", ["-wal", "-shm", "-journal"])
def test_recusa_sem_modificar_auxiliares_sqlite(operacao, auxiliar):
    banco = operacao[0].caminhos.banco
    caminho = banco.with_name(banco.name + auxiliar)
    antes = banco.read_bytes()
    caminho.write_bytes(b"auxiliar intocado")
    with pytest.raises(coordenador.CoordenadorAtualizacaoError):
        _avancar(operacao)
    _conferir_restricao(operacao)
    assert caminho.read_bytes() == b"auxiliar intocado"
    assert banco.read_bytes() == antes


@pytest.mark.parametrize("alterar", ["colisao", "seletor", "legado", "acl"])
def test_recusa_layout_ou_permissao_inadequada(operacao, alterar):
    def acl(caminho, grupo):
        resultado = _acl_valida()
        if alterar == "acl" and caminho == _seletor(operacao):
            resultado["owner_sid"] = "S-1-5-21-1"
        return resultado

    seletor = _seletor(operacao)
    if alterar == "colisao":
        destino = seletor.parent / "versions" / criar_identificador_versao(VERSAO_APP, BUILD_ID)
        destino.mkdir()
        (destino / "existente").write_bytes(b"preservado")
    elif alterar == "seletor":
        seletor.write_bytes(b"{}\n")
    elif alterar == "legado":
        seletor.unlink()
    with pytest.raises(coordenador.CoordenadorAtualizacaoError):
        _avancar(operacao, verificar_acl_administrativa=acl)
    _conferir_restricao(operacao)
    if alterar == "colisao":
        assert (destino / "existente").read_bytes() == b"preservado"


def test_falha_de_io_na_copia_preserva_seletor_e_tentativa(operacao, monkeypatch):
    def falhar(*args):
        raise OSError("arquivo indisponivel")

    monkeypatch.setattr(coordenador, "copiar_arquivo_assinado", falhar)
    with pytest.raises(coordenador.PublicacaoCoordenadaError):
        _avancar(operacao)
    _conferir_restricao(operacao)
    assert _inspecionar(operacao).seletor_observado == "PREVIOUS"
    assert (_artefatos(operacao) / "publication-attempt.json").is_file()


def test_hardlink_fisico_no_staging_impede_publicacao(operacao, tmp_path):
    arquivo = operacao[1].staging / "Sistema-PDV" / "Sistema-PDV.exe"
    try:
        os.link(arquivo, tmp_path / "segundo-vinculo.exe")
    except OSError as erro:
        pytest.skip(f"Hard link indisponível no volume de teste: {erro}")
    with pytest.raises(coordenador.PublicacaoCoordenadaError):
        _avancar(operacao)
    _conferir_restricao(operacao)
    assert _seletor(operacao).read_bytes() == bytes_documento(operacao[3])


def test_falha_de_sincronizacao_depois_da_troca_nao_declara_sucesso(operacao, monkeypatch):
    raiz = operacao[0].raiz_instalacao

    def sincronizar(caminho):
        if caminho == raiz and _seletor(operacao).read_bytes() != bytes_documento(operacao[3]):
            raise OSError("durabilidade incerta")

    monkeypatch.setattr(coordenador, "sincronizar_volume_windows", sincronizar)
    with pytest.raises(coordenador.PublicacaoCoordenadaError):
        _avancar(operacao)
    _conferir_restricao(operacao)
    resultado = _inspecionar(operacao)
    assert resultado.seletor_observado == "NEW" and resultado.evidencia is None


def test_inspecao_revalida_candidato_preparado_com_seletor_ainda_anterior(operacao):
    def interromper(etapa):
        if etapa == "BEFORE_SWITCH":
            raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        _avancar(operacao, ao_avancar=interromper)
    assert _inspecionar(operacao).seletor_observado == "PREVIOUS"
    versao = criar_identificador_versao(VERSAO_APP, BUILD_ID)
    caminho = operacao[0].raiz_instalacao / f"maintenance/integrity/{versao}.json"
    caminho.write_bytes(b"{}\n")
    from services.layout_publicavel_service import IntegridadePayloadError

    with pytest.raises(IntegridadePayloadError):
        _inspecionar(operacao)


@pytest.mark.parametrize(
    "alterar", ["publication-attempt.json", "publication-evidence.json", "seletor", "versao-antiga"],
)
def test_inspecao_recusa_adulteracao_de_publicacao_concluida(operacao, alterar):
    _avancar(operacao)
    if alterar == "seletor":
        alvo = _seletor(operacao)
        conteudo = bytes_documento(operacao[3])
    elif alterar == "versao-antiga":
        alvo = operacao[0].raiz_instalacao / operacao[3]["executable_path"]
        conteudo = b"corrompido"
    else:
        alvo = _artefatos(operacao) / alterar
        conteudo = b"{}\n"
    alvo.write_bytes(conteudo)
    with pytest.raises((coordenador.CoordenadorAtualizacaoError, RuntimeError)):
        _inspecionar(operacao)


@pytest.mark.skipif(sys.platform != "win32", reason="API de substituição Windows")
def test_windows_seletor_bloqueado_e_troca_real_em_mesmo_diretorio(tmp_path: Path):
    seletor = tmp_path / "active-version.json"
    novo = tmp_path / ".active-version.tmp"
    gravar_novo(seletor, b"anterior\n")
    gravar_novo(novo, b"novo\n")
    with seletor.open("rb") as bloqueio:
        with pytest.raises(OSError):
            substituir_seletor_windows(novo, seletor)
        assert bloqueio.read() == b"anterior\n"
        assert novo.read_bytes() == b"novo\n"
    substituir_seletor_windows(novo, seletor)
    assert seletor.read_bytes() == b"novo\n"
    assert not novo.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Barreira de volume Windows")
def test_windows_sincroniza_volume_real_quando_elevado(tmp_path: Path):
    if not coordenador._processo_windows_elevado():
        pytest.skip("Homologação em VM: FlushFileBuffers em volume exige administrador elevado.")
    seletor = tmp_path / "active-version.json"
    novo = tmp_path / ".active-version.tmp"
    gravar_novo(seletor, b"anterior\n")
    gravar_novo(novo, b"novo\n")
    sincronizar_volume_windows(tmp_path)
    substituir_seletor_windows(novo, seletor)
    sincronizar_volume_windows(tmp_path)
    assert seletor.read_bytes() == b"novo\n"
