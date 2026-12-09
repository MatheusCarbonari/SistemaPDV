"""Entrada de console para a inspeção e recuperação administrativa B4.2."""

from __future__ import annotations

import json
import os
import sys

from services import coordenador_atualizacao_service as coordenador
from services.checkpoint_confianca_grafica_service import EstadoCheckpoint
from services.console_checkpoint_grafico_service import exigir_console_grafico
from services.contexto_instalacao_service import (
    NOME_LANCADOR_GRAFICO,
    ContextoInstalacaoError,
    resolver_contexto_instalacao,
)
from services.diagnostico_publicado_service import (
    DiagnosticoPublicadoError,
    _validar_host_supervisor,
)
from services.importacao_checkpoint_grafico_service import ImportacaoCheckpointError
from services.instancia_unica_service import SYNCHRONIZE, InstanciaUnicaError
from services.integridade_host_service import (
    NOME_INVENTARIO_LANCADOR_GRAFICO,
    NOME_RUNTIME_LANCADOR_GRAFICO,
    validar_integridade_lancador_grafico,
)
from services.layout_publicavel_service import (
    LayoutPublicavelError,
    _exigir_entrada_regular,
)
from services.provisionamento_checkpoint_grafico_service import (
    ProvisionamentoCheckpointError,
    obter_contexto_leitura_checkpoint,
)
from services.recuperacao_local_checkpoint_grafico_service import (
    inspecionar_checkpoint_local,
    recuperar_checkpoint_local,
)

# Somente um lançador dedicado que verifique o pin instalado antes do CreateProcess
# pode ser aprovado no runtime do host. Nenhum artefato foi aprovado nesta etapa.
_LANCADORES_APROVADOS: dict[str, str] = {}

_ERROS_CHECKPOINT = (
    OSError, ValueError, ContextoInstalacaoError, DiagnosticoPublicadoError,
    ImportacaoCheckpointError, InstanciaUnicaError, LayoutPublicavelError,
    ProvisionamentoCheckpointError, coordenador.CoordenadorAtualizacaoError,
)


class _EntradaCheckpointError(RuntimeError):
    """Pré-condição da entrada administrativa não comprovada."""


_ERROS_RECUPERACAO = _ERROS_CHECKPOINT + (_EntradaCheckpointError, KeyboardInterrupt)


def _exigir_console():
    try:
        exigir_console_grafico()
    except OSError as erro:
        raise _EntradaCheckpointError(str(erro)) from erro


def _exigir_lancamento_confiavel(contexto):
    pin = _LANCADORES_APROVADOS.get(contexto.ambiente_id)
    if pin is None:
        raise _EntradaCheckpointError("O ambiente ainda não tem um lançador gráfico aprovado.")

    win, host = _validar_host_supervisor(contexto)
    raiz = contexto.raiz_instalacao
    diretorio = raiz / "installer"
    caminho = diretorio / NOME_LANCADOR_GRAFICO
    with win.handle(win.open_process(win.QUERY_PROCESS | SYNCHRONIZE, False, os.getppid())) as pai:
        if win.imagem_processo(pai) != caminho or win.nascimento(pai) >= win.nascimento(host):
            raise _EntradaCheckpointError("O processo pai não comprova a origem do lançamento.")
        token_pai, token_host = win.token(pai), win.token(host)
        if not token_pai["elevado"] or token_pai["usuario"] != token_host["usuario"]:
            raise _EntradaCheckpointError("A sessão elevada do lançador não foi comprovada.")
        verificar = coordenador._verificar_acl_administrativa_windows
        coordenador._acls_publicacao(contexto, verificar, raiz, (raiz,), protegida=True)
        inventario = diretorio / NOME_INVENTARIO_LANCADOR_GRAFICO
        runtime = diretorio / NOME_RUNTIME_LANCADOR_GRAFICO
        coordenador._acls_publicacao(contexto, verificar, raiz, (diretorio,), protegida=True)
        coordenador._acls_publicacao(contexto, verificar, diretorio,
                                      (caminho, inventario, *coordenador._arvore_publicacao(runtime)))
        _exigir_entrada_regular(caminho, diretorio=False)
        with win.fixar_leitura(caminho):
            validar_integridade_lancador_grafico(diretorio, inventario, pin, instalado=True)
            if win.wait(pai, 0) != win.TIMEOUT:
                raise _EntradaCheckpointError("A presença do lançador não foi comprovada.")


def _fronteira_publica(fronteira):
    if fronteira is None:
        return None
    return {
        "sequence": fronteira.sequence,
        "record_sha256": fronteira.record_sha256,
        "history_sha256": fronteira.history_sha256,
        "utc_floor": fronteira.utc_floor.isoformat(),
    }


def _exibir_inspecao(contexto, inspecao):
    _imprimir({
        "state": inspecao.estado.value,
        "installation_id": contexto.instalacao_id,
        "product_id": contexto.produto_id,
        "environment_id": contexto.ambiente_id,
        "root_config_sha256": inspecao.root_config_sha256,
        "checkpoint_sha256": inspecao.checkpoint_sha256,
        "operation_id": inspecao.operation_id,
        "confirmed": _fronteira_publica(inspecao.confirmado),
        "candidate": _fronteira_publica(inspecao.candidato),
    })


def _imprimir(documento):
    print(json.dumps(documento, sort_keys=True, allow_nan=False), flush=True)


def executar_comando_checkpoint(*, recuperar: bool) -> int:
    """Aciona somente as operações B3 com a fonte autenticada B4.1."""
    try:
        _exigir_console()
        contexto = resolver_contexto_instalacao()
        _exigir_lancamento_confiavel(contexto)

        def obter_provisionado():
            # Também chamado pelo B3 dentro do mutex, após a confirmação.
            _exigir_lancamento_confiavel(contexto)
            return obter_contexto_leitura_checkpoint()

        observacao = inspecionar_checkpoint_local(
            contexto, obter_contexto_provisionado=obter_provisionado,
        )
        inspecao = observacao.documento
        _exibir_inspecao(contexto, inspecao)
        if not recuperar:
            return int(inspecao.estado is EstadoCheckpoint.INCOMPATIVEL)
        if inspecao.estado is not EstadoCheckpoint.PENDENTE or inspecao.operation_id is None:
            print("A recuperação exige uma pendência autenticada.", file=sys.stderr)
            return 5

        _exigir_console()
        print("Digite exatamente o UUID da pendência exibido acima para confirmar:", flush=True)
        resposta = sys.stdin.readline(len(inspecao.operation_id) + 2)
        if resposta != inspecao.operation_id + "\n":
            print("Confirmação ausente ou diferente. Recuperação cancelada.", file=sys.stderr)
            return 5
    except _EntradaCheckpointError as erro:
        print(str(erro), file=sys.stderr)
        return 5
    except KeyboardInterrupt:
        print("Operação cancelada.", file=sys.stderr)
        return 5
    except _ERROS_CHECKPOINT:
        print("A instalação ou o checkpoint gráfico não pôde ser comprovado.", file=sys.stderr)
        return 1

    try:
        recibo = recuperar_checkpoint_local(
            contexto, observacao, obter_contexto_provisionado=obter_provisionado,
        )
        _imprimir({
            "operacao_recuperacao": recibo.operacao_recuperacao,
            "operacao_pendente": recibo.operacao_pendente,
            "sequence": recibo.sequence,
            "record_sha256": recibo.record_sha256,
        })
    except _ERROS_RECUPERACAO:
        print("Recuperação não confirmada. Faça nova inspeção para verificar o estado atual.", file=sys.stderr)
        return 1
    return 0
