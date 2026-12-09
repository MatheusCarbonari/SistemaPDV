import os
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

import graphic_trust_launcher as launcher
from services import lancamento_checkpoint_grafico_service as grafico
from services.console_checkpoint_grafico_service import COMANDOS_GRAFICOS
from services.instancia_unica_service import SYNCHRONIZE
from tests.test_coordenador_atualizacao_service import _acl_valida, _criar_contexto
from tests.test_provisionamento_payload_windows import _powershell
from tools.instalador_windows import gerar_integridade_host

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Exige primitivas Win32.")


@pytest.fixture
def layout(tmp_path):
    contexto = _criar_contexto(tmp_path)
    raiz = contexto.raiz_instalacao
    build = tmp_path / "build"
    host = build / "Sistema-PDV-Maintenance"
    runtime = host / "_internal"
    runtime.mkdir(parents=True)
    (runtime / "python.dll").write_bytes(b"runtime inerte")
    (host / grafico.NOME_EXECUTAVEL_HOST).write_bytes(b"exe inerte")
    inventario = gerar_integridade_host(build)
    destino = host.rename(raiz / "maintenance")
    inventario = inventario.rename(destino / inventario.name)
    instalador = raiz / "installer"
    instalador.mkdir()
    imagem = instalador / grafico.NOME_LANCADOR_GRAFICO
    imagem.write_bytes(b"lancador inerte")
    (instalador / grafico.NOME_RUNTIME_LANCADOR_GRAFICO).mkdir()
    return SimpleNamespace(
        contexto=contexto, destino=destino, imagem=imagem,
        pin=sha256(inventario.read_bytes()).hexdigest(),
    )


@pytest.mark.parametrize("args", [[], ["--force"], [COMANDOS_GRAFICOS[0], "arquivo.exe"]])
def test_cli_recusa_argumentos_imprevistos(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["launcher.exe", *args])
    monkeypatch.setattr(grafico, "executar_host_grafico", lambda *_: pytest.fail("criou processo"))
    assert launcher.main() == 2


@pytest.mark.parametrize("caso", ["valido", "sem_elevacao", "caminho", "host_adulterado", "pin", "acl"])
def test_lancamento_exige_cadeia_instalada_antes_de_criar_filho(layout, monkeypatch, caso):
    from services import diagnostico_win32 as win

    contexto = layout.contexto
    imagem = layout.imagem
    if caso == "host_adulterado":
        (layout.destino / "_internal" / "python.dll").write_bytes(b"adulterado")
    elif caso == "caminho":
        imagem = imagem.with_name("outro.exe")
    monkeypatch.setattr(win, "token", lambda _: {
        "elevado": caso != "sem_elevacao", "container": False, "restrito": False,
    })
    monkeypatch.setattr(win, "imagem_processo", lambda _: imagem)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(imagem.parent / grafico.NOME_RUNTIME_LANCADOR_GRAFICO), raising=False)
    monkeypatch.setattr(grafico, "resolver_contexto_instalacao", lambda **_: contexto)
    monkeypatch.setattr(
        grafico.coordenador, "_ler_acls_windows",
        lambda caminhos, grupo: [({} if caso == "acl" else _acl_valida()) for _ in caminhos],
    )

    class RegistroTeste:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def pin_host(self):
            return "1" * 64 if caso == "pin" else layout.pin

    monkeypatch.setattr(grafico, "_RegistroGrafico", lambda _: RegistroTeste())

    def executar(_win, caminho, comando, conferir):
        assert caso == "valido"
        assert caminho == layout.destino / grafico.NOME_EXECUTAVEL_HOST
        assert comando == COMANDOS_GRAFICOS[0]
        conferir()
        return 37

    monkeypatch.setattr(grafico, "_executar_processo", executar)
    if caso == "valido":
        assert grafico.executar_host_grafico(COMANDOS_GRAFICOS[0]) == 37
    else:
        with pytest.raises(grafico.ErroLancamentoGrafico):
            grafico.executar_host_grafico(COMANDOS_GRAFICOS[0])


def test_fixacao_win32_impede_escrita_e_substituicao(layout):
    from services import diagnostico_win32 as win

    runtime = layout.destino / "_internal"
    arquivo = runtime / "python.dll"
    copia = layout.contexto.raiz_instalacao / "copia"
    copia.write_bytes(b"substituto")
    with grafico._fixar_host(win, layout.contexto.raiz_instalacao) as conferir:
        with pytest.raises(PermissionError):
            arquivo.write_bytes(b"alterado")
        with pytest.raises(PermissionError):
            copia.replace(arquivo)
        with pytest.raises(PermissionError):
            runtime.rename(layout.destino / "_movido")
        conferir()
        extra = runtime / "extra.dll"
        extra.write_bytes(b"entrada nova")
        with pytest.raises(grafico.ErroLancamentoGrafico, match="mudou"):
            conferir()
        extra.unlink()
    copia.replace(arquivo)
    assert arquivo.read_bytes() == b"substituto"


@pytest.fixture
def exe_teste(tmp_path):
    caminho = tmp_path / "inert.exe"
    compilacao = _powershell(r"""
$ErrorActionPreference = 'Stop'
Add-Type -OutputAssembly $env:PDV_INERT_EXE -OutputType ConsoleApplication -TypeDefinition '
using System;
using System.Threading;
public static class Inert {
    public static int Main(string[] args) {
        if (args.Length != 1) { return 2; }
        if (args[0] == "--t60-inspecionar-checkpoint-grafico") { return 37; }
        Thread.Sleep(30000);
        return 38;
    }
}
'
""", PDV_INERT_EXE=str(caminho))
    assert compilacao.returncode == 0, compilacao.stderr
    return caminho


def test_criacao_win32_direta_com_fixacao_e_codigo_de_saida(exe_teste, layout):
    from services import diagnostico_win32 as win

    imagem = layout.destino / grafico.NOME_EXECUTAVEL_HOST
    imagem.write_bytes(exe_teste.read_bytes())
    conferencias = []
    with grafico._fixar_host(win, layout.contexto.raiz_instalacao) as conferir:
        def tentar_substituir():
            with pytest.raises(PermissionError):
                exe_teste.replace(imagem)
            conferir()
            conferencias.append(True)

        retorno = grafico._executar_processo(win, imagem, COMANDOS_GRAFICOS[0], tentar_substituir)
    assert retorno == 37 and conferencias == [True]


def test_job_encerra_filho_se_lancador_cair(exe_teste, tmp_path):
    from services import diagnostico_win32 as win

    filho_pid = tmp_path / "child.pid"
    partir = tmp_path / "abort"
    script = """
import os
import sys
import time
from pathlib import Path
from services import diagnostico_win32 as win
from services import lancamento_checkpoint_grafico_service as grafico

imagem, pid, abortar = map(Path, sys.argv[1:])
with grafico._job_grafico(win) as job:
    info = grafico._criar_host_suspenso(win, imagem, '--t60-recuperar-checkpoint-grafico', job)
    with win.handle(info.processo), win.handle(info.thread):
        win.comprovar_associacao(job, info.processo, info.pid)
        win.retomar(info.thread)
        pid.write_text(str(info.pid), encoding='ascii')
        limite = time.monotonic() + 12
        while not abortar.exists() and time.monotonic() < limite:
            time.sleep(0.02)
        os._exit(42)
"""
    proc = subprocess.Popen(
        [sys.executable, "-B", "-c", script, os.fspath(exe_teste), os.fspath(filho_pid), os.fspath(partir)],
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        limite = time.monotonic() + 10
        while not filho_pid.exists() and proc.poll() is None and time.monotonic() < limite:
            time.sleep(0.02)
        if not filho_pid.exists():
            proc.kill()
            pytest.fail(proc.communicate()[1].decode(errors="replace"))
        with win.handle(win.open_process(win.QUERY_PROCESS | SYNCHRONIZE, False,
                                         int(filho_pid.read_text(encoding="ascii")))) as filho:
            assert win.wait(filho, 0) == win.TIMEOUT
            partir.touch()
            assert proc.wait(timeout=5) == 42
            assert win.wait(filho, 5000) == 0
            assert win.codigo_saida(filho) != 38
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)
