"""Entrada dedicada de lançamento do host gráfico administrativo."""

import sys

from services.console_checkpoint_grafico_service import (
    COMANDOS_GRAFICOS,
    exigir_console_grafico,
)
from services.contexto_instalacao_service import ContextoInstalacaoError


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in COMANDOS_GRAFICOS:
        return 2
    try:
        exigir_console_grafico()
        from services.lancamento_checkpoint_grafico_service import executar_host_grafico
        return executar_host_grafico(sys.argv[1])
    except (ContextoInstalacaoError, OSError, KeyboardInterrupt) as erro:
        print(str(erro) or "Lançamento gráfico interrompido.", file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
