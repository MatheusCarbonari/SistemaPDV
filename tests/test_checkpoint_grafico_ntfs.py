"""Ensaios de persistência do checkpoint em processos Windows descartáveis."""

from base64 import b64decode, b64encode
import ctypes
from ctypes import wintypes
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from services import checkpoint_confianca_grafica_service as codec
from services import importacao_checkpoint_grafico_service as importador
from services.publicacao_aplicacao_service import sincronizar_volume_windows
from tests.test_checkpoint_confianca_grafica_service import documentos
from tests.test_confianca_grafica_service import vetor

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Ensaio de persistência Windows.")
SAIDA_INTERRUPCAO = 73
CORTES = [
    ("antes_da_substituicao", "initial"),
    ("pending_visivel", "pending"),
    ("pending_barreira_concluida", "pending"),
    ("confirmed_barreira_concluida", "confirmed"),
    ("concluido", "confirmed"),
]


def _exigir_ntfs_local(caminho):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    raizes = ctypes.create_unicode_buffer(32768)
    sistema = ctypes.create_unicode_buffer(64)
    obter_raiz = kernel.GetVolumePathNameW
    obter_raiz.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    obter_raiz.restype = wintypes.BOOL
    tipo = kernel.GetDriveTypeW
    tipo.argtypes = (wintypes.LPCWSTR,)
    tipo.restype = wintypes.UINT
    info = kernel.GetVolumeInformationW
    info.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPWSTR, wintypes.DWORD,
    )
    info.restype = wintypes.BOOL
    if not obter_raiz(str(caminho), raizes, len(raizes)):
        raise ctypes.WinError(ctypes.get_last_error())
    if tipo(raizes.value) != 3:
        pytest.skip("O diretório temporário precisa estar em volume fixo local.")
    if not info(raizes.value, None, 0, None, None, None, sistema, len(sistema)):
        raise ctypes.WinError(ctypes.get_last_error())
    if sistema.value != "NTFS":
        pytest.skip("O diretório temporário precisa estar em NTFS.")


def _worker():
    destino = Path(sys.argv[1])
    ponto = sys.argv[2]
    dados = json.load(sys.stdin)
    contexto = codec.ContextoLeituraCheckpoint(
        codec.IdentidadeCheckpoint(**dados["identidade"]),
        b64decode(dados["raiz"]), dados["key_id"], b64decode(dados["segredo"]),
    )
    ler = importador._ler_arquivo
    if ponto == "inspecionar":
        arquivo, _ = ler(destino)
        checkpoint = importador._autenticar(arquivo, contexto)
        print(json.dumps({
            "estado": checkpoint.estado.value,
            "digest": hashlib.sha256(arquivo).hexdigest(),
            "revogacoes": (
                list(checkpoint.confirmado.historico.registro.revoked_key_ids)
                if checkpoint.confirmado else []
            ),
        }))
        return

    gravar = importador._gravar_temporario

    def gravar_e_interromper(caminho, conteudo):
        original = gravar(caminho, conteudo)
        if ponto == "antes_da_substituicao":
            os._exit(SAIDA_INTERRUPCAO)
        return original

    def barreira(caminho):
        if ponto == "pending_visivel":
            os._exit(SAIDA_INTERRUPCAO)
        if dados["volume_real"]:
            sincronizar_volume_windows(caminho)

    importador._gravar_temporario = gravar_e_interromper
    importador.sincronizar_volume_windows = barreira
    anterior = ler(destino)
    for fase in ("pending", "confirmed"):
        anterior = importador._publicar(
            destino, anterior, b64decode(dados[fase]), contexto, ler, lambda: None, fase, dados["operacao"],
        )
        if ponto == fase + "_barreira_concluida":
            os._exit(SAIDA_INTERRUPCAO)


def _rodar_filho(destino, ponto, dados):
    return subprocess.run(
        [sys.executable, "-B", "-c",
         "from tests.test_checkpoint_grafico_ntfs import _worker; _worker()",
         str(destino), ponto],
        input=json.dumps(dados), capture_output=True, text=True, timeout=45,
    )


def _ensaiar(tmp_path, documentos, ponto, esperado, *, volume_real):
    _exigir_ntfs_local(tmp_path)
    destino = tmp_path / "checkpoint.json"
    contexto = documentos.contexto
    operacao = documentos.pendente["pending"]["operation_id"]
    candidato = documentos.confirmado["confirmed"]
    versoes = {
        "initial": documentos.inicial,
        "pending": {**documentos.inicial, "state": "pending",
                    "pending": {"operation_id": operacao, "candidate": candidato}},
        "confirmed": documentos.confirmado,
    }
    selados = {fase: codec.codificar_checkpoint(doc, contexto) for fase, doc in versoes.items()}
    importador._gravar_temporario(destino, selados["initial"])
    with pytest.raises(FileExistsError):
        importador._gravar_temporario(destino, b"deve permanecer intacto")
    if volume_real:
        sincronizar_volume_windows(tmp_path)

    dados = {
        "identidade": asdict(contexto.identidade),
        "raiz": b64encode(contexto.configuracao_raiz).decode(),
        "key_id": contexto.hmac_key_id, "segredo": b64encode(contexto.segredo).decode(),
        "operacao": operacao, "volume_real": volume_real,
        **{fase: b64encode(arquivo).decode() for fase, arquivo in selados.items()},
    }
    publicacao = _rodar_filho(destino, ponto, dados)
    assert publicacao.returncode == (0 if ponto == "concluido" else SAIDA_INTERRUPCAO), publicacao.stderr
    reabertura = _rodar_filho(destino, "inspecionar", dados)
    assert reabertura.returncode == 0, reabertura.stderr
    assert json.loads(reabertura.stdout) == {
        "estado": esperado,
        "digest": hashlib.sha256(selados[esperado]).hexdigest(),
        "revogacoes": ["revogada"] if esperado == "confirmed" else [],
    }


@pytest.mark.parametrize(("ponto", "esperado"), CORTES)
def test_checkpoint_win32_reabre_em_outro_processo(tmp_path, documentos, ponto, esperado):
    _ensaiar(tmp_path, documentos, ponto, esperado, volume_real=False)


@pytest.mark.parametrize(("ponto", "esperado"), CORTES)
def test_checkpoint_barreira_real_ntfs_e_processo_separado(tmp_path, documentos, ponto, esperado):
    if not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("A barreira de volume NTFS precisa de execução elevada específica.")
    _ensaiar(tmp_path, documentos, ponto, esperado, volume_real=True)
