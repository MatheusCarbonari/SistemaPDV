"""Ensaios opt-in com o spec T59 real e diretórios fictícios no Windows."""

from contextlib import ExitStack
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest

from services.protocolo_diagnostico_service import (
    ARGUMENTO_DIAGNOSTICO, CODIGO_RECUSA_DIAGNOSTICO, VARIAVEIS_CANAL,
)


pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("SISTEMA_PDV_TESTAR_DIAGNOSTICO_CONGELADO") != "1",
    reason="build PyInstaller real opt-in no Windows de desenvolvimento/VM",
)
RAIZ = Path(__file__).resolve().parents[1]
HOST = "Sistema-PDV-Maintenance"
BUILD = "t60-c5c-teste"


@pytest.fixture(scope="module")
def distribuicao(tmp_path_factory):
    from tools.empacotamento_windows import preparar_fontes_build

    pytest.importorskip("PyInstaller")
    pasta = tmp_path_factory.mktemp("t60-c5c-binario")
    stage = pasta / "stage"
    stage.mkdir()
    preparar_fontes_build(RAIZ, stage, identificador_build=BUILD, commit_git="722f982")
    ambiente = {**os.environ, "SISTEMA_PDV_BUILD_STAGE": str(stage)}
    dist = pasta / "dist"
    _pyinstaller(pasta, dist, RAIZ / "packaging/windows/Sistema-PDV.spec", ambiente=ambiente)
    return dist


def _pyinstaller(pasta, dist, *parametros, ambiente=None):
    specpath = [] if str(parametros[-1]).endswith(".spec") else ["--specpath", str(pasta)]
    with (pasta / "build.log").open("wb") as log:
        resultado = subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(dist),
             "--workpath", str(pasta / "work"), *specpath, *map(str, parametros)],
            cwd=pasta, env=ambiente, stdout=log, stderr=subprocess.STDOUT, timeout=240,
        )
    assert resultado.returncode == 0, (pasta / "build.log").read_text(errors="replace")[-8000:]


def test_binarios_reais_recusam_comandos_nao_autorizados(distribuicao, tmp_path):
    imagem = distribuicao / "Sistema-PDV" / "Sistema-PDV.exe"
    host = distribuicao / HOST / f"{HOST}.exe"
    assert (host.parent / "_internal" / "python314.dll").is_file()
    casos = [
        ([ARGUMENTO_DIAGNOSTICO], {}),
        ([ARGUMENTO_DIAGNOSTICO], dict(zip(VARIAVEIS_CANAL, ("1", "2", "3")))),
        ([ARGUMENTO_DIAGNOSTICO, "--t59-smoke-test"], {}),
        (["--t59-smoke-test"], {"PDV_DIAG_PEDIDO": "1"}),
    ]
    base = {k: v for k, v in os.environ.items() if not k.startswith("PDV_DIAG_")}
    for argumentos, extras in casos:
        env = {**base, **extras, "LOCALAPPDATA": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"}
        assert subprocess.run([imagem, *argumentos], env=env, cwd=tmp_path, timeout=20).returncode == CODIGO_RECUSA_DIAGNOSTICO
    if not ctypes.windll.shell32.IsUserAnAdmin():
        assert subprocess.run([host, "--t60-diagnosticar-publicacao", str(uuid4())], cwd=tmp_path, timeout=20).returncode == 5
    assert not list(tmp_path.iterdir())


def test_binario_real_preserva_smoke_t59_em_diretorio_vazio(distribuicao, tmp_path):
    imagem = distribuicao / "Sistema-PDV" / "Sistema-PDV.exe"
    ambiente = {**os.environ, "LOCALAPPDATA": str(tmp_path), "QT_QPA_PLATFORM": "offscreen",
                "SISTEMA_PDV_SMOKE_BUILD_ID": BUILD, "SISTEMA_PDV_SMOKE_COMMIT_GIT": "722f982"}
    assert subprocess.run([imagem, "--t59-smoke-test"], env=ambiente, cwd=tmp_path, timeout=20).returncode == 0
    assert not list(tmp_path.iterdir())


@pytest.fixture
def appcontainer(distribuicao, tmp_path):
    from services import diagnostico_win32 as win

    payload = tmp_path / "versions" / "build-teste"
    shutil.copytree(distribuicao / "Sistema-PDV", payload)
    nome = f"SistemaPDV.Diagnostico.{uuid4()}"
    with win.perfil(nome) as (sid, sid_texto):
        subprocess.run([win.caminho_sistema("icacls.exe"), payload, "/grant", f"*{sid_texto}:(OI)(CI)RX"],
                       check=True, capture_output=True, timeout=20)
        yield payload / "Sistema-PDV.exe", sid, sid_texto


def _criar_suspenso(win, stack, imagem, sid, objeto_job):
    sistema = win.caminho_sistema("kernel32.dll").parent
    env = {"LOCALAPPDATA": os.environ["LOCALAPPDATA"], "SystemRoot": str(sistema.parent), "PATH": str(sistema)}
    ler, escrever = win._abrir_canal_resposta("D:P(A;;GA;;;OW)")
    stack.enter_context(win.handle(ler))
    stack.enter_context(win.handle(escrever))
    with win.duplicar_para_filho(ler, win.LER_PIPE) as handle:
        info = win.criar_suspenso(imagem, [ARGUMENTO_DIAGNOSTICO], env, sid, (handle,), objeto_job)
    stack.enter_context(win.handle(info.processo))
    stack.enter_context(win.handle(info.thread))
    return info


def test_job_real_impede_segundo_processo_e_drena(appcontainer):
    from services import diagnostico_win32 as win
    from services.diagnostico_publicado_service import _confirmar_encerramento

    imagem, sid, sid_texto = appcontainer
    with ExitStack() as stack:
        objeto_job = stack.enter_context(win.job())
        info = _criar_suspenso(win, stack, imagem, sid, objeto_job)
        win.comprovar_associacao(objeto_job, info.processo, info.pid)
        win.comprovar_token(win.token(info.processo), sid_texto)
        with pytest.raises(OSError):
            _criar_suspenso(win, stack, imagem, sid, objeto_job)
        _confirmar_encerramento(win, objeto_job, info.processo)
        assert win.membros(objeto_job) == ()
        assert win.wait(info.processo, 0) == 0


def test_lista_real_de_handles_exclui_handle_herdavel_nao_autorizado(appcontainer):
    from services import diagnostico_win32 as win
    from services.diagnostico_publicado_service import _confirmar_encerramento

    imagem, sid, _ = appcontainer
    duplicar = win.api(win.KERNEL, "DuplicateHandle", win.BOOL, win.H, win.H, win.H,
                       ctypes.POINTER(win.H), win.DWORD, win.BOOL, win.DWORD)
    kernelbase = ctypes.WinDLL(str(win.caminho_sistema("KernelBase.dll")), use_last_error=True)
    mesmo_objeto = win.api(kernelbase, "CompareObjectHandles", win.BOOL, win.H, win.H)
    with ExitStack() as stack:
        objeto_job = stack.enter_context(win.job())
        ler, escrever = win._abrir_canal_resposta("D:P(A;;GA;;;OW)")
        stack.enter_context(win.handle(ler))
        stack.enter_context(win.handle(escrever))
        extra = stack.enter_context(win.duplicar_para_filho(ler, win.LER_PIPE))
        info = _criar_suspenso(win, stack, imagem, sid, objeto_job)
        observado = win.H()
        if duplicar(info.processo, extra, win.current(), ctypes.byref(observado), 0, False, 2):
            with win.handle(observado.value):
                assert not mesmo_objeto(extra, observado)
        else:
            assert ctypes.get_last_error() == 6  # ERROR_INVALID_HANDLE
        _confirmar_encerramento(win, objeto_job, info.processo)


def test_imagem_real_no_appcontainer_recusa_canal_e_host_forjados(appcontainer, monkeypatch):
    from database.contrato_estrutura import VERSAO_ESQUEMA, impressao_digital_contrato_estrutura
    from services import diagnostico_win32 as win
    from services.diagnostico_publicado_service import (
        DiagnosticoPublicadoError, _identificar_imagem, _supervisionar,
    )
    from services.protocolo_diagnostico_service import VinculoDiagnostico

    imagem, sid, sid_texto = appcontainer
    resumo = hashlib.sha256(imagem.read_bytes()).hexdigest()
    vinculo = VinculoDiagnostico(
        str(uuid4()), str(uuid4()), "HOMOLOGACAO", "hom", "pdv", "fixture",
        "0.1.0", BUILD, resumo, "a" * 64, "b" * 64, VERSAO_ESQUEMA,
        impressao_digital_contrato_estrutura(VERSAO_ESQUEMA),
    )
    monkeypatch.setattr(win, "canal_pedido", lambda: win._abrir_canal_pedido("D:P(A;;GA;;;OW)"))
    monkeypatch.setattr(win, "canal_resposta", lambda: win._abrir_canal_resposta("D:P(A;;GA;;;OW)"))
    with pytest.raises(DiagnosticoPublicadoError, match="código 41"):
        _supervisionar(
            win, imagem, vinculo, _identificar_imagem(imagem, resumo), win.current(), sid, sid_texto, nonce=bytes(32),
        )


def test_supervisor_terminado_encerra_imagem_real_ainda_suspensa(appcontainer):
    from services import diagnostico_win32 as win

    imagem, _, sid_texto = appcontainer
    with subprocess.Popen([sys.executable, "-m", "tests.test_diagnostico_pyinstaller_windows"],
                          cwd=RAIZ, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as supervisor:
        from concurrent.futures import ThreadPoolExecutor

        try:
            supervisor.stdin.write(json.dumps([str(imagem), sid_texto]) + "\n")
            supervisor.stdin.close()
            with ThreadPoolExecutor(max_workers=1) as pool:
                futuro = pool.submit(supervisor.stdout.readline)
                try:
                    linha = futuro.result(timeout=20)
                except TimeoutError:
                    supervisor.kill()
                    raise
            assert linha, supervisor.stderr.read()
            with win.handle(win.open_process(0x100000, False, int(linha))) as filho:
                assert win.wait(filho, 0) == win.TIMEOUT
                supervisor.kill()
                supervisor.wait(timeout=5)
                assert win.wait(filho, 3000) == 0
        finally:
            if supervisor.poll() is None:
                supervisor.kill()


def test_diagnostico_autenticado_no_payload_real_em_vm_elevada(appcontainer, tmp_path):
    from services import diagnostico_win32 as win

    if not win.token(win.current())["elevado"]:
        pytest.skip("o canal privado exige supervisor realmente elevado")
    imagem, _, sid = appcontainer
    condutor = tmp_path / "condutor.py"
    condutor.write_text(
        '''from pathlib import Path
import hashlib, json, secrets, sys
from uuid import uuid4
from database.contrato_estrutura import VERSAO_ESQUEMA, impressao_digital_contrato_estrutura
from services import diagnostico_win32 as win
from services.diagnostico_publicado_service import _identificar_imagem, _supervisionar
from services.protocolo_diagnostico_service import VinculoDiagnostico
import ctypes
imagem = Path(sys.argv[1])
resumo = hashlib.sha256(imagem.read_bytes()).hexdigest()
vinculo = VinculoDiagnostico(str(uuid4()), str(uuid4()), "HOMOLOGACAO", "hom", "pdv", "teste",
    "0.1.0", "t60-c5c-teste", resumo, "a" * 64, "b" * 64, VERSAO_ESQUEMA,
    impressao_digital_contrato_estrutura(VERSAO_ESQUEMA))
sid = win.P()
converter = win.api(win.ADVAPI, "ConvertStringSidToSidW", win.BOOL, win.W.LPCWSTR, ctypes.POINTER(win.P))
win.exigir(converter(sys.argv[2], ctypes.byref(sid)))
try:
    resultado = _supervisionar(win, imagem, vinculo, _identificar_imagem(imagem, resumo),
                               win.current(), sid, sys.argv[2], nonce=secrets.token_bytes(32))
    print(json.dumps({"plataforma_qt": resultado.plataforma_qt}))
    raise SystemExit(resultado.codigo_saida)
finally:
    win.local_free(sid)
''', encoding="utf-8",
    )
    dist_host = tmp_path / "dist-host"
    _pyinstaller(tmp_path, dist_host, "--onedir", "--name", HOST, "--paths", RAIZ, condutor)
    host_dir = tmp_path / "maintenance"
    shutil.copytree(dist_host / HOST, host_dir)
    resultado = subprocess.run([host_dir / f"{HOST}.exe", imagem, sid],
                               cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert resultado.returncode == 0, resultado.stderr
    assert json.loads(resultado.stdout)["plataforma_qt"] == "offscreen"


if __name__ == "__main__":
    import time
    from services import diagnostico_win32 as win

    imagem, sid_texto = json.loads(sys.stdin.readline())
    sid = win.P()
    converter = win.api(win.ADVAPI, "ConvertStringSidToSidW", win.BOOL, win.W.LPCWSTR, ctypes.POINTER(win.P))
    win.exigir(converter(sid_texto, ctypes.byref(sid)))
    try:
        with ExitStack() as stack:
            objeto_job = stack.enter_context(win.job())
            info = _criar_suspenso(win, stack, Path(imagem), sid, objeto_job)
            print(info.pid, flush=True)
            time.sleep(30)
    finally:
        win.local_free(sid)
