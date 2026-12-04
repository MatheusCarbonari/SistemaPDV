"""Identificação e remoção conservadora de staging do checkpoint gráfico."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha256
import hmac
import logging
import os
import re
import stat
import sys

from services.checkpoint_confianca_grafica_service import MAX_CHECKPOINT, inspecionar_checkpoint
from services.layout_publicavel_service import _exigir_entrada_regular

_PADRAO = re.compile(r"\.checkpoint\.json\.v1\.([0-9a-f]{32})\.(pending|confirmed)\.([0-9a-f]{64})\.tmp")
_DOMINIO = b"Sistema-PDV:graphic-checkpoint-staging:v1\x00"
_LOG = logging.getLogger(__name__)

_GENERIC_READ = 0x80000000
_DELETE = 0x00010000
_FILE_SHARE_READ = 1
_OPEN_EXISTING = 3
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_DISPOSITION_INFO = 4


def _selo(provisionado, operacao, fase, fisico, dados):
    volume, arquivo = fisico[:2]
    mensagem = "|".join((
        provisionado.identidade.installation_id,
        sha256(provisionado.configuracao_raiz).hexdigest(), provisionado.hmac_key_id,
        operacao, fase, str(volume), str(arquivo), sha256(dados).hexdigest(),
    ))
    return hmac.digest(provisionado.segredo, _DOMINIO + mensagem.encode("ascii"), "sha256").hex()


def nome_temporario_selado(provisionado, operacao, fase, fisico, dados):
    operacao = operacao.replace("-", "")
    selo = _selo(provisionado, operacao, fase, fisico, dados)
    return f".checkpoint.json.v1.{operacao}.{fase}.{selo}.tmp"


@contextmanager
def _abrir_para_excluir(caminho):
    # Mantém apenas compartilhamento de leitura e abre o próprio reparse point.
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    abrir = kernel.CreateFileW
    abrir.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    abrir.restype = wintypes.HANDLE
    fechar = kernel.CloseHandle
    fechar.argtypes = (wintypes.HANDLE,)
    fechar.restype = wintypes.BOOL
    handle = abrir(
        os.fspath(caminho), _GENERIC_READ | _DELETE, _FILE_SHARE_READ, None,
        _OPEN_EXISTING, _FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())

    def excluir():
        marcar = kernel.SetFileInformationByHandle
        marcar.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        marcar.restype = wintypes.BOOL
        disposicao = wintypes.BOOLEAN(1)
        if not marcar(handle, _FILE_DISPOSITION_INFO, ctypes.byref(disposicao), ctypes.sizeof(disposicao)):
            raise ctypes.WinError(ctypes.get_last_error())

    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        fechar(handle)
        raise
    with os.fdopen(fd, "rb") as arquivo:
        yield arquivo, excluir


def _mesmo_arquivo(caminho, estado):
    observado = _exigir_entrada_regular(caminho, diretorio=False)
    return os.path.samestat(estado, observado)


def _coberto_pelo_confirmado(dados, provisionado, confirmado, fase, operacao):
    inspecao = inspecionar_checkpoint(dados, provisionado)
    if inspecao.checkpoint is None or inspecao.estado.value != fase:
        return False
    if fase == "pending":
        pendente = inspecao.checkpoint.pendente
        if pendente.operation_id.replace("-", "") != operacao:
            return False
        candidato = pendente.candidate
    else:
        candidato = inspecao.checkpoint.confirmado
    return (
        candidato.historico == confirmado.historico
        and candidato.last_confirmed_utc <= confirmado.last_confirmed_utc
    )


def _remover_se_comprovado(caminho, campos, provisionado, confirmado, comprovar_arquivo, mesma_base):
    comprovar_arquivo(caminho)
    anterior = _exigir_entrada_regular(caminho, diretorio=False)
    with _abrir_para_excluir(caminho) as (arquivo, excluir):
        fisico = os.fstat(arquivo.fileno())
        if (
            not stat.S_ISREG(fisico.st_mode) or fisico.st_nlink != 1 or not fisico.st_ino
            or getattr(fisico, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
            or not os.path.samestat(anterior, fisico) or not 0 < fisico.st_size <= MAX_CHECKPOINT
        ):
            return
        dados = arquivo.read(MAX_CHECKPOINT + 1)
        operacao, fase, selo = campos
        if len(dados) != fisico.st_size or not hmac.compare_digest(
            selo, _selo(provisionado, operacao, fase, (fisico.st_dev, fisico.st_ino), dados),
        ):
            return
        if not _coberto_pelo_confirmado(dados, provisionado, confirmado, fase, operacao):
            return
        comprovar_arquivo(caminho)
        if mesma_base() and _mesmo_arquivo(caminho, fisico):
            excluir()


def limpar_temporarios_confirmados(diretorio, provisionado, confirmado, comprovar_arquivo, mesma_base):
    """Executa sob o mutex, em área já comprovada e com checkpoint confirmado."""
    if sys.platform != "win32" or confirmado is None:
        return
    try:
        _exigir_entrada_regular(diretorio, diretorio=True)
        for caminho in diretorio.iterdir():
            nome = _PADRAO.fullmatch(caminho.name)
            if nome is None:
                continue
            try:
                _remover_se_comprovado(
                    caminho, nome.groups(), provisionado, confirmado, comprovar_arquivo, mesma_base,
                )
            except (OSError, RuntimeError):
                _LOG.warning("Um temporário do checkpoint foi preservado por falha de verificação ou remoção.")
    except (OSError, RuntimeError):
        _LOG.warning("Não foi possível enumerar com segurança os temporários do checkpoint.")
