"""Leitura administrativa e supervisão técnica da aplicação publicada."""

from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import secrets
import stat
import sys
import time

from database.migracoes import identificar_estrutura_validada
from services import coordenador_atualizacao_service as coordenador
from services.contexto_instalacao_service import ContextoInstalacao, obter_local_app_data_confiavel
from services.protocolo_diagnostico_service import (
    ARGUMENTO_DIAGNOSTICO, CONTRATO_DIAGNOSTICO, DIAGNOSTICO_HOMOLOGADO, VARIAVEIS_CANAL,
    IdentidadeProcessoDiagnostico, RespostaDiagnosticaUnica, VinculoDiagnostico, criar_pedido, enquadrar,
)


class DiagnosticoPublicadoError(RuntimeError):
    """A prova técnica falhou ou suas pré-condições não foram comprovadas."""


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
    processo: IdentidadeProcessoDiagnostico
    verificacoes: tuple[str, ...]
    codigo_saida: int
    versao_sqlite: str
    plataforma_qt: str
    limitacoes: tuple[str, ...]


def diagnosticar_aplicacao_publicada(
    contexto: ContextoInstalacao, operacao_id: str, *, verificar_administrador=None,
    verificar_aplicativo_encerrado=None, backend_mutex=None, verificar_acl_administrativa=None,
) -> ResultadoDiagnosticoPublicado:
    """Retorna somente um diagnóstico técnico em memória, sob a exclusividade de C.4."""
    try:
        with coordenador._exclusividade_inspecao_publicacao(
            contexto, operacao_id, verificar_administrador, verificar_aplicativo_encerrado,
            backend_mutex, verificar_acl_administrativa,
        ) as verificar_acl:
            diretorio, estado = coordenador._contexto_publicacao(contexto, operacao_id, verificar_acl)
            if estado["state"] != coordenador.EstadoAtualizacao.APPLICATION_PUBLISHED.value:
                raise DiagnosticoPublicadoError("O estado da operação não autoriza diagnóstico.")
            banco = contexto.caminhos.banco
            coordenador._validar_origem_sqlite_administrativa(contexto)
            with _fixar_leitura(banco):
                snapshot = _snapshot_banco(banco)
                publicacao = coordenador._inspecionar_publicacao(contexto, diretorio, estado, verificar_acl)
                artefato = publicacao.artefato
                if not publicacao.continuidade_autorizada or publicacao.seletor_observado != "NEW" or artefato is None:
                    raise DiagnosticoPublicadoError("O seletor e a cadeia de publicação não foram autorizados.")
                vinculo = _vincular(contexto, operacao_id, artefato)
                selecao = artefato.selecao
                with _fixar_leitura(selecao.executavel):
                    identidade = _identificar_imagem(selecao.executavel, artefato.sha256_imagem)
                    resultado = _executar_isolado(contexto, selecao.executavel, vinculo, identidade)
                    if _identificar_imagem(selecao.executavel, artefato.sha256_imagem) != identidade:
                        raise DiagnosticoPublicadoError("A imagem selecionada mudou durante o diagnóstico.")
                    if _snapshot_banco(banco) != snapshot:
                        raise DiagnosticoPublicadoError("A quiescência do SQLite deixou de ser comprovada.")
                    atual = coordenador._inspecionar_publicacao(contexto, diretorio, estado, verificar_acl)
                    if not atual.continuidade_autorizada or atual.artefato != artefato:
                        raise DiagnosticoPublicadoError("A publicação mudou durante o diagnóstico.")
                    if _snapshot_banco(banco) != snapshot:
                        raise DiagnosticoPublicadoError("A quiescência do SQLite deixou de ser comprovada.")
                    return resultado
    except DiagnosticoPublicadoError:
        raise
    except Exception as erro:
        raise DiagnosticoPublicadoError("O diagnóstico publicado não pôde ser comprovado.") from erro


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


def _executar_isolado(contexto, imagem, vinculo, identidade):
    if not DIAGNOSTICO_HOMOLOGADO:
        raise DiagnosticoPublicadoError("Diagnóstico indisponível até homologação de integridade e isolamento.")
    from services import diagnostico_win32 as win

    supervisor = win.current()
    host_esperado = contexto.raiz_instalacao / "maintenance" / "Sistema-PDV-Maintenance.exe"
    if (
        not getattr(sys, "frozen", False) or not win.token(supervisor)["elevado"]
        or win.imagem_processo(supervisor) != host_esperado
        or Path(sys._MEIPASS) != host_esperado.parent / "_internal"
    ):
        raise DiagnosticoPublicadoError("O supervisor não é o host administrativo elevado onedir desta instalação.")
    nome_perfil = f"SistemaPDV.Diagnostico.{contexto.instalacao_id}"
    with win.perfil(nome_perfil) as (sid, sid_texto):
        if win.loopback_isento(sid):
            raise DiagnosticoPublicadoError("O AppContainer possui isenção de loopback.")
        resposta, filho, codigo = _supervisionar(
            win, imagem, vinculo, identidade, supervisor, sid, sid_texto,
            validar_acessos=lambda processo: _validar_acessos_appcontainer(win, processo, contexto, imagem.parent),
        )
        if win.loopback_isento(sid):
            raise DiagnosticoPublicadoError("O AppContainer adquiriu isenção de loopback.")
    return ResultadoDiagnosticoPublicado(
        vinculo, identidade, CONTRATO_DIAGNOSTICO, filho, tuple(resposta["verificacoes"]), codigo,
        resposta["versao_sqlite"], resposta["plataforma_qt"],
        ("Qt offscreen", "SQLite em memória no filho", "resultado técnico sem autorização administrativa"),
    )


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


def _supervisionar(win, imagem, vinculo, identidade, supervisor, sid, sid_texto, *, timeout=12, validar_acessos=None):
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
            info = win.criar_suspenso(
                imagem, [ARGUMENTO_DIAGNOSTICO], _ambiente(win, handles, local_app_data),
                sid, handles, objeto_job,
            )
        processo = stack.enter_context(win.handle(info.processo))
        thread = stack.enter_context(win.handle(info.thread))
        try:
            win.comprovar_associacao(objeto_job, processo, info.pid)
            win.comprovar_token(win.token(processo), sid_texto)
            if validar_acessos is not None:
                validar_acessos(processo)
            carregada = win.imagem_processo(processo)
            if carregada != imagem or _identificar_imagem(carregada, vinculo.sha256_imagem) != identidade:
                raise DiagnosticoPublicadoError("A imagem carregada diverge da seleção protegida.")
            filho = IdentidadeProcessoDiagnostico(info.pid, win.nascimento(processo))
            pai = IdentidadeProcessoDiagnostico(os.getpid(), win.nascimento(supervisor))
            pedido = criar_pedido(vinculo, filho, pai, secrets.token_hex(32), sid_texto)
            win.enviar_quadro(servidor, enquadrar(pedido))
            prazo = time.monotonic() + timeout
            win.retomar(thread)
            if win.wait(processo, max(0, int((prazo - time.monotonic()) * 1000))) != 0:
                raise DiagnosticoPublicadoError("A saída do filho antes do prazo não foi comprovada.")
            if win.membros(objeto_job):
                raise DiagnosticoPublicadoError("O Job do diagnóstico ainda possui processos ativos.")
            codigo = win.codigo_saida(processo)
            if codigo != 0:
                raise DiagnosticoPublicadoError(f"O executável encerrou com código {codigo}.")
            resposta = RespostaDiagnosticaUnica(pedido).validar(win.receber_quadro(leitura), codigo)
            return resposta, filho, codigo
        finally:
            _confirmar_encerramento(win, objeto_job, processo)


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
