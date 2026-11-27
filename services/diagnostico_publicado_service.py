"""Leitura administrativa e supervisão técnica da aplicação publicada."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import secrets
import stat
import sys
import time
from uuid import uuid4

from database.migracoes import identificar_estrutura_validada
from services import coordenador_atualizacao_service as coordenador
from services import evidencia_saude_service as saude
from services.contexto_instalacao_service import ContextoInstalacao, obter_local_app_data_confiavel
from services.protocolo_diagnostico_service import (
    ARGUMENTO_DIAGNOSTICO, CONTRATO_DIAGNOSTICO, DIAGNOSTICO_HOMOLOGADO, VARIAVEIS_CANAL,
    IdentidadeProcessoDiagnostico, RespostaDiagnosticaUnica, VinculoDiagnostico, criar_pedido, enquadrar,
)


class DiagnosticoPublicadoError(RuntimeError):
    """A prova técnica falhou ou suas pré-condições não foram comprovadas."""


class _FalhaExecucaoComprovada(DiagnosticoPublicadoError):
    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo


@dataclass(frozen=True, slots=True)
class IdentidadeExecutavelDiagnostico:
    caminho: str
    dispositivo: int
    arquivo: int
    tamanho: int


@dataclass(frozen=True, slots=True)
class ResultadoDiagnosticoPublicado:
    vinculo: VinculoDiagnostico
    executavel: IdentidadeExecutavelDiagnostico
    contrato: int
    nonce_sha256: str
    supervisor: IdentidadeProcessoDiagnostico
    processo: IdentidadeProcessoDiagnostico
    verificacoes: tuple[str, ...]
    codigo_saida: int
    plataforma_qt: str
    job_vazio: bool
    iniciado_em_utc: str
    concluido_em_utc: str


@dataclass(frozen=True, slots=True)
class _SessaoDiagnosticoPublicado:
    """Provas produzidas nesta chamada, com revalidação restrita ao contexto aberto."""

    tentativa: saude.TentativaSaude
    execucao: saude.ExecucaoSaude
    resultado: ResultadoDiagnosticoPublicado
    recibo_tentativa: saude.ResultadoPersistenciaSaude
    recibo_execucao: saude.ResultadoPersistenciaSaude
    revalidar: Callable[[], None]


def diagnosticar_aplicacao_publicada(
    contexto: ContextoInstalacao, operacao_id: str, *, verificar_administrador=None,
    verificar_aplicativo_encerrado=None, backend_mutex=None, verificar_acl_administrativa=None,
) -> saude.ExecucaoSaude:
    """Reserva e registra uma única execução técnica. Não autoriza transições."""
    _exigir_homologacao()
    try:
        with coordenador._exclusividade_inspecao_publicacao(
            contexto, operacao_id, verificar_administrador, verificar_aplicativo_encerrado,
            backend_mutex, verificar_acl_administrativa,
        ) as verificar_acl:
            with _executar_diagnostico_sob_exclusividade(contexto, operacao_id, verificar_acl) as sessao:
                return sessao.execucao
    except DiagnosticoPublicadoError:
        raise
    except Exception as erro:
        raise DiagnosticoPublicadoError("O diagnóstico publicado não pôde ser comprovado.") from erro


@contextmanager
def _executar_diagnostico_sob_exclusividade(
    contexto: ContextoInstalacao, operacao_id: str, verificar_acl,
) -> Iterator[_SessaoDiagnosticoPublicado]:
    """Executa uma tentativa nova. O chamador mantém o mutex administrativo até a saída."""
    _exigir_homologacao()
    diretorio, estado = coordenador._contexto_publicacao(contexto, operacao_id, verificar_acl)
    if estado["state"] != coordenador.EstadoAtualizacao.APPLICATION_PUBLISHED.value:
        raise DiagnosticoPublicadoError("O estado da operação não autoriza diagnóstico.")
    pasta_saude = diretorio / saude.NOME_DIRETORIO_SAUDE
    if os.path.lexists(pasta_saude):
        raise DiagnosticoPublicadoError("Já existe uma tentativa de saúde para esta operação.")

    banco = contexto.caminhos.banco
    coordenador._validar_origem_sqlite_administrativa(contexto)
    with ExitStack() as leituras:
        leituras.enter_context(_fixar_leitura(banco))
        snapshot = _snapshot_banco(banco)
        publicacao = coordenador._inspecionar_publicacao(contexto, diretorio, estado, verificar_acl)
        artefato = publicacao.artefato
        if not publicacao.continuidade_autorizada or publicacao.seletor_observado != "NEW" or artefato is None:
            raise DiagnosticoPublicadoError("O seletor e a cadeia de publicação não foram autorizados.")
        vinculo = _vincular(contexto, operacao_id, artefato)
        imagem = artefato.selecao.executavel
        leituras.enter_context(_fixar_leitura(imagem))
        identidade = _identificar_imagem(imagem, artefato.sha256_imagem)
        win, supervisor = _validar_host_supervisor(contexto)
        publicacao_saude = _vinculo_publicacao_saude(vinculo, artefato, identidade)
        nonce = secrets.token_bytes(32)
        tentativa = saude.TentativaSaude(
            saude.VERSAO_CONTRATO_SAUDE, publicacao_saude, str(uuid4()),
            saude.compromisso_nonce_saude(nonce), saude.POLITICA_TECNICA_OFFSCREEN, _agora_utc(),
        )
        caminho_tentativa = pasta_saude / saude.NOME_TENTATIVA

        def verificar_acl_saude(caminho):
            try:
                coordenador._acls_publicacao(contexto, verificar_acl, diretorio, (caminho,))
            except coordenador.CoordenadorAtualizacaoError as erro:
                raise saude.ContratoSaudeError("A ACL do artefato de saúde não foi comprovada.") from erro

        def confirmar_publicacao_e_acls():
            if _identificar_imagem(imagem, vinculo.sha256_imagem) != identidade:
                raise DiagnosticoPublicadoError("A imagem selecionada mudou durante o diagnóstico.")
            if _snapshot_banco(banco) != snapshot:
                raise DiagnosticoPublicadoError("A quiescência do SQLite deixou de ser comprovada.")
            if coordenador._contexto_publicacao(contexto, operacao_id, verificar_acl) != (diretorio, estado):
                raise DiagnosticoPublicadoError("O contexto administrativo mudou durante o diagnóstico.")
            atual = coordenador._inspecionar_publicacao(contexto, diretorio, estado, verificar_acl)
            if not atual.continuidade_autorizada or atual.artefato != artefato:
                raise DiagnosticoPublicadoError("A publicação mudou durante o diagnóstico.")
            if _vincular(contexto, operacao_id, artefato) != vinculo or _snapshot_banco(banco) != snapshot:
                raise DiagnosticoPublicadoError("O vínculo do SQLite deixou de ser comprovado.")
            verificar_acl_saude(pasta_saude)
            verificar_acl_saude(caminho_tentativa)

        recibo_tentativa = saude.reservar_tentativa_saude(diretorio, tentativa, verificar_acl=verificar_acl_saude)
        _exigir_recibo(recibo_tentativa, tentativa, "reserva da tentativa")
        try:
            resultado = _executar_isolado(contexto, imagem, vinculo, identidade, win, supervisor, nonce)
        except _FalhaExecucaoComprovada as falha:
            confirmar_publicacao_e_acls()
            _registrar_falha(diretorio, tentativa, "EXECUTION", falha.codigo, verificar_acl_saude)
            raise
        confirmar_publicacao_e_acls()
        try:
            execucao = _registro_execucao(tentativa, resultado, vinculo, identidade, nonce)
        except saude.ContratoSaudeError:
            _registrar_falha(diretorio, tentativa, "AFTER_EXECUTION", "VALIDATION_FAILED", verificar_acl_saude)
            raise
        recibo_execucao = saude.publicar_artefato_saude(
            diretorio, publicacao_saude, execucao, verificar_acl=verificar_acl_saude,
        )
        _exigir_recibo(recibo_execucao, execucao, "registro técnico da execução")

        ativa = True

        def revalidar():
            if not ativa:
                raise DiagnosticoPublicadoError("A sessão do diagnóstico já foi encerrada.")
            confirmar_publicacao_e_acls()
            verificar_acl_saude(pasta_saude / saude.NOME_EXECUCAO)
            inspecao = saude.inspecionar_artefatos_saude(diretorio, publicacao_saude)
            if (
                inspecao.situacao is not saude.SituacaoDocumentalSaude.EXECUCAO_SEM_EVIDENCIA
                or inspecao.tentativa != tentativa or inspecao.execucao != execucao
            ):
                raise DiagnosticoPublicadoError("Os documentos de saúde divergem da sessão corrente.")
            _exigir_recibo(recibo_tentativa, inspecao.tentativa, "reserva da tentativa")
            _exigir_recibo(recibo_execucao, inspecao.execucao, "registro técnico da execução")
            saude.validar_nonce_execucao_saude(tentativa, execucao, nonce)

        try:
            yield _SessaoDiagnosticoPublicado(
                tentativa, execucao, resultado, recibo_tentativa, recibo_execucao, revalidar,
            )
        finally:
            ativa = False
            nonce = b""


def _agora_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _vinculo_publicacao_saude(vinculo, artefato, identidade):
    return saude.VinculoPublicacaoSaude(
        operation_id=vinculo.operacao_id, product_id=vinculo.produto_id, environment=vinculo.ambiente,
        environment_id=vinculo.ambiente_id, installation_id=vinculo.instalacao_id,
        package_id=vinculo.pacote_id, build_id=vinculo.build, application_version=artefato.versao,
        version_id=artefato.selecao.identificador_versao, package_manifest_sha256=artefato.sha256_manifesto,
        package_signature_sha256=artefato.sha256_assinatura, selector_sha256=vinculo.sha256_seletor,
        inventory_sha256=artefato.selecao.sha256_integridade, publication_evidence_sha256=vinculo.sha256_publicacao,
        publication_event_sequence=artefato.sequencia_evento, publication_event_sha256=artefato.sha256_evento,
        schema_version=vinculo.versao_schema, schema_contract_sha256=vinculo.sha256_estrutura,
        image=_imagem_saude(vinculo.sha256_imagem, identidade),
    )


def _imagem_saude(sha256, identidade):
    return saude.IdentidadeImagemSaude(sha256, identidade.dispositivo, identidade.arquivo, identidade.tamanho)


def _registro_execucao(tentativa, resultado, vinculo, identidade, nonce):
    if resultado.vinculo != vinculo or resultado.executavel != identidade:
        raise saude.ContratoSaudeError("O supervisor observou uma publicação ou imagem diferente.")
    execucao = saude.ExecucaoSaude(
        saude.VERSAO_CONTRATO_SAUDE, saude.referencia_tentativa_saude(tentativa), resultado.nonce_sha256,
        tentativa.policy, resultado.contrato, _imagem_saude(resultado.vinculo.sha256_imagem, resultado.executavel),
        saude.IdentidadeProcessoSaude(resultado.supervisor.pid, resultado.supervisor.nascimento),
        saude.IdentidadeProcessoSaude(resultado.processo.pid, resultado.processo.nascimento),
        resultado.verificacoes, resultado.plataforma_qt, resultado.codigo_saida, resultado.job_vazio,
        resultado.iniciado_em_utc, resultado.concluido_em_utc,
    )
    saude.validar_nonce_execucao_saude(tentativa, execucao, nonce)
    return execucao


def _exigir_recibo(recibo, documento, descricao):
    if (
        type(recibo) is not saude.ResultadoPersistenciaSaude
        or recibo.comprovada is not True or recibo.etapa is not saude.EtapaPersistenciaSaude.RELEITURA
        or recibo.sha256 != saude.sha256_documento_saude(documento)
    ):
        raise DiagnosticoPublicadoError(f"Persistência não comprovada para {descricao}.")


def _registrar_falha(diretorio, tentativa, etapa, codigo, verificar_acl):
    inspecao = saude.inspecionar_artefatos_saude(diretorio, tentativa.publication)
    if inspecao.situacao is not saude.SituacaoDocumentalSaude.TENTATIVA_SEM_EXECUCAO or inspecao.tentativa != tentativa:
        return
    falha = saude.FalhaSaude(
        saude.VERSAO_CONTRATO_SAUDE, saude.referencia_tentativa_saude(tentativa),
        None, etapa, codigo, _agora_utc(),
    )
    saude.publicar_artefato_saude(diretorio, tentativa.publication, falha, verificar_acl=verificar_acl)


def _vincular(contexto, operacao_id, artefato):
    estrutura = None

    def observar(conexao, versao):
        nonlocal estrutura
        estrutura = identificar_estrutura_validada(conexao, versao)

    coordenador._validar_banco_pos_migracao(
        contexto.caminhos.banco, artefato.versao_schema, imutavel=True, inspecionar_estrutura=observar,
    )
    if estrutura is None:
        raise DiagnosticoPublicadoError("A estrutura do SQLite não foi identificada.")
    return VinculoDiagnostico(
        operacao_id, contexto.instalacao_id, contexto.ambiente.value, contexto.ambiente_id, contexto.produto_id,
        artefato.selecao.pacote_id, artefato.versao, artefato.selecao.build_id, artefato.sha256_imagem,
        artefato.sha256_seletor, artefato.sha256_evidencia, artefato.versao_schema, estrutura,
    )


def _entrada_fisica(caminho):
    estado = caminho.lstat()
    if (
        not stat.S_ISREG(estado.st_mode) or estado.st_nlink != 1 or not estado.st_ino
        or getattr(estado, "st_file_attributes", 0) & 0x400
    ):
        raise DiagnosticoPublicadoError("Foi encontrada uma entrada física incompatível.")
    return estado


def _snapshot_banco(banco):
    if any(os.path.lexists(banco.with_name(banco.name + sufixo)) for sufixo in ("-wal", "-shm", "-journal")):
        raise DiagnosticoPublicadoError("Há arquivos auxiliares SQLite presentes.")
    estado = _entrada_fisica(banco)
    return estado.st_dev, estado.st_ino, estado.st_size, estado.st_mtime_ns


def _identificar_imagem(imagem, hash_esperado):
    estado = _entrada_fisica(imagem)
    with imagem.open("rb") as arquivo:
        if not os.path.samestat(os.fstat(arquivo.fileno()), estado):
            raise DiagnosticoPublicadoError("O arquivo aberto diverge do executável selecionado.")
        if hashlib.file_digest(arquivo, "sha256").hexdigest() != hash_esperado:
            raise DiagnosticoPublicadoError("O hash da imagem diverge do inventário assinado.")
    return IdentidadeExecutavelDiagnostico(str(imagem), estado.st_dev, estado.st_ino, estado.st_size)


def _fixar_leitura(caminho):
    from services import diagnostico_win32 as win

    return win.fixar_leitura(caminho)


def _exigir_homologacao():
    if not DIAGNOSTICO_HOMOLOGADO:
        raise DiagnosticoPublicadoError("Diagnóstico indisponível até homologação de integridade e isolamento.")


def _validar_host_supervisor(contexto):
    from services import diagnostico_win32 as win

    supervisor = win.current()
    host_esperado = contexto.raiz_instalacao / "maintenance" / "Sistema-PDV-Maintenance.exe"
    if (
        not getattr(sys, "frozen", False) or not win.token(supervisor)["elevado"]
        or win.imagem_processo(supervisor) != host_esperado
        or Path(sys._MEIPASS) != host_esperado.parent / "_internal"
    ):
        raise DiagnosticoPublicadoError("O supervisor não é o host administrativo elevado onedir desta instalação.")
    return win, supervisor


def _executar_isolado(contexto, imagem, vinculo, identidade, win, supervisor, nonce):
    _exigir_homologacao()
    nome_perfil = f"SistemaPDV.Diagnostico.{contexto.instalacao_id}"
    with win.perfil(nome_perfil) as (sid, sid_texto):
        if win.loopback_isento(sid):
            raise DiagnosticoPublicadoError("O AppContainer possui isenção de loopback.")
        try:
            return _supervisionar(
                win, imagem, vinculo, identidade, supervisor, sid, sid_texto, nonce=nonce,
                validar_acessos=lambda processo: _validar_acessos_appcontainer(win, processo, contexto, imagem.parent),
            )
        finally:
            if win.loopback_isento(sid):
                raise DiagnosticoPublicadoError("O AppContainer adquiriu isenção de loopback.")


def _ambiente(win, handles, local_app_data):
    sistema = win.caminho_sistema("kernel32.dll").parent
    return {
        "SystemRoot": str(sistema.parent), "WINDIR": str(sistema.parent), "PATH": str(sistema),
        "LOCALAPPDATA": str(local_app_data), "QT_QPA_PLATFORM": "offscreen",
        **dict(zip(VARIAVEIS_CANAL, map(str, handles))),
    }


def _validar_acessos_appcontainer(win, processo, contexto, payload):
    protegidos = contexto.caminhos.raiz_ambiente
    with win.verificador_dacl(processo) as direitos:
        for caminho in coordenador._arvore_publicacao(payload):
            _exigir_acesso_diagnostico(direitos(caminho), exigir_rx=True)
        for caminho in coordenador._arvore_publicacao(protegidos):
            _exigir_acesso_diagnostico(direitos(caminho), exigir_rx=False)


def _exigir_acesso_diagnostico(mascara, *, exigir_rx):
    if mascara & 0x500D0156:
        raise DiagnosticoPublicadoError("O token AppContainer possui direitos indevidos de escrita.")
    if exigir_rx and mascara & 0x200A9 != 0x200A9:
        raise DiagnosticoPublicadoError("A DACL efetiva não comprova RX para o AppContainer.")


def _supervisionar(win, imagem, vinculo, identidade, supervisor, sid, sid_texto, *, nonce, timeout=12, validar_acessos=None):
    saude.compromisso_nonce_saude(nonce)
    local_app_data = obter_local_app_data_confiavel()
    with ExitStack() as stack:
        objeto_job = stack.enter_context(win.job())
        servidor, cliente = stack.enter_context(win.canal_pedido())
        leitura, escrita = win.canal_resposta()
        stack.enter_context(win.handle(leitura))
        with win.handle(escrita), ExitStack() as herdados:
            handles = (
                herdados.enter_context(win.duplicar_para_filho(cliente, win.LER_PIPE)),
                herdados.enter_context(win.duplicar_para_filho(escrita, win.ESCREVER_PIPE)),
                herdados.enter_context(win.duplicar_para_filho(supervisor, win.QUERY_PROCESS)),
            )
            iniciado_em = _agora_utc()
            info = win.criar_suspenso(
                imagem, [ARGUMENTO_DIAGNOSTICO], _ambiente(win, handles, local_app_data),
                sid, handles, objeto_job,
            )
            processo = stack.enter_context(win.handle(info.processo))
            thread = stack.enter_context(win.handle(info.thread))
            stack.callback(_confirmar_encerramento, win, objeto_job, processo)
        win.comprovar_associacao(objeto_job, processo, info.pid)
        win.comprovar_token(win.token(processo), sid_texto)
        if validar_acessos is not None:
            validar_acessos(processo)
        carregada = win.imagem_processo(processo)
        if carregada != imagem:
            raise DiagnosticoPublicadoError("A imagem carregada diverge da seleção protegida.")
        imagem_observada = _identificar_imagem(carregada, vinculo.sha256_imagem)
        if imagem_observada != identidade:
            raise DiagnosticoPublicadoError("A imagem carregada diverge da seleção protegida.")
        filho = IdentidadeProcessoDiagnostico(info.pid, win.nascimento(processo))
        pai = IdentidadeProcessoDiagnostico(os.getpid(), win.nascimento(supervisor))
        pedido = criar_pedido(vinculo, filho, pai, nonce.hex(), sid_texto)
        win.enviar_quadro(servidor, enquadrar(pedido))
        prazo = time.monotonic() + timeout
        win.retomar(thread)
        espera = win.wait(processo, max(0, int((prazo - time.monotonic()) * 1000)))
        if espera == win.TIMEOUT:
            raise _FalhaExecucaoComprovada("TIMEOUT", "O filho excedeu o prazo do diagnóstico.")
        if espera != 0 or win.membros(objeto_job):
            raise DiagnosticoPublicadoError("A saída do filho e o esvaziamento do Job não foram comprovados.")
        codigo = win.codigo_saida(processo)
        if codigo != 0:
            raise _FalhaExecucaoComprovada("RESPONSE_REJECTED", f"O executável encerrou com código {codigo}.")
        try:
            resposta = RespostaDiagnosticaUnica(pedido).validar(win.receber_quadro(leitura), codigo)
        except (OSError, ValueError) as erro:
            raise _FalhaExecucaoComprovada("RESPONSE_REJECTED", "A resposta diagnóstica foi recusada.") from erro
    return ResultadoDiagnosticoPublicado(
        vinculo, imagem_observada, resposta["pedido"]["contrato"],
        saude.compromisso_nonce_saude(bytes.fromhex(resposta["pedido"]["nonce"])),
        pai, filho, tuple(resposta["verificacoes"]), codigo, resposta["plataforma_qt"], True,
        iniciado_em, _agora_utc(),
    )


def _confirmar_encerramento(win, objeto_job, processo):
    if win.membros(objeto_job):
        win.encerrar_job(objeto_job)
    elif win.wait(processo, 0) == win.TIMEOUT:
        win.exigir(win.terminate(processo, 56))
    if win.wait(processo, 3000) != 0:
        raise DiagnosticoPublicadoError("A saída do processo raiz não foi comprovada.")
    prazo = time.monotonic() + 3
    while win.membros(objeto_job):
        if time.monotonic() >= prazo:
            raise DiagnosticoPublicadoError("O Job não foi drenado.")
        time.sleep(0.025)
