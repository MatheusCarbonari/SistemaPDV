"""Sondagem de segurança do runner CI, sem alterar as verificações do PDV.

Usa apenas um executável do próprio Windows, arquivos temporários e perfil
AppContainer efêmero. Não imprime identificadores da conta, SIDs ou caminhos.
"""

from contextlib import ExitStack
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from services import diagnostico_win32 as win
from services.diagnostico_publicado_service import _confirmar_encerramento


def resumo(dados, sid_esperado=None):
    saida = {
        "is_appcontainer": dados["container"],
        "elevated": dados["elevado"],
        "has_restrictions": dados["restrito"],
        "integrity_sid": dados["integridade"],
        "capabilities_count": dados["capacidades"],
        "enabled_privileges": sorted(
            item["nome"] for item in dados["privilegios"] if item["habilitado"]
        ),
    }
    if sid_esperado is not None:
        saida["expected_appcontainer_sid_matches"] = dados["sid_container"] == sid_esperado
    return saida


def main():
    print("RUNNER_TOKEN: " + json.dumps(resumo(win.token(win.current())), sort_keys=True), flush=True)
    with tempfile.TemporaryDirectory(prefix="pdv-appcontainer-probe-") as pasta:
        imagem = Path(pasta) / "imagem.exe"
        shutil.copyfile(win.caminho_sistema("whoami.exe"), imagem)
        with ExitStack() as stack:
            sid, sid_texto = stack.enter_context(win.perfil(f"SistemaPDV.Diagnostico.{uuid4()}"))
            subprocess.run(
                [str(win.caminho_sistema("icacls.exe")), str(imagem),
                 "/grant:r", f"*{sid_texto}:RX"],
                capture_output=True, check=True, timeout=10,
            )
            job = stack.enter_context(win.job())
            leitura, escrita = win._abrir_canal_resposta("D:P(A;;GA;;;OW)")
            stack.enter_context(win.handle(leitura))
            stack.enter_context(win.handle(escrita))
            system32 = win.caminho_sistema("kernel32.dll").parent
            ambiente = {
                "LOCALAPPDATA": os.environ["LOCALAPPDATA"],
                "SystemRoot": str(system32.parent),
                "PATH": str(system32),
            }
            with win.duplicar_para_filho(leitura, win.LER_PIPE) as herdado:
                processo = win.criar_suspenso(
                    imagem, [], ambiente, sid, (herdado,), job,
                )
            stack.enter_context(win.handle(processo.processo))
            stack.enter_context(win.handle(processo.thread))
            try:
                info = win.token(processo.processo)
                print(
                    "CHILD_TOKEN: "
                    + json.dumps(resumo(info, sid_texto), sort_keys=True),
                    flush=True,
                )
            finally:
                _confirmar_encerramento(win, job, processo.processo)


if __name__ == "__main__":
    main()
