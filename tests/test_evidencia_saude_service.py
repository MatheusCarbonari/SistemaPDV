"""Contrato de saúde com documentos sintéticos e armazenamento em tmp_path."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
from dataclasses import asdict, replace
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest

from services import evidencia_saude_service as saude
from services.contexto_instalacao_service import AMBIENTE_HOMOLOGACAO_ID, PRODUTO_ID
from services.layout_publicavel_service import criar_identificador_versao
from services.publicacao_aplicacao_service import bytes_documento


NONCE = b"nonce-de-teste-deterministico!!!".ljust(32, b"!")
INICIO = "2026-11-27T14:30:00+00:00"
FIM = "2026-11-27T14:30:01+00:00"
VALIDADO = "2026-11-27T14:30:02+00:00"
SITUACAO = saude.SituacaoDocumentalSaude
ETAPA = saude.EtapaPersistenciaSaude


@pytest.fixture
def documentos(tmp_path):
    imagem = saude.IdentidadeImagemSaude("a" * 64, 7, 19, 4096)
    publicacao = saude.VinculoPublicacaoSaude(
        operation_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", product_id=PRODUTO_ID,
        environment="HOMOLOGACAO", environment_id=AMBIENTE_HOMOLOGACAO_ID,
        installation_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", package_id="pacote-teste", build_id="build-01",
        application_version="0.1.0", version_id=criar_identificador_versao("0.1.0", "build-01"),
        package_manifest_sha256="b" * 64, package_signature_sha256="c" * 64,
        selector_sha256="d" * 64, inventory_sha256="e" * 64, publication_evidence_sha256="f" * 64,
        publication_event_sequence=7, publication_event_sha256="1" * 64, schema_version=10,
        schema_contract_sha256="2" * 64, image=imagem,
    )
    operacao = tmp_path / publicacao.operation_id
    operacao.mkdir()
    politica = saude.POLITICA_TECNICA_OFFSCREEN
    tentativa = saude.TentativaSaude(1, publicacao, str(uuid4()), saude.compromisso_nonce_saude(NONCE), politica, INICIO)
    referencia = saude.referencia_tentativa_saude(tentativa)
    execucao = saude.ExecucaoSaude(
        1, referencia, tentativa.nonce_sha256, politica, 1, imagem,
        saude.IdentidadeProcessoSaude(11, 101), saude.IdentidadeProcessoSaude(22, 102),
        politica.required_checks, "offscreen", 0, True, INICIO, FIM,
    )
    evidencia = saude.EvidenciaSaude(1, referencia, saude.sha256_documento_saude(execucao), politica, VALIDADO)
    falha = saude.FalhaSaude(1, referencia, None, "EXECUTION", "TIMEOUT", FIM)
    return operacao, tentativa, execucao, evidencia, falha


def _inspecionar(documentos, esperado=None):
    operacao, tentativa, *_ = documentos
    return saude.inspecionar_artefatos_saude(operacao, esperado or tentativa.publication)


def _gravar(operacao, nome, documento):
    pasta = operacao / "health"
    pasta.mkdir(exist_ok=True)
    caminho = pasta / nome
    caminho.write_bytes(saude.serializar_documento_saude(documento))
    return caminho


def _snapshot(operacao):
    return {(item.relative_to(operacao), item.is_dir(), item.stat().st_mtime_ns,
             item.read_bytes() if item.is_file() else None) for item in operacao.rglob("*")}


@pytest.fixture
def barreira_simulada(monkeypatch):
    syncs = []
    monkeypatch.setattr(saude, "sincronizar_volume_windows", syncs.append)
    if sys.platform != "win32":
        # Em Windows usa MoveFileExW real. Nos demais hosts o ensaio só simula a publicação.
        def mover(origem, destino):
            if os.path.lexists(destino):
                raise FileExistsError(destino)
            origem.rename(destino)
        monkeypatch.setattr(saude, "_mover_sem_substituir_windows", mover)
    return syncs


def test_canonico_e_limites_dos_quatro_contratos(documentos):
    _, tentativa, execucao, evidencia, falha = documentos
    for nome, documento in zip((saude.NOME_TENTATIVA, saude.NOME_EXECUCAO, saude.NOME_EVIDENCIA, saude.NOME_FALHA),
                               (tentativa, execucao, evidencia, falha)):
        conteudo = saude.serializar_documento_saude(documento)
        assert conteudo == bytes_documento(asdict(documento))
        assert saude.desserializar_documento_saude(nome, conteudo) == documento
        assert saude.sha256_documento_saude(documento) == hashlib.sha256(conteudo).hexdigest()
        assert NONCE not in conteudo
        assert NONCE.hex().encode() not in conteudo
        with pytest.raises(saude.ContratoSaudeError):
            saude.desserializar_documento_saude(nome, conteudo + b" " * 16384)


@pytest.mark.parametrize("alteracao", ["tipo", "booleano", "extra", "ausente", "path", "hash", "uuid", "data", "versao"])
def test_recusa_tipo_campos_indesejados_e_formatos(documentos, alteracao):
    doc = asdict(documentos[1])
    if alteracao == "tipo":
        doc["publication"]["image"]["size"] = "4096"
    elif alteracao == "booleano":
        doc["contract_version"] = True
    elif alteracao == "extra":
        doc["publication"]["image"]["ipc_handle"] = 22
    elif alteracao == "ausente":
        del doc["nonce_sha256"]
    elif alteracao == "path":
        doc["publication"]["package_id"] = r"C:\arquivos\privados"
    elif alteracao == "hash":
        doc["publication"]["selector_sha256"] = "D" * 64
    elif alteracao == "uuid":
        doc["publication"]["operation_id"] = doc["publication"]["operation_id"].upper()
    elif alteracao == "data":
        doc["recorded_at_utc"] = "2026-11-27T14:30:00Z"
    else:
        doc["publication"]["version_id"] = "build-outra-versao"
    with pytest.raises(saude.ContratoSaudeError):
        saude.desserializar_documento_saude(saude.NOME_TENTATIVA, bytes_documento(doc))


def test_recusa_json_truncado_duplicado_e_espacos(documentos):
    conteudo = saude.serializar_documento_saude(documentos[1])
    for invalido in (conteudo[:-3], b'{' + b'"contract_version":1,' + conteudo[1:], b" " + conteudo, b"[]\n"):
        with pytest.raises(saude.ContratoSaudeError):
            saude.desserializar_documento_saude(saude.NOME_TENTATIVA, invalido)


def test_nonce_reservado_e_compromisso_uso_documental(documentos):
    _, tentativa, execucao, *_ = documentos
    saude.validar_nonce_execucao_saude(tentativa, execucao, NONCE)
    with pytest.raises(saude.ContratoSaudeError, match="nonce"):
        saude.validar_nonce_execucao_saude(tentativa, execucao, b"x" * 32)
    with pytest.raises(saude.ContratoSaudeError, match="diverge"):
        saude.validar_nonce_execucao_saude(tentativa, replace(execucao, nonce_sha256="f" * 64), NONCE)
    with pytest.raises(saude.ContratoSaudeError):
        saude.compromisso_nonce_saude(NONCE.hex())


def test_politicas_offscreen_e_qwindows_sao_distintas(documentos):
    _, tentativa, execucao, evidencia, _ = documentos
    politica = saude.POLITICA_INTERFACE_QWINDOWS
    outra = replace(tentativa, policy=politica)
    execucao_qt = replace(execucao, attempt=saude.referencia_tentativa_saude(outra), policy=politica,
                         checks=politica.required_checks, qt_platform="qwindows")
    saude.validar_nonce_execucao_saude(outra, execucao_qt, NONCE)
    for doc in (replace(execucao_qt, qt_platform="offscreen"), replace(execucao_qt, checks=execucao.checks),
                replace(evidencia, policy=replace(politica, required_checks=("qt_qwindows",))),
                replace(execucao, job_empty=1), replace(execucao, exit_code=False)):
        with pytest.raises(saude.ContratoSaudeError):
            saude.serializar_documento_saude(doc)


def test_publicacao_exclusiva_inspecao_e_ausencia_de_mutacao(documentos, barreira_simulada):
    operacao, tentativa, execucao, evidencia, _ = documentos
    assert _inspecionar(documentos).situacao is SITUACAO.AUSENTE
    reserva = saude.reservar_tentativa_saude(operacao, tentativa)
    assert reserva.comprovada and reserva.sha256 == saude.sha256_documento_saude(tentativa)
    assert _inspecionar(documentos).situacao is SITUACAO.TENTATIVA_SEM_EXECUCAO
    assert not saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert not saude.publicar_artefato_saude(operacao, tentativa.publication, evidencia).comprovada
    assert saude.publicar_artefato_saude(operacao, tentativa.publication, execucao).comprovada
    assert _inspecionar(documentos).situacao is SITUACAO.EXECUCAO_SEM_EVIDENCIA
    assert not saude.publicar_artefato_saude(operacao, tentativa.publication, execucao).comprovada
    assert saude.publicar_artefato_saude(operacao, tentativa.publication, evidencia).comprovada
    antes = _snapshot(operacao)
    leitura = _inspecionar(documentos)
    assert leitura.situacao is SITUACAO.EVIDENCIA_INTEGRA
    assert leitura.evidencia == evidencia and _snapshot(operacao) == antes
    assert barreira_simulada == [operacao / "health"] * 3
    assert all(arquivo.stat().st_nlink == 1 for arquivo in (operacao / "health").iterdir())


def test_reserva_concorrente_publica_uma_tentativa(documentos, barreira_simulada):
    operacao, tentativa, *_ = documentos
    with ThreadPoolExecutor(max_workers=2) as executor:
        resultados = tuple(executor.map(lambda _: saude.reservar_tentativa_saude(operacao, tentativa), range(2)))
    assert sum(resultado.comprovada for resultado in resultados) == 1
    assert len(barreira_simulada) == 1


@pytest.mark.parametrize("residuo", ["vazio", "temporario", "truncado", "extra", "diretorio_extra"])
def test_preexistencia_impede_nova_reserva(documentos, barreira_simulada, residuo):
    operacao, tentativa, *_ = documentos
    pasta = operacao / "health"
    pasta.mkdir()
    if residuo == "temporario":
        (pasta / f".{saude.NOME_TENTATIVA}.{uuid4().hex}.tmp").write_bytes(b"{")
    elif residuo == "truncado":
        (pasta / saude.NOME_TENTATIVA).write_bytes(b"{")
    elif residuo == "extra":
        (pasta / "extra.json").touch()
    elif residuo == "diretorio_extra":
        (pasta / "extra").mkdir()
    antes = _snapshot(operacao)
    assert _inspecionar(documentos).situacao is (
        SITUACAO.TENTATIVA_INCOMPLETA if residuo in {"vazio", "temporario"} else SITUACAO.INCOMPATIVEL
    )
    assert saude.reservar_tentativa_saude(operacao, tentativa).etapa is ETAPA.RESERVA
    assert _snapshot(operacao) == antes and not barreira_simulada


@pytest.mark.parametrize("divergencia", ["instalacao", "operacao", "tentativa", "nonce", "execucao", "seletor", "politica"])
def test_inspecao_recusa_vinculos_divergentes(documentos, divergencia):
    operacao, tentativa, execucao, evidencia, _ = documentos
    esperado = tentativa.publication
    if divergencia == "instalacao":
        esperado = replace(esperado, installation_id=str(uuid4()))
    elif divergencia == "operacao":
        esperado = replace(esperado, operation_id=str(uuid4()))
    elif divergencia == "tentativa":
        execucao = replace(execucao, attempt=replace(execucao.attempt, attempt_sha256="f" * 64))
    elif divergencia == "nonce":
        execucao = replace(execucao, nonce_sha256="f" * 64)
    elif divergencia == "execucao":
        evidencia = replace(evidencia, run_sha256="f" * 64)
    elif divergencia == "seletor":
        esperado = replace(esperado, selector_sha256="f" * 64)
    else:
        evidencia = replace(evidencia, policy=saude.POLITICA_INTERFACE_QWINDOWS)
    for nome, doc in zip((saude.NOME_TENTATIVA, saude.NOME_EXECUCAO, saude.NOME_EVIDENCIA), (tentativa, execucao, evidencia)):
        _gravar(operacao, nome, doc)
    antes = _snapshot(operacao)
    assert _inspecionar(documentos, esperado).situacao is SITUACAO.INCOMPATIVEL
    assert _snapshot(operacao) == antes


@pytest.mark.parametrize("com_tentativa", [False, True])
def test_evidencia_orfa_nao_e_promovida(documentos, com_tentativa):
    operacao, tentativa, _, evidencia, _ = documentos
    if com_tentativa:
        _gravar(operacao, saude.NOME_TENTATIVA, tentativa)
    _gravar(operacao, saude.NOME_EVIDENCIA, evidencia)
    assert _inspecionar(documentos).situacao is SITUACAO.INCOMPATIVEL


def test_falha_terminal_e_conflito_com_evidencia(documentos, barreira_simulada):
    operacao, tentativa, execucao, evidencia, falha = documentos
    assert saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert saude.publicar_artefato_saude(operacao, tentativa.publication, falha).comprovada
    assert _inspecionar(documentos).situacao is SITUACAO.FALHA_REGISTRADA
    antes = _snapshot(operacao)
    assert not saude.publicar_artefato_saude(operacao, tentativa.publication, execucao).comprovada
    assert _snapshot(operacao) == antes
    _gravar(operacao, saude.NOME_EXECUCAO, execucao)
    _gravar(operacao, saude.NOME_EVIDENCIA, evidencia)
    assert _inspecionar(documentos).situacao is SITUACAO.INCOMPATIVEL


def test_falha_posterior_referencia_execucao(documentos, barreira_simulada):
    operacao, tentativa, execucao, _, falha = documentos
    falha = replace(falha, stage="AFTER_EXECUTION", error_code="PUBLICATION_CHANGED",
                    run_sha256=saude.sha256_documento_saude(execucao))
    assert saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert not saude.publicar_artefato_saude(operacao, tentativa.publication, falha).comprovada
    assert saude.publicar_artefato_saude(operacao, tentativa.publication, execucao).comprovada
    assert saude.publicar_artefato_saude(operacao, tentativa.publication, falha).comprovada
    assert _inspecionar(documentos).situacao is SITUACAO.FALHA_REGISTRADA


def test_recusa_hardlink_mantendo_os_dois_vinculos(documentos, tmp_path):
    arquivo = _gravar(documentos[0], saude.NOME_TENTATIVA, documentos[1])
    vinculo = tmp_path / "segundo-link"
    os.link(arquivo, vinculo)
    assert _inspecionar(documentos).situacao is SITUACAO.INCOMPATIVEL
    assert arquivo.stat().st_nlink == 2 and vinculo.samefile(arquivo)


def test_recusa_symlink_de_arquivo(documentos, tmp_path):
    arquivo = _gravar(documentos[0], saude.NOME_TENTATIVA, documentos[1])
    destino = arquivo.rename(tmp_path / "tentativa-real")
    try:
        arquivo.symlink_to(destino)
    except OSError as erro:
        pytest.skip(f"O Windows local não permite criar symlink: {erro}")
    assert _inspecionar(documentos).situacao is SITUACAO.INCOMPATIVEL
    assert arquivo.is_symlink() and destino.is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="Junction é uma entrada Windows")
def test_recusa_junction_no_diretorio_saude(documentos, tmp_path):
    operacao, tentativa, *_ = documentos
    destino = tmp_path / "destino"
    destino.mkdir()
    link = operacao / "health"
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    resultado = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference='Stop'; $null=New-Item -Path $env:PDV_HEALTH_LINK -ItemType Junction -Target $env:PDV_HEALTH_TARGET"],
        env={**os.environ, "PDV_HEALTH_LINK": str(link), "PDV_HEALTH_TARGET": str(destino)},
        capture_output=True, timeout=15,
    )
    if resultado.returncode != 0:
        pytest.skip("O Windows local não permitiu a criação da junction temporária.")
    assert link.is_junction()
    assert _inspecionar(documentos).situacao is SITUACAO.INCOMPATIVEL
    assert not saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert not list(destino.iterdir())


@pytest.mark.parametrize("etapa,funcao", [
    (ETAPA.ESCRITA, "gravar_novo"), (ETAPA.PUBLICACAO, "_mover_sem_substituir_windows"),
    (ETAPA.SINCRONIZACAO, "sincronizar_volume_windows"), (ETAPA.RELEITURA, "_ler_bytes_arquivo"),
])
@pytest.mark.parametrize("depois", [False, True])
def test_falhas_de_persistencia_preservam_residuos(documentos, barreira_simulada, monkeypatch, etapa, funcao, depois):
    operacao, tentativa, *_ = documentos
    original = getattr(saude, funcao)

    def falhar(*args):
        if etapa is ETAPA.RELEITURA and args[0].name != saude.NOME_TENTATIVA:
            return original(*args)
        if depois:
            original(*args)
        raise OSError("falha de ensaio")

    with monkeypatch.context() as m:
        m.setattr(saude, funcao, falhar)
        resultado = saude.reservar_tentativa_saude(operacao, tentativa)
    assert resultado == saude.ResultadoPersistenciaSaude(False, etapa)
    pasta = operacao / "health"
    final_esperado = etapa in {ETAPA.SINCRONIZACAO, ETAPA.RELEITURA} or (etapa is ETAPA.PUBLICACAO and depois)
    if final_esperado:
        assert (pasta / saude.NOME_TENTATIVA).read_bytes() == saude.serializar_documento_saude(tentativa)
    elif etapa is ETAPA.PUBLICACAO or depois:
        assert len(list(pasta.glob(".*.tmp"))) == 1
    else:
        assert pasta.is_dir() and not list(pasta.iterdir())
    antes = _snapshot(operacao)
    assert not saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert _snapshot(operacao) == antes


def test_fsync_falha_e_temporario_e_preservado(documentos, barreira_simulada, monkeypatch):
    def falhar(_):
        raise OSError("falha de ensaio")

    monkeypatch.setattr(os, "fsync", falhar)
    operacao, tentativa, *_ = documentos
    assert saude.reservar_tentativa_saude(operacao, tentativa).etapa is ETAPA.ESCRITA
    assert len(list((operacao / "health").glob(".*.tmp"))) == 1 and not barreira_simulada


def test_evidencia_legivel_apos_falha_de_barreira_nao_e_recibo(documentos, barreira_simulada, monkeypatch):
    operacao, tentativa, execucao, evidencia, _ = documentos
    assert saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert saude.publicar_artefato_saude(operacao, tentativa.publication, execucao).comprovada

    def falhar(_):
        raise OSError("barreira não confirmada")

    monkeypatch.setattr(saude, "sincronizar_volume_windows", falhar)
    resultado = saude.publicar_artefato_saude(operacao, tentativa.publication, evidencia)
    assert resultado == saude.ResultadoPersistenciaSaude(False, ETAPA.SINCRONIZACAO)
    leitura = _inspecionar(documentos)
    assert leitura.situacao is SITUACAO.EVIDENCIA_INTEGRA
    assert not hasattr(leitura, "comprovada") and not hasattr(leitura, "continuidade_autorizada")
    assert not saude.publicar_artefato_saude(operacao, tentativa.publication, evidencia).comprovada


def test_recusa_grafia_ambigua_do_diretorio(documentos, barreira_simulada):
    operacao, tentativa, *_ = documentos
    (operacao / "Health").mkdir()
    assert _inspecionar(documentos).situacao is SITUACAO.INCOMPATIVEL
    assert not saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert [item.name for item in operacao.iterdir()] == ["Health"]


@pytest.mark.skipif(sys.platform != "win32", reason="MoveFileExW real")
def test_windows_move_sem_substituir_e_sem_segundo_link(tmp_path):
    origem, destino = tmp_path / "temporario", tmp_path / "destino"
    origem.write_bytes(b"candidato")
    destino.write_bytes(b"preservado")
    with pytest.raises(OSError):
        saude._mover_sem_substituir_windows(origem, destino)
    assert origem.read_bytes() == b"candidato" and destino.read_bytes() == b"preservado"
    novo = tmp_path / "destino-novo"
    saude._mover_sem_substituir_windows(origem, novo)
    assert novo.read_bytes() == b"candidato" and novo.stat().st_nlink == 1 and not origem.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Sincronização NTFS Windows")
def test_windows_persistencia_com_barreira_de_volume_real(documentos):
    if not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("A barreira de volume exige uma sessão Windows elevada em NTFS local.")
    operacao, tentativa, *_ = documentos
    assert saude.reservar_tentativa_saude(operacao, tentativa).comprovada
    assert _inspecionar(documentos).situacao is SITUACAO.TENTATIVA_SEM_EXECUCAO
