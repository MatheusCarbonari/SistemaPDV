from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import os
from threading import Event, Lock

import pytest

from services import checkpoint_confianca_grafica_service as codec
from services import confianca_grafica_service as grafica
from services import importacao_checkpoint_grafico_service as b2
from services import recuperacao_local_checkpoint_grafico_service as local
from services.instancia_unica_service import InstanciaJaExecutandoError
from tests.test_checkpoint_confianca_grafica_service import documentos as fixture_documentos
from tests.test_confianca_grafica_service import vetor as fixture_vetor
from tests.test_coordenador_atualizacao_service import BackendMutexMemoria, _acl_valida
from tests.test_importacao_checkpoint_grafico_service import estado_checkpoint, importar
from tests.test_importacao_checkpoint_grafico_service import sessao as fixture_sessao

# Expõe as fixtures importadas com os nomes esperados pelo pytest.
documentos = fixture_documentos
vetor = fixture_vetor
sessao = fixture_sessao


@pytest.fixture
def pendencia(sessao, vetor, monkeypatch):
    importar(sessao, vetor, revoked_key_ids=["revogada"])
    barreira = b2.sincronizar_volume_windows

    def interromper(diretorio):
        barreira(diretorio)
        if estado_checkpoint(sessao.destino) == "pending":
            raise OSError("interrupção do B2")

    with monkeypatch.context() as falha:
        falha.setattr(b2, "sincronizar_volume_windows", interromper)
        with pytest.raises(b2.ImportacaoCheckpointError, match="interrupção do B2"):
            importar(sessao, vetor, sequence=6, issuers=[], revoked_key_ids=["nova", "revogada"])

    monkeypatch.setattr(local.coordenador, "_processo_windows_elevado", lambda: True)
    monkeypatch.setattr(local, "_validar_host_supervisor", lambda contexto: None)
    monkeypatch.setattr(local.coordenador, "_ler_acls_windows",
                        lambda caminhos, grupo: [_acl_valida() for _ in caminhos])
    monkeypatch.setattr(local, "adquirir_manutencao_exclusiva",
                        lambda contexto: b2.adquirir_manutencao_exclusiva(contexto, backend=sessao.mutex))
    sessao.eventos.clear()
    return sessao


def _inspecionar(sessao):
    return local.inspecionar_checkpoint_local(
        sessao.contexto, obter_contexto_provisionado=lambda: sessao.provisionado,
    )


def _recuperar(sessao, observacao, *, usar_prova=True):
    return local.recuperar_checkpoint_local(
        sessao.contexto, observacao, obter_contexto_provisionado=lambda: sessao.provisionado,
        provedor_horario=sessao.horario if usar_prova else None,
    )


def test_confirma_candidato_exato_e_emite_so_recibo_corrente(pendencia):
    dados = pendencia.destino.read_bytes()
    candidato = codec.inspecionar_checkpoint(dados, pendencia.provisionado).checkpoint.pendente.candidate
    observacao = _inspecionar(pendencia)
    assert pendencia.destino.read_bytes() == dados and pendencia.eventos == []
    pendencia.horario.utc += timedelta(seconds=1)
    recibo = _recuperar(pendencia, observacao)
    assert recibo.operacao_pendente == observacao.documento.operation_id
    assert recibo.operacao_recuperacao != recibo.operacao_pendente
    assert recibo.sequence == 6 and recibo.record_sha256 == candidato.historico.sha256
    confirmado = codec.inspecionar_checkpoint(
        pendencia.destino.read_bytes(), pendencia.provisionado,
    ).checkpoint.confirmado
    assert confirmado.historico == candidato.historico
    assert confirmado.last_confirmed_utc == pendencia.horario.utc
    assert confirmado.registro_bytes == candidato.registro_bytes
    assert confirmado.envelope_bytes == candidato.envelope_bytes
    assert confirmado.historico.registro.revoked_key_ids == ("nova", "revogada")
    assert len(confirmado.historico.identidades_emissoras) == 1
    assert pendencia.eventos == [
        ("barreira", "pending"), ("substituição", "confirmed"), ("barreira", "confirmed"),
    ]
    assert _inspecionar(pendencia).documento.estado is codec.EstadoCheckpoint.CONFIRMADO
    with pytest.raises(b2.ImportacaoCheckpointError, match="Nenhum recibo"):
        _recuperar(pendencia, observacao)


@pytest.mark.parametrize("caso", ["bytes", "identidade_fisica", "acl", "sem_elevacao", "host", "abandonado"])
def test_recusa_sem_alterar_checkpoint(pendencia, monkeypatch, caso):
    observacao = _inspecionar(pendencia)
    destino = pendencia.destino
    if caso == "bytes":
        destino.write_bytes(destino.read_bytes().replace(b"pending", b"changed"))
    elif caso == "identidade_fisica":
        novo = destino.with_name("copia")
        novo.write_bytes(destino.read_bytes())
        os.replace(novo, destino)
    elif caso == "acl":
        def recusar(*args, **kwargs):
            raise local.coordenador.StagingAtualizacaoError("DACL recusada.")
        monkeypatch.setattr(local.coordenador, "_acls_publicacao", recusar)
    elif caso == "sem_elevacao":
        monkeypatch.setattr(local.coordenador, "_processo_windows_elevado", lambda: False)
    elif caso == "host":
        def recusar_host(contexto):
            raise PermissionError("Host não autenticado.")
        monkeypatch.setattr(local, "_validar_host_supervisor", recusar_host)
    else:
        pendencia.mutex.abandonado = True

    anterior = destino.read_bytes()
    erros = (b2.ImportacaoCheckpointError, local.coordenador.CoordenadorAtualizacaoError, PermissionError)
    with pytest.raises(erros):
        _recuperar(pendencia, observacao)
    assert destino.read_bytes() == anterior and pendencia.eventos == []


@pytest.mark.parametrize("caso", ["sem_provedor", "prova_de_importacao", "prazo", "registro_expirado", "retrocesso"])
def test_prova_invalida_mantem_pendencia(pendencia, caso):
    observacao = _inspecionar(pendencia)
    anterior = pendencia.destino.read_bytes()
    if caso == "prova_de_importacao":
        pendencia.horario.responder = lambda prova: replace(prova, finalidade=b2.FINALIDADE_IMPORTACAO)
    elif caso == "prazo":
        pendencia.horario.prazo = pendencia.relogio
    elif caso == "registro_expirado":
        pendencia.horario.utc += timedelta(days=15)
    elif caso == "retrocesso":
        pendencia.horario.utc -= timedelta(seconds=121)
    with pytest.raises((b2.ImportacaoCheckpointError, grafica.ContratoConfiancaGraficaError)):
        _recuperar(pendencia, observacao, usar_prova=caso != "sem_provedor")
    assert pendencia.destino.read_bytes() == anterior and pendencia.eventos == []


@pytest.mark.parametrize("ponto", ["antes", "apos", "prazo_final"])
def test_interrupcao_nao_desfaz_publicacao_nem_reconstroi_recibo(pendencia, monkeypatch, ponto):
    observacao = _inspecionar(pendencia)
    anterior = pendencia.destino.read_bytes()
    barreira = b2.sincronizar_volume_windows

    def interromper(diretorio):
        barreira(diretorio)
        if ponto == "antes":
            raise OSError("antes da publicação")
        if estado_checkpoint(pendencia.destino) == "confirmed":
            if ponto == "apos":
                raise OSError("depois da publicação")
            pendencia.relogio = pendencia.horario.prazo

    with monkeypatch.context() as falha:
        falha.setattr(b2, "sincronizar_volume_windows", interromper)
        with pytest.raises((OSError, b2.ImportacaoCheckpointError)):
            _recuperar(pendencia, observacao)
    if ponto == "antes":
        assert pendencia.destino.read_bytes() == anterior
    else:
        assert _inspecionar(pendencia).documento.estado is codec.EstadoCheckpoint.CONFIRMADO
        pendencia.horario.prazo += 1
        with pytest.raises(b2.ImportacaoCheckpointError, match="Nenhum recibo"):
            _recuperar(pendencia, observacao)


def test_duas_recuperacoes_disputam_mutex_de_manutencao(pendencia, monkeypatch):
    ocupado = Lock()
    publicou, liberar = Event(), Event()
    barreira = b2.sincronizar_volume_windows

    class MutexDisputado(BackendMutexMemoria):
        def adquirir(self, nome, **opcoes):
            if not ocupado.acquire(blocking=False):
                raise InstanciaJaExecutandoError("Mutex ocupado.")
            return super().adquirir(nome, **opcoes)

        def liberar(self, recurso):
            super().liberar(recurso)
            ocupado.release()

    def pausar(diretorio):
        barreira(diretorio)
        if estado_checkpoint(pendencia.destino) == "confirmed":
            publicou.set()
            assert liberar.wait(10)

    pendencia.mutex = MutexDisputado()
    observacao = _inspecionar(pendencia)
    monkeypatch.setattr(b2, "sincronizar_volume_windows", pausar)
    with ThreadPoolExecutor(max_workers=2) as executor:
        primeira = executor.submit(_recuperar, pendencia, observacao)
        try:
            assert publicou.wait(10)
            segunda = executor.submit(_recuperar, pendencia, observacao)
            with pytest.raises(InstanciaJaExecutandoError, match="ocupado"):
                segunda.result(timeout=10)
        finally:
            liberar.set()
        assert primeira.result(timeout=10).sequence == 6
    assert _inspecionar(pendencia).documento.estado is codec.EstadoCheckpoint.CONFIRMADO
