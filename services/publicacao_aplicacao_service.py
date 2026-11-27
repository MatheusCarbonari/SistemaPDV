"""Preparação imutável do payload e primitivas de publicação local Windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
import sys

from services.layout_publicavel_service import (
    CONTRATO_INTEGRIDADE_PAYLOAD_VERSAO,
    CONTRATO_SELETOR_VERSAO,
    NOME_EXECUTAVEL_PAYLOAD,
    criar_identificador_versao,
    serializar_json_canonico,
)
from services.contexto_instalacao_service import ContextoInstalacao
from services.integridade_host_service import NOME_INVENTARIO_HOST
from services.manifesto_pacote_service import ResultadoVerificacaoPacote


_ARTEFATOS_T59 = {
    "build-report.json", "payload-integrity.json", "Sistema-PDV-Launcher.exe",
    "Sistema-PDV-Maintenance.exe",
    NOME_INVENTARIO_HOST,
}


def documentos_publicacao(
    contexto: ContextoInstalacao, pacote: ResultadoVerificacaoPacote
) -> tuple[dict, dict]:
    versao = criar_identificador_versao(pacote.versao_aplicativo_destino, pacote.build_id)
    arquivos = []
    for nome, tamanho, resumo in pacote.arquivos:
        caminho = PurePosixPath(nome)
        if caminho.parts[0] == "Sistema-PDV-Maintenance" and (
            caminho.parts == ("Sistema-PDV-Maintenance", "Sistema-PDV-Maintenance.exe")
            or (len(caminho.parts) >= 3 and caminho.parts[1] == "_internal")
        ):
            continue  # Host estável do instalador. C.4 publica somente o payload.
        if caminho.parts[0] != "Sistema-PDV" or len(caminho.parts) < 2:
            if nome not in _ARTEFATOS_T59:
                raise ValueError("O pacote possui conteúdo fora do layout T59 reconhecido.")
            continue
        if caminho.parts[1].casefold() in {
            "administrative", "backups", "config", "data", "logs", "maintenance",
            "versions", "installation.json", "active-version.json",
        }:
            raise ValueError("O pacote mistura estado da instalação com o payload T59.")
        arquivos.append(
            {"path": PurePosixPath(*caminho.parts[1:]).as_posix(),
             "size": tamanho, "sha256": resumo}
        )
    if not any(item["path"] == NOME_EXECUTAVEL_PAYLOAD for item in arquivos):
        raise ValueError("O inventário assinado não contém o executável T59.")
    identidade = {
        "product_id": contexto.produto_id,
        "application_version": pacote.versao_aplicativo_destino,
        "version_id": versao,
        "package_id": pacote.pacote_id,
        "build_id": pacote.build_id,
    }
    inventario = {
        **identidade,
        "contract_version": CONTRATO_INTEGRIDADE_PAYLOAD_VERSAO,
        "files": sorted(arquivos, key=lambda item: item["path"].casefold()),
    }
    seletor = {
        **identidade,
        "contract_version": CONTRATO_SELETOR_VERSAO,
        "environment": contexto.ambiente.value,
        "environment_id": contexto.ambiente_id,
        "installation_id": contexto.instalacao_id,
        "payload_path": f"versions/{versao}",
        "executable_path": f"versions/{versao}/{NOME_EXECUTAVEL_PAYLOAD}",
        "integrity_path": f"maintenance/integrity/{versao}.json",
        "integrity_sha256": sha256_documento(inventario),
    }
    return seletor, inventario


def bytes_documento(documento: dict) -> bytes:
    return serializar_json_canonico(documento) + b"\n"


def sha256_documento(documento: dict) -> str:
    return hashlib.sha256(bytes_documento(documento)).hexdigest()


def gravar_novo(caminho: Path, conteudo: bytes) -> None:
    with caminho.open("xb") as arquivo:
        arquivo.write(conteudo)
        arquivo.flush()
        os.fsync(arquivo.fileno())


def copiar_arquivo_assinado(origem: Path, destino: Path, tamanho: int, sha256: str) -> None:
    resumo = hashlib.sha256()
    total = 0
    with origem.open("rb") as entrada:
        estado = os.fstat(entrada.fileno())
        if not stat.S_ISREG(estado.st_mode) or estado.st_nlink != 1 or estado.st_size != tamanho:
            raise OSError("A entrada assinada não é um arquivo regular com vínculo único.")
        with destino.open("xb") as saida:
            while bloco := entrada.read(1024 * 1024):
                total += len(bloco)
                if total > tamanho:
                    raise OSError("O arquivo em staging cresceu durante a cópia.")
                resumo.update(bloco)
                saida.write(bloco)
            if total != tamanho or resumo.hexdigest() != sha256:
                raise OSError("Os bytes copiados divergem do inventário assinado.")
            saida.flush()
            os.fsync(saida.fileno())


def substituir_seletor_windows(temporario: Path, destino: Path) -> None:
    if sys.platform != "win32" or temporario.parent != destino.parent:
        raise OSError("O seletor exige substituição local no mesmo diretório Windows.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    mover = kernel.MoveFileExW
    mover.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    mover.restype = wintypes.BOOL
    # REPLACE_EXISTING | WRITE_THROUGH, sem COPY_ALLOWED ou agendamento no boot.
    if not mover(os.fspath(temporario), os.fspath(destino), 0x1 | 0x8):
        raise ctypes.WinError(ctypes.get_last_error())


def sincronizar_volume_windows(caminho: Path) -> None:
    """Usa a barreira documentada para dados e metadados do volume NTFS local."""
    if sys.platform != "win32":
        raise OSError("A durabilidade da publicação exige Windows.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    raiz = ctypes.create_unicode_buffer(32768)
    volume = ctypes.create_unicode_buffer(32768)
    sistema = ctypes.create_unicode_buffer(64)
    kernel.GetVolumePathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    kernel.GetVolumePathNameW.restype = wintypes.BOOL
    kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    kernel.GetDriveTypeW.restype = wintypes.UINT
    kernel.GetVolumeInformationW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPDWORD,
        wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPWSTR, wintypes.DWORD,
    )
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    kernel.GetVolumeNameForVolumeMountPointW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
    )
    kernel.GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL
    if not kernel.GetVolumePathNameW(os.fspath(caminho), raiz, len(raiz)):
        raise ctypes.WinError(ctypes.get_last_error())
    if kernel.GetDriveTypeW(raiz.value) != 3:  # DRIVE_FIXED
        raise OSError("A publicação exige volume fixo e local.")
    if not kernel.GetVolumeInformationW(raiz.value, None, 0, None, None, None,
                                       sistema, len(sistema)):
        raise ctypes.WinError(ctypes.get_last_error())
    if sistema.value != "NTFS":
        raise OSError("A publicação exige um volume NTFS.")
    if not kernel.GetVolumeNameForVolumeMountPointW(raiz.value, volume, len(volume)):
        raise ctypes.WinError(ctypes.get_last_error())
    abrir = kernel.CreateFileW
    abrir.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                      wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    abrir.restype = wintypes.HANDLE
    kernel.FlushFileBuffers.argtypes = (wintypes.HANDLE,)
    kernel.FlushFileBuffers.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = abrir(volume.value.rstrip("\\"), 0x40000000, 0x3, None, 3, 0, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel.FlushFileBuffers(handle):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)
