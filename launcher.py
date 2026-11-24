"""Launcher estável do layout versionado T60-C.4A."""

from __future__ import annotations

import subprocess
import sys

from services.contexto_instalacao_service import (
    ContextoInstalacaoError,
    obter_contexto_instalacao,
    verificar_estado_manutencao,
)
from services.layout_publicavel_service import (
    LayoutPublicavelError,
    validar_seletor_ativo,
)


def main() -> int:
    try:
        contexto = obter_contexto_instalacao()
        verificar_estado_manutencao(contexto)
        selecao = validar_seletor_ativo(
            contexto.raiz_instalacao,
            produto_id=contexto.produto_id,
            ambiente=contexto.ambiente.value,
            ambiente_id=contexto.ambiente_id,
            instalacao_id=contexto.instalacao_id or "",
        )
        processo = subprocess.run(
            [str(selecao.executavel), *sys.argv[1:]],
            cwd=selecao.raiz_payload,
            check=False,
            close_fds=True,
        )
        return processo.returncode
    except (ContextoInstalacaoError, LayoutPublicavelError, OSError) as erro:
        from services.instancia_unica_service import exibir_erro_inicializacao_segura

        exibir_erro_inicializacao_segura(str(erro))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
