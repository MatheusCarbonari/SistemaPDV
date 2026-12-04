import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4

import pytest

from services import checkpoint_confianca_grafica_service as codec
from services import importacao_checkpoint_grafico_service as importador
from services.instancia_unica_service import InstanciaJaExecutandoError, criar_nome_mutex_ambiente
from tests.test_checkpoint_confianca_grafica_service import documentos
from tests.test_confianca_grafica_service import assinar_registro, canonico, vetor
from tests.test_coordenador_atualizacao_service import BackendMutexMemoria, _acl_valida, _criar_contexto


class HorarioTeste:
    def __init__(self, utc):
        self.utc = utc
        self.prazo = 200
        self.responder = lambda prova: prova
        self.desafios = []

    def obter_prova(self, identidade, *, finalidade, desafio):
        self.desafios.append(desafio)
        return self.responder(codec.ProvaHorarioConfiavel(
            identidade, finalidade, desafio, self.utc, self.utc, self.utc, self.prazo,
        ))


@pytest.fixture
def sessao(tmp_path, monkeypatch, documentos, vetor):
    contexto = _criar_contexto(tmp_path)
    identidade = codec.IdentidadeCheckpoint(
        contexto.instalacao_id, contexto.produto_id, contexto.ambiente_id,
    )
    configuracao = canonico({**documentos.raiz, **asdict(identidade)})
    provisionado = replace(documentos.contexto, identidade=identidade, configuracao_raiz=configuracao)
    raiz = codec._raiz(provisionado)
    vetor.raiz = raiz
    vetor.registro.update(product_id=raiz.product_id, environment_id=raiz.environment_id)
    inicial = {
        **documentos.inicial, **asdict(identidade),
        "root_config_sha256": hashlib.sha256(configuracao).hexdigest(),
    }
    diretorio = contexto.caminhos.administrativo / importador.NOME_DIRETORIO
    diretorio.mkdir()
    destino = diretorio / importador.NOME_CHECKPOINT
    destino.write_bytes(codec.codificar_checkpoint(inicial, provisionado))
    horario = HorarioTeste(vetor.hora.utc)
    mutex = BackendMutexMemoria()
    estado = SimpleNamespace(
        contexto=contexto, destino=destino, provisionado=provisionado,
        horario=horario, mutex=mutex, relogio=100, eventos=[],
    )

    def observar_barreira(pasta):
        assert pasta == destino.parent
        estado.eventos.append(("barreira", estado_checkpoint(destino)))

    def substituir(temporario, arquivo):
        assert temporario.parent == arquivo.parent
        os.replace(temporario, arquivo)
        estado.eventos.append(("substituição", estado_checkpoint(arquivo)))

    monkeypatch.setattr(importador, "monotonic_ns", lambda: estado.relogio)
    monkeypatch.setattr(importador, "_mover_sem_substituir_windows", lambda origem, destino: origem.rename(destino))
    monkeypatch.setattr(importador, "substituir_seletor_windows", substituir)
    monkeypatch.setattr(importador, "sincronizar_volume_windows", observar_barreira)
    return estado


def estado_checkpoint(arquivo):
    return json.loads(arquivo.read_bytes())["payload"]["state"]


def importar(sessao, vetor, *, provisionado=None, registro=None, envelope=None, **alteracoes):
    dados = registro if registro is not None else canonico({**vetor.registro, **alteracoes})
    assinatura = envelope if envelope is not None else canonico(assinar_registro(vetor, dados))
    return importador.importar_checkpoint(
        sessao.contexto, dados, assinatura,
        obter_contexto_provisionado=lambda: provisionado or sessao.provisionado,
        provedor_horario=sessao.horario,
        backend_mutex=sessao.mutex, verificar_administrador=lambda: True,
        verificar_acl_administrativa=_acl_valida,
    )


def inspecionar(sessao):
    return codec.inspecionar_checkpoint(sessao.destino.read_bytes(), sessao.provisionado)


def test_importacao_inicial_sucessao_e_repeticao(sessao, vetor):
    primeira = importar(sessao, vetor, revoked_key_ids=["revogada"])
    assert primeira.sequence == 5 and primeira.operation_id is not None
    assert sessao.eventos == [
        ("barreira", "initial"),
        ("substituição", "pending"), ("barreira", "pending"),
        ("substituição", "confirmed"), ("barreira", "confirmed"),
    ]
    sessao.horario.utc += timedelta(seconds=10)
    segunda = importar(sessao, vetor, sequence=6, issuers=[], revoked_key_ids=["revogada"])
    snap = inspecionar(sessao).checkpoint.confirmado
    assert segunda.sequence == 6 and segunda.operation_id != primeira.operation_id
    assert snap.historico.registro.issuers == ()
    assert snap.historico.registro.revoked_key_ids == ("revogada",)
    assert len(snap.historico.identidades_emissoras) == 1
    assert snap.last_confirmed_utc == sessao.horario.utc
    eventos = sessao.eventos[:]
    repeticao = importar(sessao, vetor, sequence=6, issuers=[], revoked_key_ids=["revogada"])
    assert repeticao.record_sha256 == segunda.record_sha256
    assert repeticao.operation_id is None
    assert sessao.eventos == eventos
    assert len(set(sessao.horario.desafios)) == 3
    assert all(nome == criar_nome_mutex_ambiente(sessao.contexto)
               and opcoes["somente_administradores"]
               for nome, opcoes, _ in sessao.mutex.adquiridos)


@pytest.mark.parametrize(("alteracoes", "motivo"), [
    ({"sequence": 8, "revoked_key_ids": ["revogada"]}, "consecutiva"),
    ({"sequence": 5, "revoked_key_ids": ["revogada"]}, "Retrocesso da sequência"),
    ({"sequence": 6, "revoked_key_ids": ["revogada", "z"]}, "Conflito de digest"),
    ({"sequence": 7}, "Revogação removida"),
])
def test_recusa_sucessao_invalida(sessao, vetor, alteracoes, motivo):
    importar(sessao, vetor, revoked_key_ids=["revogada"])
    importar(sessao, vetor, sequence=6, revoked_key_ids=["revogada"])
    antigo = sessao.destino.read_bytes()
    with pytest.raises(importador.ImportacaoCheckpointError, match=motivo):
        importar(sessao, vetor, **alteracoes)
    assert sessao.destino.read_bytes() == antigo


def test_primeira_importacao_exige_piso_exato(sessao, vetor):
    with pytest.raises(importador.ImportacaoCheckpointError, match="consecutiva"):
        importar(sessao, vetor, sequence=6)
    assert estado_checkpoint(sessao.destino) == "initial"


@pytest.mark.parametrize("caso", ["identidade", "segredo", "raiz", "registro", "assinaturas", "histórico"])
def test_recusa_contexto_ou_documentos_incompativeis(sessao, vetor, caso):
    provisionado = sessao.provisionado
    alteracoes = {}
    if caso == "identidade":
        provisionado = replace(provisionado, identidade=replace(provisionado.identidade, installation_id=str(uuid4())))
    elif caso == "segredo":
        provisionado = replace(provisionado, segredo=bytes(x ^ 1 for x in provisionado.segredo))
    elif caso == "raiz":
        raiz = json.loads(provisionado.configuracao_raiz)
        provisionado = replace(provisionado, configuracao_raiz=canonico({**raiz, "minimum_sequence": 6}))
    elif caso == "registro":
        alteracoes["product_id"] = str(uuid4())
    elif caso == "assinaturas":
        alteracoes["envelope"] = canonico(assinar_registro(vetor, canonico(vetor.registro), signatarios=("raiz-1",)))
    else:
        importar(sessao, vetor)
        importar(sessao, vetor, sequence=6, issuers=[])
        alteracoes.update(sequence=7, issuers=[{**vetor.registro["issuers"][0], "issuer_id": "outro"}])
    antigo = sessao.destino.read_bytes()
    with pytest.raises(importador.ImportacaoCheckpointError):
        importar(sessao, vetor, provisionado=provisionado, **alteracoes)
    assert sessao.destino.read_bytes() == antigo


@pytest.mark.parametrize("caso", ["ausente", "corrompido", "adulterado", "hardlink"])
def test_checkpoint_incompativel_bloqueia_importacao(sessao, vetor, caso):
    destino = sessao.destino
    if caso == "ausente":
        destino.unlink()
    elif caso == "corrompido":
        destino.write_bytes(b"{")
    elif caso == "adulterado":
        doc = json.loads(destino.read_bytes())
        destino.write_bytes(canonico({**doc, "hmac_sha256": "0" * 64}))
    else:
        os.link(destino, destino.with_name("outro.json"))
    with pytest.raises(importador.ImportacaoCheckpointError):
        importar(sessao, vetor)
    assert not sessao.eventos


@pytest.mark.parametrize("caso", [
    "ausente", "expirada", "identidade", "finalidade", "desafio", "utc", "ordem",
    "emissão", "expiração", "retrocesso",
])
def test_recusa_prova_temporal_inadequada(sessao, vetor, caso):
    if caso == "retrocesso":
        importar(sessao, vetor)
    anterior = sessao.destino.read_bytes()

    def alterar(prova):
        if caso == "ausente":
            return None
        return replace(prova, **{
            "expirada": {"valido_ate_monotonico_ns": 100},
            "identidade": {"identidade": replace(prova.identidade, installation_id=str(uuid4()))},
            "finalidade": {"finalidade": "outra"},
            "desafio": {"desafio": b"desafio antigo"},
            "utc": {"utc": datetime.now()},
            "ordem": {"utc_minimo": prova.utc + timedelta(seconds=1)},
            "emissão": {"utc_minimo": prova.utc - timedelta(seconds=121)},
            "expiração": {"utc_maximo": prova.utc + timedelta(days=14)},
            "retrocesso": {"utc": prova.utc - timedelta(seconds=119),
                           "utc_minimo": prova.utc - timedelta(seconds=121)},
        }[caso])

    sessao.horario.responder = alterar
    with pytest.raises(importador.ImportacaoCheckpointError):
        importar(sessao, vetor, sequence=6 if caso == "retrocesso" else 5)
    assert sessao.destino.read_bytes() == anterior


def test_utc_confirmado_nunca_diminui_na_tolerancia(sessao, vetor):
    importar(sessao, vetor)
    ultimo = inspecionar(sessao).checkpoint.confirmado.last_confirmed_utc
    sessao.horario.utc -= timedelta(seconds=15)
    importar(sessao, vetor, sequence=6)
    assert inspecionar(sessao).checkpoint.confirmado.last_confirmed_utc == ultimo


@pytest.mark.parametrize(("alvo", "ocorrencia", "visivel"), [
    ("_gravar_temporario", 1, "confirmed"),
    ("substituir_seletor_windows", 1, "confirmed"),
    ("sincronizar_volume_windows", 1, "confirmed"),
    ("sincronizar_volume_windows", 2, "pending"),
    ("_gravar_temporario", 2, "pending"),
    ("substituir_seletor_windows", 2, "pending"),
    ("sincronizar_volume_windows", 3, "confirmed"),
    ("_ler_arquivo", 4, "pending"),
    ("_ler_arquivo", 7, "confirmed"),
])
def test_falhas_por_fronteira_da_publicacao(sessao, vetor, monkeypatch, alvo, ocorrencia, visivel):
    importar(sessao, vetor, revoked_key_ids=["revogada"])
    antigo = sessao.destino.read_bytes()
    real = getattr(importador, alvo)
    chamadas = 0

    def falhar(*args):
        nonlocal chamadas
        chamadas += 1
        if chamadas == ocorrencia:
            raise OSError("falha injetada")
        return real(*args)

    with monkeypatch.context() as falhas:
        falhas.setattr(importador, alvo, falhar)
        with pytest.raises(importador.ImportacaoCheckpointError, match="falha injetada"):
            importar(sessao, vetor, sequence=6, revoked_key_ids=["nova", "revogada"])

    atual = inspecionar(sessao).checkpoint
    assert atual.estado.value == visivel
    if visivel == "pending":
        assert atual.confirmado.historico.registro.revoked_key_ids == ("revogada",)
        assert atual.pendente.candidate.historico.registro.revoked_key_ids == ("nova", "revogada")
        pendente = sessao.destino.read_bytes()
        with pytest.raises(importador.ImportacaoCheckpointError, match="recuperação administrativa"):
            importar(sessao, vetor, sequence=6, revoked_key_ids=["nova", "revogada"])
        assert sessao.destino.read_bytes() == pendente
    elif (alvo, ocorrencia) in {("_ler_arquivo", 7), ("sincronizar_volume_windows", 3)}:
        assert atual.confirmado.historico.registro.revoked_key_ids == ("nova", "revogada")
        repeticao = importar(sessao, vetor, sequence=6, revoked_key_ids=["nova", "revogada"])
        assert repeticao.operation_id is None
    else:
        assert sessao.destino.read_bytes() == antigo


def test_prova_expirada_entre_fases_preserva_pendencia(sessao, vetor, monkeypatch):
    barreira = importador.sincronizar_volume_windows

    def expirar(diretorio):
        barreira(diretorio)
        if estado_checkpoint(sessao.destino) == "pending":
            sessao.relogio = sessao.horario.prazo

    monkeypatch.setattr(importador, "sincronizar_volume_windows", expirar)
    with pytest.raises(importador.ImportacaoCheckpointError, match="Prova UTC expirada"):
        importar(sessao, vetor)
    assert estado_checkpoint(sessao.destino) == "pending"


@pytest.mark.parametrize("expirar_em", ["barreira", "releitura"])
def test_expiracao_no_encerramento_nao_emite_recibo_nem_reverte(
    sessao, vetor, monkeypatch, expirar_em,
):
    barreira = importador.sincronizar_volume_windows
    autenticar = importador._autenticar
    eventos_finais = []

    def sincronizar(diretorio):
        barreira(diretorio)
        if estado_checkpoint(sessao.destino) == "confirmed":
            eventos_finais.append("barreira")
            if expirar_em == "barreira":
                sessao.relogio = sessao.horario.prazo

    def reler(dados, contexto):
        estado = autenticar(dados, contexto)
        if estado.estado is codec.EstadoCheckpoint.CONFIRMADO and sessao.destino.read_bytes() == dados:
            eventos_finais.append("releitura autenticada")
            if expirar_em == "releitura":
                sessao.relogio = sessao.horario.prazo
        return estado

    with monkeypatch.context() as falhas:
        falhas.setattr(importador, "sincronizar_volume_windows", sincronizar)
        falhas.setattr(importador, "_autenticar", reler)
        with pytest.raises(importador.ImportacaoCheckpointError, match="publicado sem recibo.*expirada"):
            importar(sessao, vetor, revoked_key_ids=["nova"])

    assert eventos_finais == ["barreira", "releitura autenticada"]
    publicado = sessao.destino.read_bytes()
    assert inspecionar(sessao).checkpoint.confirmado.historico.registro.revoked_key_ids == ("nova",)
    assert len(sessao.mutex.liberados) == 1
    sessao.horario.prazo += 10
    repeticao = importar(sessao, vetor, revoked_key_ids=["nova"])
    assert repeticao.operation_id is None
    assert sessao.destino.read_bytes() == publicado


def test_consulta_utc_nao_retem_mutex_e_usa_piso_atual(sessao, vetor):
    consultando, responder = Event(), Event()

    def fornecer_prova(prova):
        if not consultando.is_set():
            consultando.set()
            assert responder.wait(10)
        return prova

    sessao.horario.responder = fornecer_prova
    with ThreadPoolExecutor(max_workers=2) as pool:
        primeira = pool.submit(importar, sessao, vetor, sequence=6)
        try:
            assert consultando.wait(10)
            assert not sessao.mutex.adquiridos
            sessao.horario.utc += timedelta(seconds=121)
            segunda = pool.submit(importar, sessao, vetor)
            publicado = segunda.result(timeout=10)
        finally:
            responder.set()
        with pytest.raises(importador.ImportacaoCheckpointError, match="Retrocesso do relógio"):
            primeira.result(timeout=10)

    assert publicado.sequence == inspecionar(sessao).checkpoint.confirmado.historico.registro.sequence == 5
    assert len(set(sessao.horario.desafios)) == 2


def test_mutex_abandonado_bloqueia_antes_da_leitura(sessao, vetor):
    sessao.mutex.abandonado = True
    with pytest.raises(importador.ImportacaoCheckpointError, match="abandonado"):
        importar(sessao, vetor)
    assert estado_checkpoint(sessao.destino) == "initial"
    assert not sessao.eventos


def test_duas_importacoes_disputam_o_mesmo_mutex_de_manutencao(sessao, vetor, monkeypatch):
    ocupado = Lock()
    publicando, continuar = Event(), Event()
    barreira = importador.sincronizar_volume_windows

    class MutexConcorrente(BackendMutexMemoria):
        def adquirir(self, nome, **opcoes):
            assert nome == criar_nome_mutex_ambiente(sessao.contexto)
            assert opcoes["somente_administradores"]
            if not ocupado.acquire(blocking=False):
                raise InstanciaJaExecutandoError("Manutenção já possui o mutex.")
            return super().adquirir(nome, **opcoes)

        def liberar(self, recurso):
            super().liberar(recurso)
            ocupado.release()

    def pausar(diretorio):
        barreira(diretorio)
        if estado_checkpoint(sessao.destino) == "pending":
            publicando.set()
            assert continuar.wait(10)

    sessao.mutex = MutexConcorrente()
    monkeypatch.setattr(importador, "sincronizar_volume_windows", pausar)
    with ThreadPoolExecutor(max_workers=2) as pool:
        primeira = pool.submit(importar, sessao, vetor)
        try:
            assert publicando.wait(10)
            segunda = pool.submit(importar, sessao, vetor)
            with pytest.raises(importador.ImportacaoCheckpointError, match="já possui o mutex"):
                segunda.result(timeout=10)
        finally:
            continuar.set()
        assert primeira.result(timeout=10).operation_id is not None
    assert estado_checkpoint(sessao.destino) == "confirmed"
    assert len(set(sessao.horario.desafios)) == 2


def test_interrupcao_sem_tratamento_preserva_pendencia(sessao, vetor, monkeypatch):
    gravar = importador._gravar_temporario

    class Interrupcao(BaseException):
        pass

    def interromper(caminho, dados):
        if estado_checkpoint(sessao.destino) == "pending":
            raise Interrupcao()
        return gravar(caminho, dados)

    monkeypatch.setattr(importador, "_gravar_temporario", interromper)
    with pytest.raises(Interrupcao):
        importar(sessao, vetor, revoked_key_ids=["nova"])
    pendente = sessao.destino.read_bytes()
    assert inspecionar(sessao).checkpoint.pendente.candidate.historico.registro.revoked_key_ids == ("nova",)
    assert len(sessao.mutex.liberados) == 1
    with pytest.raises(importador.ImportacaoCheckpointError, match="recuperação administrativa"):
        importar(sessao, vetor, revoked_key_ids=["nova"])
    assert sessao.destino.read_bytes() == pendente


@pytest.mark.skipif(sys.platform != "win32", reason="Exige MoveFileExW do Windows.")
def test_substituicao_nativa_preserva_identidade_fisica_do_temporario(sessao, vetor, monkeypatch):
    from services.publicacao_aplicacao_service import substituir_seletor_windows

    from services.evidencia_saude_service import _mover_sem_substituir_windows

    # Apenas a barreira de volume segue simulada. As gravações e renomeações são reais.
    monkeypatch.setattr(importador, "_mover_sem_substituir_windows", _mover_sem_substituir_windows)
    monkeypatch.setattr(importador, "substituir_seletor_windows", substituir_seletor_windows)
    resultado = importar(sessao, vetor)
    assert resultado.operation_id is not None
    assert sessao.eventos == [("barreira", estado) for estado in ("initial", "pending", "confirmed")]
    assert inspecionar(sessao).estado is codec.EstadoCheckpoint.CONFIRMADO


def _criar_temporario_selado(sessao, nome=None, dados=None, *, fase="confirmed", operacao=None):
    from services.temporarios_checkpoint_grafico_service import nome_temporario_selado

    dados = sessao.destino.read_bytes() if dados is None else dados
    bruto = sessao.destino.with_name(f"{uuid4().hex}.tmp")
    fisico = importador._gravar_temporario(bruto, dados)
    nome = nome or nome_temporario_selado(sessao.provisionado, operacao or str(uuid4()), fase, fisico, dados)
    return bruto.rename(bruto.with_name(nome))


@pytest.mark.skipif(sys.platform != "win32", reason="Exclusão do temporário usa handle Win32.")
def test_exclui_temporario_comprovado_e_preserva_arquivos_desconhecidos(sessao, vetor):
    importar(sessao, vetor, revoked_key_ids=["revogada"])
    duravel = inspecionar(sessao).checkpoint.confirmado
    temporario = _criar_temporario_selado(sessao)
    antigo = sessao.destino.with_name(f".checkpoint.json.{uuid4().hex}.tmp")
    antigo.write_bytes(temporario.read_bytes())
    desconhecido = sessao.destino.with_name("relatorio.txt")
    desconhecido.write_text("preservar", encoding="utf-8")

    importar(sessao, vetor, sequence=6, revoked_key_ids=["revogada"])

    assert not temporario.exists()
    assert antigo.exists() and desconhecido.read_text(encoding="utf-8") == "preservar"
    atual = inspecionar(sessao).checkpoint.confirmado
    assert atual.historico.registro.sequence == 6
    assert atual.historico.registro.revoked_key_ids == duravel.historico.registro.revoked_key_ids


@pytest.mark.skipif(sys.platform != "win32", reason="Exclusão do temporário usa handle Win32.")
@pytest.mark.parametrize("caso", ["identidade", "troca_apos_lstat", "hardlink", "junction", "acl", "remoção", "evidência"])
def test_preserva_temporario_quando_exclusao_nao_pode_ser_comprovada(
    sessao, vetor, monkeypatch, tmp_path, caso,
):
    from contextlib import contextmanager
    import subprocess

    from services import temporarios_checkpoint_grafico_service as limpeza

    primeira = importar(sessao, vetor)
    if caso == "evidência":
        snap = inspecionar(sessao).checkpoint.confirmado
        campos = json.loads(sessao.destino.read_bytes())["payload"]
        # Documento autenticado, mas representa outro conteúdo na mesma sequência.
        reg = canonico({**vetor.registro, "revoked_key_ids": ["divergente"]})
        envelope = canonico(assinar_registro(vetor, reg))
        anterior = codec._raiz(sessao.provisionado)
        grafica = importador.grafica
        historico = grafica.validar_registro_confianca_grafica(
            reg, envelope, raiz=anterior,
            horario=grafica.HorarioConfiavel(snap.validated_at_utc, snap.validation_floor_utc),
            anterior=None,
        )
        campos["confirmed"] = importador._snapshot_documental(
            replace(snap, historico=historico, registro_bytes=reg, envelope_bytes=envelope),
        )
        dados = codec.codificar_checkpoint(campos, sessao.provisionado)
        suspeito = _criar_temporario_selado(sessao, dados=dados, operacao=primeira.operation_id)
    else:
        suspeito = _criar_temporario_selado(sessao, operacao=primeira.operation_id)
    originais = suspeito.read_bytes()
    abrir = limpeza._abrir_para_excluir
    outro = tmp_path / "outro"
    if caso == "identidade":
        suspeito.rename(outro)
        suspeito.write_bytes(originais)
    elif caso == "troca_apos_lstat":
        @contextmanager
        def trocar(caminho):
            caminho.rename(outro)
            caminho.write_bytes(originais)
            with abrir(caminho) as recurso:
                yield recurso
        monkeypatch.setattr(limpeza, "_abrir_para_excluir", trocar)
    elif caso == "hardlink":
        os.link(suspeito, outro)
    elif caso == "junction":
        suspeito.unlink()
        outro.mkdir()
        processo = subprocess.run(
            [os.environ["ComSpec"], "/d", "/c", "mklink", "/J", str(suspeito), str(outro)],
            capture_output=True, timeout=15,
        )
        assert processo.returncode == 0, processo.stderr
        assert suspeito.is_junction()
    elif caso == "acl":
        comprovar = importador.coordenador._acls_publicacao

        def acl(contexto, verificar, raiz, caminhos, **opcoes):
            if suspeito in caminhos:
                raise importador.coordenador.StagingAtualizacaoError("ACL recusada.")
            return comprovar(contexto, verificar, raiz, caminhos, **opcoes)

        monkeypatch.setattr(importador.coordenador, "_acls_publicacao", acl)
    elif caso == "remoção":
        @contextmanager
        def falhar(caminho):
            with abrir(caminho) as (arquivo, _):
                def negar():
                    raise OSError("remoção recusada")
                yield arquivo, negar
        monkeypatch.setattr(limpeza, "_abrir_para_excluir", falhar)

    assert importar(sessao, vetor, sequence=6).operation_id is not None
    assert suspeito.is_junction() if caso == "junction" else suspeito.read_bytes() == originais


@pytest.mark.skipif(sys.platform != "win32", reason="Exclusão do temporário usa handle Win32.")
def test_pendencia_persistida_impede_limpeza_e_promocao(sessao, vetor, monkeypatch):
    importar(sessao, vetor)
    temporario = _criar_temporario_selado(sessao)
    barreira = importador.sincronizar_volume_windows

    def parar(diretorio):
        barreira(diretorio)
        if estado_checkpoint(sessao.destino) == "pending":
            raise OSError("interrupção")

    monkeypatch.setattr(importador, "sincronizar_volume_windows", parar)
    # Mantém a evidência ao estabelecer a pendência, para provar o bloqueio na retomada.
    with monkeypatch.context() as m:
        m.setattr(importador, "limpar_temporarios_confirmados", lambda *args: None)
        with pytest.raises(importador.ImportacaoCheckpointError, match="interrupção"):
            importar(sessao, vetor, sequence=6)

    pendencia = sessao.destino.read_bytes()
    with pytest.raises(importador.ImportacaoCheckpointError, match="recuperação administrativa"):
        importar(sessao, vetor, sequence=6)
    assert temporario.exists() and sessao.destino.read_bytes() == pendencia
