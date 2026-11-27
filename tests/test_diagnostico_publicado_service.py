"""Cadeia T60-C.4 e fronteiras do diagnóstico, com uma instalação fictícia por teste."""

from contextlib import contextmanager, nullcontext
import ctypes
from dataclasses import asdict, replace
import hashlib
import os
import sqlite3
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

import main
import maintenance_host
from services import diagnostico_publicado_service as diagnostico
from services import entrada_diagnostico_service as entrada
from services import evidencia_saude_service as saude
from services.protocolo_diagnostico_service import (
    ARGUMENTO_DIAGNOSTICO, CHECKS, CODIGO_RECUSA_DIAGNOSTICO, VARIAVEIS_CANAL,
    IdentidadeProcessoDiagnostico, RespostaDiagnosticaUnica, VinculoDiagnostico,
    criar_pedido, decodificar, enquadrar, validar_pedido,
)
from tests.test_publicacao_aplicacao_service import (
    BackendMutexMemoria, _avancar, _opcoes, _seletor, operacao,
)


@pytest.fixture
def publicada(operacao):
    publicacao = _avancar(operacao)
    return operacao, publicacao.artefato


def _diagnosticar(fixture, **extras):
    contexto, preparacao, _, _ = fixture
    return diagnostico.diagnosticar_aplicacao_publicada(
        contexto, preparacao.operacao_id, **_opcoes(**extras),
    )


def _arquivos(contexto):
    return {
        caminho: hashlib.sha256(caminho.read_bytes()).hexdigest()
        for raiz in (contexto.raiz_instalacao, contexto.caminhos.raiz_ambiente)
        for caminho in raiz.rglob("*") if caminho.is_file()
    }


@pytest.fixture
def supervisor_simulado(publicada, monkeypatch, tmp_path):
    fixture, artefato = publicada
    pasta = fixture[1].diario.parent / saude.NOME_DIRETORIO_SAUDE
    imagem = artefato.selecao.executavel
    nonce = bytes(range(32))
    backend = BackendMutexMemoria()
    eventos = []
    simulacao = SimpleNamespace(
        pasta=pasta, nonce=nonce, backend=backend, eventos=eventos, pedido=None,
        timeout=False, forjar=False, interromper=False, falha_encerramento=False,
    )

    def registrar(evento):
        assert len(backend.adquiridos) == 1
        assert not backend.liberados
        eventos.append(evento)

    @contextmanager
    def job():
        registrar("job aberto")
        try:
            yield 1
        finally:
            registrar("job fechado")

    def criar(executavel, args, ambiente, sid, handles, objeto_job):
        registrar("filho criado")
        assert eventos.index("reserva relida") < eventos.index("filho criado")
        assert executavel == imagem and args == [ARGUMENTO_DIAGNOSTICO]
        assert sid == 23 and handles == (2, 3, 4) and objeto_job == 1
        assert nonce.hex() not in str(ambiente)
        tentativa_bytes = (pasta / saude.NOME_TENTATIVA).read_bytes()
        assert nonce.hex().encode() not in tentativa_bytes
        return SimpleNamespace(processo=10, thread=11, pid=12)

    def enviar(_, quadro):
        registrar("pedido IPC")
        simulacao.pedido = decodificar(quadro)
        assert simulacao.pedido["nonce"] == nonce.hex()

    def receber(_):
        registrar("resposta IPC")
        pedido = simulacao.pedido
        if simulacao.forjar:
            pedido = {**pedido, "nonce": "f" * 64}
        return enquadrar({
            "pedido": pedido, "verificacoes": sorted(CHECKS),
            "versao_sqlite": "3.50.4", "plataforma_qt": "offscreen",
        })

    def esperar(_, timeout):
        if simulacao.interromper and "interrupção" not in eventos:
            registrar("interrupção")
            raise KeyboardInterrupt
        if simulacao.falha_encerramento or (
            timeout and (simulacao.timeout or simulacao.interromper) and "job terminado" not in eventos
        ):
            return 258
        return 0

    def membros(_):
        if (simulacao.timeout or simulacao.interromper) and "job terminado" not in eventos:
            return (12,)
        return ()

    duplicados = iter((2, 3, 4))
    win = SimpleNamespace(
        perfil=lambda _: nullcontext((23, "S-1-15-2-1-2-3-4-5-6-7")),
        loopback_isento=lambda _: False,
        caminho_sistema=lambda _: tmp_path / "Windows/System32/kernel32.dll",
        job=job, canal_pedido=lambda: nullcontext((30, 31)), canal_resposta=lambda: (50, 51),
        duplicar_para_filho=lambda *_: nullcontext(next(duplicados)), handle=nullcontext,
        LER_PIPE=1, ESCREVER_PIPE=2, QUERY_PROCESS=3, criar_suspenso=criar,
        comprovar_associacao=lambda *_: registrar("job associado"), token=lambda _: {},
        comprovar_token=lambda *_: registrar("token comprovado"), imagem_processo=lambda _: imagem,
        nascimento=lambda handle: 100 + handle, enviar_quadro=enviar, retomar=lambda _: registrar("filho retomado"),
        TIMEOUT=258, wait=esperar, membros=membros, codigo_saida=lambda _: 0, receber_quadro=receber,
        encerrar_job=lambda _: registrar("job terminado"),
    )
    reservar = saude.reservar_tentativa_saude

    def reservar_e_observar(*args, **kwargs):
        recibo = reservar(*args, **kwargs)
        if recibo.comprovada:
            registrar("reserva relida")
        return recibo

    monkeypatch.setattr(diagnostico, "DIAGNOSTICO_HOMOLOGADO", True)
    monkeypatch.setattr(diagnostico, "secrets", SimpleNamespace(token_bytes=lambda n: nonce[:n]))
    monkeypatch.setattr(diagnostico, "_validar_host_supervisor", lambda _: (win, 22))
    monkeypatch.setattr(diagnostico, "_validar_acessos_appcontainer", lambda *_: registrar("acessos comprovados"))
    monkeypatch.setattr(diagnostico, "obter_local_app_data_confiavel", lambda: tmp_path)
    monkeypatch.setattr(saude, "sincronizar_volume_windows", lambda _: registrar("sincronização"))
    monkeypatch.setattr(saude, "reservar_tentativa_saude", reservar_e_observar)
    if sys.platform != "win32":
        monkeypatch.setattr(diagnostico, "_fixar_leitura", lambda _: nullcontext())
        monkeypatch.setattr(saude, "_mover_sem_substituir_windows", os.rename)
    return simulacao


def test_diagnostico_reutiliza_um_mutex_preserva_instalacao_e_vincula_publicacao(publicada, supervisor_simulado):
    fixture, artefato = publicada
    contexto, preparacao, _, _ = fixture
    sim = supervisor_simulado
    antes = _arquivos(contexto)
    resultado = _diagnosticar(fixture, backend_mutex=sim.backend)
    depois = _arquivos(contexto)
    assert {caminho: resumo for caminho, resumo in depois.items() if caminho.parent != sim.pasta} == antes
    assert set(caminho.name for caminho in sim.pasta.iterdir()) == {saude.NOME_TENTATIVA, saude.NOME_EXECUCAO}
    assert resultado.exit_code == 0 and resultado.checks == tuple(sorted(CHECKS)) and resultado.job_empty
    assert resultado.process == saude.IdentidadeProcessoSaude(12, 110)
    assert resultado.supervisor == saude.IdentidadeProcessoSaude(os.getpid(), 122)
    assert sim.eventos.count("sincronização") == 2
    assert sim.eventos[-2:] == ["job fechado", "sincronização"]
    assert len(sim.backend.adquiridos) == 1 and sim.backend.liberados == [sim.backend.adquiridos[0][2]]
    tentativa = saude.desserializar_documento_saude(saude.NOME_TENTATIVA, (sim.pasta / saude.NOME_TENTATIVA).read_bytes())
    inspecao = saude.inspecionar_artefatos_saude(sim.pasta.parent, tentativa.publication)
    assert inspecao.situacao is saude.SituacaoDocumentalSaude.EXECUCAO_SEM_EVIDENCIA
    assert inspecao.execucao == resultado
    saude.validar_nonce_execucao_saude(tentativa, resultado, sim.nonce)
    assert tentativa.publication.operation_id == preparacao.operacao_id
    assert tentativa.publication.image.sha256 == artefato.sha256_imagem
    assert tentativa.publication.selector_sha256 == artefato.sha256_seletor
    assert tentativa.publication.publication_evidence_sha256 == artefato.sha256_evidencia
    assert tentativa.publication.package_manifest_sha256 == artefato.sha256_manifesto
    assert tentativa.publication.package_signature_sha256 == artefato.sha256_assinatura
    assert tentativa.publication.inventory_sha256 == artefato.selecao.sha256_integridade
    assert tentativa.publication.schema_contract_sha256 == sim.pedido["vinculo"]["sha256_estrutura"]
    estado = diagnostico.coordenador.inspecionar_diario_atualizacao(contexto, preparacao.operacao_id)
    assert estado["state"] == "APPLICATION_PUBLISHED"
    assert tentativa.publication.publication_event_sha256 == estado["last_event_sha256"]
    assert tentativa.publication.publication_event_sequence == estado["sequence"]
    assert not hasattr(resultado, "continuidade_autorizada")


@contextmanager
def _abrir_sessao(fixture, backend, **opcoes):
    contexto, preparacao, _, _ = fixture
    operacao_id = preparacao.operacao_id
    with diagnostico.coordenador._exclusividade_inspecao_publicacao(
        contexto, operacao_id, **_opcoes(backend_mutex=backend, **opcoes),
    ) as verificar_acl:
        with diagnostico._executar_diagnostico_sob_exclusividade(contexto, operacao_id, verificar_acl) as sessao:
            yield sessao


def test_sessao_conserva_provas_e_bloqueios_ate_encerrar(publicada, supervisor_simulado, monkeypatch):
    fixture, artefato = publicada
    sim = supervisor_simulado
    fixar_leitura = diagnostico._fixar_leitura
    bloqueados = []

    @contextmanager
    def observar_bloqueio(caminho):
        with fixar_leitura(caminho):
            assert len(sim.backend.adquiridos) == 1 and not sim.backend.liberados
            bloqueados.append(caminho)
            yield
            assert not sim.backend.liberados
            assert bloqueados.pop() == caminho

    monkeypatch.setattr(diagnostico, "_fixar_leitura", observar_bloqueio)
    verificar_nonce = saude.validar_nonce_execucao_saude
    nonces_verificados = []

    def observar_nonce(tentativa, execucao, nonce):
        nonces_verificados.append(nonce)
        verificar_nonce(tentativa, execucao, nonce)

    monkeypatch.setattr(saude, "validar_nonce_execucao_saude", observar_nonce)
    with _abrir_sessao(fixture, sim.backend) as sessao:
        assert bloqueados == [fixture[0].caminhos.banco, artefato.selecao.executavel]
        assert not sim.backend.liberados and len(sim.backend.adquiridos) == 1
        if sys.platform == "win32":
            for caminho in bloqueados:
                with pytest.raises(OSError), caminho.open("r+b"):
                    pytest.fail("O arquivo aceitou abertura para escrita durante a sessão.")
        assert sessao.recibo_tentativa.sha256 == saude.sha256_documento_saude(sessao.tentativa)
        assert sessao.recibo_execucao.sha256 == saude.sha256_documento_saude(sessao.execucao)
        assert sessao.resultado.nonce_sha256 == sessao.tentativa.nonce_sha256 == sessao.execucao.nonce_sha256
        assert sessao.tentativa.publication.publication_event_sha256 == artefato.sha256_evento
        sessao.revalidar()
        assert nonces_verificados == [sim.nonce, sim.nonce]

    assert not bloqueados
    assert sim.backend.liberados == [sim.backend.adquiridos[0][2]]
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="sessão.*encerrada"):
        sessao.revalidar()
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="Já existe"):
        _diagnosticar(fixture)
    assert sim.eventos.count("filho criado") == 1


def test_revalidacao_da_sessao_recusa_registro_divergente_mas_documentalmente_valido(publicada, supervisor_simulado):
    fixture, _ = publicada
    sim = supervisor_simulado
    with _abrir_sessao(fixture, sim.backend) as sessao:
        caminho = sim.pasta / saude.NOME_EXECUCAO
        processo = replace(sessao.execucao.process, creation_time=sessao.execucao.process.creation_time + 1)
        divergente = replace(sessao.execucao, process=processo)
        caminho.write_bytes(saude.serializar_documento_saude(divergente))
        assert saude.inspecionar_artefatos_saude(sim.pasta.parent, sessao.tentativa.publication).execucao == divergente
        with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="divergem da sessão corrente"):
            sessao.revalidar()


def test_revalidacao_da_sessao_recusa_acl_do_registro_alterada(publicada, supervisor_simulado):
    fixture, _ = publicada
    sim = supervisor_simulado
    acl_valida = _opcoes()["verificar_acl_administrativa"]
    adulterada = False

    def verificar(caminho, grupo):
        if adulterada and caminho.name == saude.NOME_EXECUCAO:
            return {}
        return acl_valida(caminho, grupo)

    with _abrir_sessao(fixture, sim.backend, verificar_acl_administrativa=verificar) as sessao:
        adulterada = True
        with pytest.raises(saude.ContratoSaudeError, match="ACL do artefato"):
            sessao.revalidar()


@pytest.mark.parametrize("fase", ["tentativa", "execucao"])
@pytest.mark.parametrize("erro", ["ausente", "etapa", "hash"])
def test_sessao_recusa_recibo_ausente_incompativel_ou_adulterado(publicada, supervisor_simulado, monkeypatch, fase, erro):
    sim = supervisor_simulado
    atributo = "reservar_tentativa_saude" if fase == "tentativa" else "publicar_artefato_saude"
    persistir = getattr(saude, atributo)

    def adulterar(*args, **kwargs):
        recibo = persistir(*args, **kwargs)
        assert recibo.comprovada
        if erro == "ausente":
            return None
        if erro == "etapa":
            return replace(recibo, etapa=saude.EtapaPersistenciaSaude.SINCRONIZACAO)
        return replace(recibo, sha256="f" * 64)

    monkeypatch.setattr(saude, atributo, adulterar)
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="Persistência não comprovada"):
        with _abrir_sessao(publicada[0], sim.backend):
            pytest.fail("Uma sessão foi aberta com recibo inválido.")
    assert sim.eventos.count("filho criado") == int(fase == "execucao")
    assert not (sim.pasta / saude.NOME_FALHA).exists()
    assert len(sim.backend.adquiridos) == 1 and sim.backend.liberados == [sim.backend.adquiridos[0][2]]


@pytest.mark.parametrize("tipo", ["vazio", "truncado"])
def test_tentativa_preexistente_impede_reexecucao(publicada, supervisor_simulado, tipo):
    sim = supervisor_simulado
    sim.pasta.mkdir()
    if tipo == "truncado":
        (sim.pasta / saude.NOME_TENTATIVA).write_bytes(b"{")
    antes = _arquivos(publicada[0][0])
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="Já existe"):
        _diagnosticar(publicada[0], backend_mutex=sim.backend)
    assert not sim.eventos and _arquivos(publicada[0][0]) == antes


def test_diagnostico_desabilitado_nao_reserva(publicada, monkeypatch):
    fixture, _ = publicada
    backend = BackendMutexMemoria()
    antes = _arquivos(fixture[0])
    monkeypatch.setattr(saude, "reservar_tentativa_saude", lambda *_: pytest.fail("reservou tentativa"))
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="indisponível"):
        _diagnosticar(fixture, backend_mutex=backend)
    assert not backend.adquiridos
    assert _arquivos(fixture[0]) == antes


def test_reserva_visivel_sem_sincronizacao_impede_criacao_do_filho(publicada, supervisor_simulado, monkeypatch):
    sim = supervisor_simulado

    def falhar(_):
        raise OSError("sincronização não comprovada")

    monkeypatch.setattr(saude, "sincronizar_volume_windows", falhar)
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="reserva da tentativa"):
        _diagnosticar(publicada[0], backend_mutex=sim.backend)
    assert not sim.eventos
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA}
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="Já existe"):
        _diagnosticar(publicada[0])


@pytest.mark.parametrize("cenario,codigo", [("timeout", "TIMEOUT"), ("forjar", "RESPONSE_REJECTED")])
def test_falha_autenticacao_ou_timeout_registrada_apos_encerramento(publicada, supervisor_simulado, cenario, codigo):
    sim = supervisor_simulado
    setattr(sim, cenario, True)
    with pytest.raises(diagnostico.DiagnosticoPublicadoError):
        _diagnosticar(publicada[0], backend_mutex=sim.backend)
    if cenario == "timeout":
        assert sim.eventos.index("job terminado") < sim.eventos.index("job fechado")
    assert sim.eventos[-2:] == ["job fechado", "sincronização"]
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA, saude.NOME_FALHA}
    falha = saude.desserializar_documento_saude(saude.NOME_FALHA, (sim.pasta / saude.NOME_FALHA).read_bytes())
    assert falha.stage == "EXECUTION" and falha.error_code == codigo and falha.run_sha256 is None
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="Já existe"):
        _diagnosticar(publicada[0])


def test_encerramento_incerto_impede_registro_de_falha(publicada, supervisor_simulado):
    sim = supervisor_simulado
    sim.timeout = sim.falha_encerramento = True
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="saída do processo raiz"):
        _diagnosticar(publicada[0], backend_mutex=sim.backend)
    assert sim.eventos[-2:] == ["job terminado", "job fechado"]
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA}


def test_acl_incerta_da_tentativa_impede_registro_de_falha(publicada, supervisor_simulado):
    sim = supervisor_simulado
    sim.forjar = True
    acl_valida = _opcoes()["verificar_acl_administrativa"]

    def verificar(caminho, grupo):
        if caminho.name == saude.NOME_TENTATIVA and "job fechado" in sim.eventos:
            return {}
        return acl_valida(caminho, grupo)

    with pytest.raises(diagnostico.DiagnosticoPublicadoError):
        _diagnosticar(publicada[0], backend_mutex=sim.backend, verificar_acl_administrativa=verificar)
    assert sim.eventos[-1] == "job fechado"
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA}


def test_publicacao_revalidada_apos_execucao(publicada, supervisor_simulado, monkeypatch):
    sim = supervisor_simulado
    fixture, _ = publicada
    executar = diagnostico._executar_isolado

    def adulterar(*args):
        resultado = executar(*args)
        _seletor(fixture).write_bytes(b"seletor alterado por teste")
        return resultado

    monkeypatch.setattr(diagnostico, "_executar_isolado", adulterar)
    with pytest.raises(diagnostico.DiagnosticoPublicadoError):
        _diagnosticar(fixture, backend_mutex=sim.backend)
    assert sim.eventos[-1] == "job fechado"
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA}


def test_interrupcao_durante_supervisao_drena_job_sem_reexecutar(publicada, supervisor_simulado):
    sim = supervisor_simulado
    sim.interromper = True
    with pytest.raises(KeyboardInterrupt):
        _diagnosticar(publicada[0], backend_mutex=sim.backend)
    assert sim.eventos[-3:] == ["interrupção", "job terminado", "job fechado"]
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA}
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="Já existe"):
        _diagnosticar(publicada[0])


@pytest.mark.parametrize("alterar", [
    {"plataforma_qt": "qwindows"}, {"nonce_sha256": "f" * 64}, {"job_vazio": False},
    {"supervisor": IdentidadeProcessoDiagnostico(12, 110)},
])
def test_registro_tecnico_incompativel_e_recusado(publicada, supervisor_simulado, monkeypatch, alterar):
    sim = supervisor_simulado
    supervisionar = diagnostico._supervisionar

    def incompatibilidade(*args, **kwargs):
        return replace(supervisionar(*args, **kwargs), **alterar)

    monkeypatch.setattr(diagnostico, "_supervisionar", incompatibilidade)
    with pytest.raises(diagnostico.DiagnosticoPublicadoError):
        _diagnosticar(publicada[0], backend_mutex=sim.backend)
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA, saude.NOME_FALHA}
    falha = saude.desserializar_documento_saude(saude.NOME_FALHA, (sim.pasta / saude.NOME_FALHA).read_bytes())
    assert falha.stage == "AFTER_EXECUTION" and falha.error_code == "VALIDATION_FAILED"


def test_registro_visivel_sem_sincronizacao_nao_e_aceito(publicada, supervisor_simulado, monkeypatch):
    sim = supervisor_simulado
    sincronizar = saude.sincronizar_volume_windows

    def falhar_registro(pasta):
        if (pasta / saude.NOME_EXECUCAO).exists():
            raise OSError("sincronização do registro não comprovada")
        sincronizar(pasta)

    monkeypatch.setattr(saude, "sincronizar_volume_windows", falhar_registro)
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="registro técnico da execução"):
        _diagnosticar(publicada[0], backend_mutex=sim.backend)
    assert sim.eventos[-1] == "job fechado"
    assert {caminho.name for caminho in sim.pasta.iterdir()} == {saude.NOME_TENTATIVA, saude.NOME_EXECUCAO}
    tentativa = saude.desserializar_documento_saude(saude.NOME_TENTATIVA, (sim.pasta / saude.NOME_TENTATIVA).read_bytes())
    assert (
        saude.inspecionar_artefatos_saude(sim.pasta.parent, tentativa.publication).situacao
        is saude.SituacaoDocumentalSaude.EXECUCAO_SEM_EVIDENCIA
    )
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="Já existe"):
        _diagnosticar(publicada[0])


@pytest.mark.parametrize("adulteracao", ["imagem", "dll", "seletor", "schema", "extras", "staging"])
def test_recusa_adulteracoes_sem_criar_processo(publicada, monkeypatch, adulteracao):
    fixture, artefato = publicada
    contexto, preparacao, _, _ = fixture
    if adulteracao in {"schema", "extras"}:
        with sqlite3.connect(contexto.caminhos.banco, autocommit=True) as conexao:
            conexao.execute("PRAGMA user_version=99" if adulteracao == "schema" else "CREATE TABLE sobra (id INTEGER)")
        conexao.close()
    else:
        caminhos = {
            "imagem": artefato.selecao.executavel,
            "dll": artefato.selecao.raiz_payload / "_internal/python314.dll",
            "seletor": _seletor(fixture),
            "staging": preparacao.staging / "Sistema-PDV/_internal/python314.dll",
        }
        caminhos[adulteracao].write_bytes(b"alterado")
    _recusar_processo(monkeypatch)
    antes = _arquivos(contexto)
    with pytest.raises(diagnostico.DiagnosticoPublicadoError):
        _diagnosticar(fixture)
    assert _arquivos(contexto) == antes


@pytest.mark.parametrize("sufixo", ["-wal", "-shm", "-journal"])
def test_recusa_auxiliares_sem_abrir_sqlite(publicada, monkeypatch, sufixo):
    fixture, _ = publicada
    banco = fixture[0].caminhos.banco
    auxiliar = banco.with_name(banco.name + sufixo)
    auxiliar.write_bytes(b"auxiliar de ensaio")
    _recusar_processo(monkeypatch)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("abriu SQLite"))
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="auxiliares"):
        _diagnosticar(fixture)
    assert auxiliar.read_bytes() == b"auxiliar de ensaio"


def _recusar_processo(monkeypatch):
    monkeypatch.setattr(diagnostico, "DIAGNOSTICO_HOMOLOGADO", True)
    monkeypatch.setattr(diagnostico, "_validar_host_supervisor", lambda _: pytest.fail("alcançou o supervisor"))
    monkeypatch.setattr(diagnostico, "_executar_isolado", lambda *_: pytest.fail("criou processo"))
    if sys.platform != "win32":
        monkeypatch.setattr(diagnostico, "_fixar_leitura", lambda _: nullcontext())


def test_recusa_new_com_evidencia_fisica_em_manutencao_restrita(operacao, monkeypatch):
    def interromper(fase):
        if fase == "EVIDENCE_PUBLISHED":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _avancar(operacao, ao_avancar=interromper)
    _recusar_processo(monkeypatch)
    antes = _arquivos(operacao[0])
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="estado"):
        _diagnosticar(operacao)
    assert _arquivos(operacao[0]) == antes


@pytest.mark.parametrize("opcao,valor", [
    ("verificar_administrador", lambda: False),
    ("verificar_aplicativo_encerrado", lambda: False),
    ("backend_mutex", BackendMutexMemoria(abandonado=True)),
    ("verificar_acl_administrativa", lambda *_: {}),
])
def test_recusa_controles_administrativos(publicada, monkeypatch, opcao, valor):
    _recusar_processo(monkeypatch)
    fixture, _ = publicada
    with pytest.raises(diagnostico.DiagnosticoPublicadoError):
        _diagnosticar(fixture, **{opcao: valor})
    assert not (fixture[1].diario.parent / saude.NOME_DIRETORIO_SAUDE).exists()
    if opcao == "backend_mutex":
        assert len(valor.adquiridos) == 1 and valor.liberados == [valor.adquiridos[0][2]]


@pytest.mark.parametrize("argumentos,variaveis", [
    ([ARGUMENTO_DIAGNOSTICO], {}),
    ([ARGUMENTO_DIAGNOSTICO, "--t59-smoke-test"], {}),
    (["--t59-smoke-test"], {"PDV_DIAG_PEDIDO": "12"}),
    ([ARGUMENTO_DIAGNOSTICO], dict(zip(VARIAVEIS_CANAL, ("1", "2", "3")), PDV_DIAG_EXTRA="5")),
    ([ARGUMENTO_DIAGNOSTICO], dict(zip(VARIAVEIS_CANAL, ("1", "1", "3")))),
])
def test_rota_invalida_e_terminal_antes_do_smoke_ou_da_operacao(monkeypatch, argumentos, variaveis):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "build-temporario", raising=False)
    monkeypatch.setattr(sys, "argv", ["Sistema-PDV.exe", *argumentos])
    monkeypatch.setattr(os, "environ", variaveis)
    for modulo, nome in ((main, "obter_contexto_instalacao"), (main, "_executar_smoke_test_empacotamento"), (entrada, "_atender")):
        monkeypatch.setattr(modulo, nome, lambda *_: pytest.fail("executou rota proibida"))
    assert main.main() == CODIGO_RECUSA_DIAGNOSTICO


def test_host_sem_elevacao_recusa_comando(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["host", maintenance_host.COMANDO_DIAGNOSTICO, str(uuid4())])
    monkeypatch.setattr(maintenance_host, "administrador_elevado", lambda: False)
    assert maintenance_host.main() == 5


def test_host_elevado_continua_indisponivel_ate_homologacao(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["host", maintenance_host.COMANDO_DIAGNOSTICO, str(uuid4())])
    monkeypatch.setattr(maintenance_host, "administrador_elevado", lambda: True)
    assert maintenance_host.main() == 5
    assert "indisponível" in capsys.readouterr().err
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="indisponível"):
        diagnostico._executar_isolado(None, None, None, None, None, None, None)


@pytest.mark.parametrize("mascara,exigir_rx", [(0, True), (0x20089, True), (0x200AB, True), (0x40000, False)])
def test_dacl_do_token_recusa_acesso_insuficiente_ou_escrita(mascara, exigir_rx):
    with pytest.raises(diagnostico.DiagnosticoPublicadoError):
        diagnostico._exigir_acesso_diagnostico(mascara, exigir_rx=exigir_rx)


@pytest.mark.skipif(sys.platform != "win32", reason="AccessCheck Windows")
def test_accesscheck_real_le_dacl_com_o_token_observado(tmp_path):
    from services import diagnostico_win32 as win

    arquivo = tmp_path / "fixture.txt"
    arquivo.write_bytes(b"dados inertes")
    with win.verificador_dacl(win.current()) as direitos:
        acesso = direitos(arquivo)
    assert acesso & 0x20089 == 0x20089
    assert acesso & 0x2
    with pytest.raises(diagnostico.DiagnosticoPublicadoError, match="escrita"):
        diagnostico._exigir_acesso_diagnostico(acesso, exigir_rx=False)
    assert arquivo.read_bytes() == b"dados inertes"


@pytest.fixture
def troca():
    vinculo = VinculoDiagnostico(str(uuid4()), str(uuid4()), "HOMOLOGACAO", "hom", "prod", "pkg",
                                "0.1.0", "build", "a" * 64, "b" * 64, "c" * 64, 10, "d" * 64)
    filho = IdentidadeProcessoDiagnostico(12, 134)
    pai = IdentidadeProcessoDiagnostico(14, 132)
    pedido = criar_pedido(vinculo, filho, pai, "e" * 64, "S-1-15-2-1-2-3-4-5-6-7")
    resposta = {"pedido": pedido, "verificacoes": sorted(CHECKS), "versao_sqlite": "3.50.4", "plataforma_qt": "offscreen"}
    return vinculo, filho, pai, pedido, resposta


@pytest.mark.parametrize("alterar", ["pid", "nascimento", "supervisor", "hash", "incompleto", "extra"])
def test_pedido_invalido(troca, alterar):
    vinculo, filho, pai, pedido, _ = troca
    if alterar == "pid":
        filho = replace(filho, pid=55)
    elif alterar == "nascimento":
        filho = replace(filho, nascimento=56)
    elif alterar == "supervisor":
        pai = replace(pai, pid=57)
    elif alterar == "hash":
        vinculo = replace(vinculo, sha256_imagem="0" * 64)
    elif alterar == "incompleto":
        pedido.pop("nonce")
    else:
        pedido["caminho_do_banco"] = "proibido"
    with pytest.raises(ValueError):
        validar_pedido(enquadrar(pedido), filho, pai, vinculo.sha256_imagem)


def test_resposta_unica_e_vinculada_ao_pedido_e_ao_codigo_de_saida(troca):
    vinculo, filho, pai, pedido, resposta = troca
    assert validar_pedido(enquadrar(pedido), filho, pai, vinculo.sha256_imagem) == (pedido, vinculo)
    quadro = enquadrar(resposta)
    recibo = RespostaDiagnosticaUnica(pedido)
    assert recibo.validar(quadro, 0) == resposta
    with pytest.raises(ValueError, match="repetida"):
        recibo.validar(quadro, 0)
    for dados, codigo in ((quadro, 53), (quadro[:150], 0), (enquadrar({**resposta, "extra": 1}), 0),
                           (enquadrar({**resposta, "pedido": {**pedido, "nonce": "f" * 64}}), 0)):
        with pytest.raises(ValueError):
            RespostaDiagnosticaUnica(pedido).validar(dados, codigo)


@pytest.mark.parametrize("falha", ["criar", "token", "imagem", "timeout", "crash", "descendente"])
def test_supervisao_recusa_sem_fallback_e_drena(troca, tmp_path, monkeypatch, falha):
    _, _, _, pedido, _ = troca
    imagem = tmp_path / "Sistema-PDV.exe"
    imagem.write_bytes(b"imagem inerte")
    resumo = hashlib.sha256(imagem.read_bytes()).hexdigest()
    vinculo = replace(troca[0], sha256_imagem=resumo)
    identidade = diagnostico._identificar_imagem(imagem, resumo)
    marcadores = {"criar": 0, "retomar": 0, "terminar": 0}
    argumentos = []

    def criar(executavel, args, ambiente, sid, handles, job):
        marcadores["criar"] += 1
        assert executavel == imagem and job == 1 and handles == (2, 3, 4)
        assert not any("banco" in k.lower() for k in ambiente)
        argumentos.extend(args)
        if falha == "criar":
            raise OSError("isolamento indisponível")
        return SimpleNamespace(processo=10, thread=11, pid=12)

    def token(*_):
        if falha == "token":
            raise OSError("token inadequado")

    def esperar(*_):
        return 258 if not marcadores["terminar"] and falha in {"token", "imagem", "timeout"} else 0

    def membros(*_):
        return (12, 99) if falha == "descendente" and not marcadores["terminar"] else ()

    duplicados = iter((2, 3, 4))
    win = SimpleNamespace(
        caminho_sistema=lambda _: tmp_path / "Windows" / "System32" / "kernel32.dll",
        job=lambda: nullcontext(1), canal_pedido=lambda: nullcontext((30, 31)),
        canal_resposta=lambda: (50, 51),
        duplicar_para_filho=lambda *_: nullcontext(next(duplicados)),
        LER_PIPE=0x120089, ESCREVER_PIPE=0x120116, QUERY_PROCESS=0x1000,
        criar_suspenso=criar, handle=nullcontext, comprovar_associacao=lambda *_: None,
        token=lambda *_: {}, comprovar_token=token,
        imagem_processo=lambda _: imagem.with_name("outra.exe") if falha == "imagem" else imagem,
        nascimento=lambda _: 5, enviar_quadro=lambda *_: None,
        retomar=lambda *_: marcadores.__setitem__("retomar", marcadores["retomar"] + 1),
        TIMEOUT=258, wait=esperar, membros=membros, codigo_saida=lambda _: 53,
        encerrar_job=lambda *_: marcadores.__setitem__("terminar", 1),
        terminate=lambda *_: marcadores.__setitem__("terminar", 1) or True, exigir=bool,
    )
    monkeypatch.setattr(diagnostico, "obter_local_app_data_confiavel", lambda: tmp_path)
    with pytest.raises((OSError, ValueError, diagnostico.DiagnosticoPublicadoError)):
        diagnostico._supervisionar(
            win, imagem, vinculo, identidade, 22, 23, pedido["sid"], nonce=bytes(32), timeout=0.01,
        )
    assert marcadores == {
        "criar": 1,
        "retomar": int(falha in {"timeout", "crash", "descendente"}),
        "terminar": int(falha in {"token", "imagem", "timeout", "descendente"}),
    }
    assert argumentos == [ARGUMENTO_DIAGNOSTICO]


@pytest.mark.skipif(sys.platform != "win32", reason="direitos de compartilhamento Win32")
def test_bloqueio_real_do_sqlite_exclui_escrita(tmp_path):
    from services import diagnostico_win32 as win

    banco = tmp_path / "sintetico.db"
    with sqlite3.connect(banco) as conexao:
        conexao.execute("CREATE TABLE sonda (valor INTEGER)")
    conexao.close()
    with banco.open("r+b"), pytest.raises(OSError):
        with win.fixar_leitura(banco):
            pytest.fail("SQLite com writer existente aceito")
    with win.fixar_leitura(banco):
        with pytest.raises(OSError):
            with banco.open("r+b"):
                pytest.fail("abriu escritor durante a inspeção")
        with sqlite3.connect(banco.as_uri() + "?mode=ro&immutable=1", uri=True) as leitor:
            assert leitor.execute("SELECT * FROM sonda").fetchall() == []
        leitor.close()
    assert set(tmp_path.iterdir()) == {banco}


@pytest.mark.skipif(sys.platform != "win32", reason="IPC Win32")
def test_pipe_windows_identifica_pid_e_recusa_dois_quadros():
    from services import diagnostico_win32 as win

    quadro = enquadrar({"sonda": 1})
    consultar = win.api(win.KERNEL, "GetNamedPipeServerProcessId", win.BOOL, win.H, ctypes.POINTER(win.DWORD))
    with win._abrir_canal_pedido("D:P(A;;GA;;;OW)") as (servidor, cliente):
        pid = win.DWORD()
        win.exigir(consultar(cliente, ctypes.byref(pid)))
        assert pid.value == os.getpid()
        win.enviar_quadro(servidor, quadro)
        assert win.receber_quadro(cliente) == quadro
        win.enviar_quadro(servidor, quadro)
        win.enviar_quadro(servidor, quadro)
        with pytest.raises(OSError, match="duplicado"):
            win.receber_quadro(cliente)


@pytest.mark.skipif(sys.platform != "win32", reason="proprietário administrativo Win32")
def test_conta_padrao_nao_cria_canal_administrativo():
    from services import diagnostico_win32 as win

    if win.token(win.current())["elevado"]:
        pytest.skip("requer conta padrão sem elevação")
    with pytest.raises(OSError):
        with win.canal_pedido():
            pytest.fail("Windows aceitou um canal com proprietário administrativo sem elevação")


@pytest.mark.skipif(sys.platform != "win32", reason="IPC Win32")
@pytest.mark.parametrize("quantidade", [1, 2])
def test_resposta_pipe_windows_recusa_quadros_adicionais_apos_saida(quantidade):
    from services import diagnostico_win32 as win

    quadro = enquadrar({"sonda": 1})
    ler, escrever = win._abrir_canal_resposta("D:P(A;;GA;;;OW)")
    with win.handle(ler):
        with win.handle(escrever):
            for _ in range(quantidade):
                win.enviar_quadro(escrever, quadro)
        if quantidade == 1:
            assert win.receber_quadro(ler) == quadro
        else:
            with pytest.raises(OSError, match="duplicado"):
                win.receber_quadro(ler)
