"""Entrada terminal e não operacional do executável publicado."""

from contextlib import closing, ExitStack
import hashlib
from pathlib import Path
import sys

from services.protocolo_diagnostico_service import (
    ARGUMENTO_DIAGNOSTICO, CHECKS, CODIGO_RECUSA_DIAGNOSTICO, VARIAVEIS_CANAL,
    IdentidadeProcessoDiagnostico, enquadrar, validar_pedido,
)


def executar_entrada_diagnostica(argumentos, ambiente) -> int:
    if (
        argumentos != [ARGUMENTO_DIAGNOSTICO]
        or sys.platform != "win32" or not getattr(sys, "frozen", False)
        or not hasattr(sys, "_MEIPASS")
        or set(k for k in ambiente if k.startswith("PDV_DIAG_")) != set(VARIAVEIS_CANAL)
    ):
        return CODIGO_RECUSA_DIAGNOSTICO
    try:
        textos = [ambiente.pop(nome) for nome in VARIAVEIS_CANAL]
        handles = [int(texto) for texto in textos]
        if len(set(handles)) != 3 or any(
            not 0 < valor < 2**64 or str(valor) != texto for valor, texto in zip(handles, textos)
        ):
            return CODIGO_RECUSA_DIAGNOSTICO
        _atender(*handles)
    except Exception:
        # Nenhuma recusa inicia o PDV, abre UI de erro ou emite log operacional.
        return CODIGO_RECUSA_DIAGNOSTICO
    return 0


def _atender(canal, resposta, supervisor):
    from services import diagnostico_win32 as win

    with ExitStack() as stack:
        for objeto in (canal, resposta, supervisor):
            stack.enter_context(win.handle(objeto))
            win.exigir(win.set_handle(objeto, win.INHERIT, 0))
        win.comprovar_servidor_canal(canal, supervisor)
        win.comprovar_job_filho()
        processo = win.current()
        imagem = win.imagem_processo(processo)
        host = imagem.parents[2] / "maintenance" / "Sistema-PDV-Maintenance.exe"
        if (
            not imagem.samefile(Path(sys.executable))
            or Path(sys._MEIPASS) != imagem.parent / "_internal"
            or win.imagem_processo(supervisor) != host
        ):
            raise OSError("imagem do host ou do filho incompatível com o layout")
        with imagem.open("rb") as arquivo:
            sha256 = hashlib.file_digest(arquivo, "sha256").hexdigest()
        pedido, vinculo = validar_pedido(
            win.receber_quadro(canal),
            IdentidadeProcessoDiagnostico(win.exigir(win.process_id(processo)), win.nascimento(processo)),
            IdentidadeProcessoDiagnostico(win.exigir(win.process_id(supervisor)), win.nascimento(supervisor)),
            sha256,
        )
        win.comprovar_token(win.token(processo), pedido["sid"])
        conteudo = _verificar_runtime(vinculo)
        quadro = enquadrar({"pedido": pedido, "verificacoes": sorted(CHECKS), **conteudo})
        win.enviar_quadro(resposta, quadro)


def _verificar_runtime(vinculo):
    import _sqlite3
    import sqlite3

    import shiboken6
    from PySide6 import QtCore, QtGui, QtWidgets

    from database.contrato_estrutura import VERSAO_ESQUEMA, impressao_digital_contrato_estrutura
    from services.version_service import obter_identificacao_aplicativo

    identificacao = obter_identificacao_aplicativo()
    if (
        identificacao.versao != vinculo.versao or identificacao.identificador_build != vinculo.build
        or vinculo.versao_schema != VERSAO_ESQUEMA
        or vinculo.sha256_estrutura != impressao_digital_contrato_estrutura(VERSAO_ESQUEMA)
    ):
        raise ValueError("contrato embutido do executável diverge da publicação ou do schema")
    with closing(sqlite3.connect(":memory:")) as conexao:
        conexao.execute("CREATE TABLE sonda (valor INTEGER NOT NULL)")
        conexao.execute("INSERT INTO sonda VALUES (7)")
        if conexao.execute("SELECT valor FROM sonda").fetchall() != [(7,)]:
            raise RuntimeError("sonda do SQLite em memória falhou")
        versao_sqlite, = conexao.execute("SELECT sqlite_version()").fetchone()
        if type(conexao) is not _sqlite3.Connection or versao_sqlite != sqlite3.sqlite_version:
            raise RuntimeError("biblioteca SQLite distribuída divergente")
    app = QtWidgets.QApplication(["Sistema-PDV-Diagnostico", "-platform", "offscreen"])
    widget = QtWidgets.QWidget()
    try:
        app.processEvents()
        plataforma = app.platformName()
        if (
            plataforma != "offscreen" or any(janela.isVisible() for janela in app.topLevelWidgets())
            or not shiboken6.isValid(widget) or not QtCore.qVersion()
            or QtGui.QImage(2, 2, QtGui.QImage.Format.Format_RGB32).isNull()
        ):
            raise RuntimeError("runtime nativo ou Qt offscreen incompatível")
    finally:
        widget.close()
    return {"versao_sqlite": versao_sqlite, "plataforma_qt": plataforma}
