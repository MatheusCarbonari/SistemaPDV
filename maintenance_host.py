"""Host administrativo do diagnóstico técnico da publicação coordenada."""

from __future__ import annotations

import ctypes
from dataclasses import asdict
import json
from pathlib import Path
import sys


COMANDO_DIAGNOSTICO = "--t60-diagnosticar-publicacao"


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
    if len(sys.argv) != 3 or sys.argv[1] != COMANDO_DIAGNOSTICO:
        return 2

    from services.protocolo_diagnostico_service import DIAGNOSTICO_HOMOLOGADO

    if not DIAGNOSTICO_HOMOLOGADO:
        print("Diagnóstico indisponível até homologação de integridade e isolamento.", file=sys.stderr)
        return 5

    from services.contexto_instalacao_service import execucao_empacotada, obter_contexto_instalacao

    host = Path(sys.executable)
    if not execucao_empacotada() or Path(sys._MEIPASS) != host.parent / "_internal":
        return 5
    try:
        contexto = obter_contexto_instalacao()
        from services.diagnostico_publicado_service import diagnosticar_aplicacao_publicada

        resultado = diagnosticar_aplicacao_publicada(contexto, sys.argv[2])
        print(json.dumps(asdict(resultado), sort_keys=True, allow_nan=False))
    except Exception:
        print("O diagnóstico técnico não pôde ser comprovado.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
