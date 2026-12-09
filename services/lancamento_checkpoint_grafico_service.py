"""Verifica o host instalado e o mantém fixado durante a execução gráfica."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

from services import coordenador_atualizacao_service as coordenador
from services.console_checkpoint_grafico_service import COMANDOS_GRAFICOS
from services.contexto_instalacao_service import (
    NOME_LANCADOR_GRAFICO,
    ContextoInstalacaoError,
    execucao_empacotada,
    resolver_contexto_instalacao,
)
from services.integridade_host_service import (
    NOME_EXECUTAVEL_HOST,
    NOME_INVENTARIO_HOST,
    NOME_RUNTIME_LANCADOR_GRAFICO,
)
from services.layout_publicavel_service import (
    LayoutPublicavelError,
    _exigir_entrada_regular,
)
from services.provisionamento_checkpoint_grafico_service import (
    ProvisionamentoCheckpointError,
    _RegistroGrafico,
    _verificar_host_instalado,
)


class ErroLancamentoGrafico(OSError):
    """O lançamento administrativo não pôde ser comprovado."""


def _contexto_do_lancador(win):
    atual = win.current()
    token = win.token(atual)
    if not token["elevado"] or token["container"] or token["restrito"]:
        raise ErroLancamentoGrafico("O lançador exige o token administrativo elevado.")
    imagem = win.imagem_processo(atual)
    pasta = imagem.parent
    if (not execucao_empacotada() or imagem.name != NOME_LANCADOR_GRAFICO
            or pasta.name != "installer" or Path(sys._MEIPASS) != pasta / NOME_RUNTIME_LANCADOR_GRAFICO):
        raise ErroLancamentoGrafico("O executável não corresponde ao lançador instalado.")
    raiz = pasta.parent
    runtime = pasta / NOME_RUNTIME_LANCADOR_GRAFICO
    _exigir_entrada_regular(runtime, diretorio=True)
    for ancestral in (*reversed(imagem.parents), imagem):
        _exigir_entrada_regular(ancestral, diretorio=ancestral != imagem)
    contexto = resolver_contexto_instalacao(
        caminho_executavel=raiz / "maintenance" / NOME_EXECUTAVEL_HOST,
    )
    if not contexto.comercial or contexto.raiz_instalacao != raiz:
        raise ErroLancamentoGrafico("A identidade registrada diverge do lançador instalado.")
    acl = coordenador._verificar_acl_administrativa_windows
    coordenador._acls_publicacao(contexto, acl, raiz, (pasta, runtime), protegida=True)
    coordenador._acls_publicacao(contexto, acl, pasta, (imagem,))
    return contexto


def _entradas_host(raiz):
    pasta = raiz / "maintenance"
    yield raiz, True
    yield pasta, True
    nomes = {NOME_EXECUTAVEL_HOST, NOME_INVENTARIO_HOST, "_internal"}
    if not nomes <= {item.name for item in pasta.iterdir()} <= nomes | {"integrity"}:
        raise ErroLancamentoGrafico("A árvore do host contém entrada inesperada.")
    yield pasta / NOME_EXECUTAVEL_HOST, False
    yield pasta / NOME_INVENTARIO_HOST, False
    pendentes = [pasta / "_internal"]
    while pendentes:
        caminho = pendentes.pop()
        _exigir_entrada_regular(caminho, diretorio=True)
        yield caminho, True
        for entrada in sorted(caminho.iterdir()):
            if entrada.is_dir():
                pendentes.append(entrada)
            else:
                yield entrada, False


def _identidade(caminho, diretorio):
    estado = _exigir_entrada_regular(caminho, diretorio=diretorio)
    if not estado.st_ino:
        raise ErroLancamentoGrafico("A entrada do host não tem identidade física.")
    return estado.st_dev, estado.st_ino, estado.st_nlink


@contextmanager
def _fixar_host(win, raiz):
    consultar = win.api(
        win.KERNEL, "GetFileInformationByHandleEx", win.BOOL, win.H, ctypes.c_int, win.P, win.DWORD,
    )
    fixados = {}
    with ExitStack() as objetos:
        # As DACLs governam a criação de novos nomes nos diretórios.
        for caminho, diretorio in _entradas_host(raiz):
            anterior = _identidade(caminho, diretorio)
            if diretorio:
                objeto = win.handle(win._abrir_arquivo(caminho, 1, 3, 0x02200000))
            else:
                objeto = win.fixar_leitura(caminho)
            handle = objetos.enter_context(objeto)
            atributos = (win.DWORD * 2)()
            win.exigir(consultar(handle, 9, ctypes.byref(atributos), ctypes.sizeof(atributos)))
            if (atributos[0] & 0x400 or bool(atributos[0] & 0x10) != diretorio
                    or _identidade(caminho, diretorio) != anterior):
                raise ErroLancamentoGrafico("Uma entrada do host mudou durante a fixação.")
            fixados[caminho] = anterior

        def conferir():
            atuais = {caminho: _identidade(caminho, diretorio)
                      for caminho, diretorio in _entradas_host(raiz)}
            if atuais != fixados:
                raise ErroLancamentoGrafico("A árvore do host mudou durante o lançamento.")

        conferir()
        yield conferir


@contextmanager
def _job_grafico(win):
    criar = win.api(win.KERNEL, "CreateJobObjectW", win.H, win.P, win.W.LPCWSTR)
    limitar = win.api(win.KERNEL, "SetInformationJobObject", win.BOOL, win.H, ctypes.c_int, win.P, win.DWORD)
    with win.handle(criar(None, None)) as job:
        limites = win.LimitesJob()
        limites.basicos.flags = 0x2000  # KILL_ON_JOB_CLOSE
        win.exigir(limitar(job, 9, ctypes.byref(limites), ctypes.sizeof(limites)))
        yield job


def _criar_host_suspenso(win, imagem, comando, job):
    iniciar = win.api(
        win.KERNEL, "InitializeProcThreadAttributeList", win.BOOL,
        win.P, win.DWORD, win.DWORD, ctypes.POINTER(win.SZ),
    )
    definir = win.api(
        win.KERNEL, "UpdateProcThreadAttribute", win.BOOL,
        win.P, win.DWORD, win.SZ, win.P, win.SZ, win.P, win.P,
    )
    destruir = win.api(win.KERNEL, "DeleteProcThreadAttributeList", None, win.P)
    criar = win.api(
        win.KERNEL, "CreateProcessW", win.BOOL,
        win.W.LPCWSTR, win.W.LPWSTR, win.P, win.P, win.BOOL, win.DWORD, win.P,
        win.W.LPCWSTR, ctypes.POINTER(win.StartupEx), ctypes.POINTER(win.ProcessInfo),
    )
    tamanho = win.SZ()
    iniciar(None, 1, 0, ctypes.byref(tamanho))
    if not tamanho.value or ctypes.get_last_error() != 122:
        raise OSError("A lista Win32 de atributos está indisponível.")
    lista = ctypes.create_string_buffer(tamanho.value)
    win.exigir(iniciar(lista, 1, 0, ctypes.byref(tamanho)))
    try:
        jobs = (win.H * 1)(job)
        win.exigir(definir(lista, 0, 0x2000D, jobs, ctypes.sizeof(jobs), None, None))
        startup = win.StartupEx()
        startup.startup.cb = ctypes.sizeof(startup)
        startup.lista = ctypes.cast(lista, win.P)
        info = win.ProcessInfo()
        linha = ctypes.create_unicode_buffer(subprocess.list2cmdline([os.fspath(imagem), comando]))
        sistema = win.caminho_sistema("")
        ambiente = ctypes.create_unicode_buffer(
            f"PATH={sistema}\0SystemRoot={sistema.parent}\0WINDIR={sistema.parent}\0\0",
        )
        # Console compartilhado, sem shell nem herança genérica de handles.
        flags = 0x4 | 0x80000 | 0x400  # SUSPENDED | EXTENDED_STARTUPINFO | UNICODE_ENVIRONMENT
        win.exigir(criar(os.fspath(imagem), linha, None, None, False, flags, ambiente,
                         os.fspath(imagem.parent), ctypes.byref(startup), ctypes.byref(info)))
        return info
    finally:
        destruir(lista)


def _executar_processo(win, imagem, comando, conferir):
    with _job_grafico(win) as job:
        info = _criar_host_suspenso(win, imagem, comando, job)
        with win.handle(info.processo) as filho, win.handle(info.thread) as thread:
            win.comprovar_associacao(job, filho, info.pid)
            if win.imagem_processo(filho) != imagem:
                raise ErroLancamentoGrafico("A imagem do processo filho diverge do host verificado.")
            conferir()
            win.retomar(thread)
            while (estado := win.wait(filho, 250)) == win.TIMEOUT:
                pass
            if estado != 0:
                raise ErroLancamentoGrafico("Não foi possível aguardar o host gráfico.")
            return win.codigo_saida(filho)


def executar_host_grafico(comando: str) -> int:
    if comando not in COMANDOS_GRAFICOS or sys.platform != "win32":
        raise ErroLancamentoGrafico("Comando de lançamento gráfico inválido.")

    from services import diagnostico_win32 as win

    try:
        contexto = _contexto_do_lancador(win)
        raiz = contexto.raiz_instalacao
        imagem = raiz / "maintenance" / NOME_EXECUTAVEL_HOST
        with _fixar_host(win, raiz) as conferir:
            with _RegistroGrafico(contexto) as registro:
                _verificar_host_instalado(contexto, registro)
            conferir()
            return _executar_processo(win, imagem, comando, conferir)
    except (ContextoInstalacaoError, LayoutPublicavelError, ProvisionamentoCheckpointError,
            coordenador.CoordenadorAtualizacaoError) as erro:
        raise ErroLancamentoGrafico("A instalação, as DACLs ou a integridade do host não foram comprovadas.") from erro
