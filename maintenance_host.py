"""Host administrativo estável da instalação Windows."""

from __future__ import annotations

import ctypes
import json
import sys
from dataclasses import asdict
from pathlib import Path

COMANDO_DIAGNOSTICO = "--t60-diagnosticar-publicacao"
COMANDO_INSPECAO_GRAFICA = "--t60-inspecionar-checkpoint-grafico"
COMANDO_RECUPERACAO_GRAFICA = "--t60-recuperar-checkpoint-grafico"
_ENTRADA_SETUP_GRAFICO = "--t60-setup-graphic-trust"
_SETUP_SEM_POLITICA = 10
_SETUP_APTO = 11


def _executar_setup_grafico() -> int:
    from services.provisionamento_checkpoint_grafico_service import (
        ProvisionamentoCheckpointError,
        provisionar_checkpoint_inicial,
        sondar_provisionamento_setup,
    )

    try:
        if sys.stdin is None or sys.stdin.isatty():
            return 5
        prova = sys.stdin.readline(66)
        if not prova:
            return _SETUP_APTO if sondar_provisionamento_setup() else _SETUP_SEM_POLITICA
        if len(prova) != 65 or not prova.endswith("\n") or sys.stdin.read(1):
            return 5
        provisionar_checkpoint_inicial(prova_setup=prova[:-1])
    except (OSError, ValueError, ProvisionamentoCheckpointError):
        print("O provisionamento gráfico do Setup não pôde ser comprovado.", file=sys.stderr)
        return 1
    return 0


def administrador_elevado() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def main() -> int:
    if not administrador_elevado():
        return 5
    if sys.argv[1:] == [_ENTRADA_SETUP_GRAFICO]:
        return _executar_setup_grafico()
    if len(sys.argv) == 2 and sys.argv[1] in (COMANDO_INSPECAO_GRAFICA, COMANDO_RECUPERACAO_GRAFICA):
        from services.comandos_checkpoint_grafico_service import (
            executar_comando_checkpoint,
        )

        return executar_comando_checkpoint(recuperar=sys.argv[1] == COMANDO_RECUPERACAO_GRAFICA)
    if len(sys.argv) != 3 or sys.argv[1] != COMANDO_DIAGNOSTICO:
        return 2

    from services.protocolo_diagnostico_service import DIAGNOSTICO_HOMOLOGADO

    if not DIAGNOSTICO_HOMOLOGADO:
        print("Diagnóstico indisponível até homologação de integridade e isolamento.", file=sys.stderr)
        return 5

    from services.contexto_instalacao_service import (
        execucao_empacotada,
        obter_contexto_instalacao,
    )

    host = Path(sys.executable)
    if not execucao_empacotada() or Path(sys._MEIPASS) != host.parent / "_internal":
        return 5
    try:
        contexto = obter_contexto_instalacao()
        from services.diagnostico_publicado_service import (
            diagnosticar_aplicacao_publicada,
        )

        resultado = diagnosticar_aplicacao_publicada(contexto, sys.argv[2])
        print(json.dumps(asdict(resultado), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - A fronteira do diagnóstico mantém o retorno genérico.
        print("O diagnóstico técnico não pôde ser comprovado.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
